"""Weakly-typed cross-function carrier clustering and unbound schema anchor clusters."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field

from codespine.analysis._aliases import build_alias_to_field, canonicalize_keys
from codespine.analysis._anchors import AnchorReadSite, build_standalone_anchor_clusters
from codespine.analysis._carrier_flow import (
    build_carrier_escape_index,
    merge_carrier_flow_edges,
    propagate_serialized_sink_vars,
)
from codespine.analysis._models import (
    CARRIER_JACCARD_THRESHOLD,
    CARRIER_MIN_KEYS,
    CARRIER_TYPED_JACCARD_THRESHOLD,
    GENERIC_FIELD_MIN_N_FOR_DF_RATIO,
    GENERIC_FIELDS_BASELINE,
    IGNORED_ALIASES,
    PARALLEL_MIN_NON_GENERIC_FIELDS,
    ClusterShell,
    ClusterSite,
    ConceptCluster,
    UnionFind,
    build_serialization_qnames,
    compute_field_idf_from_sets,
    is_test_module,
    jaccard,
    match_target_param,
    module_component_id,
    module_root_scope,
    resolve_callee_fn,
    weighted_jaccard,
)
from codespine.ir.facts import CodeFacts, FunctionFact, ModuleFacts

_NON_BOUNDARY_CALLEES: frozenset[str] = frozenset(
    {
        "len",
        "sorted",
        "dict",
        "list",
        "tuple",
        "set",
        "frozenset",
        "str",
        "repr",
        "bool",
        "int",
        "float",
        "isinstance",
        "issubclass",
        "type",
        "enumerate",
        "zip",
        "any",
        "all",
        "min",
        "max",
        "sum",
        "print",
        "next",
        "iter",
        "reversed",
    }
)
_NON_BOUNDARY_METHOD_TAILS: frozenset[str] = frozenset(
    {
        "get",
        "pop",
        "setdefault",
        "keys",
        "values",
        "items",
        "update",
        "copy",
        "clear",
        "rename",
        "select",
        "drop",
        "with_columns",
        "sort",
        "group_by",
        "groupby",
        "filter",
        "clone",
        "assign",
        "pipe",
        "astype",
        "cast",
        "append",
        "extend",
    }
)


@dataclass
class WeakCarrierNode:
    """One weakly-typed mapping/table variable group that crosses a function boundary."""

    key: str
    mod: ModuleFacts
    fn: FunctionFact
    var_names: set[str]
    keys: set[str]
    carrier_kind: str
    renames: list[tuple[tuple[str, str], ClusterSite]]
    line: int
    written_keys: set[str] = field(default_factory=set)
    read_keys: set[str] = field(default_factory=set)
    has_dynamic_key: bool = False
    is_exported: bool = False
    is_serialized_sink: bool = False
    is_escaped_external: bool = False
    write_lines: dict[str, int] = field(default_factory=dict)
    read_unknown: bool = False


# Envelope/protocol keys that should not drive weak carrier merges or typed matching.
_CARRIER_GENERIC_KEYS: frozenset[str] = GENERIC_FIELDS_BASELINE | frozenset(
    {
        "schema",
        "items",
        "ok",
        "result",
        "payload",
        "records",
        "entries",
        "count",
        "total",
        "code",
        "state",
        "meta",
    }
)


# Whole-carrier calls that neither read nor forward the carrier contents.
_READ_NEUTRAL_CALLEES: frozenset[str] = frozenset(
    {"len", "isinstance", "issubclass", "bool", "id", "type", "hash", "callable"}
)


def _is_boundary_call(callee: str) -> bool:
    if not callee or callee == "<call>":
        return False
    tail = callee.split(".")[-1]
    if callee in _NON_BOUNDARY_CALLEES or tail in _NON_BOUNDARY_METHOD_TAILS:
        return False
    return True


def extract_boundary_carrier_groups(
    facts: CodeFacts,
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]],
    var_to_root: dict[tuple[str, str], str],
    hub_barriers: set[str],
    *,
    by_qname: dict[str, ClusterShell] | None = None,
    by_name: dict[str, list[ClusterShell]] | None = None,
    reexports: Mapping[str, str] | None = None,
) -> list[list[WeakCarrierNode]]:
    """Collect and cluster weak mapping/table containers that cross function boundaries."""

    serial_fn_qnames = build_serialization_qnames(facts)
    serialized_sink_vars = propagate_serialized_sink_vars(
        facts, fn_by_qname, fn_by_name, reexports=reexports
    )
    return_escaped_fns, escaped_vars = build_carrier_escape_index(
        facts,
        by_qname=by_qname or {},
        by_name=by_name or {},
        fn_by_qname=fn_by_qname,
        fn_by_name=fn_by_name,
        hub_barriers=hub_barriers,
        non_boundary_callees=_NON_BOUNDARY_CALLEES,
        non_boundary_tails=_NON_BOUNDARY_METHOD_TAILS,
        reexports=reexports,
    )
    cand_nodes: dict[str, WeakCarrierNode] = {}
    seeded_ids: set[str] = set()
    var_to_cand: dict[tuple[str, str], str] = {}

    for mod in facts.modules:
        for fn in mod.functions:
            if fn.qualified_name in serial_fn_qnames or fn.is_constructor_for:
                continue
            param_names = {p.name for p in fn.params}
            typed_non_generic_params = {p.name for p in fn.params if not p.is_generic_or_untyped}
            boundary_vars: set[str] = set(param_names) | {"<return>"}
            export_vars: set[str] = {"<return>"}
            whole_pass_vars: set[str] = set()
            for call in fn.calls:
                if not _is_boundary_call(call.callee):
                    if call.arg_var and call.callee.split(".")[-1] not in _READ_NEUTRAL_CALLEES:
                        whole_pass_vars.add(call.arg_var)
                    continue
                target = resolve_callee_fn(
                    call.callee,
                    caller_mod=mod,
                    fn_by_qname=fn_by_qname,
                    fn_by_name=fn_by_name,
                    reexports=reexports,
                )
                if target is None:
                    continue
                if call.arg_var:
                    boundary_vars.add(call.arg_var)
                    export_vars.add(call.arg_var)
                if call.return_var:
                    boundary_vars.add(call.return_var)

            all_vars: set[str] = set()
            var_keys: dict[str, set[str]] = defaultdict(set)
            var_written: dict[str, set[str]] = defaultdict(set)
            var_read: dict[str, set[str]] = defaultdict(set)
            var_dynamic: dict[str, bool] = defaultdict(bool)
            var_write_lines: dict[str, dict[str, int]] = defaultdict(dict)
            var_kinds: dict[str, str] = {}
            var_lines: dict[str, int] = {}
            var_renames: dict[str, list[tuple[tuple[str, str], ClusterSite]]] = defaultdict(list)

            for ka in fn.key_accesses:
                if (fn.qualified_name, ka.var_name) in var_to_root:
                    continue
                all_vars.add(ka.var_name)
                var_keys[ka.var_name].update(ka.keys)
                if ka.access_kind == "write":
                    var_written[ka.var_name].update(ka.keys)
                    for k in ka.keys:
                        var_write_lines[ka.var_name].setdefault(k, ka.line)
                elif ka.access_kind == "read":
                    var_read[ka.var_name].update(ka.keys)
                if ka.has_dynamic_key:
                    var_dynamic[ka.var_name] = True
                var_lines.setdefault(ka.var_name, ka.line)
                if ka.carrier_kind != "unknown":
                    var_kinds[ka.var_name] = ka.carrier_kind

            for rn in fn.renames:
                if (fn.qualified_name, rn.var_name) in var_to_root:
                    continue
                all_vars.add(rn.var_name)
                var_keys[rn.var_name].update((rn.old_key, rn.new_key))
                var_lines.setdefault(rn.var_name, rn.line)
                site = ClusterSite(
                    mod.file_path,
                    rn.line,
                    rn.var_name,
                    "schema_churn",
                    f"Renamed `{rn.old_key}` -> `{rn.new_key}` on `{rn.var_name}`",
                )
                var_renames[rn.var_name].append(((rn.old_key, rn.new_key), site))

            # Include untyped boundary variables so 0-key pass-through functions can bridge flows
            cand_vars = set(all_vars) | {
                vn
                for vn in boundary_vars
                if (fn.qualified_name, vn) not in var_to_root and vn not in typed_non_generic_params
            }
            for _ in range(max(1, len(fn.assignments))):
                changed = False
                for edge in fn.assignments:
                    if edge.kind != "assign":
                        continue
                    if (
                        (edge.source in cand_vars or edge.target in cand_vars)
                        and (edge.source not in cand_vars or edge.target not in cand_vars)
                        and (fn.qualified_name, edge.source) not in var_to_root
                        and (fn.qualified_name, edge.target) not in var_to_root
                        and edge.source not in typed_non_generic_params
                        and edge.target not in typed_non_generic_params
                    ):
                        cand_vars.update((edge.source, edge.target))
                        changed = True
                if not changed:
                    break

            if not cand_vars:
                continue

            local_uf = UnionFind(sorted(cand_vars))
            for edge in fn.assignments:
                if edge.kind == "assign" and edge.source in cand_vars and edge.target in cand_vars:
                    local_uf.union(edge.source, edge.target)

            local_groups: dict[str, list[str]] = defaultdict(list)
            for v in sorted(cand_vars):
                local_groups[local_uf.find(v)].append(v)

            for rep, vnames in sorted(local_groups.items()):
                # Gate out function-local constant/enum dicts that never cross a function boundary
                if not any(vn in boundary_vars for vn in vnames):
                    continue
                merged_keys: set[str] = set()
                merged_written: set[str] = set()
                merged_read: set[str] = set()
                merged_write_lines: dict[str, int] = {}
                merged_renames: list[tuple[tuple[str, str], ClusterSite]] = []
                has_dyn = False
                kind = "unknown"
                line = fn.line
                for vn in vnames:
                    merged_keys.update(var_keys[vn])
                    merged_written.update(var_written[vn])
                    merged_read.update(var_read[vn])
                    for k, ln in var_write_lines[vn].items():
                        merged_write_lines[k] = min(merged_write_lines.get(k, ln), ln)
                    merged_renames.extend(var_renames[vn])
                    if var_dynamic[vn]:
                        has_dyn = True
                    if vn in var_kinds and kind == "unknown":
                        kind = var_kinds[vn]
                    if vn in var_lines:
                        line = min(line, var_lines[vn]) if line != fn.line else var_lines[vn]

                node_id = f"{fn.qualified_name}::{rep}"
                is_seeded = bool(merged_keys) or has_dyn or (kind != "unknown")
                escaped = ("<return>" in vnames and fn.qualified_name in return_escaped_fns) or any(
                    (fn.qualified_name, vn) in escaped_vars for vn in vnames
                )
                cand_nodes[node_id] = WeakCarrierNode(
                    key=node_id,
                    mod=mod,
                    fn=fn,
                    var_names=set(vnames),
                    keys=merged_keys,
                    carrier_kind=kind,
                    renames=merged_renames,
                    line=line,
                    written_keys=merged_written,
                    read_keys=merged_read,
                    has_dynamic_key=has_dyn,
                    is_exported=any(vn in export_vars for vn in vnames),
                    is_serialized_sink=any(
                        (fn.qualified_name, vn) in serialized_sink_vars for vn in vnames
                    ),
                    is_escaped_external=escaped,
                    write_lines=merged_write_lines,
                    read_unknown=any(
                        (fn.qualified_name, vn) in escaped_vars or vn in whole_pass_vars
                        for vn in vnames
                    ),
                )
                if is_seeded:
                    seeded_ids.add(node_id)
                for vn in vnames:
                    var_to_cand[(fn.qualified_name, vn)] = node_id

    fwd_edges: dict[str, set[str]] = defaultdict(set)
    rev_edges: dict[str, set[str]] = defaultdict(set)
    for mod in facts.modules:
        for fn in mod.functions:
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
                _, target_fn = target
                if call.arg_var:
                    src_id = var_to_cand.get((fn.qualified_name, call.arg_var))
                    pname = match_target_param(call.param_name, call.param_index, target_fn)
                    if src_id is not None and pname:
                        dst_id = var_to_cand.get((target_fn.qualified_name, pname))
                        if dst_id is not None and dst_id != src_id:
                            fwd_edges[src_id].add(dst_id)
                            rev_edges[dst_id].add(src_id)
                        elif dst_id is None:
                            cand_nodes[src_id].is_escaped_external = True
                            cand_nodes[src_id].read_unknown = True
                    elif src_id is not None:
                        cand_nodes[src_id].is_escaped_external = True
                        cand_nodes[src_id].read_unknown = True
                if call.return_var:
                    ret_id = var_to_cand.get((target_fn.qualified_name, "<return>"))
                    dst_id = var_to_cand.get((fn.qualified_name, call.return_var))
                    if ret_id is not None and dst_id is not None and ret_id != dst_id:
                        fwd_edges[ret_id].add(dst_id)
                        rev_edges[dst_id].add(ret_id)
                    elif ret_id is not None and dst_id is None:
                        cand_nodes[ret_id].read_unknown = True

    def _bfs(starts: set[str], adj: dict[str, set[str]]) -> set[str]:
        seen = set(starts)
        q = deque(sorted(starts))
        while q:
            cur = q.popleft()
            for nxt in sorted(adj.get(cur, ())):
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        return seen

    # Propagate downstream escape/serialization along real call/return edges before Track 1 cuts
    escaped_seeds = {
        nid
        for nid, node in cand_nodes.items()
        if node.is_escaped_external or node.is_serialized_sink
    }
    if escaped_seeds:
        for nid in _bfs(escaped_seeds, rev_edges):
            cand_nodes[nid].is_escaped_external = True

    # Promote 0-key call/return variables connected along real container flows to a seeded node
    active_ids = seeded_ids | _bfs(seeded_ids, fwd_edges) | _bfs(seeded_ids, rev_edges)
    node_keys = sorted(active_ids)
    node_vocab = {
        k: set(cand_nodes[k].keys) | {rk for pair, _ in cand_nodes[k].renames for rk in pair}
        for k in node_keys
    }
    uf = merge_carrier_flow_edges(node_keys, node_vocab, fwd_edges, rev_edges)

    # Track 2: IDF-weighted similarity merge across >= 3-key disconnected call-flow components
    cc_members: dict[str, list[WeakCarrierNode]] = defaultdict(list)
    for k in node_keys:
        cc_members[uf.find(k)].append(cand_nodes[k])
    cc_roots = sorted(cc_members)
    cc_keys: dict[str, set[str]] = {
        r: set().union(*(m.keys for m in ms)) for r, ms in cc_members.items()
    }
    cc_kinds: dict[str, str] = {
        r: next((m.carrier_kind for m in ms if m.carrier_kind != "unknown"), "unknown")
        for r, ms in cc_members.items()
    }
    typed_idf_sets = [
        set(sh.fields)
        for sh in (by_qname or {}).values()
        if sh.type_fact is not None
        and sh.type_fact.role == "data"
        and sh.fields
        and not is_test_module(sh.file_path, sh.module_id)
    ]
    non_test_cc_roots = [
        r
        for r in cc_roots
        if len(cc_keys[r]) >= CARRIER_MIN_KEYS
        and any(not is_test_module(m.mod.file_path, m.mod.module_id) for m in cc_members[r])
    ]
    idf_weights, generic_keys = compute_field_idf_from_sets(
        [*typed_idf_sets, *(cc_keys[r] for r in non_test_cc_roots)]
    )
    table_idf_sets = [cc_keys[r] for r in non_test_cc_roots if cc_kinds[r] == "table"]
    if len(table_idf_sets) >= GENERIC_FIELD_MIN_N_FOR_DF_RATIO:
        tbl_weights, tbl_generic = compute_field_idf_from_sets(table_idf_sets)
        generic_keys = set(generic_keys) | tbl_generic
        idf_weights = dict(idf_weights)
        for gk in tbl_generic:
            if gk in tbl_weights:
                idf_weights[gk] = min(idf_weights.get(gk, tbl_weights[gk]), tbl_weights[gk])

    all_generic_keys = set(generic_keys) | _CARRIER_GENERIC_KEYS
    t2_adj: dict[str, set[str]] = defaultdict(set)
    for idx, ra in enumerate(cc_roots):
        ka = cc_keys[ra]
        if len(ka) < CARRIER_MIN_KEYS:
            continue
        for rb in cc_roots[idx + 1 :]:
            kb = cc_keys[rb]
            if len(kb) < CARRIER_MIN_KEYS:
                continue
            if (
                cc_kinds[ra] != "unknown"
                and cc_kinds[rb] != "unknown"
                and cc_kinds[ra] != cc_kinds[rb]
            ):
                continue
            shared = ka & kb
            if (
                len(shared) >= CARRIER_MIN_KEYS
                and len(shared - all_generic_keys) >= PARALLEL_MIN_NON_GENERIC_FIELDS
                and weighted_jaccard(ka, kb, idf_weights) >= CARRIER_JACCARD_THRESHOLD
            ):
                t2_adj[ra].add(rb)
                t2_adj[rb].add(ra)

    t2_active = sorted(
        (r for r, nbrs in t2_adj.items() if nbrs), key=lambda r: (-len(t2_adj[r]), r)
    )
    t2_assigned: set[str] = set()
    for seed in t2_active:
        if seed in t2_assigned:
            continue
        grp = [seed]
        t2_assigned.add(seed)
        cands = sorted(
            (n for n in t2_adj[seed] if n not in t2_assigned),
            key=lambda n: (-len(t2_adj[n] & t2_adj[seed]), -len(t2_adj[n]), n),
        )
        for cand in cands:
            links = sum(1 for member in grp if cand in t2_adj[member])
            can_join = (links == len(grp)) if len(grp) <= 2 else (links * 2 > len(grp))
            if can_join:
                grp.append(cand)
                t2_assigned.add(cand)
        for member in grp[1:]:
            uf.union(grp[0], member)

    groups: dict[str, list[WeakCarrierNode]] = defaultdict(list)
    for k in node_keys:
        groups[uf.find(k)].append(cand_nodes[k])
    # A carrier handed to a separately clustered consumer has an unknown read state (A5).
    active_set = set(node_keys)
    for src_id in node_keys:
        if any(
            dst in active_set and uf.find(dst) != uf.find(src_id)
            for dst in fwd_edges.get(src_id, ())
        ):
            cand_nodes[src_id].read_unknown = True
    return [groups[root] for root in sorted(groups)]


def has_non_generic_carrier_overlap(
    carrier_keys: set[str],
    root_fields: set[str],
    alias_map: Mapping[str, str],
    generic_fields: set[str],
) -> bool:
    """Return True if carrier keys share at least one non-generic field with root_fields."""
    mapped = canonicalize_keys(carrier_keys, alias_map) if alias_map else carrier_keys
    return bool((mapped & root_fields) - (generic_fields | _CARRIER_GENERIC_KEYS))


def match_carrier_to_typed_root(
    carrier_keys: set[str],
    typed_groups: dict[str, list[ClusterShell]],
    generic_fields: set[str],
) -> str | None:
    """Return the best matching public typed data concept root for a carrier key set, or None."""

    all_generic = generic_fields | _CARRIER_GENERIC_KEYS
    best_score: tuple[float, int, str] | None = None
    best_root: str | None = None
    for root in sorted(typed_groups):
        alias_map = build_alias_to_field(typed_groups[root])
        for sh in typed_groups[root]:
            if (
                sh.shell_kind != "typed"
                or sh.type_fact is None
                or sh.type_fact.role != "data"
                or sh.type_fact.is_private
            ):
                continue
            tf_fields = set(sh.fields)
            mapped_keys = canonicalize_keys(carrier_keys, alias_map) if alias_map else carrier_keys
            shared = mapped_keys & tf_fields
            if len(shared) < CARRIER_MIN_KEYS:
                continue
            if len(shared - all_generic) < PARALLEL_MIN_NON_GENERIC_FIELDS:
                continue
            score = jaccard(mapped_keys, tf_fields)
            if score < CARRIER_TYPED_JACCARD_THRESHOLD:
                continue
            cand = (score, len(shared), root)
            if best_score is None or (cand[0], cand[1]) > (best_score[0], best_score[1]):
                best_score = cand
                best_root = root
    return best_root


def build_standalone_carrier_and_anchor_clusters(
    facts: CodeFacts,
    unmerged_carrier_groups: list[list[WeakCarrierNode]],
    consumed_anchors: set[tuple[str, str, int]],
    *,
    parse_points: Mapping[str, list[AnchorReadSite]] | None = None,
) -> list[ConceptCluster]:
    """Build standalone carrier and anchor ConceptClusters for unmerged weak representations."""

    clusters: list[ConceptCluster] = []
    for members in unmerged_carrier_groups:
        carrier_kind = next(
            (m.carrier_kind for m in members if m.carrier_kind != "unknown"), "mapping"
        )
        # Bare dict/mapping carriers are subordinate views, not standalone concepts.
        if carrier_kind != "table":
            continue
        key_counts: Counter[str] = Counter()
        aliases: Counter[str] = Counter()
        mods: set[str] = set()
        pkgs: set[str] = set()
        comps: set[str] = set()
        scopes: set[str] = set()
        funcs: set[str] = set()
        writer_funcs: set[str] = set()
        reader_funcs: set[str] = set()
        written_keys: set[str] = set()
        read_keys: set[str] = set()
        has_dynamic = False
        has_export = False
        is_serialized_sink = False
        has_escaped = False
        read_unknown = False
        key_by_mod: dict[str, set[str]] = defaultdict(set)
        r_pairs: list[tuple[str, str]] = []
        r_sites: list[ClusterSite] = []
        shells: list[ClusterShell] = []

        for m in members:
            key_counts.update(sorted(m.keys))
            written_keys.update(m.written_keys)
            read_keys.update(m.read_keys)
            has_dynamic = has_dynamic or m.has_dynamic_key
            has_export = has_export or m.is_exported
            is_serialized_sink = is_serialized_sink or m.is_serialized_sink
            has_escaped = has_escaped or m.is_escaped_external
            read_unknown = read_unknown or m.read_unknown
            for vn in sorted(m.var_names):
                if vn not in IGNORED_ALIASES:
                    aliases[vn] += 1
            mods.add(m.mod.module_id)
            pkgs.add(m.mod.package_id)
            comps.add(module_component_id(m.mod))
            scopes.add(module_root_scope(m.mod))
            funcs.add(m.fn.qualified_name)
            if m.written_keys:
                writer_funcs.add(m.fn.qualified_name)
            if m.read_keys:
                reader_funcs.add(m.fn.qualified_name)
            key_by_mod[m.mod.module_id].update(m.keys)
            for pair, site in m.renames:
                r_pairs.append(pair)
                r_sites.append(site)
            shells.append(
                ClusterShell(
                    shell_kind="carrier",
                    identifier=f"carrier:{m.key}",
                    name=m.fn.name,
                    detail_kind=m.carrier_kind if m.carrier_kind != "unknown" else carrier_kind,
                    module_id=m.mod.module_id,
                    package_id=m.mod.package_id,
                    component_id=module_component_id(m.mod),
                    root_scope=module_root_scope(m.mod),
                    file_path=m.mod.file_path,
                    line=m.line,
                    fields=tuple(sorted(m.keys)),
                    type_fact=None,
                )
            )

        total_keys = set(key_counts)
        if len(total_keys) < CARRIER_MIN_KEYS:
            continue

        top_keys = [k for k, _ in sorted(key_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
        cname = f"carrier[{', '.join(top_keys)}]"
        producers = tuple(sorted(writer_funcs)) if writer_funcs else tuple(sorted(funcs)[:1])
        consumers = tuple(sorted(reader_funcs)) if reader_funcs else tuple(sorted(funcs))
        clusters.append(
            ConceptCluster(
                concept_id=f"carrier:{members[0].key}",
                canonical_name=cname,
                primary_kind="carrier",
                shells=tuple(shells),
                touched_root_scopes=tuple(sorted(scopes)),
                touched_components=tuple(sorted(comps)),
                touched_modules=tuple(sorted(mods)),
                touched_packages=tuple(sorted(pkgs)),
                touched_functions=tuple(sorted(funcs)),
                boundary_edges=max(0, len(mods) - 1) + len(r_sites),
                producers=producers,
                consumers=consumers,
                aliases=dict(sorted(aliases.items())),
                rename_pairs=tuple(dict.fromkeys(r_pairs)),
                key_sets_by_module={m: tuple(sorted(ks)) for m, ks in sorted(key_by_mod.items())},
                rename_sites=tuple(r_sites),
                cross_file_ref_count=max(0, len(mods) - 1),
                carrier_written_keys=tuple(sorted(written_keys)),
                carrier_read_keys=tuple(sorted(read_keys)),
                carrier_has_dynamic_key=has_dynamic,
                carrier_has_boundary_export=has_export,
                carrier_is_serialized_sink=is_serialized_sink,
                carrier_escaped_external=has_escaped,
                carrier_read_unknown=read_unknown and not is_serialized_sink,
            )
        )

    clusters.extend(
        build_standalone_anchor_clusters(facts, consumed_anchors, parse_points=parse_points)
    )
    return clusters
