"""Table column alias (`col(old).alias(new)`) rename extraction for Python call expressions."""

from __future__ import annotations

import ast

from codespine.ir.facts import RenameFact
from codespine.parsers._python_types import dotted_name

_TABLE_CALL_METHODS: frozenset[str] = frozenset(
    {"select", "drop", "with_columns", "sort", "group_by", "groupby", "filter"}
)
_ADDITIVE_COLUMN_METHODS: frozenset[str] = frozenset({"with_columns", "with_column", "assign"})
_NESTED_TABLE_METHODS: frozenset[str] = _TABLE_CALL_METHODS | _ADDITIVE_COLUMN_METHODS
_TEMP_ALIAS_PREFIX = "__"


def _str_arg(call: ast.Call) -> str | None:
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    return None


def _col_alias_pair(node: ast.AST) -> tuple[str, str, int] | None:
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "alias"
        and isinstance(node.func.value, ast.Call)
        and (dotted_name(node.func.value.func) or "").split(".")[-1] == "col"
    ):
        return None
    new_col = _str_arg(node)
    old_col = _str_arg(node.func.value)
    if new_col is None or old_col is None or old_col == new_col:
        return None
    return old_col, new_col, node.lineno


def _kept_plain_columns(call: ast.Call) -> set[str]:
    """Columns selected as-is (`"a"` or bare `col("a")`) next to aliases in the same call."""

    kept: set[str] = set()
    for arg in [*call.args, *(kw.value for kw in call.keywords if kw.arg is None)]:
        items = arg.elts if isinstance(arg, (ast.List, ast.Tuple)) else [arg]
        for item in items:
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                kept.add(item.value)
            elif (
                isinstance(item, ast.Call)
                and (dotted_name(item.func) or "").split(".")[-1] == "col"
                and (name := _str_arg(item)) is not None
            ):
                kept.add(name)
    return kept


def _is_nested_table_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _NESTED_TABLE_METHODS
    )


def _walk_call_arg_exprs(call: ast.Call) -> list[ast.AST]:
    nodes: list[ast.AST] = []

    def _visit(node: ast.AST) -> None:
        if _is_nested_table_call(node):
            return
        nodes.append(node)
        for child in ast.iter_child_nodes(node):
            _visit(child)

    for arg in call.args:
        _visit(arg)
    for kw in call.keywords:
        _visit(kw.value)
    return nodes


def extract_col_aliases(call: ast.Call, recv: str) -> list[RenameFact]:
    """Extract `col(old).alias(new)` renames that truly replace a column name.

    Aliases inside additive calls (`with_columns`) add columns, aliases in `select` whose
    original column is also kept are copies, and `__`-prefixed temporary aliases are ignored.
    """

    method = call.func.attr if isinstance(call.func, ast.Attribute) else ""
    if method in _ADDITIVE_COLUMN_METHODS:
        return []
    kept = _kept_plain_columns(call) if method == "select" else set()
    found: list[RenameFact] = []
    for sub in _walk_call_arg_exprs(call):
        pair = _col_alias_pair(sub)
        if pair is None:
            continue
        old_col, new_col, line = pair
        if old_col.startswith(_TEMP_ALIAS_PREFIX) or new_col.startswith(_TEMP_ALIAS_PREFIX):
            continue
        if old_col in kept:
            continue
        found.append(RenameFact(recv, old_col, new_col, line))
    return found
