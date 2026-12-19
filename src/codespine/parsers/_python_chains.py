"""Pure variable attribute-chain AST helpers for Python."""

from __future__ import annotations

import ast
from collections.abc import Callable

from codespine.ir.facts import AttrAccessFact, AttrAccessMode


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def extract_attr_chain(node: ast.AST) -> tuple[str, tuple[str, ...]] | None:
    """Return `(root_var, (attr_1, ...))` for pure `Name(.attr)+` chains without dunders."""

    if not isinstance(node, ast.Attribute):
        return None
    attrs: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        if _is_dunder(cur.attr):
            return None
        attrs.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    attrs.reverse()
    return cur.id, tuple(attrs)


def iter_chain_attr_accesses(
    node: ast.Attribute,
    *,
    is_trackable_var: Callable[[str], bool],
) -> list[AttrAccessFact]:
    """Emit inner-to-outer AttrAccessFact hops for a trackable pure variable attribute chain."""

    chain = extract_attr_chain(node)
    if chain is None:
        return []
    root_var, _ = chain
    if not is_trackable_var(root_var):
        return []
    nodes: list[ast.Attribute] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        nodes.append(cur)
        cur = cur.value
    nodes.reverse()

    facts: list[AttrAccessFact] = []
    prefix = root_var
    last_idx = len(nodes) - 1
    for idx, attr_node in enumerate(nodes):
        mode: AttrAccessMode = (
            "mutate" if idx == last_idx and isinstance(node.ctx, (ast.Store, ast.Del)) else "read"
        )
        facts.append(AttrAccessFact(prefix, attr_node.attr, mode, attr_node.lineno))
        prefix = f"{prefix}.{attr_node.attr}"
    return facts


def extract_chain_source(node: ast.AST) -> str | None:
    """Return `name` or dotted `a.b.c` source string for pure variable/attribute chains."""

    if isinstance(node, ast.Name):
        return node.id
    chain = extract_attr_chain(node)
    if chain is None:
        return None
    root_var, attrs = chain
    return ".".join((root_var, *attrs))
