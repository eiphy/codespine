"""Type-annotation, decorator, serialization-predicate, and anchor AST utilities for Python."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Mapping

from codespine.ir.facts import SERIALIZATION_METHOD_NAMES, AnchorFact
from codespine.parsers._python_anchors import (
    extract_anchors_impl,
    extract_module_anchors_impl,
)

BUILTIN_OR_STDLIB_TYPES: frozenset[str] = frozenset(
    {
        "int",
        "str",
        "float",
        "bool",
        "bytes",
        "bytearray",
        "memoryview",
        "complex",
        "None",
        "NoneType",
        "Any",
        "object",
        "Self",
        "Never",
        "NoReturn",
        "Literal",
        "Path",
        "PurePath",
        "PurePosixPath",
        "PureWindowsPath",
        "PosixPath",
        "WindowsPath",
        "datetime",
        "date",
        "time",
        "timedelta",
        "timezone",
        "Decimal",
        "UUID",
        "Pattern",
        "Match",
        "IO",
        "TextIO",
        "BinaryIO",
        "Callable",
        "Iterator",
        "Generator",
        "AsyncIterator",
        "Coroutine",
        "Awaitable",
        "Mapping",
        "MutableMapping",
        "Sequence",
        "MutableSequence",
        "Iterable",
        "Collection",
        "AbstractSet",
        "Set",
        "list",
        "List",
        "dict",
        "Dict",
        "tuple",
        "Tuple",
        "set",
        "frozenset",
        "FrozenSet",
        "type",
        "Type",
        "Enum",
        "StrEnum",
        "IntEnum",
        "Exception",
        "BaseException",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "OSError",
        "DataFrame",
        "LazyFrame",
        "Series",
        "ndarray",
    }
)
_WRAPPER_TYPES: frozenset[str] = frozenset(
    {
        "Optional",
        "Union",
        "Annotated",
        "Final",
        "ClassVar",
        "Required",
        "NotRequired",
        "ReadOnly",
        "Sequence",
        "MutableSequence",
        "Iterable",
        "Collection",
        "AbstractSet",
        "Set",
        "list",
        "List",
        "set",
        "frozenset",
        "FrozenSet",
        "tuple",
        "Tuple",
        "Mapping",
        "MutableMapping",
        "dict",
        "Dict",
        "type",
        "Type",
        "Mapped",
    }
)
_GENERIC_ROOT_NAMES: frozenset[str] = frozenset(
    {
        "Any",
        "object",
        "Mapping",
        "MutableMapping",
        "Sequence",
        "MutableSequence",
        "Iterable",
        "Collection",
        "dict",
        "Dict",
        "list",
        "List",
        "tuple",
        "Tuple",
        "set",
        "Set",
        "frozenset",
    }
)

_SERIALIZATION_PATTERN_RE = re.compile(
    r"^(?:to|from)_(?:[A-Za-z0-9_]+_)?(?:dict|json|mapping|row|payload)$"
)
_ORM_MODEL_BASES: frozenset[str] = frozenset(
    {"DeclarativeBase", "DeclarativeBaseNoMeta", "SQLModel"}
)
_DATA_MODEL_BASES: frozenset[str] = (
    frozenset({"TypedDict", "NamedTuple", "BaseModel", "BaseSettings"}) | _ORM_MODEL_BASES
)
_DJANGO_MODEL_FQNS: frozenset[str] = frozenset(
    {
        "django.db.models.Model",
        "django.contrib.gis.db.models.Model",
        "django.db.models.base.Model",
    }
)
_SQLALCHEMY_DECLARATIVE_BASE_FQNS: frozenset[str] = frozenset(
    {
        "sqlalchemy.orm.declarative_base",
        "sqlalchemy.ext.declarative.declarative_base",
    }
)
_ATTRS_MODULES: frozenset[str] = frozenset({"attr", "attrs"})
_ATTRS_DECORATORS: frozenset[str] = frozenset(
    {"define", "frozen", "mutable", "s", "attrs", "dataclass"}
)
_STD_EXCEPTION_NAMES: frozenset[str] = frozenset(
    (
        "Exception BaseException ArithmeticError AssertionError AttributeError BufferError "
        "EOFError FloatingPointError GeneratorExit ImportError ModuleNotFoundError IndexError "
        "KeyError KeyboardInterrupt LookupError MemoryError NameError NotImplementedError "
        "OSError FileExistsError FileNotFoundError IsADirectoryError NotADirectoryError "
        "PermissionError ProcessLookupError TimeoutError OverflowError RecursionError "
        "ReferenceError RuntimeError StopIteration StopAsyncIteration SyntaxError "
        "IndentationError TabError SystemError SystemExit TypeError ValueError UnicodeError "
        "UnicodeDecodeError UnicodeEncodeError UnicodeTranslateError Warning UserWarning "
        "DeprecationWarning FutureWarning ZeroDivisionError ConnectionError BrokenPipeError "
        "ConnectionAbortedError ConnectionRefusedError ConnectionResetError"
    ).split()
)
_ENUM_BASE_NAMES: frozenset[str] = frozenset(
    {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum"}
)


def is_serialization_method_name(name: str) -> bool:
    """Return True for standard or `(to|from)_*_(dict|json|mapping|row|payload)` methods."""

    return name in SERIALIZATION_METHOD_NAMES or bool(_SERIALIZATION_PATTERN_RE.match(name))


def dotted_name(node: ast.AST) -> str | None:
    """Return dotted attribute/name string for simple expressions, or None."""

    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    if isinstance(node, ast.Subscript):
        return dotted_name(node.value)
    return None


def decorator_tails(decorators: list[ast.expr]) -> set[str]:
    """Return last-segment names of all decorators on a class or function."""

    tails: set[str] = set()
    for dec in decorators:
        expr = dec.func if isinstance(dec, ast.Call) else dec
        name = dotted_name(expr)
        if name:
            tails.add(name.split(".")[-1])
    return tails


def is_direct_type_annotation(annotation: ast.AST | None) -> bool:
    """Return True for non-container single-type annotations (`Foo`, `mod.Foo`, or `'Foo'`)."""

    if isinstance(annotation, (ast.Name, ast.Attribute)):
        return True
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            parsed = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return False
        return isinstance(parsed, (ast.Name, ast.Attribute))
    return False


def is_classmethod_or_staticmethod(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True when function carries `@classmethod` or `@staticmethod`."""

    return bool(decorator_tails(fn_node.decorator_list) & {"classmethod", "staticmethod"})


def _resolve_head(raw: str, import_map: Mapping[str, str] | None) -> str:
    head, sep, tail = raw.partition(".")
    if import_map and head in import_map:
        mapped = import_map[head]
        return f"{mapped}.{tail}" if sep else mapped
    return raw


def _is_attrs_decorator(dec: ast.expr, import_map: Mapping[str, str] | None) -> bool:
    raw = dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
    if not raw:
        return False
    parts = _resolve_head(raw, import_map).split(".")
    return len(parts) >= 2 and parts[0] in _ATTRS_MODULES and parts[-1] in _ATTRS_DECORATORS


def is_django_model_class(
    node: ast.ClassDef,
    import_map: Mapping[str, str] | None = None,
) -> bool:
    """Return True when `node` inherits from an import-verified Django ORM Model base."""

    for base in node.bases:
        raw = dotted_name(base)
        if raw and _resolve_head(raw, import_map) in _DJANGO_MODEL_FQNS:
            return True
    return False


def is_orm_model_class(
    node: ast.ClassDef,
    import_map: Mapping[str, str] | None = None,
) -> bool:
    """Return True for SQLAlchemy DeclarativeBase, SQLModel, or verified Django ORM models."""

    for base in node.bases:
        raw = dotted_name(base)
        if raw and raw.split(".")[-1] in _ORM_MODEL_BASES:
            return True
    return is_django_model_class(node, import_map)


def is_sqlalchemy_declarative_base_call(
    call: ast.Call,
    import_map: Mapping[str, str] | None = None,
) -> bool:
    """Return True when `call` invokes an import-verified SQLAlchemy `declarative_base()`."""

    raw = dotted_name(call.func)
    if not raw:
        return False
    resolved = _resolve_head(raw, import_map)
    return resolved in _SQLALCHEMY_DECLARATIVE_BASE_FQNS or (
        resolved.startswith("sqlalchemy.") and resolved.endswith(".declarative_base")
    )


def has_data_model_marker(node: ast.ClassDef, import_map: Mapping[str, str] | None = None) -> bool:
    """Return True for dataclass, attrs, NamedTuple, TypedDict, pydantic, msgspec, or ORM types."""

    if "dataclass" in decorator_tails(node.decorator_list):
        return True
    if any(_is_attrs_decorator(dec, import_map) for dec in node.decorator_list):
        return True
    if is_orm_model_class(node, import_map):
        return True
    for base in node.bases:
        raw = dotted_name(base)
        if not raw:
            continue
        if raw.split(".")[-1] in _DATA_MODEL_BASES:
            return True
        if _resolve_head(raw, import_map) == "msgspec.Struct":
            return True
    return False


def _collect_base_closure(
    tree: ast.Module,
    is_seed: Callable[[ast.ClassDef, set[str]], bool],
) -> set[str]:
    class_nodes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    matched: set[str] = set()
    base_map: dict[str, set[str]] = {}
    for node in class_nodes:
        base_tails = {
            name.split(".")[-1] for base in node.bases if (name := dotted_name(base)) is not None
        }
        base_map[node.name] = base_tails
        if is_seed(node, base_tails):
            matched.add(node.name)

    for _ in range(len(class_nodes)):
        changed = False
        for node in class_nodes:
            if node.name not in matched and (base_map[node.name] & matched):
                matched.add(node.name)
                changed = True
        if not changed:
            break
    return matched


def collect_exception_names(tree: ast.Module) -> set[str]:
    """Collect exception class names in `tree` via direct and intra-module inheritance."""

    return _collect_base_closure(
        tree,
        lambda node, base_tails: (
            bool(base_tails & _STD_EXCEPTION_NAMES)
            or any(b.endswith(("Error", "Exception")) for b in base_tails)
            or (node.name.endswith(("Error", "Exception")) and not has_data_model_marker(node))
        ),
    )


def collect_enum_names(tree: ast.Module) -> set[str]:
    """Collect Enum/Flag class names in `tree` via direct and intra-module inheritance."""

    return _collect_base_closure(
        tree,
        lambda _node, base_tails: bool(base_tails & _ENUM_BASE_NAMES),
    )


def _resolve_sym_ref(
    raw: str,
    *,
    import_map: dict[str, str],
    local_types: dict[str, str],
) -> str:
    head, sep, tail = raw.partition(".")
    if head in local_types:
        mapped_local = local_types[head]
        return f"{mapped_local}.{tail}" if sep else mapped_local
    if head in import_map:
        mapped = import_map[head]
        return f"{mapped}.{tail}" if sep else mapped
    return raw


def extract_class_bases(
    node: ast.ClassDef,
    *,
    import_map: dict[str, str],
    local_types: dict[str, str],
) -> tuple[str, ...]:
    """Extract ordered, deduplicated resolved base class references from `node.bases`."""

    bases: list[str] = []
    seen: set[str] = set()
    for base in node.bases:
        raw = dotted_name(base)
        if not raw:
            continue
        resolved = _resolve_sym_ref(raw, import_map=import_map, local_types=local_types)
        if resolved not in seen:
            seen.add(resolved)
            bases.append(resolved)
    return tuple(bases)


def extract_type_refs(
    annotation: ast.AST | None,
    *,
    import_map: dict[str, str],
    local_types: dict[str, str],
    typevar_names: frozenset[str],
    self_class_qname: str | None = None,
    type_aliases: Mapping[str, tuple[ast.expr, frozenset[str]]] | None = None,
) -> tuple[tuple[str, ...], bool]:
    """Unwrap type annotations into resolved domain type references and generic-only flag."""

    if annotation is None:
        return (), True

    refs: list[str] = []
    seen: set[str] = set()
    visited_aliases: set[str] = set()
    generic_hit = False

    def _resolve_sym(raw: str) -> str:
        return _resolve_sym_ref(raw, import_map=import_map, local_types=local_types)

    def _visit(expr: ast.AST, active_tvs: frozenset[str]) -> None:
        nonlocal generic_hit
        if isinstance(expr, ast.Constant):
            if isinstance(expr.value, str):
                try:
                    _visit(ast.parse(expr.value, mode="eval").body, active_tvs)
                except SyntaxError:
                    return
            return
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            _visit(expr.left, active_tvs)
            _visit(expr.right, active_tvs)
            return
        if isinstance(expr, ast.Subscript):
            base_name = dotted_name(expr.value)
            tail = base_name.split(".")[-1] if base_name else ""
            if tail == "Literal":
                return
            if tail in _GENERIC_ROOT_NAMES:
                generic_hit = True
            if tail in _WRAPPER_TYPES:
                if tail == "Annotated" and isinstance(expr.slice, ast.Tuple) and expr.slice.elts:
                    _visit(expr.slice.elts[0], active_tvs)
                else:
                    _visit(expr.slice, active_tvs)
                return
            if base_name:
                _visit(expr.value, active_tvs)
            _visit(expr.slice, active_tvs)
            return
        if isinstance(expr, ast.Tuple):
            for elt in expr.elts:
                _visit(elt, active_tvs)
            return
        if isinstance(expr, (ast.Name, ast.Attribute)):
            raw = dotted_name(expr)
            if not raw:
                return
            tail = raw.split(".")[-1]
            if tail == "Self" and self_class_qname:
                if self_class_qname not in seen:
                    seen.add(self_class_qname)
                    refs.append(self_class_qname)
                return
            if raw in active_tvs or tail in _GENERIC_ROOT_NAMES:
                generic_hit = True
                return
            if isinstance(expr, ast.Name) and type_aliases is not None and raw in type_aliases:
                if raw in visited_aliases:
                    return
                alias_expr, alias_tvs = type_aliases[raw]
                visited_aliases.add(raw)
                try:
                    _visit(alias_expr, typevar_names | alias_tvs)
                finally:
                    visited_aliases.discard(raw)
                return
            if tail in BUILTIN_OR_STDLIB_TYPES:
                return
            resolved = _resolve_sym(raw)
            if resolved not in seen:
                seen.add(resolved)
                refs.append(resolved)

    _visit(annotation, typevar_names)
    return tuple(refs), (generic_hit and not refs)


def extract_module_anchors(
    tree: ast.Module,
    *,
    import_map: Mapping[str, str] | None = None,
) -> tuple[list[AnchorFact], dict[int, tuple[AnchorFact, ...]]]:
    """Single-pass extraction of module `schema_anchors` and per-function `anchor_refs`."""

    return extract_module_anchors_impl(
        tree,
        import_map=import_map,
        dotted_name_fn=dotted_name,
        resolve_head_fn=_resolve_head,
    )


def extract_anchors(
    tree: ast.AST,
    *,
    skip_nested_defs: bool = False,
    import_map: Mapping[str, str] | None = None,
) -> list[AnchorFact]:
    """Extract config-file/schema anchors; `read` requires structured parse or loader evidence."""

    return extract_anchors_impl(
        tree,
        skip_nested_defs=skip_nested_defs,
        import_map=import_map,
        dotted_name_fn=dotted_name,
        resolve_head_fn=_resolve_head,
    )
