"""Anchor literal extraction and intra-scope parse-evidence resolution for Python."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from codespine.ir.boundary import is_generic_bare_config_name
from codespine.ir.facts import AccessKind, AnchorFact

_CallEvidenceKind = Literal["read", "write", "text_io"]
_DottedNameFn = Callable[[ast.AST], str | None]
_ResolveHeadFn = Callable[[str, Mapping[str, str] | None], str]

_CONFIG_FILE_RE = re.compile(r"^[A-Za-z0-9_./-]+\.(?:ya?ml|json|toml)$")
_SCHEMA_VERSION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*/v\d+(?:\.\d+)*$")
_PATH_CTOR_TAILS: frozenset[str] = frozenset({"Path", "PurePath", "PurePosixPath", "PosixPath"})
_CONFIGPARSER_CLASSES: frozenset[str] = frozenset(
    {"ConfigParser", "RawConfigParser", "SafeConfigParser"}
)
_WRITE_CALL_NAMES: frozenset[str] = frozenset(
    {"write_text", "write_bytes", "write", "dump", "dumps", "safe_dump", "save", "atomic_write"}
)
_WRITE_CALL_PREFIXES: tuple[str, ...] = ("write_", "save_", "dump_", "atomic_write")
_STANDARD_PARSER_READERS: frozenset[str] = frozenset(
    {
        "yaml.safe_load",
        "yaml.load",
        "yaml.full_load",
        "yaml.safe_load_all",
        "yaml.load_all",
        "json.load",
        "json.loads",
        "tomllib.load",
        "tomllib.loads",
        "tomli.load",
        "tomli.loads",
        "configparser.ConfigParser.read",
        "configparser.RawConfigParser.read",
        "configparser.SafeConfigParser.read",
        "ConfigParser.read",
        "RawConfigParser.read",
        "SafeConfigParser.read",
    }
)
_NAMED_LOADER_TAILS: frozenset[str] = frozenset(
    {"safe_load", "full_load", "load", "loads", "parse"}
)
_NAMED_LOADER_PREFIXES: tuple[str, ...] = ("load_", "parse_")
_TEXT_IO_CALL_NAMES: frozenset[str] = frozenset({"read_text", "read_bytes", "read"})
_TEXT_IO_CALL_PREFIXES: tuple[str, ...] = ("read_", "scan_")
_ACCESS_RANK: dict[AccessKind, int] = {"unknown": 0, "write": 1, "read": 2}
_CONTAINER_NODES = (ast.Tuple, ast.List, ast.Set, ast.Dict)


def _reader_rank(reader: str | None) -> int:
    if reader is None:
        return 0
    if reader in _STANDARD_PARSER_READERS:
        return 1
    return 2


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


def _open_mode_access(call: ast.Call) -> tuple[_CallEvidenceKind, str | None]:
    mode_expr: ast.AST | None = None
    if isinstance(call.func, ast.Attribute) and call.args:
        mode_expr = call.args[0]
    elif not isinstance(call.func, ast.Attribute) and len(call.args) >= 2:
        mode_expr = call.args[1]
    if mode_expr is None:
        mode_expr = next((kw.value for kw in call.keywords if kw.arg == "mode"), None)
    if isinstance(mode_expr, ast.Constant) and isinstance(mode_expr.value, str):
        if any(ch in mode_expr.value for ch in ("w", "a", "x", "+")):
            return "write", "open"
    return "text_io", None


@dataclass(slots=True)
class _AnchorLit:
    kind: str
    value: str
    line: int
    access: AccessKind
    reader: str | None
    node_id: int

    def upgrade(self, access: AccessKind, reader: str | None) -> None:
        new_rank = _ACCESS_RANK[access]
        cur_rank = _ACCESS_RANK[self.access]
        if new_rank > cur_rank:
            self.access = access
            self.reader = reader
        elif new_rank == cur_rank and access == "read":
            if _reader_rank(reader) > _reader_rank(self.reader):
                self.reader = reader


class _AnchorScope:
    """Anchor literals of one function or module scope with intra-scope parse evidence."""

    def __init__(
        self,
        import_map: Mapping[str, str] | None,
        *,
        dotted_name_fn: _DottedNameFn,
        resolve_head_fn: _ResolveHeadFn,
        exempt: bool = False,
        is_module: bool = False,
        configparser_vars: set[str] | None = None,
    ) -> None:
        self.import_map = import_map
        self.dotted_name_fn = dotted_name_fn
        self.resolve_head_fn = resolve_head_fn
        self.exempt = exempt
        self.is_module = is_module
        self.configparser_vars: set[str] = set(configparser_vars or ())
        self.lits: list[_AnchorLit] = []
        self.direct: dict[str, list[tuple[_AnchorLit, bool]]] = defaultdict(list)
        self.edges: list[tuple[str, str, bool]] = []
        self.uses: list[tuple[str, AccessKind, str | None]] = []
        self.nested: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
        self._calls: list[tuple[_CallEvidenceKind | None, str | None]] = []

    def _is_configparser_expr(self, node: ast.AST | None) -> bool:
        if node is None:
            return False
        raw = self.dotted_name_fn(node.func if isinstance(node, ast.Call) else node)
        if not raw:
            return False
        resolved = self.resolve_head_fn(raw, self.import_map)
        return resolved.split(".")[-1] in _CONFIGPARSER_CLASSES

    def _classify_call_evidence(
        self, call: ast.Call
    ) -> tuple[_CallEvidenceKind | None, str | None]:
        raw = self.dotted_name_fn(call.func)
        if not raw:
            return None, None
        resolved = self.resolve_head_fn(raw, self.import_map)
        tail = raw.split(".")[-1]
        clean = tail.lstrip("_").lower()
        if tail == "open":
            return _open_mode_access(call)
        if clean in _WRITE_CALL_NAMES or clean.startswith(_WRITE_CALL_PREFIXES):
            return "write", resolved
        if isinstance(call.func, ast.Attribute) and call.func.attr == "read":
            recv = call.func.value
            if (
                (isinstance(recv, ast.Name) and recv.id in self.configparser_vars)
                or (isinstance(recv, ast.Call) and self._is_configparser_expr(recv))
                or resolved in _STANDARD_PARSER_READERS
            ):
                return "read", "configparser.ConfigParser.read"
        if resolved in _STANDARD_PARSER_READERS:
            return "read", resolved
        if resolved == "ast.parse":
            return None, None
        if clean in _NAMED_LOADER_TAILS or clean.startswith(_NAMED_LOADER_PREFIXES):
            return "read", resolved
        if clean in _TEXT_IO_CALL_NAMES or clean.startswith(_TEXT_IO_CALL_PREFIXES):
            return "text_io", None
        return None, None

    def _in_text_io(self) -> bool:
        return any(kind == "text_io" for kind, _ in self._calls)

    def _evidence(self) -> tuple[AccessKind | None, str | None]:
        best_read: str | None = None
        has_read = False
        saw_text_io = False
        for kind, reader in reversed(self._calls):
            if kind == "read":
                if not has_read or _reader_rank(reader) > _reader_rank(best_read):
                    best_read = reader
                    has_read = True
            elif kind == "text_io":
                saw_text_io = True
            elif kind == "write" and not has_read and not saw_text_io:
                return "write", reader
        if has_read:
            return "read", best_read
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
                    in_text_io = self._in_text_io()
                    for name in targets:
                        self.direct[name].append((lit, in_text_io))
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                access, reader = self._evidence()
                if access is not None:
                    self.uses.append((node.id, access, reader))
                else:
                    in_text_io = self._in_text_io()
                    self.edges.extend((name, node.id, in_text_io) for name in targets)
            return
        if isinstance(node, ast.Call):
            self._calls.append(self._classify_call_evidence(node))
            try:
                for child in ast.iter_child_nodes(node):
                    self.visit(child, targets)
            finally:
                self._calls.pop()
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            raw_targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = tuple(n for tgt in raw_targets for n in _bound_names(tgt))
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if self._is_configparser_expr(node.annotation):
                    self.configparser_vars.add(node.target.id)
            if isinstance(node.value, ast.Call) and self._is_configparser_expr(node.value):
                self.configparser_vars.update(names)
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
            if isinstance(node.context_expr, ast.Call) and self._is_configparser_expr(
                node.context_expr
            ):
                self.configparser_vars.update(bound)
            self.visit(node.context_expr, bound)
            return
        for child in ast.iter_child_nodes(node):
            self.visit(child, targets if isinstance(node, ast.expr) else ())

    def resolve(self, consts: Mapping[str, list[_AnchorLit]]) -> list[_AnchorLit]:
        taint: dict[str, dict[int, tuple[_AnchorLit, bool]]] = defaultdict(dict)
        for name, entries in self.direct.items():
            for lit, via_text_io in entries:
                prev = taint[name].get(id(lit))
                is_text_only = via_text_io if prev is None else (prev[1] and via_text_io)
                taint[name][id(lit)] = (lit, is_text_only)
        assigned = set(self.direct) | {tgt for tgt, _, _ in self.edges}
        for name, lits in consts.items():
            if name not in assigned:
                for lit in lits:
                    taint[name][id(lit)] = (lit, False)
        for _ in range(len(self.edges) + 1):
            changed = False
            for tgt, src, edge_text_io in self.edges:
                for key, (lit, src_text_io) in list(taint.get(src, {}).items()):
                    via_text_io = src_text_io or edge_text_io
                    prev = taint[tgt].get(key)
                    if prev is None or (prev[1] and not via_text_io):
                        taint[tgt][key] = (lit, via_text_io)
                        changed = True
            if not changed:
                break
        own_ids = {id(lit) for lit in self.lits}
        const_hits: dict[int, _AnchorLit] = {}
        for name, access, reader in self.uses:
            for lit_id, (lit, via_text_io) in taint.get(name, {}).items():
                if access == "write" and via_text_io:
                    continue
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


def _fn_configparser_params(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    import_map: Mapping[str, str] | None,
    *,
    dotted_name_fn: _DottedNameFn,
    resolve_head_fn: _ResolveHeadFn,
) -> set[str]:
    names: set[str] = set()
    for arg in (*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs):
        if arg.annotation is None:
            continue
        raw = dotted_name_fn(arg.annotation)
        if raw and resolve_head_fn(raw, import_map).split(".")[-1] in _CONFIGPARSER_CLASSES:
            names.add(arg.arg)
    return names


def _module_path_consts(
    scope: _AnchorScope,
    tree: ast.Module,
    *,
    dotted_name_fn: _DottedNameFn,
) -> dict[str, list[_AnchorLit]]:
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
            and (dotted_name_fn(value.func) or "").split(".")[-1] in _PATH_CTOR_TAILS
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


def _run_anchor_scope(
    stmts: list[ast.stmt],
    collected: list[_AnchorLit],
    *,
    import_map: Mapping[str, str] | None,
    dotted_name_fn: _DottedNameFn,
    resolve_head_fn: _ResolveHeadFn,
    exempt: bool,
    is_module: bool,
    cp_vars: set[str] | None = None,
) -> _AnchorScope:
    scope = _AnchorScope(
        import_map,
        dotted_name_fn=dotted_name_fn,
        resolve_head_fn=resolve_head_fn,
        exempt=exempt,
        is_module=is_module,
        configparser_vars=cp_vars,
    )
    scope.visit_stmts(stmts)
    collected.extend(scope.lits)
    return scope


def _descend_anchor_scopes(
    scope: _AnchorScope,
    collected: list[_AnchorLit],
    *,
    import_map: Mapping[str, str] | None,
    dotted_name_fn: _DottedNameFn,
    resolve_head_fn: _ResolveHeadFn,
    consts: Mapping[str, list[_AnchorLit]],
    fn_anchors: dict[int, tuple[AnchorFact, ...]] | None = None,
) -> None:
    for node in scope.nested:
        is_fn = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        cp_vars = (
            _fn_configparser_params(
                node,
                import_map,
                dotted_name_fn=dotted_name_fn,
                resolve_head_fn=resolve_head_fn,
            )
            if is_fn
            else None
        )
        child = _run_anchor_scope(
            node.body,
            collected,
            import_map=import_map,
            dotted_name_fn=dotted_name_fn,
            resolve_head_fn=resolve_head_fn,
            exempt=isinstance(node, ast.ClassDef),
            is_module=False,
            cp_vars=cp_vars,
        )
        const_lits = child.resolve(consts)
        if fn_anchors is not None and is_fn:
            fn_anchors[id(node)] = _to_anchor_facts([*child.lits, *const_lits])
        _descend_anchor_scopes(
            child,
            collected,
            import_map=import_map,
            dotted_name_fn=dotted_name_fn,
            resolve_head_fn=resolve_head_fn,
            consts=consts,
            fn_anchors=fn_anchors,
        )


def extract_module_anchors_impl(
    tree: ast.Module,
    *,
    import_map: Mapping[str, str] | None = None,
    dotted_name_fn: _DottedNameFn,
    resolve_head_fn: _ResolveHeadFn,
) -> tuple[list[AnchorFact], dict[int, tuple[AnchorFact, ...]]]:
    """Single-pass extraction of module `schema_anchors` and per-function `anchor_refs`."""

    collected: list[_AnchorLit] = []
    fn_anchors: dict[int, tuple[AnchorFact, ...]] = {}
    top = _run_anchor_scope(
        tree.body,
        collected,
        import_map=import_map,
        dotted_name_fn=dotted_name_fn,
        resolve_head_fn=resolve_head_fn,
        exempt=False,
        is_module=True,
    )
    consts = _module_path_consts(top, tree, dotted_name_fn=dotted_name_fn)
    top.resolve({})
    _descend_anchor_scopes(
        top,
        collected,
        import_map=import_map,
        dotted_name_fn=dotted_name_fn,
        resolve_head_fn=resolve_head_fn,
        consts=consts,
        fn_anchors=fn_anchors,
    )
    return list(_to_anchor_facts(collected)), fn_anchors


def extract_anchors_impl(
    tree: ast.AST,
    *,
    skip_nested_defs: bool = False,
    import_map: Mapping[str, str] | None = None,
    dotted_name_fn: _DottedNameFn,
    resolve_head_fn: _ResolveHeadFn,
) -> list[AnchorFact]:
    """Extract config-file/schema anchors; `read` requires structured parse or loader evidence."""

    if isinstance(tree, ast.Module) and not skip_nested_defs:
        anchors, _ = extract_module_anchors_impl(
            tree,
            import_map=import_map,
            dotted_name_fn=dotted_name_fn,
            resolve_head_fn=resolve_head_fn,
        )
        return anchors

    collected: list[_AnchorLit] = []
    if isinstance(tree, ast.Module):
        top = _run_anchor_scope(
            tree.body,
            collected,
            import_map=import_map,
            dotted_name_fn=dotted_name_fn,
            resolve_head_fn=resolve_head_fn,
            exempt=False,
            is_module=True,
        )
        top.resolve({})
    else:
        is_def = isinstance(tree, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        body = tree.body if is_def else []
        cp_vars = (
            _fn_configparser_params(
                tree,
                import_map,
                dotted_name_fn=dotted_name_fn,
                resolve_head_fn=resolve_head_fn,
            )
            if isinstance(tree, (ast.FunctionDef, ast.AsyncFunctionDef))
            else None
        )
        scope = _run_anchor_scope(
            body,
            collected,
            import_map=import_map,
            dotted_name_fn=dotted_name_fn,
            resolve_head_fn=resolve_head_fn,
            exempt=isinstance(tree, ast.ClassDef),
            is_module=False,
            cp_vars=cp_vars,
        )
        scope.resolve({})
        if not skip_nested_defs:
            _descend_anchor_scopes(
                scope,
                collected,
                import_map=import_map,
                dotted_name_fn=dotted_name_fn,
                resolve_head_fn=resolve_head_fn,
                consts={},
            )
    return list(_to_anchor_facts(collected))
