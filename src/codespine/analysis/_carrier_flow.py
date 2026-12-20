"""Return-hub barriers, cross-function carrier flow merging, and closed-world escape checks."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping

from codespine.analysis._models import (
    HUB_BARRIER_MIN_CONCEPTS,
    IGNORED_ALIASES,
    ClusterShell,
    UnionFind,
    build_function_index,
    build_serialization_qnames,
    build_type_resolver,
    detect_hub_barriers,
    match_target_param,
    resolve_callee_fn,
    resolve_type_ref,
)
from codespine.analysis._protocol_flow import expand_multi_shell_sources
from codespine.ir.facts import (
    SERIALIZATION_DESERIALIZE_METHODS,
    CodeFacts,
    FunctionFact,
    ModuleFacts,
    is_serialization_method_name,
    is_single_private,
)

_CONTAINER_MUTATION_TAILS: frozenset[str] = frozenset(
    {"append", "extend", "insert", "add", "update", "setdefault"}
)
_SERIAL_FN_SUFFIXES: tuple[str, ...] = ("_to_dict", "_to_json", "_to_payload")
_SERIAL_DUNDER_HOOKS: frozenset[str] = frozenset(
    {"__getstate__", "__json__", "__get_pydantic_json_schema__", "__get_pydantic_core_schema__"}
)
_SERIAL_LOCAL_PASSTHROUGHS: frozenset[str] = frozenset({"dict", "list", "tuple", "cast"})


def is_outbound_serializer_name(name: str) -> bool:
    """Return True for dunder or conventional outbound serializer method/function names."""

    if name in SERIALIZATION_DESERIALIZE_METHODS or name.startswith("from_"):
        return False
    return (
        name in _SERIAL_DUNDER_HOOKS
        or is_serialization_method_name(name)
        or name.endswith(_SERIAL_FN_SUFFIXES)
    )


def propagate_serialized_sink_vars(
    facts: CodeFacts,
    fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
    *,
    reexports: Mapping[str, str] | None = None,
) -> set[tuple[str, str]]:
    """Reverse-propagate serialization sink reachability independently of hub barriers."""

    type_qnames = {tf.qualified_name for mod in facts.modules for tf in mod.types}
    assign_adj: dict[str, dict[str, set[str]]] = {}
    unpack_edges: dict[str, tuple[ModuleFacts, list[tuple[str, str]]]] = {}
    for mod in facts.modules:
        for fn in mod.functions:
            adj: dict[str, set[str]] = defaultdict(set)
            u_list: list[tuple[str, str]] = []
            for edge in fn.assignments:
                if (
                    edge.kind == "unpack_ret"
                    and edge.source.startswith("<ret:")
                    and edge.source.endswith(">")
                ):
                    u_list.append((edge.source[5:-1], edge.target))
                if edge.kind != "assign":
                    continue
                if edge.source in type_qnames or edge.target in type_qnames:
                    continue
                adj[edge.source].add(edge.target)
                adj[edge.target].add(edge.source)
            assign_adj[fn.qualified_name] = adj
            if u_list:
                unpack_edges[fn.qualified_name] = (mod, u_list)

    skip_vars = {"self", "cls", "_"}

    def _mark_cc(target_set: set[tuple[str, str]], fq: str, start_var: str) -> None:
        if not start_var or start_var in skip_vars or start_var in type_qnames:
            return
        adj = assign_adj.get(fq, {})
        q = deque([start_var])
        while q:
            cur = q.popleft()
            if not cur or cur in skip_vars or cur in type_qnames or (fq, cur) in target_set:
                continue
            target_set.add((fq, cur))
            for nxt in adj.get(cur, ()):
                if (fq, nxt) not in target_set:
                    q.append(nxt)

    def _resolve_fn(
        callee_ref: str, caller_mod: ModuleFacts
    ) -> tuple[ModuleFacts, FunctionFact] | None:
        return resolve_callee_fn(
            callee_ref,
            caller_mod=caller_mod,
            fn_by_qname=fn_by_qname,
            fn_by_name=fn_by_name,
            reexports=reexports,
        )

    def _apply_unpack_edges(
        check_set: set[tuple[str, str]], dest_set: set[tuple[str, str]]
    ) -> None:
        for fq, (caller_mod, u_list) in unpack_edges.items():
            for callee_ref, tgt_var in u_list:
                if (fq, tgt_var) in check_set and (target := _resolve_fn(callee_ref, caller_mod)):
                    _mark_cc(dest_set, target[1].qualified_name, "<return>")

    def _propagate_backward(target_set: set[tuple[str, str]]) -> None:
        for _ in range(6):
            before = len(target_set)
            for mod in facts.modules:
                for fn in mod.functions:
                    fq = fn.qualified_name
                    for call in fn.calls:
                        target = _resolve_fn(call.callee, mod)
                        if target is None:
                            tail = call.callee.split(".")[-1]
                            if (
                                tail in _SERIAL_LOCAL_PASSTHROUGHS
                                and call.arg_var
                                and call.return_var
                                and (fq, call.return_var) in target_set
                                and not (tail == "cast" and call.param_index == 0)
                            ):
                                _mark_cc(target_set, fq, call.arg_var)
                            continue
                        _, target_fn = target
                        tfq = target_fn.qualified_name
                        if call.arg_var:
                            pname = match_target_param(call.param_name, call.param_index, target_fn)
                            if (
                                pname
                                and pname not in IGNORED_ALIASES
                                and (tfq, pname) in target_set
                            ):
                                _mark_cc(target_set, fq, call.arg_var)
                        if call.return_var and (fq, call.return_var) in target_set:
                            _mark_cc(target_set, tfq, "<return>")
            _apply_unpack_edges(target_set, target_set)
            if len(target_set) == before:
                break

    serialized: set[tuple[str, str]] = set()
    for mod in facts.modules:
        for fn in mod.functions:
            fq = fn.qualified_name
            for sv in fn.serialized_vars:
                if sv.startswith("<ret:") and sv.endswith(">"):
                    if (target := _resolve_fn(sv[5:-1], mod)) is not None:
                        _mark_cc(serialized, target[1].qualified_name, "<return>")
                else:
                    _mark_cc(serialized, fq, sv)
            if is_outbound_serializer_name(fn.name):
                _mark_cc(serialized, fq, "<return>")
    _propagate_backward(serialized)

    if unpack_edges:
        consumed = set(serialized)
        for mod in facts.modules:
            for fn in mod.functions:
                for ka in fn.key_accesses:
                    if ka.access_kind == "read" and (ka.keys or ka.has_dynamic_key):
                        _mark_cc(consumed, fn.qualified_name, ka.var_name)
        _propagate_backward(consumed)
        _apply_unpack_edges(consumed, serialized)
        _propagate_backward(serialized)
    return serialized


def _local_alias_components(
    fn: FunctionFact,
) -> tuple[UnionFind, dict[str, set[str]], dict[str, set[str]]]:
    vars_seen: set[str] = {"<return>"}
    all_keys: dict[str, set[str]] = defaultdict(set)
    written_keys: dict[str, set[str]] = defaultdict(set)
    for ka in fn.key_accesses:
        vars_seen.add(ka.var_name)
        all_keys[ka.var_name].update(ka.keys)
        if ka.access_kind == "write":
            written_keys[ka.var_name].update(ka.keys)
    for edge in fn.assignments:
        if edge.kind == "assign":
            vars_seen.update((edge.source, edge.target))
    for call in fn.calls:
        if call.return_var:
            vars_seen.add(call.return_var)
        if call.arg_var:
            vars_seen.add(call.arg_var)
    uf = UnionFind(sorted(vars_seen))
    for edge in fn.assignments:
        if edge.kind == "assign":
            uf.union(edge.source, edge.target)
    comp_all: dict[str, set[str]] = defaultdict(set)
    comp_written: dict[str, set[str]] = defaultdict(set)
    for v in vars_seen:
        root = uf.find(v)
        comp_all[root].update(all_keys.get(v, ()))
        comp_written[root].update(written_keys.get(v, ()))
    return uf, comp_all, comp_written


def detect_return_hub_barriers(
    facts: CodeFacts,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
    *,
    reexports: Mapping[str, str] | None = None,
) -> set[str]:
    """Identify generic dictionary/mapping loader functions consumed by disjoint caller schemas."""

    fn_local: dict[str, tuple[UnionFind, dict[str, set[str]], dict[str, set[str]]]] = {}
    cand_own_keys: dict[str, set[str]] = {}

    for mod in facts.modules:
        for fn in mod.functions:
            local_info = _local_alias_components(fn)
            fn_local[fn.qualified_name] = local_info
            if fn.is_constructor_for:
                continue
            if not any(p.name not in IGNORED_ALIASES for p in fn.params):
                continue
            if any(anc.kind == "config_file" for anc in fn.anchor_refs):
                continue
            if any(
                resolve_type_ref(
                    ref, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
                )
                is not None
                for ref in fn.return_type_refs
            ):
                continue
            uf, _comp_all, comp_written = local_info
            ret_written = comp_written.get(uf.find("<return>"), set())
            if len(ret_written) < 2:
                cand_own_keys[fn.qualified_name] = set(ret_written)

    if not cand_own_keys:
        return set()

    caller_sites: dict[str, set[tuple[str, int]]] = defaultdict(set)
    caller_keysets: dict[str, list[set[str]]] = defaultdict(list)

    for mod in facts.modules:
        for fn in mod.functions:
            uf, comp_all, _ = fn_local[fn.qualified_name]
            for call in fn.calls:
                if not call.return_var:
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
                tfq = target[1].qualified_name
                own_keys = cand_own_keys.get(tfq)
                if own_keys is None:
                    continue
                caller_sites[tfq].add((fn.qualified_name, call.line))
                ks = set(comp_all.get(uf.find(call.return_var), set())) - own_keys
                if ks:
                    caller_keysets[tfq].append(ks)

    barriers: set[str] = set()
    for tfq, sites in caller_sites.items():
        ksets = caller_keysets.get(tfq, [])
        if len(ksets) < 2:
            continue
        if len(sites) >= HUB_BARRIER_MIN_CONCEPTS:
            barriers.add(tfq)
            continue
        has_disjoint = any(
            not (ksets[i] & ksets[j]) for i in range(len(ksets)) for j in range(i + 1, len(ksets))
        )
        if has_disjoint:
            barriers.add(tfq)
    return barriers


def detect_all_hub_barriers(
    facts: CodeFacts,
    *,
    reexports: Mapping[str, str] | None = None,
) -> frozenset[str]:
    """Compute the union of argument-hub and return-hub barrier function qualified names."""

    by_q, by_n, _ = build_type_resolver(facts)
    fn_q, fn_n = build_function_index(facts)
    return frozenset(
        detect_hub_barriers(facts, by_q, by_n, fn_q, fn_n, reexports=reexports)
        | detect_return_hub_barriers(facts, by_q, by_n, fn_q, fn_n, reexports=reexports)
    )


def _has_pairwise_disjoint(keysets: list[set[str]]) -> bool:
    return any(
        not (keysets[i] & keysets[j])
        for i in range(len(keysets))
        for j in range(i + 1, len(keysets))
    )


def merge_carrier_flow_edges(
    node_keys: list[str],
    node_vocab: Mapping[str, set[str]],
    fwd_edges: Mapping[str, set[str]],
    rev_edges: Mapping[str, set[str]],
) -> UnionFind:
    """Merge cross-function carrier nodes while cutting polymorphic zero-overlap bridges."""

    active = set(node_keys)
    poly_bridges: set[str] = set()
    for nid in node_keys:
        own = node_vocab.get(nid, set())
        if len(own) >= 2:
            continue
        in_sets = [
            ks - own
            for src in sorted(rev_edges.get(nid, ()))
            if src in active and (ks := node_vocab.get(src, set())) and (ks - own)
        ]
        out_sets = [
            ks - own
            for dst in sorted(fwd_edges.get(nid, ()))
            if dst in active and (ks := node_vocab.get(dst, set())) and (ks - own)
        ]
        if _has_pairwise_disjoint(in_sets) or _has_pairwise_disjoint(out_sets):
            poly_bridges.add(nid)

    uf = UnionFind(node_keys)
    comp_vocab: dict[str, set[str]] = {k: set(node_vocab.get(k, set())) for k in node_keys}
    comp_size: dict[str, int] = {k: 1 for k in node_keys}

    for src_id in node_keys:
        if src_id in poly_bridges:
            continue
        for dst_id in sorted(fwd_edges.get(src_id, ())):
            if dst_id not in active or dst_id in poly_bridges:
                continue
            ra, rb = uf.find(src_id), uf.find(dst_id)
            if ra == rb:
                continue
            va, vb = comp_vocab[ra], comp_vocab[rb]
            is_multi_branch = (
                comp_size[ra] > 1
                or comp_size[rb] > 1
                or (len(fwd_edges.get(src_id, ())) + len(rev_edges.get(dst_id, ())) > 2)
            )
            if is_multi_branch and va and vb and not (va & vb):
                continue
            uf.union(ra, rb)
            new_root = uf.find(ra)
            merged_v = va | vb
            total_sz = comp_size[ra] + comp_size[rb]
            comp_vocab[new_root] = merged_v
            comp_size[new_root] = total_sz
    return uf


def build_carrier_escape_index(
    facts: CodeFacts,
    *,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
    hub_barriers: set[str],
    non_boundary_callees: frozenset[str],
    non_boundary_tails: frozenset[str],
    reexports: Mapping[str, str] | None = None,
) -> tuple[set[str], set[tuple[str, str]]]:
    """Return `(public_or_uncaptured_return_fns, escaped_vars)` exempting `DEAD_CARRIER`."""

    captured_returns: dict[str, int] = defaultdict(int)
    uncaptured_returns: set[str] = set()
    escaped_vars: set[tuple[str, str]] = set()
    all_type_names = {tf.name for mod in facts.modules for tf in mod.types}
    all_type_qnames = {tf.qualified_name for mod in facts.modules for tf in mod.types}
    serial_fn_qnames = build_serialization_qnames(facts)

    for mod in facts.modules:
        for fn in mod.functions:
            fq = fn.qualified_name
            caller_skipped_by_carriers = fq in serial_fn_qnames or bool(fn.is_constructor_for)
            unpacked_by_call: dict[tuple[str, int], list[str]] = defaultdict(list)
            returned_or_called_vars: set[str] = set()
            for edge in fn.assignments:
                if edge.kind == "assign":
                    if "." in edge.target or edge.target.startswith("<sub:"):
                        escaped_vars.add((fq, edge.source))
                    elif edge.target == "<return>":
                        returned_or_called_vars.add(edge.source)
                elif (
                    edge.kind == "unpack_ret"
                    and edge.source.startswith("<ret:")
                    and edge.source.endswith(">")
                ):
                    unpacked_by_call[(edge.source[5:-1], edge.line)].append(edge.target)
            for c0 in fn.calls:
                if c0.arg_var:
                    returned_or_called_vars.add(c0.arg_var)

            for call in fn.calls:
                callee = call.callee
                tail = callee.split(".")[-1]
                if call.arg_var:
                    arg_tail = call.arg_var.split(".")[-1]
                    for cand_mod, cand_fn in fn_by_name.get(arg_tail, ()):
                        if cand_mod.module_id == mod.module_id and (
                            "." in call.arg_var or call.arg_var == cand_fn.name
                        ):
                            uncaptured_returns.add(cand_fn.qualified_name)
                target = resolve_callee_fn(
                    callee,
                    caller_mod=mod,
                    fn_by_qname=fn_by_qname,
                    fn_by_name=fn_by_name,
                    reexports=reexports,
                )
                if target is not None:
                    tfq = target[1].qualified_name
                    if caller_skipped_by_carriers:
                        uncaptured_returns.add(tfq)
                    elif call.return_var:
                        captured_returns[tfq] += 1
                    elif unpacked_tgts := unpacked_by_call.get((callee, call.line)):
                        captured_returns[tfq] += 1
                        if any(
                            ut in returned_or_called_vars or (fq, ut) in escaped_vars
                            for ut in unpacked_tgts
                        ):
                            uncaptured_returns.add(tfq)
                    else:
                        uncaptured_returns.add(tfq)
                    if call.arg_var and tfq in hub_barriers:
                        escaped_vars.add((fq, call.arg_var))
                    continue

                if not call.arg_var:
                    continue
                is_type_ctor = (
                    resolve_type_ref(
                        callee, mod=mod, by_qname=by_qname, by_name=by_name, reexports=reexports
                    )
                    is not None
                    or callee in all_type_qnames
                    or tail in all_type_names
                )
                if is_type_ctor or tail in _CONTAINER_MUTATION_TAILS:
                    escaped_vars.add((fq, call.arg_var))
                elif (
                    callee
                    and callee != "<call>"
                    and callee not in non_boundary_callees
                    and tail not in non_boundary_tails
                ):
                    escaped_vars.add((fq, call.arg_var))

    exported_by_mod = {
        m.module_id: set(m.exported_symbols)
        for m in facts.modules
        if not any(is_single_private(seg) for seg in m.module_id.split(".") if seg)
    }
    public_reexport_targets = {
        target_q
        for alias_q, target_q in (reexports or {}).items()
        if (alias_mod := alias_q.rpartition(".")[0]) in exported_by_mod
        and alias_q.rpartition(".")[2] in exported_by_mod[alias_mod]
    }
    return_escaped_fns: set[str] = set()
    for mod in facts.modules:
        mod_is_private = any(is_single_private(seg) for seg in mod.module_id.split(".") if seg)
        exported = set(mod.exported_symbols)
        ep_syms = {ep.symbol for ep in mod.entrypoints}
        for fn in mod.functions:
            fq = fn.qualified_name
            rel_parts = [p for p in fq.removeprefix(f"{mod.module_id}.").split(".") if p]
            top_sym = rel_parts[0] if rel_parts else fn.name
            is_public_in_mod = (
                not mod_is_private
                and top_sym in exported
                and not any(is_single_private(seg) for seg in rel_parts)
            )
            is_public_callable = (
                fn.name in ep_syms or fq in public_reexport_targets or is_public_in_mod
            )
            if is_public_callable or fq in uncaptured_returns or captured_returns.get(fq, 0) == 0:
                return_escaped_fns.add(fq)

    return return_escaped_fns, escaped_vars


def collect_intra_shell_edges(
    facts: CodeFacts,
    *,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    var_to_shell: Mapping[tuple[str, str], str],
    fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
    hub_barriers: set[str],
    reexports: Mapping[str, str] | None = None,
    var_to_shells: Mapping[tuple[str, str], frozenset[str]] | None = None,
) -> dict[tuple[str, str], set[str]]:
    """Extract directed intra-concept conversion edges from mappings, roundtrips, and calls."""

    fn_vars: dict[str, dict[str, str]] = defaultdict(dict)
    for (fq, vn), sh_id in var_to_shell.items():
        fn_vars[fq][vn] = sh_id
    shells_map = var_to_shells or {}
    edges: dict[tuple[str, str], set[str]] = defaultdict(set)

    def _add(src: str | None, dst: str | None, via: str) -> None:
        if src and dst and src != dst:
            edges[(src, dst)].add(via)

    def _ctor_sources(
        fq: str, fvars: Mapping[str, str], arg_var: str, dst_sh: str
    ) -> tuple[str, ...]:
        direct = expand_multi_shell_sources(
            fq, arg_var, single_shell=fvars.get(arg_var), var_to_shells=shells_map
        )
        if direct or "." not in arg_var:
            return direct
        head, _, attr = arg_var.partition(".")
        if not head or not attr or "." in attr:
            return ()
        return tuple(
            src_sh
            for src_sh in expand_multi_shell_sources(
                fq, head, single_shell=fvars.get(head), var_to_shells=shells_map
            )
            if src_sh != dst_sh and src_sh in by_qname and attr in by_qname[src_sh].fields
        )

    for mod in facts.modules:

        def _res(ref: str, m: ModuleFacts = mod) -> str | None:
            return resolve_type_ref(
                ref, mod=m, by_qname=by_qname, by_name=by_name, reexports=reexports
            )

        for fn in mod.functions:
            fq = fn.qualified_name
            fvars = fn_vars.get(fq, {})
            ret_refs = [
                *([fn.is_constructor_for] if fn.is_constructor_for else []),
                *fn.return_type_refs,
            ]
            ret_typed = {r for ref in ret_refs if (r := _res(ref))}
            single_ret = next(iter(ret_typed)) if len(ret_typed) == 1 else None
            for fm in fn.field_mappings:
                d_ref = None if fm.dst_type in {"cls", "self"} else fm.dst_type
                dst_sh = _res(d_ref) if d_ref else single_ret
                fm_sources = expand_multi_shell_sources(
                    fq, fm.src_var, single_shell=fvars.get(fm.src_var), var_to_shells=shells_map
                )
                for src_sh in fm_sources:
                    if (
                        len(fm_sources) > 1
                        and src_sh in by_qname
                        and fm.src_field not in by_qname[src_sh].fields
                    ):
                        continue
                    _add(src_sh, dst_sh, fq)
            for rt in fn.roundtrips:
                dst_sh = fvars.get(rt.target_var or "<return>")
                if dst_sh is None and rt.target_kind == "record":
                    tv = rt.target_var
                    dst_sh = (
                        _res(tv) if tv and tv not in {"cls", "self", "<return>"} else None
                    ) or single_ret
                for src_sh in expand_multi_shell_sources(
                    fq,
                    rt.source_var,
                    single_shell=fvars.get(rt.source_var),
                    var_to_shells=shells_map,
                ):
                    _add(src_sh, dst_sh, fq)
            constructed: set[str] = set()
            for call in fn.calls:
                arg_sh = fvars.get(call.arg_var) if call.arg_var else None
                if (csh := _res(call.callee)) is not None:
                    constructed.add(csh)
                    if call.arg_var:
                        for src_sh in _ctor_sources(fq, fvars, call.arg_var, csh):
                            _add(src_sh, csh, fq)
                tgt = resolve_callee_fn(
                    call.callee,
                    caller_mod=mod,
                    fn_by_qname=fn_by_qname,
                    fn_by_name=fn_by_name,
                    reexports=reexports,
                )
                if tgt is None or tgt[1].qualified_name in hub_barriers:
                    continue
                tmod, tfn = tgt
                tfq = tfn.qualified_name
                if (
                    tfn.is_constructor_for
                    and (tc := _res(tfn.is_constructor_for, tmod)) is not None
                ):
                    constructed.add(tc)
                    if call.arg_var:
                        for src_sh in _ctor_sources(fq, fvars, call.arg_var, tc):
                            _add(src_sh, tc, tfq)
                if arg_sh and (pname := match_target_param(call.param_name, call.param_index, tfn)):
                    _add(arg_sh, fn_vars.get(tfq, {}).get(pname), tfq)
                if call.return_var and (ret_dst := fvars.get(call.return_var)):
                    _add(fn_vars.get(tfq, {}).get("<return>"), ret_dst, tfq)
            carriers = {sh for sh in fvars.values() if sh.startswith("carrier:")}
            param_c = {
                fvars[p.name] for p in fn.params if fvars.get(p.name, "").startswith("carrier:")
            }
            ret_c = (
                fvars.get("<return>") if fvars.get("<return>", "").startswith("carrier:") else None
            )
            param_t = {r for p in fn.params for ref in p.type_refs if (r := _res(ref))}
            if single_ret:
                for c_sh in carriers:
                    if c_sh in param_c or (single_ret not in param_t and c_sh != ret_c):
                        _add(c_sh, single_ret, fq)
            for tc in constructed - param_t:
                for c_sh in param_c:
                    _add(c_sh, tc, fq)
            target_c = ({ret_c} if ret_c else set()) | (
                (carriers - param_c) if not ret_typed else set()
            )
            if target_c:
                local_t = {sh for sh in fvars.values() if not sh.startswith("carrier:")}
                for t_sh in (param_t | local_t) - ret_typed:
                    for c_sh in target_c:
                        _add(t_sh, c_sh, fq)
    return edges
