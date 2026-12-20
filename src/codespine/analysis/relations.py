"""Directed representation relation graph, cross-shell field renames, and cohesion metrics."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from codespine.analysis._carriers import WeakCarrierNode
from codespine.analysis._inheritance import (
    InheritanceLineage,
    TypedReadIndex,
    build_typed_read_index,
)
from codespine.analysis._models import (
    COHESION_CARRIER_MIN_KEYS,
    COHESION_DEAD_MIN_COUNT,
    COHESION_MAX_PAIR_JACCARD,
    COHESION_MAX_READ_RATIO,
    COHESION_MIN_COMPONENTS,
    COHESION_MIN_FIELDS,
    COHESION_MIN_FUNCTIONS,
    COHESION_MIN_MODULES,
    IGNORED_ALIASES,
    ClusterShell,
    ClusterSite,
    ConceptCluster,
    UnionFind,
    encapsulation_boundary,
    jaccard,
    resolve_callee_fn,
    resolve_type_ref,
)
from codespine.ir.facts import CodeFacts, FunctionFact, ModuleFacts
from codespine.ir.report import ConceptRelation, FieldUsageSummary, ShellFlow, ShellFlowPattern

_EXPLICIT_CONV_PREFIXES: tuple[str, ...] = tuple(
    "to_ from_ as_ convert_ adapt_ build_ save_".split()
)


@dataclass(frozen=True, slots=True)
class DirectedConversionEdge:
    """Single-target conversion edge observed from one function's signature or body."""

    src_qname: str
    dst_qname: str
    module_id: str
    fn_qname: str
    is_explicit: bool


@dataclass(frozen=True, slots=True)
class ConversionGraph:
    """Directed conversion graph enforcing single-target return & distinct reverse functions."""

    param_edges: dict[tuple[str, str], list[DirectedConversionEdge]]
    flow_fns: dict[tuple[str, str], set[str]]
    renamed_pairs: frozenset[tuple[str, str]] = frozenset()

    def has_explicit_pair(self, qa: str, qb: str) -> bool:
        return any(e.is_explicit for e in self.param_edges.get((qa, qb), ())) or any(
            e.is_explicit for e in self.param_edges.get((qb, qa), ())
        )

    def has_distinct_reverse(self, qa: str, qb: str) -> bool:
        fns_ab = self.flow_fns.get((qa, qb), set())
        fns_ba = self.flow_fns.get((qb, qa), set())
        return bool(fns_ab and fns_ba and len(fns_ab | fns_ba) >= 2)


def is_explicit_conversion_fn(fn: FunctionFact, dst_qname: str) -> bool:
    """Return True if function name or constructor ownership indicates explicit model conversion."""

    clean = fn.name.lstrip("_").lower()
    if fn.is_constructor_for == dst_qname:
        return True
    return clean.startswith(_EXPLICIT_CONV_PREFIXES) or "_to_" in clean


def _is_public_data(qname: str | None, by_qname: dict[str, ClusterShell]) -> bool:
    if qname is None:
        return False
    sh = by_qname.get(qname)
    return (
        sh is not None
        and sh.type_fact is not None
        and sh.type_fact.role == "data"
        and not sh.type_fact.is_private
    )


def build_conversion_graph(
    facts: CodeFacts,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]],
    hub_barriers: set[str],
    *,
    reexports: Mapping[str, str] | None = None,
) -> ConversionGraph:
    """Build directed conversion edges only for functions returning a single public data type."""

    param_edges: dict[tuple[str, str], list[DirectedConversionEdge]] = defaultdict(list)
    flow_fns: dict[tuple[str, str], set[str]] = defaultdict(set)
    renamed_pairs: set[tuple[str, str]] = set()

    for mod in facts.modules:
        for fn in mod.functions:
            ret_qnames: set[str] = set()
            for ref in fn.return_type_refs:
                rq = resolve_type_ref(
                    ref, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
                )
                if _is_public_data(rq, by_qname) and rq is not None:
                    ret_qnames.add(rq)
            cq: str | None = None
            if fn.is_constructor_for:
                cq = resolve_type_ref(
                    fn.is_constructor_for,
                    mod=mod,
                    by_qname=by_qname,
                    by_name=by_name,
                    reexports=reexports,
                )
                if _is_public_data(cq, by_qname) and cq is not None:
                    ret_qnames.add(cq)
            # Single-target return gate eliminates multi-type tuple loader false bidirectional flows
            if len(ret_qnames) != 1:
                continue
            dst_q = next(iter(ret_qnames))
            is_exp = is_explicit_conversion_fn(fn, dst_q)

            param_qnames: set[str] = set()
            local_var_qnames: dict[str, set[str]] = defaultdict(set)
            is_self_conv = fn.name.lstrip("_").lower().startswith(("to_", "as_")) or (
                "_to_" in fn.name.lower()
            )
            for idx, p in enumerate(fn.params):
                if p.name in IGNORED_ALIASES and (idx == 0 and not is_self_conv):
                    continue
                for ref in p.type_refs:
                    pq = resolve_type_ref(
                        ref, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
                    )
                    if _is_public_data(pq, by_qname) and pq is not None:
                        param_qnames.add(pq)
                        local_var_qnames[p.name].add(pq)
            has_dst_only_param = any(qs == {dst_q} for qs in local_var_qnames.values())

            body_qnames: set[str] = set()
            for edge in fn.assignments:
                if edge.kind != "assign":
                    continue
                sq = resolve_type_ref(
                    edge.source,
                    mod=mod,
                    by_qname=by_qname,
                    by_name=by_name,
                    reexports=reexports,
                )
                if _is_public_data(sq, by_qname) and sq is not None:
                    body_qnames.add(sq)
                    local_var_qnames[edge.target].add(sq)
            for call in fn.calls:
                target = resolve_callee_fn(
                    call.callee,
                    caller_mod=mod,
                    fn_by_qname=fn_by_qname,
                    fn_by_name=fn_by_name,
                    reexports=reexports,
                )
                if target is None or target[1].qualified_name in hub_barriers:
                    continue
                tmod, tfn = target
                for ref in tfn.return_type_refs:
                    tq = resolve_type_ref(
                        ref, mod=tmod, by_qname=by_qname, by_name=by_name, reexports=reexports
                    )
                    if _is_public_data(tq, by_qname) and tq is not None:
                        body_qnames.add(tq)
                        if call.return_var:
                            local_var_qnames[call.return_var].add(tq)
                if tfn.is_constructor_for:
                    tcq = resolve_type_ref(
                        tfn.is_constructor_for,
                        mod=tmod,
                        by_qname=by_qname,
                        by_name=by_name,
                        reexports=reexports,
                    )
                    if _is_public_data(tcq, by_qname) and tcq is not None:
                        body_qnames.add(tcq)
                        if call.return_var:
                            local_var_qnames[call.return_var].add(tcq)

            dst_fields = set(by_qname[dst_q].fields)
            for fm in fn.field_mappings:
                if fm.src_field == fm.dst_field or fm.dst_field not in dst_fields:
                    continue
                if fm.dst_type and (
                    resolve_type_ref(
                        fm.dst_type,
                        mod=mod,
                        by_qname=by_qname,
                        by_name=by_name,
                        reexports=reexports,
                    )
                    != dst_q
                ):
                    continue
                for sq in local_var_qnames.get(fm.src_var, ()):
                    if sq != dst_q and fm.src_field in by_qname[sq].fields:
                        renamed_pairs.add((sq, dst_q))

            dst_mod_id = by_qname[dst_q].module_id
            is_lookup = (
                has_dst_only_param and cq != dst_q and fn.is_constructor_for != dst_q and not is_exp
            )
            if not is_lookup:
                for pq in param_qnames:
                    if pq == dst_q or by_qname[pq].module_id == dst_mod_id:
                        continue
                    flow_fns[(pq, dst_q)].add(fn.qualified_name)
                    param_edges[(pq, dst_q)].append(
                        DirectedConversionEdge(pq, dst_q, mod.module_id, fn.qualified_name, is_exp)
                    )

            for bq in body_qnames:
                if bq == dst_q or by_qname[bq].module_id == dst_mod_id:
                    continue
                flow_fns[(bq, dst_q)].add(fn.qualified_name)

    return ConversionGraph(
        param_edges=param_edges,
        flow_fns=flow_fns,
        renamed_pairs=frozenset(renamed_pairs),
    )


def extract_cross_shell_renames(
    facts: CodeFacts,
    *,
    uf: UnionFind,
    groups: dict[str, list[ClusterShell]],
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    var_to_root: dict[tuple[str, str], str],
    reexports: Mapping[str, str] | None = None,
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, list[ClusterSite]]]:
    """Extract cross-shell field renames from FieldMapFact within the same merged concept."""

    rename_pairs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    rename_sites: dict[str, list[ClusterSite]] = defaultdict(list)

    def _to_root(ref: str, mod: ModuleFacts) -> tuple[str | None, str | None]:
        resolved = resolve_type_ref(
            ref, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
        )
        if resolved is None:
            return None, None
        return resolved, uf.find(resolved)

    fields_by_root: dict[str, set[str]] = {
        root: {f for sh in shells for f in sh.fields} for root, shells in groups.items()
    }

    for mod in facts.modules:
        for fn in mod.functions:
            for fm in fn.field_mappings:
                if fm.src_field == fm.dst_field:
                    continue
                src_root = var_to_root.get((fn.qualified_name, fm.src_var))
                if src_root is None:
                    continue
                dst_q: str | None = None
                dst_root: str | None = None
                if fm.dst_type:
                    dst_q, dst_root = _to_root(fm.dst_type, mod)
                elif len(fn.return_type_refs) == 1:
                    dst_q, dst_root = _to_root(fn.return_type_refs[0], mod)
                if dst_root is None or dst_root != src_root:
                    continue
                if fm.src_field not in fields_by_root.get(src_root, ()):
                    continue
                if dst_q is not None and dst_q in by_qname:
                    if fm.dst_field not in by_qname[dst_q].fields:
                        continue
                elif fm.dst_field not in fields_by_root.get(src_root, ()):
                    continue
                pair = (fm.src_field, fm.dst_field)
                if pair not in rename_pairs[src_root]:
                    rename_pairs[src_root].append(pair)
                detail = (
                    f"Cross-shell field rename `{fm.src_field}` -> `{fm.dst_field}` in `{fn.name}`"
                )
                rename_sites[src_root].append(
                    ClusterSite(mod.file_path, fm.line, fn.name, "schema_churn", detail)
                )

    return rename_pairs, rename_sites


def _score_orthogonal_slices(
    n_fields: int,
    comp_reads: Mapping[str, set[str]],
    fn_reads: Mapping[str, set[str]],
    *,
    file_path: str,
    line: int,
    symbol: str,
    use_explicit: bool = False,
) -> tuple[float, tuple[ClusterSite, ...]]:
    min_groups = COHESION_MIN_COMPONENTS if use_explicit else COHESION_MIN_MODULES
    group_label = "components" if use_explicit else "modules"
    if len(comp_reads) < min_groups or len(fn_reads) < COHESION_MIN_FUNCTIONS:
        return 0.0, ()

    mean_read_ratio = sum(len(r) / n_fields for r in fn_reads.values()) / len(fn_reads)
    if mean_read_ratio > COHESION_MAX_READ_RATIO:
        return 0.0, ()

    comp_ids = sorted(comp_reads)
    pair_jaccards = [
        jaccard(comp_reads[comp_ids[i]], comp_reads[comp_ids[j]])
        for i in range(len(comp_ids))
        for j in range(i + 1, len(comp_ids))
    ]
    mean_pair_jaccard = sum(pair_jaccards) / len(pair_jaccards)
    if mean_pair_jaccard >= COHESION_MAX_PAIR_JACCARD:
        return 0.0, ()

    sparsity = max(
        0.0, min(1.0, (COHESION_MAX_READ_RATIO - mean_read_ratio) / COHESION_MAX_READ_RATIO)
    )
    orthogonality = max(
        0.0, min(1.0, (COHESION_MAX_PAIR_JACCARD - mean_pair_jaccard) / COHESION_MAX_PAIR_JACCARD)
    )
    score = round(min(15.0, 10.0 + 5.0 * (0.5 * sparsity + 0.5 * orthogonality)), 2)

    slices_preview = "; ".join(
        f"{cid}=[{', '.join(sorted(comp_reads[cid])[:4])}]" for cid in comp_ids[:4]
    )
    site = ClusterSite(
        file_path=file_path,
        line=line,
        symbol=symbol,
        kind="cohesion_bloat",
        detail=(
            f"Low cohesion across {len(comp_reads)} {group_label}/{len(fn_reads)} readers "
            f"({n_fields} fields, mean_ratio={mean_read_ratio:.2f}, "
            f"pair_jaccard={mean_pair_jaccard:.2f}): {slices_preview}"
        ),
    )
    return score, (site,)


def _compute_carrier_key_usage(
    *,
    written_keys: set[str],
    read_keys: set[str],
    has_dynamic_key: bool,
    is_serialized_sink: bool = False,
    write_sites: Sequence[tuple[str, int, str, set[str]]],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], float, tuple[ClusterSite, ...]]:
    if has_dynamic_key:
        return (), (), (), 0.0, ()
    unread = tuple(sorted(written_keys - read_keys))
    unbacked = tuple(sorted(read_keys - written_keys)) if written_keys else ()
    if is_serialized_sink:
        return (), unread, unbacked, 0.0, ()
    write_only = unread
    if not read_keys or not write_only:
        return write_only, (), unbacked, 0.0, ()

    if len(write_only) < COHESION_DEAD_MIN_COUNT:
        return write_only, (), unbacked, 0.0, ()

    dead_ratio = len(write_only) / max(1, len(written_keys))
    score = round(6.0 + 6.0 * min(1.0, max(0.0, dead_ratio)), 2)
    wo_set = set(write_only)
    chosen = next(
        (
            ws
            for ws in sorted(write_sites, key=lambda item: (item[0], item[1], item[2]))
            if ws[3] & wo_set
        ),
        write_sites[0] if write_sites else None,
    )
    if chosen is None:
        return write_only, (), unbacked, score, ()
    preview = ", ".join(write_only[:8]) + (
        f" (+{len(write_only) - 8} more)" if len(write_only) > 8 else ""
    )
    site = ClusterSite(
        file_path=chosen[0],
        line=chosen[1],
        symbol=chosen[2],
        kind="cohesion_bloat",
        detail=f"Write-only carrier keys with 0 reads: {preview}",
    )
    return write_only, (), unbacked, score, (site,)


def compute_typed_usage_and_bloat(
    facts: CodeFacts,
    *,
    primary_shell: ClusterShell,
    root: str,
    group_shells: list[ClusterShell],
    consumers: set[str],
    var_to_root: dict[tuple[str, str], str],
    is_test_fn_mod: dict[str, bool],
    merged_carrier_written: set[str] | None = None,
    merged_carrier_read: set[str] | None = None,
    merged_carrier_has_dynamic: bool = False,
    merged_carrier_is_serialized_sink: bool = False,
    merged_carrier_write_sites: Sequence[tuple[str, int, str, set[str]]] = (),
    read_index: TypedReadIndex | None = None,
    lineage: InheritanceLineage | None = None,
    explicit_components: Sequence[str] = (),
) -> tuple[FieldUsageSummary, float, tuple[ClusterSite, ...]]:
    """Compute typed field-usage ledger and Axis-4 cohesion bloat (slices + carrier dead keys)."""

    if (
        primary_shell.shell_kind != "typed"
        or primary_shell.type_fact is None
        or primary_shell.type_fact.role != "data"
    ):
        return FieldUsageSummary(), 0.0, ()

    concept_fields = {f for f in primary_shell.fields if not f.startswith("_")}
    if not concept_fields:
        return FieldUsageSummary(), 0.0, ()

    idx = (
        read_index
        if read_index is not None
        else build_typed_read_index(
            facts,
            var_to_root=var_to_root,
            var_to_shell={},
            uf=UnionFind(()),
            by_qname={},
            lineage=lineage,
            is_test_fn_mod=is_test_fn_mod,
        )
    )
    own_prefixes = tuple(f"{sh.identifier}." for sh in group_shells if sh.shell_kind == "typed")
    fn_reads: dict[str, set[str]] = {}
    comp_reads: dict[str, set[str]] = defaultdict(set)
    readers_by_field: dict[str, set[str]] = defaultdict(set)
    has_record_to_mapping = (root in idx.record_to_mapping_roots) or any(
        fq.startswith(own_prefixes) for fq in idx.record_to_mapping_fns
    )
    mod_by_id = {m.module_id: m for m in facts.modules} if explicit_components else {}
    for fq, comp_id, mod_id, raw_attrs in idx.reads_by_root.get(root, ()):
        if fq.startswith(own_prefixes):
            continue
        read_attrs = raw_attrs & concept_fields
        if not read_attrs:
            continue
        fn_reads.setdefault(fq, set()).update(read_attrs)
        grp_key = (
            encapsulation_boundary(mod_by_id[mod_id], explicit_components=explicit_components)
            if (explicit_components and mod_id in mod_by_id)
            else (comp_id if explicit_components else mod_id)
        )
        comp_reads[grp_key].update(read_attrs)
        for fname in read_attrs:
            readers_by_field[fname].add(fq)

    has_serialized_export = has_record_to_mapping or any(
        sh.type_fact is not None and bool(sh.type_fact.serialization_methods)
        for sh in group_shells
        if sh.shell_kind == "typed"
    )
    audit_fields = concept_fields
    if lineage is not None and lineage.ancestors_by_qname.get(primary_shell.identifier):
        own_decl = lineage.own_fields_by_qname.get(primary_shell.identifier, frozenset())
        audit_fields = concept_fields & own_decl
    unread = sorted(f for f in audit_fields if not readers_by_field[f])
    unused_fields = () if has_serialized_export else tuple(unread)
    serialized_only_fields = tuple(unread) if has_serialized_export else ()
    ext_consumers = {
        fn_q
        for fn_q in consumers
        if not idx.fn_is_test.get(fn_q, False) and not fn_q.startswith(own_prefixes)
    } | set(fn_reads)
    low_use_fields = (
        tuple(sorted(f for f in audit_fields if len(readers_by_field[f]) == 1))
        if len(ext_consumers) >= 3
        else ()
    )

    c_written = merged_carrier_written or set()
    c_read = merged_carrier_read or set()
    wo_keys, c_serial_only, ub_keys, carrier_dead_score, carrier_dead_sites = (
        _compute_carrier_key_usage(
            written_keys=c_written,
            read_keys=c_read,
            has_dynamic_key=merged_carrier_has_dynamic,
            is_serialized_sink=merged_carrier_is_serialized_sink,
            write_sites=merged_carrier_write_sites,
        )
    )
    combined_serial_only = tuple(sorted(set(serialized_only_fields) | set(c_serial_only)))
    usage = FieldUsageSummary(unused_fields, combined_serial_only, low_use_fields, wo_keys, ub_keys)
    if primary_shell.type_fact.is_private:
        return usage, 0.0, ()

    slice_score, slice_sites = 0.0, ()
    if len(concept_fields) >= COHESION_MIN_FIELDS:
        slice_score, slice_sites = _score_orthogonal_slices(
            len(concept_fields),
            comp_reads,
            fn_reads,
            file_path=primary_shell.file_path,
            line=primary_shell.line,
            symbol=primary_shell.name,
            use_explicit=bool(explicit_components),
        )

    total = round(min(15.0, slice_score + carrier_dead_score), 2)
    sites = tuple(dict.fromkeys([*slice_sites, *carrier_dead_sites]))
    return usage, total, sites


def enrich_carrier_clusters(
    clusters: Sequence[ConceptCluster],
    member_groups_by_cid: Mapping[str, Sequence[WeakCarrierNode]],
    is_test_fn_mod: Mapping[str, bool],
    *,
    explicit_components: Sequence[str] = (),
) -> list[ConceptCluster]:
    """Attach FieldUsageSummary and Axis-4 bloat scores onto standalone carrier clusters."""

    enriched: list[ConceptCluster] = []
    for cluster in clusters:
        if cluster.primary_kind != "carrier":
            enriched.append(cluster)
            continue
        members = member_groups_by_cid.get(cluster.concept_id, ())
        written_keys = set(cluster.carrier_written_keys)
        read_keys = set(cluster.carrier_read_keys)
        write_sites: list[tuple[str, int, str, set[str]]] = []
        fn_reads: dict[str, set[str]] = defaultdict(set)
        comp_reads: dict[str, set[str]] = defaultdict(set)

        for m in members:
            for k in sorted(m.written_keys):
                ln = m.write_lines.get(k, m.line)
                write_sites.append((m.mod.file_path, ln, m.fn.name, {k}))
            if not is_test_fn_mod.get(m.mod.module_id, False) and m.read_keys:
                fn_reads[m.fn.qualified_name].update(m.read_keys)
                grp_key = (
                    encapsulation_boundary(m.mod, explicit_components=explicit_components)
                    if explicit_components
                    else m.mod.module_id
                )
                comp_reads[grp_key].update(m.read_keys)

        wo_keys, serial_only_keys, ub_keys, dead_score, dead_sites = _compute_carrier_key_usage(
            written_keys=written_keys,
            read_keys=read_keys,
            has_dynamic_key=cluster.carrier_has_dynamic_key or cluster.carrier_read_unknown,
            is_serialized_sink=cluster.carrier_is_serialized_sink,
            write_sites=write_sites,
        )
        usage = FieldUsageSummary((), serial_only_keys, (), wo_keys, ub_keys)
        trivial_score, trivial_sites, slice_score, slice_sites = 0.0, (), 0.0, ()
        first_sh = cluster.shells[0] if cluster.shells else None
        if cluster.is_trivial_carrier and first_sh is not None:
            trivial_score = round(min(12.0, 8.0 + max(0, len(cluster.touched_functions) - 2)), 2)
            only_key = next(iter(written_keys | read_keys), cluster.canonical_name)
            detail = (
                f"Single-key wrapper carrier `{only_key}` crosses "
                f"{len(cluster.touched_functions)} function(s) across "
                f"{len(cluster.touched_modules)} module(s)"
            )
            trivial_sites = (
                ClusterSite(
                    first_sh.file_path,
                    first_sh.line,
                    cluster.canonical_name,
                    "trivial_carrier",
                    detail,
                ),
            )
        elif not cluster.carrier_has_dynamic_key and first_sh is not None:
            public_keys = {k for k in (written_keys | read_keys) if not k.startswith("_")}
            if len(public_keys) >= COHESION_CARRIER_MIN_KEYS:
                scoped_fn = {
                    fq: ks & public_keys for fq, ks in fn_reads.items() if ks & public_keys
                }
                scoped_comp = {
                    cid: ks & public_keys for cid, ks in comp_reads.items() if ks & public_keys
                }
                slice_score, slice_sites = _score_orthogonal_slices(
                    len(public_keys),
                    scoped_comp,
                    scoped_fn,
                    file_path=first_sh.file_path,
                    line=first_sh.line,
                    symbol=cluster.canonical_name,
                    use_explicit=bool(explicit_components),
                )

        total_bloat = round(min(15.0, slice_score + dead_score + trivial_score), 2)
        all_sites = tuple(dict.fromkeys([*slice_sites, *dead_sites, *trivial_sites]))
        enriched.append(
            replace(
                cluster,
                field_usage=usage,
                cohesion_bloat_score=total_bloat,
                cohesion_bloat_sites=all_sites,
            )
        )
    return enriched


def attach_layered_projections(
    clusters: list[ConceptCluster],
    *,
    graph: ConversionGraph,
    uf: UnionFind,
    root_to_cluster_id: dict[str, str],
    by_qname: dict[str, ClusterShell],
    generic_fields: set[str],
    facts: CodeFacts,
    var_to_root: dict[tuple[str, str], str],
    by_name: dict[str, list[ClusterShell]],
    reexports: Mapping[str, str] | None = None,
) -> tuple[ConceptCluster, ...]:
    """Attach bidirectional layered_projection ConceptRelations without merging concepts."""

    by_cid = {c.concept_id: c for c in clusters}
    fn_mapped_pairs: set[tuple[str, str, str]] = set()
    for mod in facts.modules:
        for fn in mod.functions:
            for fm in fn.field_mappings:
                src_r = var_to_root.get((fn.qualified_name, fm.src_var))
                if src_r is None:
                    continue
                dst_ref = fm.dst_type or (
                    fn.return_type_refs[0] if len(fn.return_type_refs) == 1 else None
                )
                if dst_ref is None:
                    continue
                dst_q = resolve_type_ref(
                    dst_ref, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
                )
                if dst_q is not None:
                    fn_mapped_pairs.add((fn.qualified_name, src_r, uf.find(dst_q)))

    rels_by_cid: dict[str, list[ConceptRelation]] = defaultdict(list)
    seen_edges: set[tuple[str, str, str]] = set()

    for (src_q, dst_q), edges in sorted(graph.param_edges.items()):
        src_root = uf.find(src_q)
        dst_root = uf.find(dst_q)
        if src_root == dst_root:
            continue
        src_cid = root_to_cluster_id.get(src_root)
        dst_cid = root_to_cluster_id.get(dst_root)
        if src_cid is None or dst_cid is None or src_cid == dst_cid:
            continue

        src_fields = set(by_qname[src_q].fields)
        dst_fields = set(by_qname[dst_q].fields)
        shared = src_fields & dst_fields
        non_gen = shared - generic_fields
        for edge in edges:
            has_mapping = (edge.fn_qname, src_root, dst_root) in fn_mapped_pairs
            has_overlap = len(non_gen) >= 2 or len(shared) >= 3
            if not (edge.is_explicit or has_mapping or has_overlap):
                continue
            ekey = (src_cid, dst_cid, edge.fn_qname)
            if ekey in seen_edges:
                continue
            seen_edges.add(ekey)
            src_c = by_cid[src_cid]
            dst_c = by_cid[dst_cid]
            rels_by_cid[src_cid].append(
                ConceptRelation(
                    dst_cid, dst_c.canonical_name, "layered_projection", "outbound", edge.fn_qname
                )
            )
            rels_by_cid[dst_cid].append(
                ConceptRelation(
                    src_cid, src_c.canonical_name, "layered_projection", "inbound", edge.fn_qname
                )
            )

    out: list[ConceptCluster] = []
    for cluster in clusters:
        raw_rels = rels_by_cid.get(cluster.concept_id, [])
        if raw_rels:
            dedup = tuple(
                sorted(
                    dict.fromkeys(raw_rels),
                    key=lambda r: (r.direction, r.target_name, r.via_symbol),
                )
            )
            out.append(replace(cluster, relations=dedup))
        else:
            out.append(cluster)
    return tuple(out)


def classify_shell_flow_pattern(shell_count: int, flows: Sequence[ShellFlow]) -> ShellFlowPattern:
    """Classify intra-concept multi-shell conversion topology."""

    if shell_count <= 1:
        return "single_shell"
    if not flows:
        return "disconnected"
    if any(f.direction == "bidirectional" for f in flows):
        return "bidirectional"
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = defaultdict(int)
    outdeg: dict[str, int] = defaultdict(int)
    for f in flows:
        adj[f.source_shell].append(f.target_shell)
        outdeg[f.source_shell] += 1
        indeg[f.target_shell] += 1
    visit: dict[str, int] = {}

    def _has_cycle(node: str) -> bool:
        visit[node] = 1
        for nxt in adj.get(node, ()):
            st = visit.get(nxt, 0)
            if st == 1 or (st == 0 and _has_cycle(nxt)):
                return True
        visit[node] = 2
        return False

    if any(visit.get(n, 0) == 0 and _has_cycle(n) for n in list(adj)):
        return "bidirectional"
    return "multi_hop" if any(indeg[n] > 0 and outdeg[n] > 0 for n in outdeg) else "unidirectional"


def attach_shell_flows(
    clusters: Sequence[ConceptCluster],
    *,
    graph: ConversionGraph,
    raw_edges: Mapping[tuple[str, str], set[str]],
    protocol_edges: Mapping[tuple[str, str], set[str]] | None = None,
) -> tuple[ConceptCluster, ...]:
    """Merge ConversionGraph & intra-concept conversion edges into ShellFlow and pattern."""

    shell_to_cid = {
        sh.identifier: c.concept_id for c in clusters if len(c.shells) >= 2 for sh in c.shells
    }
    if not shell_to_cid:
        return tuple(clusters)
    edges_by_cid: dict[str, dict[tuple[str, str], set[str]]] = defaultdict(lambda: defaultdict(set))
    edge_maps = (
        (graph.flow_fns, raw_edges, protocol_edges)
        if protocol_edges
        else (graph.flow_fns, raw_edges)
    )
    for edge_map in edge_maps:
        for (src, dst), fns in edge_map.items():
            if src != dst and (cid := shell_to_cid.get(src)) is not None:
                if cid == shell_to_cid.get(dst):
                    edges_by_cid[cid][(src, dst)].update(fns)
    out: list[ConceptCluster] = []
    for c in clusters:
        if len(c.shells) <= 1:
            out.append(c)
            continue
        emap, seen, flows = edges_by_cid.get(c.concept_id, {}), set(), []
        for src, dst in sorted(emap):
            pair = (src, dst) if src < dst else (dst, src)
            if pair in seen:
                continue
            seen.add(pair)
            fwd, rev = emap.get((src, dst), set()), emap.get((dst, src), set())
            if fwd and rev and len(fwd | rev) >= 2:
                flows.append(ShellFlow(pair[0], pair[1], "bidirectional", tuple(sorted(fwd | rev))))
            elif fwd and not rev:
                flows.append(ShellFlow(src, dst, "unidirectional", tuple(sorted(fwd))))
            elif rev and not fwd:
                flows.append(ShellFlow(dst, src, "unidirectional", tuple(sorted(rev))))
        ftup = tuple(sorted(flows, key=lambda f: (f.source_shell, f.target_shell, f.direction)))
        out.append(
            replace(
                c,
                shell_flow_pattern=classify_shell_flow_pattern(len(c.shells), ftup),
                shell_flows=ftup,
            )
        )
    return tuple(out)
