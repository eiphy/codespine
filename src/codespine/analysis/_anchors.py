"""Config anchor parse points, typed-root anchor binding, and standalone anchor clusters."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

from codespine.analysis._models import (
    ClusterShell,
    ClusterSite,
    ConceptCluster,
    UnionFind,
    build_function_index,
    is_test_module,
    module_component_id,
    module_root_scope,
    resolve_callee_fn,
    resolve_type_ref,
)
from codespine.ir.boundary import ConfigReadFact
from codespine.ir.facts import AnchorFact, CodeFacts, FunctionFact, ModuleFacts


def normalize_config_key(value: str) -> str:
    """Normalize a config file path anchor for exact cross-module comparison."""

    return value.strip().replace("\\", "/").removeprefix("./")


def collect_written_config_keys(facts: CodeFacts) -> frozenset[str]:
    """Collect config-file anchor keys written by non-test modules (in-repo runtime artifacts)."""

    return frozenset(
        normalize_config_key(anc.value)
        for mod in facts.modules
        if not is_test_module(mod.file_path, mod.module_id)
        for anc in mod.schema_anchors
        if anc.kind == "config_file" and anc.access_kind == "write"
    )


def make_sprawl_anchor_cluster(
    ingress_id: str,
    key: str,
    source_kind: str,
    observations: Sequence[tuple[ModuleFacts, ConfigReadFact]],
) -> ConceptCluster:
    """Build a standalone anchor ConceptCluster for a scattered or conflicting config ingress."""

    obs = sorted(observations, key=lambda item: (item[0].module_id, item[1].line))
    m0, cr0 = obs[0]
    shell = ClusterShell(
        shell_kind="anchor",
        identifier=f"{source_kind}:{key}",
        name=key,
        detail_kind=source_kind,
        module_id=m0.module_id,
        package_id=m0.package_id,
        component_id=module_component_id(m0),
        root_scope=module_root_scope(m0),
        file_path=m0.file_path,
        line=cr0.line,
        fields=(),
        type_fact=None,
    )
    t_mods = tuple(sorted({m.module_id for m, _ in obs}))
    return ConceptCluster(
        concept_id=ingress_id,
        canonical_name=f"env:{key}" if source_kind == "env_var" else key,
        primary_kind="anchor",
        shells=(shell,),
        touched_root_scopes=tuple(sorted({module_root_scope(m) for m, _ in obs})),
        touched_components=tuple(sorted({module_component_id(m) for m, _ in obs})),
        touched_modules=t_mods,
        touched_packages=tuple(sorted({m.package_id for m, _ in obs})),
        touched_functions=tuple(
            sorted({c.enclosing_symbol for _, c in obs if c.enclosing_symbol != "<module>"})
        ),
        boundary_edges=len(obs),
        consumers=t_mods,
        cross_file_ref_count=len(t_mods),
    )


def _make_anchor_shell(mod: ModuleFacts, anc_val: str, detail_kind: str, line: int) -> ClusterShell:
    return ClusterShell(
        shell_kind="anchor",
        identifier=f"anchor:{anc_val}",
        name=anc_val,
        detail_kind=detail_kind,
        module_id=mod.module_id,
        package_id=mod.package_id,
        component_id=module_component_id(mod),
        root_scope=module_root_scope(mod),
        file_path=mod.file_path,
        line=line,
        fields=(),
        type_fact=None,
    )


def _make_reparse_site(
    mod: ModuleFacts, anc_val: str, line: int, *, loader: str | None = None, calls: int = 1
) -> ClusterSite:
    detail = (
        f"Module `{mod.module_id}` parses shared anchor `{anc_val}` independently"
        if loader is None
        else f"Shared loader `{loader}` parses anchor `{anc_val}` ({calls} call site(s))"
    )
    return ClusterSite(mod.file_path, line, anc_val, "cross_boundary_reparse", detail)


AnchorReadSite = tuple[ModuleFacts, AnchorFact, str]


def collect_anchor_parse_points(
    facts: CodeFacts, *, reexports: Mapping[str, str] | None = None
) -> dict[str, list[AnchorReadSite]]:
    """Group read config anchors by parse point; calls into one in-repo loader count once."""

    written_keys = collect_written_config_keys(facts)
    fn_by_qname, fn_by_name = build_function_index(facts)
    points: dict[str, list[AnchorReadSite]] = defaultdict(list)
    for mod in facts.modules:
        for anc in mod.schema_anchors:
            if anc.kind != "config_file" or anc.access_kind != "read":
                continue
            if normalize_config_key(anc.value) in written_keys:
                continue
            target = (
                resolve_callee_fn(
                    anc.reader,
                    caller_mod=mod,
                    fn_by_qname=fn_by_qname,
                    fn_by_name=fn_by_name,
                    reexports=reexports,
                )
                if anc.reader
                else None
            )
            key = f"fn:{target[1].qualified_name}" if target else f"mod:{mod.module_id}"
            points[anc.value].append((mod, anc, key))

    for anc_val, sites in list(points.items()):
        loaders_by_mod: dict[str, set[str]] = defaultdict(set)
        for _, _, key in sites:
            if key.startswith("fn:") and (entry := fn_by_qname.get(key[3:])) is not None:
                loaders_by_mod[entry[0].module_id].add(key[3:])
        if not loaders_by_mod:
            continue
        remap_mod_to_fn: dict[str, str] = {}
        for mod_id, fqs in loaders_by_mod.items():
            if len(fqs) != 1 or not any(k == f"mod:{mod_id}" for _, _, k in sites):
                continue
            fq = next(iter(fqs))
            loader_mod, loader_fn = fn_by_qname[fq]
            reader_fns = [
                fn
                for fn in loader_mod.functions
                if any(
                    a.kind == "config_file" and a.access_kind == "read" and a.value == anc_val
                    for a in fn.anchor_refs
                )
            ]
            fn_lines = {
                a.line
                for a in loader_fn.anchor_refs
                if a.kind == "config_file" and a.access_kind == "read" and a.value == anc_val
            }
            if reader_fns == [loader_fn] and all(
                anc.line in fn_lines for _, anc, k in sites if k == f"mod:{mod_id}"
            ):
                remap_mod_to_fn[f"mod:{mod_id}"] = f"fn:{fq}"
        if remap_mod_to_fn:
            points[anc_val] = [(m, anc, remap_mod_to_fn.get(k, k)) for m, anc, k in sites]
    return points


def _reparse_sites(anc_val: str, readers: list[AnchorReadSite]) -> list[ClusterSite]:
    sites: list[ClusterSite] = []
    loader_calls = Counter(key for _, _, key in readers if key.startswith("fn:"))
    seen_loaders: set[str] = set()
    for mod, anc, key in readers:
        if not key.startswith("fn:"):
            sites.append(_make_reparse_site(mod, anc_val, anc.line))
        elif key not in seen_loaders:
            seen_loaders.add(key)
            sites.append(
                _make_reparse_site(mod, anc_val, anc.line, loader=key[3:], calls=loader_calls[key])
            )
    return sites


def bind_function_anchors(
    facts: CodeFacts,
    *,
    uf: UnionFind,
    groups: dict[str, list[ClusterShell]],
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    reexports: Mapping[str, str] | None = None,
    parse_points: Mapping[str, list[AnchorReadSite]] | None = None,
) -> tuple[
    dict[str, list[ClusterShell]],
    dict[str, list[ClusterSite]],
    set[tuple[str, str, int]],
]:
    """Attribute shared read config anchors via unambiguous function-level data bindings."""

    anchor_readers = (
        parse_points
        if parse_points is not None
        else collect_anchor_parse_points(facts, reexports=reexports)
    )
    fn_anchor_hits: dict[str, list[tuple[ModuleFacts, FunctionFact, AnchorFact]]] = defaultdict(
        list
    )
    for mod in facts.modules:
        for fn in mod.functions:
            for anc in fn.anchor_refs:
                if anc.kind == "config_file" and anc.access_kind == "read":
                    fn_anchor_hits[anc.value].append((mod, fn, anc))

    def _is_data_root(root: str | None) -> bool:
        return root is not None and any(
            sh.type_fact is not None and sh.type_fact.role == "data" for sh in groups[root]
        )

    def _resolve_root(ref: str, mod: ModuleFacts) -> str | None:
        sid = resolve_type_ref(
            ref, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
        )
        return uf.find(sid) if sid else None

    extra_shells: dict[str, list[ClusterShell]] = defaultdict(list)
    reparse_sites: dict[str, list[ClusterSite]] = defaultdict(list)
    consumed_anchors: set[tuple[str, str, int]] = set()

    for anc_val, readers in sorted(anchor_readers.items()):
        n_points = len({key for _, _, key in readers})
        if n_points < 2:
            continue
        bound_roots: set[str] = set()
        bound_mods_by_root: dict[str, set[str]] = defaultdict(set)
        for mod, fn, _anc in fn_anchor_hits.get(anc_val, ()):
            fn_direct: set[str] = set()
            candidates = [
                *([fn.is_constructor_for] if fn.is_constructor_for else ()),
                *fn.return_type_refs,
                *(call.callee for call in fn.calls),
            ]
            for ref in candidates:
                root = _resolve_root(ref, mod)
                if _is_data_root(root) and root is not None:
                    fn_direct.add(root)
            for edge in fn.assignments:
                if edge.kind != "assign":
                    continue
                if edge.source in by_qname:
                    er = uf.find(edge.source)
                    if _is_data_root(er):
                        fn_direct.add(er)
            if len(fn_direct) == 1:
                r = next(iter(fn_direct))
                bound_roots.add(r)
                bound_mods_by_root[r].add(mod.module_id)

        if len(bound_roots) == 1:
            target_root = next(iter(bound_roots))
            bound_fn_mods = bound_mods_by_root[target_root]
            if len(bound_fn_mods) >= 2 or (n_points == 2 and len(bound_fn_mods) == 1):
                first_mod, first_anc, _ = readers[0]
                extra_shells[target_root].append(
                    _make_anchor_shell(first_mod, anc_val, first_anc.kind, first_anc.line)
                )
                for m, anc, _ in readers:
                    consumed_anchors.add((anc_val, m.module_id, anc.line))
                reparse_sites[target_root].extend(_reparse_sites(anc_val, readers))

    return extra_shells, reparse_sites, consumed_anchors


def build_standalone_anchor_clusters(
    facts: CodeFacts,
    consumed_anchors: set[tuple[str, str, int]],
    *,
    parse_points: Mapping[str, list[AnchorReadSite]] | None = None,
) -> list[ConceptCluster]:
    """Build anchor clusters for read config anchors parsed at >= 2 distinct parse points."""

    points = parse_points if parse_points is not None else collect_anchor_parse_points(facts)
    clusters: list[ConceptCluster] = []
    for anc_val, all_sites in sorted(points.items()):
        sites = [
            site
            for site in all_sites
            if (anc_val, site[0].module_id, site[1].line) not in consumed_anchors
        ]
        if len({key for _, _, key in sites}) < 2:
            continue
        mods = [m for m, _, _ in sites]
        mod_ids = sorted({m.module_id for m in mods})
        first_mod, first_anc, _ = sites[0]
        rep_sites = tuple(_reparse_sites(anc_val, sites))
        clusters.append(
            ConceptCluster(
                concept_id=f"anchor:{anc_val}",
                canonical_name=anc_val,
                primary_kind="anchor",
                shells=(_make_anchor_shell(first_mod, anc_val, first_anc.kind, first_anc.line),),
                touched_root_scopes=tuple(sorted({module_root_scope(m) for m in mods})),
                touched_components=tuple(sorted({module_component_id(m) for m in mods})),
                touched_modules=tuple(mod_ids),
                touched_packages=tuple(sorted({m.package_id for m in mods})),
                touched_functions=(),
                boundary_edges=len({s.file_path for s in rep_sites}),
                producers=(),
                consumers=tuple(mod_ids),
                reparse_sites=rep_sites,
                cross_file_ref_count=len(mod_ids),
            )
        )
    return clusters
