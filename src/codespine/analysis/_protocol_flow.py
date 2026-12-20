"""Leaf helpers for multi-shell union expansion and Protocol structural bridge edges."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from codespine.analysis._aliases import build_alias_to_field, canonicalize_keys
from codespine.analysis._models import (
    ClusterShell,
    ConceptCluster,
    is_test_module,
    resolve_type_ref,
)
from codespine.ir.facts import CodeFacts, ModuleFacts, TypeFact

__all__ = ["collect_protocol_bridge_edges", "expand_multi_shell_sources"]


def expand_multi_shell_sources(
    fn_qname: str,
    var_name: str,
    *,
    single_shell: str | None,
    var_to_shells: Mapping[tuple[str, str], frozenset[str]],
) -> tuple[str, ...]:
    """Return ordered candidate shells from union bindings, falling back to `single_shell`."""

    multi = var_to_shells.get((fn_qname, var_name))
    if multi:
        return tuple(sorted(multi))
    return (single_shell,) if single_shell is not None else ()


def _index_multi_shell_targets(
    clusters: Sequence[ConceptCluster],
) -> dict[str, tuple[dict[str, str], dict[str, set[str]]]]:
    dst_info: dict[str, tuple[dict[str, str], dict[str, set[str]]]] = {}
    for cluster in clusters:
        typed_shells = [
            sh for sh in cluster.shells if sh.shell_kind == "typed" and sh.type_fact is not None
        ]
        if len(typed_shells) < 2:
            continue
        alias_to_field = build_alias_to_field(cluster.shells)
        canon_by_id = {
            sh.identifier: canonicalize_keys(set(sh.fields), alias_to_field) for sh in typed_shells
        }
        for sh in typed_shells:
            dst_info[sh.identifier] = (alias_to_field, canon_by_id)
    return dst_info


def collect_protocol_bridge_edges(
    facts: CodeFacts,
    clusters: Sequence[ConceptCluster],
    *,
    by_qname: Mapping[str, ClusterShell],
    by_name: Mapping[str, Sequence[ClusterShell]],
    var_to_type: Mapping[tuple[str, str], str],
    holder_by_qname: Mapping[str, tuple[ModuleFacts, TypeFact]],
    reexports: Mapping[str, str] | None = None,
) -> dict[tuple[str, str], set[str]]:
    """Bridge intra-cluster data shells connected through structural Protocol interfaces.

    Three guardrails must hold simultaneously for each emitted edge `(S, D) -> fn_qname`:
    1. Same merged multi-shell cluster (`len(typed_shells) >= 2`) and non-self (`S != D`).
    2. Source variable resolves to a structural interface (`role == "interface"` and
       `kind == "interface"`) with at least 2 canonical fields satisfying
       `canon(P.fields) <= canon(S.fields)`.
    3. Function maps at least `max(2, ceil(0.5 * len(shared_sd)))` canonical protocol fields
       into `D` via `FieldMapFact` or direct `CallBinding(callee -> D)` `v.attr` arguments.
    """

    dst_info = _index_multi_shell_targets(clusters)
    if not dst_info:
        return {}

    qname_dict = by_qname if isinstance(by_qname, dict) else dict(by_qname)
    name_dict = (
        by_name
        if isinstance(by_name, dict) and all(isinstance(v, list) for v in by_name.values())
        else {k: list(v) for k, v in by_name.items()}
    )

    edges: dict[tuple[str, str], set[str]] = defaultdict(set)
    for mod in facts.modules:
        if is_test_module(mod.file_path, mod.module_id):
            continue

        def _res(ref: str, m: ModuleFacts = mod) -> str | None:
            return resolve_type_ref(
                ref, mod=m, by_qname=qname_dict, by_name=name_dict, reexports=reexports
            )

        for fn in mod.functions:
            fq = fn.qualified_name
            ret_refs = [
                *([fn.is_constructor_for] if fn.is_constructor_for else []),
                *fn.return_type_refs,
            ]
            ret_typed = {r for ref in ret_refs if (r := _res(ref)) is not None}
            single_ret = next(iter(ret_typed)) if len(ret_typed) == 1 else None

            mapped_by_pair: dict[tuple[str, str], set[str]] = defaultdict(set)
            for fm in fn.field_mappings:
                if (fq, fm.src_var) not in var_to_type:
                    continue
                d_ref = None if not fm.dst_type or fm.dst_type in {"cls", "self"} else fm.dst_type
                dst_q = _res(d_ref) if d_ref is not None else single_ret
                if dst_q is not None and dst_q in dst_info:
                    mapped_by_pair[(fm.src_var, dst_q)].add(fm.src_field)

            for call in fn.calls:
                if not call.arg_var or "." not in call.arg_var:
                    continue
                head, _, attr = call.arg_var.partition(".")
                if not head or not attr or "." in attr or (fq, head) not in var_to_type:
                    continue
                csh = _res(call.callee)
                if csh is not None and csh in dst_info:
                    mapped_by_pair[(head, csh)].add(attr)

            for (src_var, dst_q), mapped_fields in mapped_by_pair.items():
                src_type_q = var_to_type.get((fq, src_var))
                holder = holder_by_qname.get(src_type_q) if src_type_q is not None else None
                if holder is None:
                    continue
                proto_tf = holder[1]
                if proto_tf.role != "interface" or proto_tf.kind != "interface":
                    continue
                if len(proto_tf.fields) < 2:
                    continue
                alias_to_field, canon_by_id = dst_info[dst_q]
                canon_proto = canonicalize_keys(set(proto_tf.fields), alias_to_field)
                if len(canon_proto) < 2:
                    continue
                canon_mapped = canonicalize_keys(mapped_fields, alias_to_field)
                if not canon_mapped <= canon_proto:
                    continue
                canon_dst = canon_by_id[dst_q]
                for src_id, canon_src in canon_by_id.items():
                    if src_id == dst_q or not canon_proto <= canon_src:
                        continue
                    shared_sd = canon_src & canon_dst
                    min_mapped = max(2, (len(shared_sd) + 1) // 2)
                    if len(canon_mapped & shared_sd) >= min_mapped:
                        edges[(src_id, dst_q)].add(fq)

    return edges
