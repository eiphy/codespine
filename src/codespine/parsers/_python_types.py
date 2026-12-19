"""Type-annotation, decorator, serialization-predicate, and anchor AST utilities for Python."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from codespine.ir.boundary import is_generic_bare_config_name
from codespine.ir.facts import SERIALIZATION_METHOD_NAMES, AccessKind, AnchorFact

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
_CONFIG_FILE_RE = re.compile(r"^[A-Za-z0-9_./-]+\.(?:ya?ml|json)$")
_SCHEMA_VERSION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*/v\d+(?:\.\d+)*$")
_PATH_CTOR_TAILS: frozenset[str] = frozenset({"Path", "PurePath", "PurePosixPath", "PosixPath"})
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
_WRITE_CALL_NAMES: frozenset[str] = frozenset(
    {"write_text", "write_bytes", "write", "dump", "dumps", "safe_dump", "save", "atomic_write"}
)
_WRITE_CALL_PREFIXES: tuple[str, ...] = ("write_", "save_", "dump_", "atomic_write")
_READ_CALL_NAMES: frozenset[str] = frozenset(
    {"read_text", "read_bytes", "load", "loads", "safe_load", "parse", "read"}
)
_READ_CALL_PREFIXES: tuple[str, ...] = ("read_", "load_", "parse_", "scan_")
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
) -> tuple[tuple[str, ...], bool]:
    """Unwrap type annotations into resolved domain type references and generic-only flag."""

    if annotation is None:
        return (), True

    refs: list[str] = []
    seen: set[str] = set()
    generic_hit = False

    def _resolve_sym(raw: str) -> str:
        return _resolve_sym_ref(raw, import_map=import_map, local_types=local_types)

    def _visit(expr: ast.AST) -> None:
        nonlocal generic_hit
        if isinstance(expr, ast.Constant):
            if isinstance(expr.value, str):
                try:
                    _visit(ast.parse(expr.value, mode="eval").body)
                except SyntaxError:
                    return
            return
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            _visit(expr.left)
            _visit(expr.right)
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
                    _visit(expr.slice.elts[0])
                else:
                    _visit(expr.slice)
                return
            if base_name:
                _visit(expr.value)
            _visit(expr.slice)
            return
        if isinstance(expr, ast.Tuple):
            for elt in expr.elts:
                _visit(elt)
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
            if raw in typevar_names or tail in _GENERIC_ROOT_NAMES:
                generic_hit = True
                return
            if tail in BUILTIN_OR_STDLIB_TYPES:
                return
            resolved = _resolve_sym(raw)
            if resolved not in seen:
                seen.add(resolved)
                refs.append(resolved)

    _visit(annotation)
    return tuple(refs), (generic_hit and not refs)


def _classify_call_access(call: ast.Call) -> AccessKind | None:
    raw = dotted_name(call.func)
    if not raw:
        return None
    tail = raw.split(".")[-1]
    clean = tail.lstrip("_").lower()
    if tail == "open":
        mode_expr: ast.AST | None = None
        if isinstance(call.func, ast.Attribute) and call.args:
            mode_expr = call.args[0]
        elif not isinstance(call.func, ast.Attribute) and len(call.args) >= 2:
            mode_expr = call.args[1]
        if mode_expr is None:
            mode_expr = next((kw.value for kw in call.keywords if kw.arg == "mode"), None)
        if isinstance(mode_expr, ast.Constant) and isinstance(mode_expr.value, str):
            if any(ch in mode_expr.value for ch in ("w", "a", "x", "+")):
                return "write"
        return "read"
    if clean in _WRITE_CALL_NAMES or clean.startswith(_WRITE_CALL_PREFIXES):
        return "write"
    if clean in _READ_CALL_NAMES or clean.startswith(_READ_CALL_PREFIXES):
        return "read"
    return None


_ACCESS_RANK: dict[AccessKind, int] = {"unknown": 0, "write": 1, "read": 2}
_CONTAINER_NODES = (ast.Tuple, ast.List, ast.Set, ast.Dict)


def _anchor_kind(val: str) -> str | None:
    if len(val) > 200 or "\n" in val:
        return None
    if _CONFIG_FILE_RE.match(val):
        return None if is_generic_bare_config_name(val) else "config_file"
    if _SCHEMA_VERSION_RE.match(val):
        return "schema_version"
    return None


def _bound_names(target: ast.AST) -> tuple[str, ...]:
    if isinstance(target, ast.Name):
        return (target.id,)
    if isinstance(target, ast.Starred):
        return _bound_names(target.value)
    if isinstance(target, (ast.Tuple, ast.List)):
        return tuple(n for elt in target.elts for n in _bound_names(elt))
    return ()


def _is_container_constant(value: ast.AST | None) -> bool:
    if isinstance(value, _CONTAINER_NODES):
        return True
    return (
        isinstance(value, ast.Call)
        and len(value.args) == 1
        and isinstance(value.args[0], _CONTAINER_NODES)
    )


@dataclass(slots=True)
class _AnchorLit:
    kind: str
    value: str
    line: int
    access: AccessKind
    reader: str | None
    node_id: int

    def upgrade(self, access: AccessKind, reader: str | None) -> None:
        if _ACCESS_RANK[access] > _ACCESS_RANK[self.access]:
            self.access = access
            self.reader = reader


class _AnchorScope:
    """Anchor literals of one function or module scope with intra-scope read evidence."""

    def __init__(
        self,
        import_map: Mapping[str, str] | None,
        *,
        exempt: bool = False,
        is_module: bool = False,
    ) -> None:
        self.import_map = import_map
        self.exempt = exempt
        self.is_module = is_module
        self.lits: list[_AnchorLit] = []
        self.direct: dict[str, list[_AnchorLit]] = defaultdict(list)
        self.edges: list[tuple[str, str]] = []
        self.uses: list[tuple[str, AccessKind, str | None]] = []
        self.nested: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
        self._calls: list[tuple[ast.Call, AccessKind | None]] = []

    def _evidence(self) -> tuple[AccessKind | None, str | None]:
        for call, kind in reversed(self._calls):
            if kind is not None:
                raw = dotted_name(call.func)
                return kind, _resolve_head(raw, self.import_map) if raw else None
        return None, None

    def visit_stmts(self, stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            self.visit(stmt, ())

    def visit(self, node: ast.AST, targets: tuple[str, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.nested.append(node)
            return
        if isinstance(node, ast.Constant):
            kind = _anchor_kind(node.value.strip()) if isinstance(node.value, str) else None
            if kind is not None and isinstance(node.value, str):
                access, reader = (None, None) if self.exempt else self._evidence()
                lit = _AnchorLit(
                    kind, node.value.strip(), node.lineno, access or "unknown", reader, id(node)
                )
                self.lits.append(lit)
                if access is None and not self.exempt:
                    for name in targets:
                        self.direct[name].append(lit)
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                access, reader = self._evidence()
                if access is not None:
                    self.uses.append((node.id, access, reader))
                else:
                    self.edges.extend((name, node.id) for name in targets)
            return
        if isinstance(node, ast.Call):
            self._calls.append((node, _classify_call_access(node)))
            try:
                for child in ast.iter_child_nodes(node):
                    self.visit(child, targets)
            finally:
                self._calls.pop()
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            raw_targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = tuple(n for tgt in raw_targets for n in _bound_names(tgt))
            if self.is_module and _is_container_constant(node.value):
                names = ()
            if node.value is not None:
                self.visit(node.value, names)
            for tgt in raw_targets:
                if not isinstance(tgt, ast.Name):
                    self.visit(tgt, ())
            return
        if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            self.visit(node.iter, _bound_names(node.target))
            for child in ast.iter_child_nodes(node):
                if child is not node.iter and child is not node.target:
                    self.visit(child, ())
            return
        if isinstance(node, ast.withitem):
            bound = _bound_names(node.optional_vars) if node.optional_vars else ()
            self.visit(node.context_expr, bound)
            return
        for child in ast.iter_child_nodes(node):
            self.visit(child, targets if isinstance(node, ast.expr) else ())

    def resolve(self, consts: Mapping[str, list[_AnchorLit]]) -> list[_AnchorLit]:
        taint: dict[str, dict[int, _AnchorLit]] = defaultdict(dict)
        for name, lits in self.direct.items():
            taint[name].update((id(lit), lit) for lit in lits)
        assigned = set(self.direct) | {tgt for tgt, _ in self.edges}
        for name, lits in consts.items():
            if name not in assigned:
                taint[name].update((id(lit), lit) for lit in lits)
        for _ in range(len(self.edges) + 1):
            changed = False
            for tgt, src in self.edges:
                for key, lit in list(taint.get(src, {}).items()):
                    if key not in taint[tgt]:
                        taint[tgt][key] = lit
                        changed = True
            if not changed:
                break
        own_ids = {id(lit) for lit in self.lits}
        const_hits: dict[int, _AnchorLit] = {}
        for name, access, reader in self.uses:
            for lit_id, lit in taint.get(name, {}).items():
                lit.upgrade(access, reader)
                if lit_id not in own_ids:
                    clone = const_hits.get(lit_id)
                    if clone is None:
                        const_hits[lit_id] = _AnchorLit(
                            lit.kind, lit.value, lit.line, access, reader, lit.node_id
                        )
                    else:
                        clone.upgrade(access, reader)
        return list(const_hits.values())


def _module_path_consts(scope: _AnchorScope, tree: ast.Module) -> dict[str, list[_AnchorLit]]:
    """Map module-level single-literal path constants (`NAME = Path("x.yaml")`) to anchors."""

    by_node = {lit.node_id: lit for lit in scope.lits}
    consts: dict[str, list[_AnchorLit]] = {}
    for stmt in tree.body:
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or stmt.value is None:
            continue
        raw_targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        if len(raw_targets) != 1 or not isinstance(raw_targets[0], ast.Name):
            continue
        value: ast.AST = stmt.value
        if (
            isinstance(value, ast.Call)
            and (dotted_name(value.func) or "").split(".")[-1] in _PATH_CTOR_TAILS
            and len(value.args) == 1
        ):
            value = value.args[0]
        if isinstance(value, ast.Constant) and (lit := by_node.get(id(value))) is not None:
            consts[raw_targets[0].id] = [lit]
    return consts


def _to_anchor_facts(lits: list[_AnchorLit]) -> tuple[AnchorFact, ...]:
    ordered = sorted(lits, key=lambda lit: lit.line)
    return tuple(
        AnchorFact(
            lit.kind, lit.value, lit.line, lit.access, lit.reader if lit.access == "read" else None
        )
        for lit in ordered
    )


def extract_module_anchors(
    tree: ast.Module,
    *,
    import_map: Mapping[str, str] | None = None,
) -> tuple[list[AnchorFact], dict[int, tuple[AnchorFact, ...]]]:
    """Single-pass extraction of module `schema_anchors` and per-function `anchor_refs`."""

    collected: list[_AnchorLit] = []
    fn_anchors: dict[int, tuple[AnchorFact, ...]] = {}

    def _run(stmts: list[ast.stmt], *, exempt: bool, is_module: bool) -> _AnchorScope:
        scope = _AnchorScope(import_map, exempt=exempt, is_module=is_module)
        scope.visit_stmts(stmts)
        collected.extend(scope.lits)
        return scope

    top = _run(tree.body, exempt=False, is_module=True)
    consts = _module_path_consts(top, tree)
    top.resolve({})

    def _descend(scope: _AnchorScope) -> None:
        for node in scope.nested:
            child = _run(node.body, exempt=isinstance(node, ast.ClassDef), is_module=False)
            const_lits = child.resolve(consts)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_anchors[id(node)] = _to_anchor_facts([*child.lits, *const_lits])
            _descend(child)

    _descend(top)
    return list(_to_anchor_facts(collected)), fn_anchors


def extract_anchors(
    tree: ast.AST,
    *,
    skip_nested_defs: bool = False,
    import_map: Mapping[str, str] | None = None,
) -> list[AnchorFact]:
    """Extract config-file/schema anchors; `read` requires same-scope read or loader evidence."""

    if isinstance(tree, ast.Module) and not skip_nested_defs:
        anchors, _ = extract_module_anchors(tree, import_map=import_map)
        return anchors

    collected: list[_AnchorLit] = []

    def _run(stmts: list[ast.stmt], *, exempt: bool, is_module: bool) -> _AnchorScope:
        scope = _AnchorScope(import_map, exempt=exempt, is_module=is_module)
        scope.visit_stmts(stmts)
        collected.extend(scope.lits)
        return scope

    def _descend(scope: _AnchorScope) -> None:
        for node in scope.nested:
            child = _run(node.body, exempt=isinstance(node, ast.ClassDef), is_module=False)
            child.resolve({})
            _descend(child)

    if isinstance(tree, ast.Module):
        top = _run(tree.body, exempt=False, is_module=True)
        top.resolve({})
    else:
        is_def = isinstance(tree, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        body = tree.body if is_def else []
        scope = _run(body, exempt=isinstance(tree, ast.ClassDef), is_module=False)
        scope.resolve({})
        if not skip_nested_defs:
            _descend(scope)
    return list(_to_anchor_facts(collected))
