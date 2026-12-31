"""Language-agnostic concept clustering, polymorphic shell merging, and precision attribution."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from codespine.analysis._anchors import (
    AnchorReadSite,
    bind_function_anchors,
    collect_anchor_parse_points,
)
from codespine.analysis._attr_chains import build_holder_by_qname, resolve_attr_chain_refs
from codespine.analysis._carrier_flow import (
    collect_intra_shell_edges,
    detect_return_hub_barriers,
)
from codespine.analysis._carriers import (
    WeakCarrierNode,
    build_standalone_carrier_and_anchor_clusters,
    extract_boundary_carrier_groups,
)
from codespine.analysis._config_apply import expand_and_apply_config
from codespine.analysis._inheritance import (
    InheritanceLineage,
    TypedReadIndex,
    build_typed_read_index,
)
from codespine.analysis._models import (
    CARRIER_MIN_KEYS,
    HUB_BARRIER_MIN_CONCEPTS,
    IGNORED_ALIASES,
    PARALLEL_JACCARD_THRESHOLD,
    PARALLEL_MIN_SHARED_FIELDS,
    ClusterShell,
    ClusterSite,
    ConceptCluster,
    UnionFind,
    build_function_index,
    build_reexport_index,
    build_serialization_qnames,
    build_type_resolver,
    detect_hub_barriers,
    encapsulation_boundary,
    is_test_module,
    match_target_param,
    module_component_id,
    module_root_scope,
    resolve_callee_fn,
    resolve_type_ref,
)
from codespine.analysis._protocol_flow import collect_protocol_bridge_edges
from codespine.analysis._signals import (
    _ClusterState,
    _collect_function_signals,
    _collect_import_signals,
    _merge_matched_carriers,
    _MergedCarrierInfo,
    _seed_cluster_state,
)
from codespine.analysis._typed_clustering import merge_typed_concepts
from codespine.analysis.relations import (
    attach_layered_projections,
    attach_shell_flows,
    build_conversion_graph,
    compute_typed_usage_and_bloat,
    enrich_carrier_clusters,
    extract_cross_shell_renames,
)
from codespine.config import CodeSpineConfig
from codespine.ir.facts import CodeFacts, FunctionFact, ModuleFacts, TypeFact

__all__ = [
    "CARRIER_MIN_KEYS",
    "HUB_BARRIER_MIN_CONCEPTS",
    "PARALLEL_JACCARD_THRESHOLD",
    "PARALLEL_MIN_SHARED_FIELDS",
    "ClusterShell",
    "ClusterSite",
    "ConceptCluster",
    "cluster_concepts",
    "is_test_module",
]


def _propagate_typed_bindings(
    facts: CodeFacts,
    uf: UnionFind,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]],
    hub_barriers: set[str],
    *,
    reexports: Mapping[str, str] | None = None,
    ancestors_by_qname: Mapping[str, frozenset[str]] | None = None,
) -> tuple[
    dict[tuple[str, str], str],
    dict[tuple[str, str], str],
    dict[tuple[str, str], frozenset[str]],
    dict[tuple[str, str], str],
    dict[str, tuple[ModuleFacts, TypeFact]],
    Callable[[str, ModuleFacts], str | None],
]:
    var_to_root: dict[tuple[str, str], str] = {}
    var_to_shell: dict[tuple[str, str], str] = {}
    var_to_shells: dict[tuple[str, str], frozenset[str]] = {}
    var_to_type: dict[tuple[str, str], str] = {}

    holder_by_qname = build_holder_by_qname(facts)
    all_qnames = dict(by_qname)
    all_names: dict[str, list[ClusterShell]] = {k: list(v) for k, v in by_name.items()}
    for mod in facts.modules:
        for tf in mod.types:
            if tf.qualified_name not in all_qnames:
                sh = ClusterShell(
                    shell_kind="typed",
                    identifier=tf.qualified_name,
                    name=tf.name,
                    detail_kind=tf.kind,
                    module_id=mod.module_id,
                    package_id=mod.package_id,
                    component_id=module_component_id(mod),
                    root_scope=module_root_scope(mod),
                    file_path=mod.file_path,
                    line=tf.line,
                    fields=tf.fields,
                    type_fact=tf,
                )
                all_qnames[tf.qualified_name] = sh
                all_names.setdefault(tf.name, []).append(sh)

    def _to_all(ref: str, mod: ModuleFacts) -> str | None:
        return resolve_type_ref(
            ref, mod=mod, by_qname=all_qnames, by_name=all_names, reexports=reexports
        )

    def _bind_refs(
        fq: str, vn: str, refs: Sequence[str], ref_mod: ModuleFacts, *, overwrite: bool
    ) -> bool:
        hits = [s for ref in refs if (s := _to_all(ref, ref_mod)) is not None]
        if not hits:
            return False
        k = (fq, vn)
        did = False
        if len(set(hits)) == 1 and (overwrite or k not in var_to_type):
            var_to_type[k] = hits[0]
            did = True
        if vn in IGNORED_ALIASES:
            return did
        shells = [s for s in hits if s in by_qname]
        roots = [uf.find(s) for s in shells]
        if len(shells) == len(hits):
            if len(set(shells)) >= 1 and (overwrite or k not in var_to_shells):
                var_to_shells[k] = frozenset(shells)
                did = True
            if len(set(roots)) == 1 and (overwrite or k not in var_to_root):
                var_to_root[k] = roots[0]
                did = True
            if len(set(shells)) == 1 and (overwrite or k not in var_to_shell):
                var_to_shell[k] = shells[0]
                did = True
            elif ancestors_by_qname and len(set(shells)) >= 2:
                common = [
                    s
                    for s in set.intersection(
                        *(set(ancestors_by_qname.get(sh, ())) | {sh} for sh in shells)
                    )
                    if s in by_qname
                ]
                if len(common) == 1:
                    base_sh = common[0]
                    if overwrite or k not in var_to_root:
                        var_to_root[k] = uf.find(base_sh)
                        did = True
                    if overwrite or k not in var_to_shell:
                        var_to_shell[k] = base_sh
                        did = True
        return did

    for mod in facts.modules:
        for fn in mod.functions:
            fq = fn.qualified_name
            for p in fn.params:
                _bind_refs(fq, p.name, p.type_refs, mod, overwrite=True)
            for edge in fn.assignments:
                if edge.kind == "assign" and (s := _to_all(edge.source, mod)) is not None:
                    _bind_refs(fq, edge.target, (s,), mod, overwrite=True)
            for call in fn.calls:
                if not call.return_var:
                    continue
                if (callee_sh := _to_all(call.callee, mod)) is not None:
                    _bind_refs(fq, call.return_var, (callee_sh,), mod, overwrite=True)
                    continue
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
                if (
                    tfn.is_constructor_for
                    and (s := _to_all(tfn.is_constructor_for, tmod)) is not None
                ):
                    _bind_refs(fq, call.return_var, (s,), tmod, overwrite=True)
                else:
                    _bind_refs(fq, call.return_var, tfn.return_type_refs, tmod, overwrite=True)

    for _ in range(6):
        changed = False
        for mod in facts.modules:
            for fn in mod.functions:
                fq = fn.qualified_name
                for edge in fn.assignments:
                    if edge.kind == "unpack_ret":
                        continue
                    tgt_key = (fq, edge.target)
                    if "." in edge.source:
                        resolved_refs = resolve_attr_chain_refs(
                            fq,
                            edge.source,
                            var_to_type=var_to_type,
                            holder_by_qname=holder_by_qname,
                            resolve_ref=_to_all,
                            var_to_shell=var_to_shell,
                        )
                        if resolved_refs is not None:
                            frefs, omod = resolved_refs
                            if _bind_refs(fq, edge.target, frefs, omod, overwrite=False):
                                changed = True
                        continue
                    src_key = (fn.qualified_name, edge.source)
                    if src_key in var_to_type and tgt_key not in var_to_type:
                        var_to_type[tgt_key] = var_to_type[src_key]
                        changed = True
                    if edge.target in IGNORED_ALIASES:
                        continue
                    if src_key in var_to_root and tgt_key not in var_to_root:
                        var_to_root[tgt_key] = var_to_root[src_key]
                        changed = True
                    if src_key in var_to_shell and tgt_key not in var_to_shell:
                        var_to_shell[tgt_key] = var_to_shell[src_key]
                        changed = True
                    if src_key in var_to_shells and tgt_key not in var_to_shells:
                        var_to_shells[tgt_key] = var_to_shells[src_key]
                        changed = True
                for call in fn.calls:
                    if not call.arg_var:
                        continue
                    arg_key = (fn.qualified_name, call.arg_var)
                    if not any(arg_key in m for m in (var_to_root, var_to_type, var_to_shells)):
                        continue
                    target = resolve_callee_fn(
                        call.callee,
                        caller_mod=mod,
                        fn_by_qname=fn_by_qname,
                        fn_by_name=fn_by_name,
                        reexports=reexports,
                    )
                    if target is None or target[1].qualified_name in hub_barriers:
                        continue
                    param_name = match_target_param(call.param_name, call.param_index, target[1])
                    if param_name and param_name not in IGNORED_ALIASES:
                        tgt_key = (target[1].qualified_name, param_name)
                        if arg_key in var_to_type and tgt_key not in var_to_type:
                            var_to_type[tgt_key] = var_to_type[arg_key]
                            changed = True
                        if arg_key in var_to_root and tgt_key not in var_to_root:
                            var_to_root[tgt_key] = var_to_root[arg_key]
                            changed = True
                        if arg_key in var_to_shell and tgt_key not in var_to_shell:
                            var_to_shell[tgt_key] = var_to_shell[arg_key]
                            changed = True
                        if arg_key in var_to_shells and tgt_key not in var_to_shells:
                            var_to_shells[tgt_key] = var_to_shells[arg_key]
                            changed = True
        if not changed:
            break
    return var_to_root, var_to_shell, var_to_shells, var_to_type, holder_by_qname, _to_all


def _assemble_typed_cluster(
    root: str,
    state: _ClusterState,
    facts: CodeFacts,
    fm_rename_pairs: dict[str, list[tuple[str, str]]],
    fm_rename_sites: dict[str, list[ClusterSite]],
    merged_carrier_info: _MergedCarrierInfo | None = None,
    *,
    read_index: TypedReadIndex | None = None,
    lineage: InheritanceLineage | None = None,
    unmerged_parallel_peers: Mapping[str, tuple[str, ...]] | None = None,
    explicit_components: Sequence[str] = (),
) -> ConceptCluster:
    typed_shells = state.groups[root]
    typed_with_reach = [
        replace(
            sh,
            shell_reach_modules=tuple(
                sorted(state.shell_mod_reach.get(sh.identifier) or {sh.module_id})
            ),
            shell_ref_count=len(state.shell_cross_refs.get(sh.identifier, ()))
            + (
                0
                if state.mod_is_test_map.get(sh.module_id, False)
                else state.mod_by_id[sh.module_id].intra_file_type_refs.get(sh.name, 0)
            ),
        )
        for sh in typed_shells
    ]
    all_shells = [*typed_with_reach, *state.extra_shells_by_root.get(root, ())]
    all_shells.sort(
        key=lambda sh: (
            0 if sh.shell_kind == "typed" else (1 if sh.shell_kind == "carrier" else 2),
            sh.module_id,
            sh.line,
            sh.identifier,
        )
    )
    # Canonical name election by (is_typed, shell_cross_file_refs, shell_module_reach, -line)
    public_typed = [
        sh for sh in typed_shells if sh.type_fact is None or not sh.type_fact.is_private
    ]
    election_pool = public_typed or typed_shells
    primary = max(
        election_pool,
        key=lambda sh: (
            1 if sh.shell_kind == "typed" else 0,
            len(state.shell_cross_refs[sh.identifier]),
            len(state.shell_mod_reach[sh.identifier]),
            -sh.line,
        ),
    )
    unmerged_peers = (
        ()
        if (
            not unmerged_parallel_peers
            or len(typed_shells) != 1
            or root in state.carrier_merged_roots
        )
        else tuple(
            sorted(
                {
                    peer
                    for sh in typed_shells
                    for peer in unmerged_parallel_peers.get(sh.identifier, ())
                }
            )
        )
    )
    is_parallel = (
        root in state.parallel_roots
        or root in state.carrier_merged_roots
        or len({sh.module_id for sh in typed_shells}) >= 2
        or bool(unmerged_peers)
    )
    intra_refs = sum(
        state.mod_by_id[sh.module_id].intra_file_type_refs.get(sh.name, 0) for sh in typed_shells
    )

    has_dom_fac = bool(state.domain_factories[root])
    has_ser = bool(state.has_serializer[root])
    factory_dominant = has_dom_fac and (
        (
            state.ext_factory_calls[root] >= 1
            and state.ext_factory_calls[root] > state.ext_direct_calls[root]
        )
        or (state.total_factory_calls[root] >= 2 and state.ext_direct_calls[root] <= 1)
    )
    ctor_bypass_sites: list[ClusterSite] = []
    if has_ser or has_dom_fac:
        ctor_bypass_sites.extend(state.unpack_bypass_sites[root])
    if factory_dominant:
        ctor_bypass_sites.extend(state.direct_class_bypass_sites[root])

    merged_renames = list(dict.fromkeys(fm_rename_pairs.get(root, ())))
    merged_rename_sites = list(fm_rename_sites.get(root, ()))
    field_usage, cohesion_score, cohesion_sites = compute_typed_usage_and_bloat(
        facts,
        primary_shell=primary,
        root=root,
        group_shells=typed_shells,
        consumers=state.consumers[root],
        var_to_root=state.var_to_root,
        is_test_fn_mod=state.mod_is_test_map,
        merged_carrier_written=merged_carrier_info.written_keys if merged_carrier_info else None,
        merged_carrier_read=merged_carrier_info.read_keys if merged_carrier_info else None,
        merged_carrier_has_dynamic=bool(
            merged_carrier_info
            and (
                merged_carrier_info.has_dynamic_key
                or (merged_carrier_info.read_unknown and not merged_carrier_info.is_serialized_sink)
            )
        ),
        merged_carrier_is_serialized_sink=(
            merged_carrier_info.is_serialized_sink if merged_carrier_info else False
        ),
        merged_carrier_write_sites=(merged_carrier_info.write_sites if merged_carrier_info else ()),
        read_index=read_index,
        lineage=lineage,
        explicit_components=explicit_components,
    )
    return ConceptCluster(
        concept_id=f"typed:{primary.identifier}",
        canonical_name=primary.name,
        primary_kind="typed",
        shells=tuple(all_shells),
        touched_root_scopes=tuple(sorted(state.touched_scopes[root])),
        touched_components=tuple(sorted(state.touched_comps[root])),
        touched_modules=tuple(sorted(state.touched_mods[root])),
        touched_packages=tuple(sorted(state.touched_pkgs[root])),
        touched_functions=tuple(sorted(state.touched_funcs[root])),
        boundary_edges=state.boundary_edges[root],
        producers=tuple(sorted(state.producers[root])),
        consumers=tuple(sorted(state.consumers[root])),
        aliases=dict(sorted(state.alias_counts[root].items())),
        rename_pairs=tuple(merged_renames),
        key_sets_by_module={
            m: tuple(sorted(ks)) for m, ks in sorted(state.key_sets_by_mod[root].items())
        },
        roundtrip_sites=tuple(state.roundtrip_sites[root]),
        rename_sites=tuple(merged_rename_sites),
        private_bypass_sites=tuple(state.private_sites[root]),
        constructor_calls=state.total_factory_calls[root],
        has_domain_factory=has_dom_fac,
        has_serializer=has_ser,
        manual_assembly_sites=tuple(ctor_bypass_sites),
        reparse_sites=tuple(state.reparse_sites[root]),
        cohesion_bloat_score=cohesion_score,
        cohesion_bloat_sites=cohesion_sites,
        cross_file_ref_count=len(state.cross_file_refs[root]),
        parallel_shell_evidence=is_parallel,
        unmerged_parallel_peers=unmerged_peers,
        intra_file_ref_count=intra_refs,
        excluded_non_data_types=state.excluded_non_data_types,
        field_usage=field_usage,
    )


def _build_typed_clusters(
    facts: CodeFacts,
    uf: UnionFind,
    parallel_roots: set[str],
    generic_fields: set[str],
    excluded_non_data_types: int,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]],
    var_to_root: dict[tuple[str, str], str],
    hub_barriers: set[str],
    carrier_groups: list[list[WeakCarrierNode]],
    reexports: Mapping[str, str],
    *,
    read_index: TypedReadIndex | None = None,
    lineage: InheritanceLineage | None = None,
    parse_points: Mapping[str, list[AnchorReadSite]] | None = None,
    unmerged_parallel_peers: Mapping[str, tuple[str, ...]] | None = None,
    explicit_components: Sequence[str] = (),
    var_to_type: Mapping[tuple[str, str], str] | None = None,
    var_to_shell: Mapping[tuple[str, str], str] | None = None,
    holder_by_qname: Mapping[str, tuple[ModuleFacts, TypeFact]] | None = None,
    resolve_any_ref: Callable[[str, ModuleFacts], str | None] | None = None,
) -> tuple[
    list[ConceptCluster],
    dict[str, str],
    set[tuple[str, str, int]],
    list[list[WeakCarrierNode]],
    dict[tuple[str, str], str],
]:
    groups: dict[str, list[ClusterShell]] = defaultdict(list)
    for qname, shell in by_qname.items():
        groups[uf.find(qname)].append(shell)

    mod_by_id = {m.module_id: m for m in facts.modules}
    exp_comps = tuple(explicit_components)
    state = _ClusterState(
        uf=uf,
        groups=groups,
        parallel_roots=parallel_roots,
        generic_fields=generic_fields,
        excluded_non_data_types=excluded_non_data_types,
        by_qname=by_qname,
        by_name=by_name,
        fn_by_qname=fn_by_qname,
        fn_by_name=fn_by_name,
        var_to_root=var_to_root,
        hub_barriers=hub_barriers,
        mod_by_id=mod_by_id,
        mod_is_test_map={
            m.module_id: is_test_module(m.file_path, m.module_id) for m in facts.modules
        },
        shell_mods_map={root: {sh.module_id for sh in shs} for root, shs in groups.items()},
        explicit_components=exp_comps,
        shell_bounds_map={
            root: {
                encapsulation_boundary(mod_by_id[sh.module_id], explicit_components=exp_comps)
                for sh in shs
                if sh.module_id in mod_by_id
            }
            for root, shs in groups.items()
        },
        reexports=reexports,
        serial_fn_qnames=build_serialization_qnames(facts),
        var_to_type=var_to_type if var_to_type is not None else {},
        var_to_shell=var_to_shell if var_to_shell is not None else {},
        holder_by_qname=holder_by_qname if holder_by_qname is not None else {},
        resolve_any_ref=resolve_any_ref,
    )
    _seed_cluster_state(state, facts)
    for mod in facts.modules:
        _collect_import_signals(state, mod)
        _collect_function_signals(state, mod)

    unmerged_carrier_groups, merged_carrier_info, merged_carrier_vars = _merge_matched_carriers(
        state, carrier_groups
    )
    anchor_shells, anchor_reparse, consumed_anchors = bind_function_anchors(
        facts,
        uf=uf,
        groups=groups,
        by_qname=by_qname,
        by_name=by_name,
        reexports=reexports,
        parse_points=parse_points,
    )
    mod_by_file = {m.file_path: m for m in facts.modules}
    for root, shs in anchor_shells.items():
        sites = anchor_reparse.get(root, ())
        for ash in shs:
            matching = [s for s in sites if s.symbol == ash.name]
            mods = tuple(
                sorted(
                    {
                        mod_by_file[s.file_path].module_id
                        for s in matching
                        if s.file_path in mod_by_file
                    }
                    | {ash.module_id}
                )
            )
            refs = {
                (s.file_path, s.line)
                for s in matching
                if s.file_path in mod_by_file
                and not state.mod_is_test_map.get(mod_by_file[s.file_path].module_id, False)
            }
            state.extra_shells_by_root[root].append(
                replace(ash, shell_reach_modules=mods, shell_ref_count=len(refs))
            )
    for root, sites in anchor_reparse.items():
        state.reparse_sites[root].extend(sites)

    fm_rename_pairs, fm_rename_sites = extract_cross_shell_renames(
        facts,
        uf=uf,
        groups=groups,
        by_qname=by_qname,
        by_name=by_name,
        var_to_root=var_to_root,
        reexports=reexports,
    )

    clusters: list[ConceptCluster] = []
    root_to_cluster_id: dict[str, str] = {}
    for root in sorted(groups):
        cluster = _assemble_typed_cluster(
            root,
            state,
            facts,
            fm_rename_pairs,
            fm_rename_sites,
            merged_carrier_info.get(root),
            read_index=read_index,
            lineage=lineage,
            unmerged_parallel_peers=unmerged_parallel_peers,
            explicit_components=exp_comps,
        )
        root_to_cluster_id[root] = cluster.concept_id
        clusters.append(cluster)

    return (
        clusters,
        root_to_cluster_id,
        consumed_anchors,
        unmerged_carrier_groups,
        merged_carrier_vars,
    )


def cluster_concepts(
    facts: CodeFacts,
    *,
    config: CodeSpineConfig | None = None,
    reexports: Mapping[str, str] | None = None,
    expanded_facts: CodeFacts | None = None,
    lineage: InheritanceLineage | None = None,
) -> tuple[ConceptCluster, ...]:
    """Cluster CodeFacts into ConceptClusters with polymorphic shells & relations."""

    reexports = build_reexport_index(facts) if reexports is None else reexports
    explicit_components = config.components if config is not None else ()
    if expanded_facts is None or lineage is None:
        facts, lineage = expand_and_apply_config(facts, reexports=reexports, config=config)
    else:
        facts = expanded_facts
    by_qname, by_name, excluded_non_data = build_type_resolver(facts)
    fn_by_qname, fn_by_name = build_function_index(facts)
    hub_barriers = detect_hub_barriers(
        facts, by_qname, by_name, fn_by_qname, fn_by_name, reexports=reexports
    ) | detect_return_hub_barriers(
        facts, by_qname, by_name, fn_by_qname, fn_by_name, reexports=reexports
    )
    graph = build_conversion_graph(
        facts, by_qname, by_name, fn_by_qname, fn_by_name, hub_barriers, reexports=reexports
    )
    uf, parallel_roots, generic_fields, unmerged_parallel_peers = merge_typed_concepts(
        by_qname, graph, lineage.ancestors_by_qname
    )
    (
        var_to_root,
        var_to_typed_shell,
        var_to_shells,
        var_to_type,
        holder_by_qname,
        resolve_any_ref,
    ) = _propagate_typed_bindings(
        facts,
        uf,
        by_qname,
        by_name,
        fn_by_qname,
        fn_by_name,
        hub_barriers,
        reexports=reexports,
        ancestors_by_qname=lineage.ancestors_by_qname,
    )
    carrier_groups = extract_boundary_carrier_groups(
        facts,
        fn_by_qname,
        fn_by_name,
        var_to_root,
        hub_barriers,
        by_qname=by_qname,
        by_name=by_name,
        reexports=reexports,
    )
    mod_is_test = {m.module_id: is_test_module(m.file_path, m.module_id) for m in facts.modules}
    parse_points = collect_anchor_parse_points(facts, reexports=reexports)
    read_index = build_typed_read_index(
        facts,
        var_to_root=var_to_root,
        var_to_shell=var_to_typed_shell,
        uf=uf,
        by_qname=by_qname,
        lineage=lineage,
        is_test_fn_mod=mod_is_test,
        var_to_type=var_to_type,
        holder_by_qname=holder_by_qname,
        resolve_ref=resolve_any_ref,
    )
    (
        typed_clusters,
        root_to_cluster_id,
        consumed_anchors,
        unmerged_carriers,
        merged_carrier_vars,
    ) = _build_typed_clusters(
        facts,
        uf,
        parallel_roots,
        generic_fields,
        excluded_non_data,
        by_qname,
        by_name,
        fn_by_qname,
        fn_by_name,
        var_to_root,
        hub_barriers,
        carrier_groups,
        reexports,
        read_index=read_index,
        lineage=lineage,
        parse_points=parse_points,
        unmerged_parallel_peers=unmerged_parallel_peers,
        explicit_components=explicit_components,
        var_to_type=var_to_type,
        var_to_shell=var_to_typed_shell,
        holder_by_qname=holder_by_qname,
        resolve_any_ref=resolve_any_ref,
    )
    typed_with_relations = attach_layered_projections(
        typed_clusters,
        graph=graph,
        uf=uf,
        root_to_cluster_id=root_to_cluster_id,
        by_qname=by_qname,
        generic_fields=generic_fields,
        facts=facts,
        var_to_root=var_to_root,
        by_name=by_name,
        reexports=reexports,
    )
    weak_clusters = build_standalone_carrier_and_anchor_clusters(
        facts, unmerged_carriers, consumed_anchors, parse_points=parse_points
    )
    mod_by_file = {m.file_path: m for m in facts.modules}
    member_groups_by_cid = {
        f"carrier:{members[0].key}": members for members in unmerged_carriers if members
    }
    weak_enriched = enrich_carrier_clusters(
        weak_clusters,
        member_groups_by_cid,
        mod_is_test,
        explicit_components=explicit_components,
    )
    weak_with_reach: list[ConceptCluster] = []
    for c in weak_enriched:
        if c.primary_kind == "carrier":
            shs = tuple(
                replace(
                    sh,
                    shell_reach_modules=(sh.module_id,),
                    shell_ref_count=0 if mod_is_test.get(sh.module_id, False) else 1,
                )
                for sh in c.shells
            )
        else:
            anchor_refs = len(
                {
                    (s.file_path, s.line)
                    for s in c.reparse_sites
                    if s.file_path in mod_by_file
                    and not mod_is_test.get(mod_by_file[s.file_path].module_id, False)
                }
            )
            shs = tuple(
                replace(
                    sh,
                    shell_reach_modules=c.touched_modules or (sh.module_id,),
                    shell_ref_count=anchor_refs,
                )
                for sh in c.shells
            )
        weak_with_reach.append(replace(c, shells=shs))

    var_to_shell: dict[tuple[str, str], str] = {
        **{
            (m.fn.qualified_name, vn): f"carrier:{m.key}"
            for members in unmerged_carriers
            for m in members
            for vn in m.var_names
        },
        **merged_carrier_vars,
        **var_to_typed_shell,
    }
    raw_shell_edges = collect_intra_shell_edges(
        facts,
        by_qname=by_qname,
        by_name=by_name,
        var_to_shell=var_to_shell,
        var_to_shells=var_to_shells,
        fn_by_qname=fn_by_qname,
        fn_by_name=fn_by_name,
        hub_barriers=hub_barriers,
        reexports=reexports,
    )
    all_raw_clusters = [*typed_with_relations, *weak_with_reach]
    protocol_edges = collect_protocol_bridge_edges(
        facts,
        all_raw_clusters,
        by_qname=by_qname,
        by_name=by_name,
        var_to_type=var_to_type,
        holder_by_qname=holder_by_qname,
        reexports=reexports,
    )
    all_clusters = attach_shell_flows(
        all_raw_clusters,
        graph=graph,
        raw_edges=raw_shell_edges,
        protocol_edges=protocol_edges,
    )
    return tuple(sorted(all_clusters, key=lambda c: c.concept_id))
