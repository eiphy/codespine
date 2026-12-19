"""Table column alias (`col(old).alias(new)`) and Pydantic field alias extraction helpers."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Mapping

from codespine.ir.facts import RenameFact
from codespine.parsers._python_types import dotted_name

_TABLE_CALL_METHODS: frozenset[str] = frozenset(
    {"select", "drop", "with_columns", "sort", "group_by", "groupby", "filter"}
)
_ADDITIVE_COLUMN_METHODS: frozenset[str] = frozenset({"with_columns", "with_column", "assign"})
_NESTED_TABLE_METHODS: frozenset[str] = _TABLE_CALL_METHODS | _ADDITIVE_COLUMN_METHODS
_TEMP_ALIAS_PREFIX = "__"

_UNDERSCORE_EDGES_RE = re.compile(r"^(_*)(.*?)(_*)$")
_SNAKE_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SNAKE_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")

_PYDANTIC_BASE_TAILS: frozenset[str] = frozenset({"BaseModel", "BaseSettings"})
_PYDANTIC_PACKAGES: frozenset[str] = frozenset({"pydantic", "pydantic_settings", "sqlmodel"})
_FIELD_PACKAGES: frozenset[str] = frozenset({"pydantic", "sqlmodel"})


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


def to_pascal(snake: str) -> str:
    """Convert a snake_case name to PascalCase while preserving edge underscores."""

    if not snake:
        return snake
    match = _UNDERSCORE_EDGES_RE.match(snake)
    if match is None:
        return snake
    leading, core, trailing = match.groups()
    parts = [part for part in core.split("_") if part]
    if not parts:
        return snake
    converted = "".join(part[:1].upper() + part[1:].lower() for part in parts)
    return f"{leading}{converted}{trailing}"


def to_camel(snake: str) -> str:
    """Convert a snake_case name to camelCase while preserving edge underscores."""

    if not snake:
        return snake
    match = _UNDERSCORE_EDGES_RE.match(snake)
    if match is None:
        return snake
    leading, core, trailing = match.groups()
    parts = [part for part in core.split("_") if part]
    if not parts:
        return snake
    converted = parts[0].lower() + "".join(
        part[:1].upper() + part[1:].lower() for part in parts[1:]
    )
    return f"{leading}{converted}{trailing}"


def to_snake(name: str) -> str:
    """Convert a camelCase or PascalCase name to snake_case."""

    if not name:
        return name
    snake = _SNAKE_ACRONYM_RE.sub(r"\1_\2", name)
    snake = _SNAKE_BOUNDARY_RE.sub(r"\1_\2", snake)
    return snake.replace("-", "_").lower()


_BUILTIN_ALIAS_GENERATORS: dict[str, Callable[[str], str]] = {
    "to_camel": to_camel,
    "to_pascal": to_pascal,
    "to_snake": to_snake,
}


def _resolve_raw_name(raw: str, import_map: Mapping[str, str]) -> str:
    head, sep, tail = raw.partition(".")
    if head in import_map:
        mapped = import_map[head]
        return f"{mapped}.{tail}" if sep else mapped
    return raw


def _is_pydantic_symbol_call(
    func: ast.expr,
    symbol_name: str,
    import_map: Mapping[str, str],
) -> bool:
    raw = dotted_name(func)
    if not raw:
        return False
    head, sep, _ = raw.partition(".")
    if head in import_map:
        resolved = _resolve_raw_name(raw, import_map)
        return resolved.split(".")[0] in _FIELD_PACKAGES and resolved.split(".")[-1] == symbol_name
    if raw.split(".")[-1] != symbol_name:
        return False
    return not sep or head in _FIELD_PACKAGES


def _is_config_dict_annotation(
    ann: ast.AST,
    import_map: Mapping[str, str] | None = None,
) -> bool:
    if isinstance(ann, (ast.Name, ast.Attribute)):
        raw = dotted_name(ann)
        if not raw:
            return False
        head, sep, _ = raw.partition(".")
        if import_map and head in import_map:
            resolved = _resolve_raw_name(raw, import_map)
            return (
                resolved.split(".")[0] in _PYDANTIC_PACKAGES
                and resolved.split(".")[-1] == "ConfigDict"
            )
        return raw.split(".")[-1] == "ConfigDict" and (not sep or head in _PYDANTIC_PACKAGES)
    if isinstance(ann, ast.Subscript):
        base_tail = (dotted_name(ann.value) or "").split(".")[-1]
        if base_tail in {"ClassVar", "Final"}:
            return _is_config_dict_annotation(ann.slice, import_map)
        if base_tail == "Annotated" and isinstance(ann.slice, ast.Tuple) and ann.slice.elts:
            return _is_config_dict_annotation(ann.slice.elts[0], import_map)
    return False


def _is_config_dict_call(
    value: ast.AST | None, import_map: Mapping[str, str] | None = None
) -> bool:
    if not isinstance(value, ast.Call):
        return False
    raw = dotted_name(value.func)
    if not raw:
        return False
    head, sep, _ = raw.partition(".")
    if import_map and head in import_map:
        resolved = _resolve_raw_name(raw, import_map)
        return (
            resolved.split(".")[0] in _PYDANTIC_PACKAGES and resolved.split(".")[-1] == "ConfigDict"
        )
    if raw.split(".")[-1] != "ConfigDict":
        return False
    if import_map:
        return not sep or head in _PYDANTIC_PACKAGES
    return True


def is_pydantic_model_class(
    node: ast.ClassDef,
    import_map: Mapping[str, str] | None = None,
) -> bool:
    """Return True when `node` directly inherits Pydantic `BaseModel` or `BaseSettings`."""

    for base in node.bases:
        raw = dotted_name(base)
        if not raw:
            continue
        head, sep, _ = raw.partition(".")
        if import_map and head in import_map:
            resolved = _resolve_raw_name(raw, import_map)
            if (
                resolved.split(".")[0] in _PYDANTIC_PACKAGES
                and resolved.split(".")[-1] in _PYDANTIC_BASE_TAILS
            ):
                return True
            continue
        if raw.split(".")[-1] in _PYDANTIC_BASE_TAILS and (not sep or head in _PYDANTIC_PACKAGES):
            return True
    return False


def _is_builtin_alias_generator_dict(
    value: ast.AST | None,
    import_map: Mapping[str, str] | None,
) -> bool:
    if not isinstance(value, ast.Dict):
        return False
    _, gen = _extract_generator_from_value(value, import_map or {})
    return gen is not None


def is_pydantic_model_config_stmt(
    stmt: ast.stmt,
    *,
    is_pydantic_model: bool,
    import_map: Mapping[str, str] | None = None,
) -> bool:
    """Return True for Pydantic `model_config` class attributes that are not data fields."""

    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        if stmt.target.id != "model_config":
            return False
        return (
            is_pydantic_model
            or _is_config_dict_annotation(stmt.annotation, import_map)
            or _is_config_dict_call(stmt.value, import_map)
            or _is_builtin_alias_generator_dict(stmt.value, import_map)
        )
    if isinstance(stmt, ast.Assign):
        has_model_config = any(
            isinstance(tgt, ast.Name) and tgt.id == "model_config" for tgt in stmt.targets
        )
        if not has_model_config:
            return False
        return (
            is_pydantic_model
            or _is_config_dict_call(stmt.value, import_map)
            or _is_builtin_alias_generator_dict(stmt.value, import_map)
        )
    return False


def _resolve_builtin_generator(
    expr: ast.expr,
    import_map: Mapping[str, str],
) -> Callable[[str], str] | None:
    raw = dotted_name(expr)
    if not raw:
        return None
    head, sep, _ = raw.partition(".")
    if head in import_map:
        resolved = _resolve_raw_name(raw, import_map)
        tail = resolved.split(".")[-1]
        if tail not in _BUILTIN_ALIAS_GENERATORS:
            return None
        allowed = {
            f"pydantic.alias_generators.{tail}",
            f"pydantic.{tail}",
            f"alias_generators.{tail}",
        }
        return _BUILTIN_ALIAS_GENERATORS[tail] if resolved in allowed else None
    tail = raw.split(".")[-1]
    if tail not in _BUILTIN_ALIAS_GENERATORS:
        return None
    if not sep or raw in {f"pydantic.alias_generators.{tail}", f"alias_generators.{tail}"}:
        return _BUILTIN_ALIAS_GENERATORS[tail]
    return None


def _extract_generator_from_value(
    value: ast.AST | None,
    import_map: Mapping[str, str],
) -> tuple[bool, Callable[[str], str] | None]:
    if value is None:
        return False, None
    if _is_config_dict_call(value, import_map) and isinstance(value, ast.Call):
        for kw in value.keywords:
            if kw.arg == "alias_generator":
                return True, _resolve_builtin_generator(kw.value, import_map)
        return False, None
    if isinstance(value, ast.Dict):
        for key, val in zip(value.keys, value.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == "alias_generator":
                return True, _resolve_builtin_generator(val, import_map)
    return False, None


def _extract_class_alias_generator(
    node: ast.ClassDef,
    import_map: Mapping[str, str],
) -> Callable[[str], str] | None:
    """Return the built-in generator from v2 `model_config` or v1 nested `class Config`."""

    v1_generator: Callable[[str], str] | None = None
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == "model_config":
                found, gen = _extract_generator_from_value(stmt.value, import_map)
                if found:
                    return gen
        elif isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "model_config" for t in stmt.targets):
                found, gen = _extract_generator_from_value(stmt.value, import_map)
                if found:
                    return gen
        elif isinstance(stmt, ast.ClassDef) and stmt.name == "Config":
            for sub in stmt.body:
                if isinstance(sub, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "alias_generator" for t in sub.targets
                ):
                    v1_generator = _resolve_builtin_generator(sub.value, import_map)
                elif (
                    isinstance(sub, ast.AnnAssign)
                    and isinstance(sub.target, ast.Name)
                    and sub.target.id == "alias_generator"
                    and sub.value is not None
                ):
                    v1_generator = _resolve_builtin_generator(sub.value, import_map)
    return v1_generator


def _extract_literal_aliases(expr: ast.expr, import_map: Mapping[str, str]) -> list[str]:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [expr.value] if expr.value else []
    if isinstance(expr, ast.Call) and _is_pydantic_symbol_call(
        expr.func, "AliasChoices", import_map
    ):
        return [
            arg.value
            for arg in expr.args
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value
        ]
    return []


def extract_pydantic_field_aliases(
    node: ast.ClassDef,
    fields: tuple[str, ...],
    *,
    import_map: Mapping[str, str],
) -> dict[str, tuple[str, ...]]:
    """Extract normalized static Pydantic wire aliases mapped by canonical field name."""

    is_pydantic = is_pydantic_model_class(node, import_map)
    generator = _extract_class_alias_generator(node, import_map)

    declared_fields: list[str] = []
    explicit_by_field: dict[str, set[str]] = {}
    has_explicit_alias: set[str] = set()

    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            fname = stmt.target.id
            ann_name = dotted_name(stmt.annotation)
            if ann_name and ann_name.split(".")[-1] == "ClassVar":
                continue
            if is_pydantic_model_config_stmt(
                stmt, is_pydantic_model=is_pydantic, import_map=import_map
            ):
                continue
            declared_fields.append(fname)
            if isinstance(stmt.value, ast.Call) and _is_pydantic_symbol_call(
                stmt.value.func, "Field", import_map
            ):
                for kw in stmt.value.keywords:
                    if kw.arg == "alias":
                        if isinstance(kw.value, ast.Constant) and kw.value.value is None:
                            continue
                        has_explicit_alias.add(fname)
                        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            if kw.value.value:
                                explicit_by_field.setdefault(fname, set()).add(kw.value.value)
                    elif kw.arg == "validation_alias":
                        vals = _extract_literal_aliases(kw.value, import_map)
                        if vals:
                            explicit_by_field.setdefault(fname, set()).update(vals)
                    elif kw.arg == "serialization_alias":
                        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            if kw.value.value:
                                explicit_by_field.setdefault(fname, set()).add(kw.value.value)
        elif isinstance(stmt, ast.Assign):
            if is_pydantic_model_config_stmt(
                stmt, is_pydantic_model=is_pydantic, import_map=import_map
            ):
                continue
            for tgt in stmt.targets:
                if (
                    isinstance(tgt, ast.Name)
                    and not tgt.id.isupper()
                    and not (tgt.id.startswith("__") and tgt.id.endswith("__"))
                ):
                    declared_fields.append(tgt.id)

    if not is_pydantic and not explicit_by_field and generator is None:
        return {}

    allowed = set(fields)
    result: dict[str, tuple[str, ...]] = {}
    for fname in dict.fromkeys(declared_fields):
        if fname not in allowed:
            continue
        aliases = set(explicit_by_field.get(fname, ()))
        if generator is not None and fname not in has_explicit_alias:
            generated = generator(fname)
            if generated:
                aliases.add(generated)
        cleaned = tuple(sorted(alias for alias in aliases if alias and alias != fname))
        if cleaned:
            result[fname] = cleaned
    return {k: result[k] for k in sorted(result)}
