"""Language-agnostic in-repository class inheritance lineage and field expansion."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from codespine.analysis._attr_chains import resolve_attr_chain_type
from codespine.analysis._models import (
    IGNORED_ALIASES,
    ClusterShell,
    UnionFind,
    module_component_id,
    module_root_scope,
    resolve_type_ref,
)
from codespine.ir.boundary import BEHAVIOR_CLASS_SUFFIXES
from codespine.ir.facts import CodeFacts, ModuleFacts, TypeFact, TypeKind, TypeRole

_DTO_BOUNDARY_TOKENS: frozenset[str] = frozenset(
    {
        "Create",
        "Update",
        "Patch",
        "Upsert",
        "Request",
        "Response",
        "In",
        "Out",
        "Input",
        "Output",
        "Params",
        "Query",
        "Payload",
        "Public",
        "Read",
        "Write",
        "View",
        "Summary",
        "Brief",
        "Draft",
        "Detail",
        "Dto",
        "DTO",
    }
)
_CAMEL_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")


@dataclass(frozen=True, slots=True)
class InheritanceLineage:
    """Expanded in-repository inheritance closures and field declaration ownership."""

    ancestors_by_qname: dict[str, frozenset[str]]
    own_fields_by_qname: dict[str, frozenset[str]]
    field_origins_by_qname: dict[str, dict[str, tuple[str, ...]]]


def _build_parent_graph(
    facts: CodeFacts,
    *,
    reexports: Mapping[str, str] | None = None,
) -> tuple[
    dict[str, tuple[ModuleFacts, TypeFact]],
    dict[str, tuple[str, ...]],
    dict[str, tuple[str, ...]],
]:
    all_qnames: dict[str, ClusterShell] = {}
    all_names: dict[str, list[ClusterShell]] = defaultdict(list)
    entries: dict[str, tuple[ModuleFacts, TypeFact]] = {}

    for mod in facts.modules:
        comp_id = module_component_id(mod)
        root_scope = module_root_scope(mod)
        for tf in mod.types:
            shell = ClusterShell(
                shell_kind="typed",
                identifier=tf.qualified_name,
                name=tf.name,
                detail_kind=tf.kind,
                module_id=mod.module_id,
                package_id=mod.package_id,
                component_id=comp_id,
                root_scope=root_scope,
                file_path=mod.file_path,
                line=tf.line,
                fields=tf.fields,
                type_fact=tf,
            )
            all_qnames[tf.qualified_name] = shell
            all_names[tf.name].append(shell)
            entries[tf.qualified_name] = (mod, tf)

    direct_parents: dict[str, tuple[str, ...]] = {}
    for qname, (mod, tf) in entries.items():
        parents: list[str] = []
        seen: set[str] = set()
        for base_ref in tf.bases:
            resolved = resolve_type_ref(
                base_ref,
                mod=mod,
                by_qname=all_qnames,
                by_name=all_names,
                reexports=reexports,
            )
            if resolved is not None and resolved != qname and resolved not in seen:
                seen.add(resolved)
                parents.append(resolved)
        direct_parents[qname] = tuple(parents)

    ordered_ancestors: dict[str, tuple[str, ...]] = {}
    for qname, parents in direct_parents.items():
        # BFS collects nearest ancestors first; reversing puts root bases first for field merging.
        visited: list[str] = []
        seen_anc: set[str] = set()
        queue = deque(parents)
        while queue:
            parent = queue.popleft()
            if parent == qname or parent in seen_anc:
                continue
            seen_anc.add(parent)
            visited.append(parent)
            for gp in direct_parents.get(parent, ()):
                if gp != qname and gp not in seen_anc:
                    queue.append(gp)
        ordered_ancestors[qname] = tuple(reversed(visited))

    return entries, direct_parents, ordered_ancestors


def _is_enum_type(tf: TypeFact) -> bool:
    return tf.role == "interface" and tf.kind == "class"


def expand_in_repo_inheritance(
    facts: CodeFacts,
    *,
    reexports: Mapping[str, str] | None = None,
) -> tuple[CodeFacts, InheritanceLineage]:
    """Propagate in-repository base fields, field type refs, and data/exclusion roles."""

    entries, _direct, ordered_ancs = _build_parent_graph(facts, reexports=reexports)
    ancestors_by_qname = {q: frozenset(ancs) for q, ancs in ordered_ancs.items()}
    own_fields_by_qname = {q: frozenset(tf.fields) for q, (_m, tf) in entries.items()}
    field_origins_by_qname: dict[str, dict[str, tuple[str, ...]]] = {}

    if not any(ancs for ancs in ordered_ancs.values()):
        return (
            facts,
            InheritanceLineage(
                ancestors_by_qname=ancestors_by_qname,
                own_fields_by_qname=own_fields_by_qname,
                field_origins_by_qname={},
            ),
        )

    expanded_by_qname: dict[str, TypeFact] = {}
    topo_entries = sorted(
        entries.items(), key=lambda item: (len(ordered_ancs.get(item[0], ())), item[0])
    )
    for qname, (_mod, orig_tf) in topo_entries:
        anc_qnames = ordered_ancs.get(qname, ())
        if not anc_qnames:
            expanded_by_qname[qname] = orig_tf
            continue

        anc_origs = [
            expanded_by_qname.get(aq, entries[aq][1]) for aq in anc_qnames if aq in entries
        ]
        new_role: TypeRole = orig_tf.role
        new_kind: TypeKind = orig_tf.kind
        inherits_behavior = False

        if orig_tf.role == "exception" or any(a.role == "exception" for a in anc_origs):
            new_role = "exception"
        elif orig_tf.role == "interface" or any(_is_enum_type(a) for a in anc_origs):
            new_role = "interface"
        elif new_kind == "class":
            for anc in reversed(anc_origs):
                if anc.kind in {"record", "mapping_schema"} and anc.role != "interface":
                    new_kind = anc.kind
                    break
            if new_kind == "class" and any(
                a.role == "behavior" and a.method_count > 0 for a in anc_origs
            ):
                # Unmarked subclasses inherit the public behavior of their in-repo bases.
                inherits_behavior = True
                new_role = "behavior"

        if new_role in {"exception", "interface"}:
            expanded_by_qname[qname] = (
                orig_tf
                if (new_role == orig_tf.role and new_kind == orig_tf.kind)
                else replace(orig_tf, kind=new_kind, role=new_role)
            )
            continue

        merged_fields: list[str] = []
        seen_fields: set[str] = set()
        merged_refs: dict[str, tuple[str, ...]] = {}
        merged_aliases: dict[str, tuple[str, ...]] = {}
        origins: dict[str, list[str]] = defaultdict(list)

        for aq in anc_qnames:
            anc_tf = expanded_by_qname.get(aq, entries[aq][1])
            if anc_tf.role == "exception" or _is_enum_type(anc_tf):
                continue
            for fname in anc_tf.fields:
                if fname not in seen_fields:
                    seen_fields.add(fname)
                    merged_fields.append(fname)
                if aq not in origins[fname]:
                    origins[fname].append(aq)
            for fname, frefs in anc_tf.field_type_refs.items():
                if frefs and not (fname.startswith("__") and not fname.endswith("__")):
                    merged_refs[fname] = frefs
            for fname, faliases in anc_tf.field_aliases.items():
                if faliases:
                    merged_aliases[fname] = faliases

        for fname in orig_tf.fields:
            if fname not in seen_fields:
                seen_fields.add(fname)
                merged_fields.append(fname)
        for fname, frefs in orig_tf.field_type_refs.items():
            if frefs:
                merged_refs[fname] = frefs
        # Matches field_type_refs semantics: without IR tombstones, child opt-outs are ignored.
        for fname, faliases in orig_tf.field_aliases.items():
            if faliases:
                merged_aliases[fname] = faliases

        final_fields = tuple(merged_fields)
        valid_set = set(final_fields)
        final_refs = {
            k: v for k, v in merged_refs.items() if not (k.startswith("__") and k.endswith("__"))
        }
        final_aliases: dict[str, tuple[str, ...]] = {}
        for k in sorted(merged_aliases):
            if k not in valid_set:
                continue
            cleaned = tuple(sorted({alias for alias in merged_aliases[k] if alias and alias != k}))
            if cleaned:
                final_aliases[k] = cleaned
        if origins:
            field_origins_by_qname[qname] = {k: tuple(v) for k, v in origins.items()}

        needs_role_recompute = bool(final_fields) and (
            not orig_tf.fields
            or (orig_tf.kind == "class" and new_kind in {"record", "mapping_schema"})
        )
        if orig_tf.role == "behavior" and needs_role_recompute and not inherits_behavior:
            hits_behavior_suffix = orig_tf.name.endswith(BEHAVIOR_CLASS_SUFFIXES) and (
                new_kind == "class" or orig_tf.method_count > 0
            )
            if not hits_behavior_suffix:
                if new_kind in {"record", "mapping_schema"} or orig_tf.method_count == 0:
                    new_role = "data"

        if (
            new_kind == orig_tf.kind
            and new_role == orig_tf.role
            and final_fields == orig_tf.fields
            and final_refs == orig_tf.field_type_refs
            and final_aliases == orig_tf.field_aliases
        ):
            expanded_by_qname[qname] = orig_tf
        else:
            expanded_by_qname[qname] = replace(
                orig_tf,
                kind=new_kind,
                role=new_role,
                fields=final_fields,
                field_type_refs=final_refs,
                field_aliases=final_aliases,
            )

    new_modules: list[ModuleFacts] = []
    any_mod_changed = False
    for mod in facts.modules:
        new_types = tuple(expanded_by_qname.get(tf.qualified_name, tf) for tf in mod.types)
        if new_types == mod.types:
            new_modules.append(mod)
        else:
            any_mod_changed = True
            new_modules.append(replace(mod, types=new_types))

    updated_facts = replace(facts, modules=tuple(new_modules)) if any_mod_changed else facts
    return (
        updated_facts,
        InheritanceLineage(
            ancestors_by_qname=ancestors_by_qname,
            own_fields_by_qname=own_fields_by_qname,
            field_origins_by_qname=field_origins_by_qname,
        ),
    )


def build_in_repo_ancestors(
    facts: CodeFacts,
    *,
    reexports: Mapping[str, str] | None = None,
) -> dict[str, frozenset[str]]:
    """Build cycle-safe ancestor closures across all scanned repository types."""

    _, lineage = expand_in_repo_inheritance(facts, reexports=reexports)
    return lineage.ancestors_by_qname


def shares_in_repo_lineage(
    qa: str,
    qb: str,
    ancestors_by_qname: Mapping[str, frozenset[str]],
) -> bool:
    """Return True if `qa` and `qb` are ancestor/descendant or share an in-repo ancestor."""

    if qa == qb:
        return True
    anc_a = ancestors_by_qname.get(qa, frozenset())
    anc_b = ancestors_by_qname.get(qb, frozenset())
    return qa in anc_b or qb in anc_a or bool(anc_a & anc_b)


def has_dto_boundary_marker(type_name: str) -> bool:
    """Return True when `type_name` carries a standard request/response/CRUD DTO token."""

    tokens = _CAMEL_TOKEN_RE.findall(type_name)
    if not tokens:
        return False
    return tokens[-1] in _DTO_BOUNDARY_TOKENS or (
        len(tokens) >= 2 and tokens[0] in {"Create", "Update", "Patch", "Read", "Write", "Public"}
    )


def is_exempt_dto_projection(
    shell_a: ClusterShell,
    shell_b: ClusterShell,
    *,
    fields_a: set[str],
    fields_b: set[str],
    fwd_param: bool,
    rev_param: bool,
    fwd_flow: bool,
    rev_flow: bool,
    has_rename: bool,
) -> bool:
    """Return True for clean unidirectional strict-subset DTO boundary projections."""

    if has_rename or not (fields_a < fields_b or fields_b < fields_a):
        return False
    strict_unidir = (fwd_param and not rev_flow) or (rev_param and not fwd_flow)
    if not strict_unidir:
        return False
    return has_dto_boundary_marker(shell_a.name) or has_dto_boundary_marker(shell_b.name)


@dataclass(frozen=True, slots=True)
class TypedReadIndex:
    """Single-pass pre-indexed attribute/key reads and record-to-mapping sites per concept root."""

    reads_by_root: dict[str, list[tuple[str, str, str, set[str]]]]
    fn_is_test: dict[str, bool]
    record_to_mapping_roots: frozenset[str]
    record_to_mapping_fns: frozenset[str]


def build_typed_read_index(
    facts: CodeFacts,
    *,
    var_to_root: Mapping[tuple[str, str], str],
    var_to_shell: Mapping[tuple[str, str], str],
    uf: UnionFind,
    by_qname: Mapping[str, ClusterShell],
    lineage: InheritanceLineage | None,
    is_test_fn_mod: Mapping[str, bool],
    var_to_type: Mapping[tuple[str, str], str] | None = None,
    holder_by_qname: Mapping[str, tuple[ModuleFacts, TypeFact]] | None = None,
    resolve_ref: Callable[[str, ModuleFacts], str | None] | None = None,
) -> TypedReadIndex:
    """Scan all modules once to index typed attribute/key reads (with Liskov ancestor credit)."""

    reads_by_root: dict[str, list[tuple[str, str, str, set[str]]]] = defaultdict(list)
    fn_is_test: dict[str, bool] = {}
    rt_roots: set[str] = set()
    rt_fns: set[str] = set()

    for mod in facts.modules:
        mod_test = is_test_fn_mod.get(mod.module_id, False)
        comp_id = module_component_id(mod)
        for fn in mod.functions:
            fq = fn.qualified_name
            fn_is_test[fq] = mod_test
            if mod_test:
                continue
            for rt in fn.roundtrips:
                if rt.source_kind == "record" and rt.target_kind == "mapping":
                    rt_fns.add(fq)
                    if (rt_root := var_to_root.get((fq, rt.source_var))) is not None:
                        rt_roots.add(rt_root)

            per_root: dict[str, set[str]] = defaultdict(set)
            for aa in fn.attr_accesses:
                if aa.mode != "read" or aa.var_name in IGNORED_ALIASES:
                    continue
                if "." in aa.var_name:
                    if var_to_type is None or holder_by_qname is None or resolve_ref is None:
                        continue
                    owner_q = resolve_attr_chain_type(
                        fq,
                        aa.var_name,
                        var_to_type=var_to_type,
                        holder_by_qname=holder_by_qname,
                        resolve_ref=resolve_ref,
                        var_to_shell=var_to_shell,
                    )
                    if owner_q is None:
                        continue
                    if owner_q in by_qname:
                        per_root[uf.find(owner_q)].add(aa.attr)
                    if lineage is not None:
                        for anc_q in lineage.field_origins_by_qname.get(owner_q, {}).get(
                            aa.attr, ()
                        ):
                            if anc_q in by_qname:
                                per_root[uf.find(anc_q)].add(aa.attr)
                    continue
                vkey = (fq, aa.var_name)
                if (r := var_to_root.get(vkey)) is not None:
                    per_root[r].add(aa.attr)
                if lineage is not None and (sh_q := var_to_shell.get(vkey)) is not None:
                    for anc_q in lineage.field_origins_by_qname.get(sh_q, {}).get(aa.attr, ()):
                        if anc_q in by_qname:
                            per_root[uf.find(anc_q)].add(aa.attr)

            for ka in fn.key_accesses:
                if ka.access_kind != "read" or ka.var_name in IGNORED_ALIASES or not ka.keys:
                    continue
                vkey = (fq, ka.var_name)
                if (r := var_to_root.get(vkey)) is not None:
                    per_root[r].update(ka.keys)
                if lineage is not None and (sh_q := var_to_shell.get(vkey)) is not None:
                    origins_map = lineage.field_origins_by_qname.get(sh_q)
                    if origins_map:
                        for k in ka.keys:
                            for anc_q in origins_map.get(k, ()):
                                if anc_q in by_qname:
                                    per_root[uf.find(anc_q)].add(k)

            for r, attrs in per_root.items():
                reads_by_root[r].append((fq, comp_id, mod.module_id, attrs))

    return TypedReadIndex(
        reads_by_root=reads_by_root,
        fn_is_test=fn_is_test,
        record_to_mapping_roots=frozenset(rt_roots),
        record_to_mapping_fns=frozenset(rt_fns),
    )


def filter_lineage_merge_adj(
    raw_edges: list[tuple[str, str, float, int]],
    ancestors_by_qname: Mapping[str, frozenset[str]] | None,
) -> dict[str, set[str]]:
    """Bind external parallel types only to the highest-similarity member of each lineage."""

    adj: dict[str, set[str]] = defaultdict(set)
    if not raw_edges:
        return adj
    if not ancestors_by_qname:
        for qa, qb, _, _ in raw_edges:
            adj[qa].add(qb)
            adj[qb].add(qa)
        return adj

    nbrs_by_node: dict[str, list[tuple[str, float, int]]] = defaultdict(list)
    for qa, qb, w_jac, n_shared in raw_edges:
        nbrs_by_node[qa].append((qb, w_jac, n_shared))
        nbrs_by_node[qb].append((qa, w_jac, n_shared))

    preferred: dict[str, set[str]] = {}
    for node, cands in nbrs_by_node.items():
        if len(cands) <= 1:
            preferred[node] = {c[0] for c in cands}
            continue
        # Group candidate targets that share an in-repo lineage and pick the single best match.
        kept: set[str] = set()
        ordered = sorted(
            cands,
            key=lambda item: (
                -item[1],
                -item[2],
                len(ancestors_by_qname.get(item[0], ())),
                item[0],
            ),
        )
        for cand_q, _wj, _ns in ordered:
            if not any(shares_in_repo_lineage(cand_q, prev, ancestors_by_qname) for prev in kept):
                kept.add(cand_q)
        preferred[node] = kept

    for qa, qb, _, _ in raw_edges:
        if qb in preferred.get(qa, set()) and qa in preferred.get(qb, set()):
            adj[qa].add(qb)
            adj[qb].add(qa)
    return adj
