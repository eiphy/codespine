"""End-to-end orchestration pipeline: discovery -> parsers -> CodeFacts -> analysis -> report."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from codespine.analysis import (
    analyze_entrypoints_and_config,
    analyze_hygiene,
    cluster_concepts,
    prepare_analysis_facts,
    score_concepts,
)
from codespine.analysis.clustering import is_test_module
from codespine.config import CodeSpineConfig, load_config
from codespine.discovery import DiscoveredFile, discover_files, discover_project_scripts
from codespine.ir.boundary import EntrypointFact
from codespine.ir.facts import (
    FACTS_SCHEMA_VERSION,
    CallBinding,
    CodeFacts,
    ConversionFact,
    FieldMapFact,
    FlowEdge,
    FunctionFact,
    ImportFact,
    ModuleFacts,
    ParamFact,
    ParseError,
    assign_component_hierarchy,
    match_component_boundary,
)
from codespine.ir.health import compute_health_summary
from codespine.ir.report import AnalysisReport, ComponentMode
from codespine.parsers import FactExtractor, default_extractors

_GENERIC_ROOT_SEGMENTS: frozenset[str] = frozenset({"src", "lib", "python", "app", "packages"})


@dataclass(frozen=True, slots=True)
class AnalyzeOptions:
    """Configuration options controlling discovery, scoring, and Markdown budget."""

    top: int = 20
    min_modules: int = 2
    exclude: tuple[str, ...] = ()
    include_tests: bool = False
    include_generated: bool = False
    md_token_budget: int = 4000
    config_path: Path | None = None
    no_config: bool = False
    ignore_components: bool = False
    config: CodeSpineConfig | None = None

    def __post_init__(self) -> None:
        if self.top < 1:
            raise ValueError(f"top must be >= 1, got {self.top}")
        if self.min_modules < 1:
            raise ValueError(f"min_modules must be >= 1, got {self.min_modules}")
        if self.md_token_budget < 100:
            raise ValueError(f"md_token_budget must be >= 100, got {self.md_token_budget}")
        if self.config_path is not None and self.no_config:
            raise ValueError("--config and --no-config cannot be used together")


def _sanitize_scope_token(raw: str) -> str:
    token = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_")
    if not token:
        return "root"
    return f"r_{token}" if token[0].isdigit() else token


def _derive_root_labels(roots: Sequence[Path]) -> dict[Path, str]:
    if len(roots) <= 1:
        return {}
    meaningful_parts: list[tuple[str, ...]] = []
    for r in roots:
        parts = [
            _sanitize_scope_token(p)
            for p in r.parts
            if p not in {"/", "\\"} and p.lower() not in _GENERIC_ROOT_SEGMENTS
        ]
        if not parts:
            parts = [_sanitize_scope_token(r.name or "root")]
        meaningful_parts.append(tuple(parts))

    depths = [1] * len(roots)
    max_depth = max((len(p) for p in meaningful_parts), default=1)
    for _ in range(max_depth + 1):
        labels = [
            "_".join(p[-min(len(p), d) :]) for p, d in zip(meaningful_parts, depths, strict=True)
        ]
        by_lbl: dict[str, list[int]] = defaultdict(list)
        for idx, lbl in enumerate(labels):
            by_lbl[lbl].append(idx)
        clashes = [idxs for idxs in by_lbl.values() if len(idxs) > 1]
        if not clashes:
            break
        progressed = False
        for idxs in clashes:
            for idx in idxs:
                if depths[idx] < len(meaningful_parts[idx]):
                    depths[idx] += 1
                    progressed = True
        if not progressed:
            break

    result: dict[Path, str] = {}
    seen: dict[str, int] = defaultdict(int)
    for r, parts, d in zip(roots, meaningful_parts, depths, strict=True):
        lbl = "_".join(parts[-min(len(parts), d) :]) or "root"
        cnt = seen[lbl]
        seen[lbl] += 1
        result[r] = lbl if cnt == 0 else f"{lbl}_{cnt + 1}"
    return result


def _rewrite_scoped_ref(ref: str, scope_label: str, raw_tops: frozenset[str]) -> str:
    if not ref:
        return ref
    if ref.startswith("<ret:") and ref.endswith(">"):
        inner = _rewrite_scoped_ref(ref[5:-1], scope_label, raw_tops)
        return f"<ret:{inner}>"
    head = ref.split(".", 1)[0]
    return f"{scope_label}.{ref}" if head in raw_tops else ref


def _collect_fn_local_vars(fn: FunctionFact) -> set[str]:
    names = {p.name for p in fn.params}
    for e in fn.assignments:
        if e.target and not e.target.startswith("<") and "." not in e.target:
            names.add(e.target)
    for c in fn.calls:
        if c.return_var and c.return_var != "<return>" and "." not in c.return_var:
            names.add(c.return_var)
    return names


def _namespace_colliding_root_module(
    mod: ModuleFacts,
    *,
    scope_label: str,
    raw_tops: frozenset[str],
    root_type_qnames: frozenset[str],
    prefix_module: bool,
) -> ModuleFacts:
    if not prefix_module:
        return replace(mod, root_scope=scope_label)

    def _rw(val: str) -> str:
        return _rewrite_scoped_ref(val, scope_label, raw_tops)

    new_mod_id = f"{scope_label}.{mod.module_id}"
    new_pkg_id = f"{scope_label}.{mod.package_id}" if mod.package_id else scope_label
    imported_type_refs = {
        f"{imp.source_module}.{imp.symbol}"
        for imp in mod.imports
        if imp.source_module
        and imp.symbol != "*"
        and imp.source_module.split(".", 1)[0] in raw_tops
    } | set(root_type_qnames)

    entrypoints = tuple(
        replace(
            ep,
            entrypoint_id=(
                ep.entrypoint_id.replace(f":{mod.module_id}", f":{new_mod_id}", 1)
                if f":{mod.module_id}" in ep.entrypoint_id
                else f"{ep.entrypoint_id}@{scope_label}"
            ),
            module_id=new_mod_id,
        )
        for ep in mod.entrypoints
    )
    config_reads = tuple(
        replace(
            cr,
            enclosing_symbol=(
                _rw(cr.enclosing_symbol) if cr.enclosing_symbol != "<module>" else "<module>"
            ),
        )
        for cr in mod.config_reads
    )
    imports = tuple(
        ImportFact(
            source_module=(new_src := (_rw(imp.source_module) if imp.source_module else "")),
            symbol=(
                new_src if (imp.source_module and imp.symbol == imp.source_module) else imp.symbol
            ),
            alias=imp.alias,
            is_private=imp.is_private,
            line=imp.line,
        )
        for imp in mod.imports
    )
    types = tuple(
        replace(
            tf,
            qualified_name=f"{scope_label}.{tf.qualified_name}",
            field_type_refs={k: tuple(_rw(r) for r in v) for k, v in tf.field_type_refs.items()},
            bases=tuple(_rw(b) for b in tf.bases),
        )
        for tf in mod.types
    )
    functions: list[FunctionFact] = []
    for fn in mod.functions:
        local_vars = _collect_fn_local_vars(fn)
        rewritten_assigns = tuple(
            FlowEdge(
                source=(
                    _rw(e.source)
                    if (
                        e.source.startswith("<ret:")
                        or (
                            e.kind == "assign"
                            and e.source in imported_type_refs
                            and e.source not in local_vars
                        )
                    )
                    else e.source
                ),
                target=e.target,
                line=e.line,
                kind=e.kind,
            )
            for e in fn.assignments
        )
        rewritten_rts = tuple(
            ConversionFact(
                source_var=rt.source_var,
                source_kind=rt.source_kind,
                target_var=(
                    _rw(rt.target_var)
                    if (
                        rt.target_kind == "record"
                        and rt.target_var
                        and rt.target_var != "<return>"
                        and rt.target_var not in local_vars
                    )
                    else rt.target_var
                ),
                target_kind=rt.target_kind,
                via=rt.via,
                line=rt.line,
            )
            for rt in fn.roundtrips
        )
        rewritten_ser = tuple(
            _rw(sv) if (sv.startswith("<ret:") and sv.endswith(">")) else sv
            for sv in fn.serialized_vars
        )
        functions.append(
            FunctionFact(
                qualified_name=f"{scope_label}.{fn.qualified_name}",
                name=fn.name,
                line=fn.line,
                is_constructor_for=_rw(fn.is_constructor_for) if fn.is_constructor_for else None,
                params=tuple(
                    ParamFact(p.name, tuple(_rw(r) for r in p.type_refs), p.is_generic_or_untyped)
                    for p in fn.params
                ),
                return_type_refs=tuple(_rw(r) for r in fn.return_type_refs),
                assignments=rewritten_assigns,
                calls=tuple(
                    CallBinding(
                        _rw(c.callee), c.arg_var, c.param_name, c.param_index, c.return_var, c.line
                    )
                    for c in fn.calls
                ),
                key_accesses=fn.key_accesses,
                renames=fn.renames,
                roundtrips=rewritten_rts,
                attr_accesses=fn.attr_accesses,
                field_mappings=tuple(
                    FieldMapFact(
                        fm.src_var,
                        fm.src_field,
                        _rw(fm.dst_type) if fm.dst_type else None,
                        fm.dst_field,
                        fm.line,
                    )
                    for fm in fn.field_mappings
                ),
                anchor_refs=fn.anchor_refs,
                serialized_vars=rewritten_ser,
            )
        )
    return replace(
        mod,
        module_id=new_mod_id,
        package_id=new_pkg_id,
        root_scope=scope_label,
        entrypoints=entrypoints,
        config_reads=config_reads,
        imports=imports,
        types=types,
        functions=tuple(functions),
    )


def _plan_multi_root_scopes(
    roots: Sequence[Path],
    discovered: Sequence[DiscoveredFile],
) -> tuple[Mapping[Path, str], frozenset[Path], Mapping[Path, frozenset[str]]]:
    root_labels = _derive_root_labels(roots)
    if not root_labels:
        return {}, frozenset(), {}
    tops_by_root: dict[Path, set[str]] = defaultdict(set)
    owners_by_top: dict[str, set[Path]] = defaultdict(set)
    for item in discovered:
        top = item.module_id.split(".", 1)[0]
        tops_by_root[item.root].add(top)
        owners_by_top[top].add(item.root)
    colliding_roots = frozenset(
        r for owners in owners_by_top.values() if len(owners) >= 2 for r in owners
    )
    frozen_tops = {r: frozenset(ts) for r, ts in tops_by_root.items()}
    return root_labels, colliding_roots, frozen_tops


def _resolve_explicit_components(
    modules: Sequence[ModuleFacts],
    components: Sequence[str],
    warnings_sink: list[str],
) -> tuple[tuple[str, ...], ComponentMode]:
    cleaned = tuple(dict.fromkeys(pat for raw in components if (pat := raw.strip())))
    if not cleaned:
        return (), "none"
    non_test_modules = [mod for mod in modules if not is_test_module(mod.file_path, mod.module_id)]
    matched: list[str] = []
    for pat in cleaned:
        if any(
            match_component_boundary(mod.module_id, (pat,)) is not None for mod in non_test_modules
        ):
            matched.append(pat)
        else:
            warnings_sink.append(f"Configured component pattern '{pat}' matched 0 scanned modules.")
    if not matched:
        return (), "none"
    return tuple(matched), "explicit"


def analyze_paths(
    paths: Sequence[Path],
    options: AnalyzeOptions | None = None,
    *,
    extractors: Sequence[FactExtractor] | None = None,
) -> tuple[CodeFacts, AnalysisReport]:
    """Scan target paths and return immutable `(CodeFacts, AnalysisReport)` IR pair."""

    opts = options or AnalyzeOptions()
    active_config = (
        opts.config
        if opts.config is not None
        else load_config(paths, config_path=opts.config_path, no_config=opts.no_config)
    )
    if opts.ignore_components and active_config.components:
        active_config = replace(active_config, components=())
    merged_exclude = (*active_config.exclude, *opts.exclude)
    active_extractors = tuple(extractors) if extractors is not None else default_extractors()
    ext_map: dict[str, FactExtractor] = {}
    for extractor in active_extractors:
        for ext in extractor.extensions:
            ext_map[ext] = extractor

    scope_warnings: list[str] = []
    roots, discovered = discover_files(
        paths,
        exclude=merged_exclude,
        include_tests=opts.include_tests,
        include_generated=opts.include_generated,
        extensions=tuple(ext_map.keys()),
        warnings=scope_warnings,
        skip_peripheral_dirs=active_config.skip_peripheral_dirs,
        config_base_dir=active_config.base_dir,
    )
    root_labels, colliding_roots, tops_by_root = _plan_multi_root_scopes(roots, discovered)

    raw_extracted: list[tuple[Path, ModuleFacts]] = []
    type_qnames_by_root: dict[Path, set[str]] = defaultdict(set)
    parse_errors: list[ParseError] = []
    languages_seen: set[str] = set()

    for item in discovered:
        extractor = ext_map.get(item.file_path.suffix)
        if extractor is None:
            continue
        languages_seen.add(extractor.language)
        mod_facts, parse_err = extractor.extract_file(
            item.file_path,
            module_id=item.module_id,
            package_id=item.package_id,
        )
        if mod_facts is not None:
            raw_extracted.append((item.root, mod_facts))
            for tf in mod_facts.types:
                type_qnames_by_root[item.root].add(tf.qualified_name)
        if parse_err is not None:
            parse_errors.append(parse_err)

    modules: list[ModuleFacts] = []
    for root_path, mod_facts in raw_extracted:
        scope_lbl = root_labels.get(root_path)
        if scope_lbl is not None:
            mod_facts = _namespace_colliding_root_module(
                mod_facts,
                scope_label=scope_lbl,
                raw_tops=tops_by_root.get(root_path, frozenset()),
                root_type_qnames=frozenset(type_qnames_by_root.get(root_path, ())),
                prefix_module=root_path in colliding_roots,
            )
        modules.append(mod_facts)

    matched_components, component_mode = _resolve_explicit_components(
        modules, active_config.components, scope_warnings
    )
    effective_config = (
        replace(active_config, components=matched_components)
        if matched_components != active_config.components
        else active_config
    )
    normalized_modules = assign_component_hierarchy(modules, components=effective_config.components)
    ep_map: dict[str, EntrypointFact] = {}
    for mod in normalized_modules:
        for ep in mod.entrypoints:
            if ep.entrypoint_id not in ep_map:
                ep_map[ep.entrypoint_id] = ep
    for r in roots:
        scope_lbl = root_labels.get(r)
        scoped_mods = (
            [m for m in normalized_modules if m.root_scope == scope_lbl]
            if scope_lbl is not None
            else list(normalized_modules)
        )
        if scope_lbl is not None and r in colliding_roots:
            # Allow `[project.scripts]` module specs without the synthetic root prefix to match.
            unprefixed = [
                replace(m, module_id=m.module_id.removeprefix(f"{scope_lbl}.")) for m in scoped_mods
            ]
            for ep in discover_project_scripts((r,), unprefixed):
                pref_mod = f"{scope_lbl}.{ep.module_id}"
                ep_id = (
                    f"{ep.entrypoint_id}@{scope_lbl}"
                    if ep.entrypoint_id in ep_map
                    else ep.entrypoint_id
                )
                ep_map.setdefault(ep_id, replace(ep, entrypoint_id=ep_id, module_id=pref_mod))
        else:
            for ep in discover_project_scripts((r,), scoped_mods):
                ep_map.setdefault(ep.entrypoint_id, ep)
    merged_entrypoints = tuple(
        sorted(ep_map.values(), key=lambda ep: (ep.entrypoint_id, ep.module_id, ep.line, ep.symbol))
    )

    facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=tuple(sorted(languages_seen)),
        roots=tuple(str(r) for r in roots),
        modules=normalized_modules,
        entrypoints=merged_entrypoints,
        parse_errors=tuple(parse_errors),
    )
    reexports, expanded_facts, lineage = prepare_analysis_facts(facts, config=effective_config)
    clusters = cluster_concepts(
        facts,
        config=effective_config,
        reexports=reexports,
        expanded_facts=expanded_facts,
        lineage=lineage,
    )
    boundary = analyze_entrypoints_and_config(
        clusters,
        facts,
        config=effective_config,
        reexports=reexports,
        expanded_facts=expanded_facts,
    )
    report = score_concepts(
        clusters,
        facts,
        min_modules=opts.min_modules,
        top=opts.top,
        targets=facts.roots,
        boundary=boundary,
        config=effective_config,
        component_mode=component_mode,
        warnings_sink=scope_warnings,
        reexports=reexports,
        expanded_facts=expanded_facts,
    )
    hygiene = analyze_hygiene(
        discovered,
        config=effective_config.hygiene,
        base_dir=effective_config.base_dir,
        warnings_sink=scope_warnings,
    )
    updated_health = compute_health_summary(
        report.concepts,
        module_count=report.stats.module_count,
        hygiene=hygiene.summary,
    )
    return facts, replace(
        report,
        health=updated_health,
        hygiene=hygiene,
        scope_warnings=tuple(dict.fromkeys(scope_warnings)),
    )
