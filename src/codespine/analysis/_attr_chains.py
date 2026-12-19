"""Stateless recursive attribute-chain type resolution with cycle guards."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from codespine.ir.facts import CodeFacts, ModuleFacts, TypeFact


def build_holder_by_qname(facts: CodeFacts) -> dict[str, tuple[ModuleFacts, TypeFact]]:
    """Map every declared type qualified name (including behavior types) to its module and fact."""

    return {tf.qualified_name: (mod, tf) for mod in facts.modules for tf in mod.types}


def resolve_attr_chain_type(
    fq: str,
    var_expr: str,
    *,
    var_to_type: Mapping[tuple[str, str], str],
    holder_by_qname: Mapping[str, tuple[ModuleFacts, TypeFact]],
    resolve_ref: Callable[[str, ModuleFacts], str | None],
    var_to_shell: Mapping[tuple[str, str], str] | None = None,
) -> str | None:
    """Resolve a dotted variable/attribute expression to a unique holding type qualified name."""

    head, *attrs = var_expr.split(".")
    if not head or head in {"_", "<return>"}:
        return None
    key = (fq, head)
    cur = var_to_type.get(key) or (var_to_shell.get(key) if var_to_shell is not None else None)
    if cur is None:
        return None
    seen_steps: set[tuple[str, str]] = set()
    for attr in attrs:
        step = (cur, attr)
        if step in seen_steps:
            return None
        seen_steps.add(step)
        entry = holder_by_qname.get(cur)
        if entry is None:
            return None
        omod, otf = entry
        refs = otf.field_type_refs.get(attr)
        if not refs:
            return None
        hits = {resolved for ref in refs if (resolved := resolve_ref(ref, omod)) is not None}
        if len(hits) != 1:
            return None
        cur = next(iter(hits))
    return cur


def resolve_attr_chain_refs(
    fq: str,
    source_expr: str,
    *,
    var_to_type: Mapping[tuple[str, str], str],
    holder_by_qname: Mapping[str, tuple[ModuleFacts, TypeFact]],
    resolve_ref: Callable[[str, ModuleFacts], str | None],
    var_to_shell: Mapping[tuple[str, str], str] | None = None,
) -> tuple[tuple[str, ...], ModuleFacts] | None:
    """Resolve the prefix of a dotted assignment source and return the leaf field's raw refs."""

    prefix, sep, leaf = source_expr.rpartition(".")
    if not sep or not prefix or not leaf:
        return None
    owner_q = resolve_attr_chain_type(
        fq,
        prefix,
        var_to_type=var_to_type,
        holder_by_qname=holder_by_qname,
        resolve_ref=resolve_ref,
        var_to_shell=var_to_shell,
    )
    if owner_q is None:
        return None
    entry = holder_by_qname.get(owner_q)
    if entry is None:
        return None
    omod, otf = entry
    frefs = otf.field_type_refs.get(leaf)
    return (frefs, omod) if frefs else None
