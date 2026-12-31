"""Pure-stdlib AST extraction, normalization, and window-relative shingles for hygiene analysis."""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from codespine.analysis._suppression import (
    match_func_hygiene_suppressions,
    parse_hygiene_directives,
)
from codespine.config import HygieneConfig
from codespine.discovery import DiscoveredFile
from codespine.ir.hygiene import HygieneSuppression

_NESTED_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_FUNCTION_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPOUND_BLOCK_NODES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.With, ast.AsyncWith,
)
_COMPOUND_STMT_NODES = (*_COMPOUND_BLOCK_NODES, ast.Match)
_COMPLEX_EXPR_NODES = (
    ast.Call, ast.Lambda, ast.IfExp, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)
_NON_SIMPLE_FLAT_EXPRS = (
    ast.Lambda, ast.IfExp, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)
_SIMPLE_FLAT_STMT_NODES = (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Return)
_DATA_LITERAL_NODES = (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict)
_HEADER_LINE_NODES = (
    *_COMPOUND_STMT_NODES, *_NESTED_DEF_NODES, ast.Assign, ast.AnnAssign,
    ast.AugAssign, ast.ExceptHandler, ast.match_case,
)
_GEN_KW_RE = re.compile(r"\b(?:auto-?gen(?:erated)?|generated)\b", re.I)
_DNE_RE = re.compile(r"\b(?:do\s+not|don't)\s+edit\b", re.I)
_GEN_H_RE = re.compile(
    r"#\s*(?:generated\s+by\s+datamodel-codegen|code\s+generated\s+by)\b", re.I
)
_LITERAL_TAGS: dict[type[object], str] = {
    type(None): "<NONE>", bool: "<BOOL>", int: "<INT>", float: "<FLOAT>",
    str: "<STR>", bytes: "<BYTES>",
}
_MIN_FUNCTION_AST_NODES, _MIN_BLOCK_AST_NODES, _DATA_TABLE_MIN_SPAN = 40, 50, 8
_MIN_LOOSE_AST_NODES, _MIN_NEAR_AST_NODES, _MIN_NEAR_SHINGLES = 45, 55, 15
_SHINGLE_SIZE = 5
_LOC_PREFIX = "Loc:"
_LOCAL_SLOTS = ("L0", "L1", "L2", "L3", "L4")
_STORE_DEL, _EXCLUDED_SELF_PARAMS = (ast.Store, ast.Del), frozenset({"self", "cls"})
_CTX_PARENT_TYPES = frozenset({ast.Subscript, ast.Starred, ast.List, ast.Tuple})
_StmtShape = tuple[type[ast.AST], type[ast.AST] | None, int]


def _build_child_fields() -> dict[type[ast.AST], tuple[str, ...]]:
    skip = {
        "arg", "asname", "attr", "conversion", "ctx", "id", "is_async", "kind", "kwd_attrs",
        "level", "lineno", "module", "name", "rest", "simple", "str", "tag", "type_comment",
        "type_ignores",
    }
    leaves = {ast.Constant, ast.MatchSingleton, ast.MatchStar, ast.alias, ast.Global, ast.Nonlocal}
    ta_cls, table, q = ast.TypeAlias, {}, [ast.AST]
    while q:
        if (cls := q.pop()) is not ast.AST:
            flds = getattr(cls, "_fields", ())
            table[cls] = () if cls in leaves else tuple(
                f for f in flds if f not in skip or (f == "name" and cls is ta_cls)
            )
        q.extend(cls.__subclasses__())
    return table


_AST_CHILD_FIELDS = _build_child_fields()


@dataclass(frozen=True, slots=True)
class _ParsedFunc:
    func_key: str
    function_id: str
    file_path: str
    module_id: str
    qualname: str
    line: int
    end_line: int
    raw_lines: int
    exec_lines: int
    non_data_lines: int
    branches: int
    max_depth: int
    exec_lines_sorted: tuple[int, ...]
    body_stmts: tuple[ast.stmt, ...]
    clone_stmts: tuple[ast.stmt, ...]
    dead_stmt_ids: frozenset[int]
    local_names: frozenset[str]
    scope_locals: dict[int, frozenset[str]]
    scope_own_locals: dict[int, frozenset[str]]
    strict_hash: str
    loose_hash: str
    ast_nodes: int
    shingles: tuple[tuple[int, int], ...]
    shingle_total: int
    shingle_seq: tuple[int, ...]
    s_toks: tuple[str, ...]
    s_spans: tuple[tuple[int, int], ...]
    hygiene_suppressions: tuple[HygieneSuppression, ...] = ()


def _strip_docstring(body: Sequence[ast.stmt]) -> tuple[ast.stmt, ...]:
    if body and isinstance(f := body[0], ast.Expr) and isinstance(f.value, ast.Constant):
        if isinstance(f.value.value, str):
            return tuple(body[1:])
    return tuple(body)


def _is_dropped_stmt(node: object, dead_stmt_ids: frozenset[int]) -> bool:
    return isinstance(node, ast.stmt) and (
        id(node) in dead_stmt_ids or (isinstance(node, ast.AnnAssign) and node.value is None)
    )


def _stmt_shape(stmt: ast.stmt, dead_stmt_ids: frozenset[int] = frozenset()) -> _StmtShape:
    cls = ast.Assign if isinstance(stmt, ast.AnnAssign) and stmt.value is not None else type(stmt)
    if isinstance(val := getattr(stmt, "value", None), ast.Call):
        return (cls, type(val.func), len(val.args) + len(val.keywords))
    vcls = type(val) if isinstance(val, ast.AST) else None
    raw = (
        _strip_docstring(stmt.body)
        if isinstance(stmt, _FUNCTION_DEF_NODES)
        else getattr(stmt, "body", ())
    )
    body = _filter_clone_stmts(raw, dead_stmt_ids) if raw else ()
    return (cls, vcls, len(body))


def _matches_hygiene_exclude(
    item: DiscoveredFile, exclude_globs: Sequence[str], base_dir: Path | None
) -> bool:
    if not exclude_globs:
        return False
    resolved, rels = item.file_path.resolve(), []
    for anchor in (base_dir, item.root):
        if anchor is not None and resolved.is_relative_to(anc := anchor.resolve()):
            rels.append(resolved.relative_to(anc).as_posix())
    return any(
        fnmatch.fnmatch(item.file_path.name, p)
        or any(
            fnmatch.fnmatch(r, p) or PurePosixPath(r).match(p) or r.startswith(f"{p}/")
            for r in rels
        )
        for raw in exclude_globs
        if (p := raw.rstrip("/") if raw not in {"/", ""} else raw)
    )


def _extract_code_lines(source: str, tree: ast.AST | None = None) -> set[int]:
    lines = {
        idx for idx, raw_ln in enumerate(source.splitlines(), 1)
        if (stripped := raw_ln.lstrip()) and not stripped.startswith("#")
    }
    parsed = tree
    if parsed is None:
        try:
            parsed = ast.parse(source)
        except SyntaxError:
            return lines
    for node in ast.walk(parsed):
        if isinstance(node, ast.JoinedStr) or (
            isinstance(node, ast.Constant) and isinstance(node.value, str)
        ):
            s_ln, e_ln = getattr(node, "lineno", None), getattr(node, "end_lineno", None)
            if s_ln and e_ln and e_ln > s_ln:
                lines.update(range(s_ln, e_ln + 1))
    return lines


def _collect_data_table_lines(body: Sequence[ast.stmt]) -> set[int]:
    data_lines: set[int] = set()

    def _visit(node: ast.AST) -> None:
        if isinstance(node, _NESTED_DEF_NODES):
            return
        s_ln, e_ln = getattr(node, "lineno", None), getattr(node, "end_lineno", None)
        if s_ln is not None and e_ln is not None:
            if (e_ln - s_ln + 1) < _DATA_TABLE_MIN_SPAN:
                return
            if isinstance(node, _DATA_LITERAL_NODES) and not any(
                isinstance(sub, _COMPLEX_EXPR_NODES) for sub in ast.walk(node)
            ):
                data_lines.update(range(s_ln + 1, e_ln))
                return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    for stmt in body:
        _visit(stmt)
    return data_lines


def _measure_branches_and_depth(body: Sequence[ast.stmt]) -> tuple[int, int]:
    branches, max_depth = 1, 0

    def _walk_expr(node: ast.AST | None) -> None:
        nonlocal branches
        if node is None or isinstance(node, ast.Lambda):
            return
        branches += (
            1 if isinstance(node, ast.IfExp)
            else max(0, len(node.values) - 1) if isinstance(node, ast.BoolOp)
            else sum(1 + len(c.ifs) for c in node.generators)
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp))
            else 0
        )
        for child in ast.iter_child_nodes(node):
            _walk_expr(child)

    def _walk_stmts(stmts: Sequence[ast.stmt], depth: int) -> None:
        nonlocal branches, max_depth
        for stmt in stmts:
            if isinstance(stmt, _NESTED_DEF_NODES):
                continue
            if not isinstance(stmt, _COMPOUND_STMT_NODES):
                _walk_expr(stmt)
                continue
            max_depth = max(max_depth, depth + 1)
            branches += (
                1 if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While))
                else len(stmt.handlers) if isinstance(stmt, (ast.Try, ast.TryStar))
                else len(stmt.cases) if isinstance(stmt, ast.Match) else 0
            )
            for a in ("test", "iter", "target", "subject"):
                _walk_expr(getattr(stmt, a, None))
            for it in getattr(stmt, "items", ()):
                _walk_expr(it.context_expr)
                _walk_expr(it.optional_vars)
            for sub in (*getattr(stmt, "handlers", ()), *getattr(stmt, "cases", ())):
                _walk_expr(getattr(sub, "type", None) or getattr(sub, "guard", None))
                _walk_stmts(sub.body, depth + 1)
            _walk_stmts(getattr(stmt, "body", ()), depth + 1)
            if orelse := getattr(stmt, "orelse", ()):
                is_elif = (
                    isinstance(stmt, ast.If) and len(orelse) == 1
                    and isinstance(orelse[0], ast.If)
                )
                _walk_stmts(orelse, depth if is_elif else depth + 1)
            _walk_stmts(getattr(stmt, "finalbody", ()), depth + 1)

    _walk_stmts(body, 0)
    return branches, max_depth


def _is_pure_literal_value(expr: ast.expr) -> bool:
    stack: list[ast.AST] = [expr]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.Constant):
            continue
        if isinstance(cur, (ast.List, ast.Tuple, ast.Set)):
            stack.extend(cur.elts)
        elif isinstance(cur, ast.Dict):
            for k, v in zip(cur.keys, cur.values, strict=True):
                if k is None:
                    return False
                stack.extend((k, v))
        elif isinstance(cur, ast.UnaryOp):
            stack.append(cur.operand)
        else:
            return False
    return True


def _analyze_function_scopes(
    root_fn: ast.FunctionDef | ast.AsyncFunctionDef, body_stmts: Sequence[ast.stmt]
) -> tuple[dict[int, frozenset[str]], dict[int, frozenset[str]], frozenset[int]]:
    """Compute per-scope local name tables and lexically verified dead-assign statement IDs."""
    scope_locals: dict[int, frozenset[str]] = {}
    scope_own_locals: dict[int, frozenset[str]] = {}
    dead_ids: set[int] = set()

    def _walk(
        scope_node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
        stmts: Sequence[ast.stmt] | None,
        parent_locals: frozenset[str],
    ) -> set[str]:
        a = scope_node.args
        bound = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if x}
        global_names, nonlocal_names, reads = set(), set(), set()
        candidates: list[tuple[int, str]] = []
        child_scopes: list[
            tuple[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda, Sequence[ast.stmt] | None]
        ] = []
        stack: list[tuple[ast.AST, bool]] = (
            [(s, False) for s in stmts] if stmts is not None else [(scope_node.body, False)]
        )
        while stack:
            node, in_cls = stack.pop()
            cls = type(node)
            if cls is ast.Constant:
                continue
            if isinstance(node, _FUNCTION_DEF_NODES):
                if not in_cls:
                    bound.add(node.name)
                stack.extend((d, in_cls) for d in node.decorator_list)
                stack.extend((d, in_cls) for d in node.args.defaults)
                stack.extend((d, in_cls) for d in node.args.kw_defaults if d is not None)
                child_scopes.append((node, _strip_docstring(node.body)))
                continue
            if cls is ast.Lambda and isinstance(node, ast.Lambda):
                stack.extend((d, in_cls) for d in node.args.defaults)
                stack.extend((d, in_cls) for d in node.args.kw_defaults if d is not None)
                child_scopes.append((node, None))
                continue
            if cls is ast.ClassDef and isinstance(node, ast.ClassDef):
                if not in_cls:
                    bound.add(node.name)
                stack.extend(
                    (sub, True)
                    for sub in (*node.decorator_list, *node.bases, *node.keywords, *node.body)
                )
                continue
            if cls is ast.Name and isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load):
                    reads.add(node.id)
                elif not in_cls and isinstance(node.ctx, _STORE_DEL):
                    bound.add(node.id)
                continue
            if not in_cls:
                if isinstance(node, ast.Global):
                    global_names.update(node.names)
                    continue
                if isinstance(node, ast.Nonlocal):
                    nonlocal_names.update(node.names)
                    continue
                if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                    bound.add(node.name)
                elif isinstance(node, ast.MatchMapping) and node.rest:
                    bound.add(node.rest)
                elif cls is ast.AugAssign and isinstance(node, ast.AugAssign):
                    if isinstance(node.target, ast.Name):
                        reads.add(node.target.id)
                elif cls is ast.Assign and isinstance(node, ast.Assign):
                    if (
                        len(node.targets) == 1
                        and isinstance(tgt := node.targets[0], ast.Name)
                        and _is_pure_literal_value(node.value)
                    ):
                        candidates.append((id(node), tgt.id))
                elif cls is ast.AnnAssign and isinstance(node, ast.AnnAssign):
                    if node.value is None:
                        candidates.append((id(node), ""))
                    elif (
                        isinstance(tgt := node.target, ast.Name)
                        and _is_pure_literal_value(node.value)
                    ):
                        candidates.append((id(node), tgt.id))
            for fname in _AST_CHILD_FIELDS.get(cls, ()):
                if (cls is ast.AnnAssign or cls is ast.arg) and fname == "annotation":
                    continue
                if cls in _FUNCTION_DEF_NODES and fname == "returns":
                    continue
                val = getattr(node, fname)
                if type(val) is list:
                    stack.extend((sub, in_cls) for sub in val)
                elif val is not None:
                    stack.append((val, in_cls))

        own_locals = frozenset((bound - global_names - nonlocal_names) - _EXCLUDED_SELF_PARAMS)
        active_locals = (parent_locals - global_names) | own_locals
        scope_locals[id(scope_node)] = active_locals
        scope_own_locals[id(scope_node)] = own_locals
        for child_node, child_stmts in child_scopes:
            reads.update(_walk(child_node, child_stmts, active_locals))
        for sid, name in candidates:
            if not name or (name in own_locals and name not in reads):
                dead_ids.add(sid)
        return reads - own_locals - global_names

    _walk(root_fn, body_stmts, frozenset())
    return scope_locals, scope_own_locals, frozenset(dead_ids)


def _filter_clone_stmts(
    stmts: Sequence[ast.stmt], dead_stmt_ids: frozenset[int]
) -> tuple[ast.stmt, ...]:
    return tuple(
        s for s in stmts
        if id(s) not in dead_stmt_ids and not (isinstance(s, ast.AnnAssign) and s.value is None)
    )


def _is_flat_simple_calls(clone_stmts: Sequence[ast.stmt], branches: int) -> bool:
    if branches != 1 or len(clone_stmts) >= 5 or not clone_stmts:
        return False
    for stmt in clone_stmts:
        if not isinstance(stmt, _SIMPLE_FLAT_STMT_NODES):
            return False
        stack: list[ast.AST] = [stmt]
        while stack:
            node = stack.pop()
            if isinstance(node, (_NESTED_DEF_NODES, _COMPOUND_STMT_NODES, _NON_SIMPLE_FLAT_EXPRS)):
                return False
            cls = type(node)
            for fname in _AST_CHILD_FIELDS.get(cls, ()):
                if (cls is ast.AnnAssign or cls is ast.arg) and fname == "annotation":
                    continue
                val = getattr(node, fname)
                if type(val) is list:
                    stack.extend(val)
                elif val is not None:
                    stack.append(val)
    return True


def _count_lines_in_range(sorted_lines: Sequence[int], start_ln: int, end_ln: int) -> int:
    return (
        0 if end_ln < start_ln
        else (bisect_right(sorted_lines, end_ln) - bisect_left(sorted_lines, start_ln))
    )


_TAG_BUILDERS: dict[type[ast.AST], Callable[..., str]] = {
    ast.keyword: lambda n, _: f"kw:{n.arg or '**'}",
    ast.arg: lambda n, af: f"Arg:{af(n.arg)}",
    ast.alias: lambda n, _: f"alias:{n.name}:{n.asname or ''}",
    ast.ExceptHandler: lambda n, af: (
        f"Exc:{int(n.type is not None)}:{af(n.name) if n.name else ''}"
    ),
    ast.ClassDef: lambda n, _: (
        f"Cls:{n.name}:{len(n.bases)}:{len(n.keywords)}:{len(n.body)}:{len(n.decorator_list)}"
    ),
    ast.ImportFrom: lambda n, _: f"ImpF:{n.level}:{n.module or ''}",
    ast.FormattedValue: lambda n, _: f"Fmt:{n.conversion}",
    ast.comprehension: lambda n, _: f"comp:{n.is_async}",
    ast.MatchSingleton: lambda n, _: f"MSing:{n.value!r}",
    ast.MatchAs: lambda n, af: f"MAs:{int(n.pattern is not None)}:{af(n.name) if n.name else ''}",
    ast.MatchStar: lambda n, af: f"MStar:{af(n.name)}" if n.name else "MStar",
    ast.MatchMapping: lambda n, af: f"MMap:{len(n.keys)}:{af(n.rest) if n.rest else ''}",
    ast.MatchClass: lambda n, _: f"MCls:{len(n.patterns)}:{','.join(n.kwd_attrs)}",
    ast.match_case: lambda n, _: f"MCase:{int(n.guard is not None)}",
    ast.Global: lambda n, _: f"Global:{','.join(n.names)}",
    ast.Nonlocal: lambda n, af: f"Nonlocal:{','.join(af(x) for x in n.names)}",
}
_TAG_BUILDERS[ast.TypeVar] = _TAG_BUILDERS[ast.ParamSpec] = _TAG_BUILDERS[ast.TypeVarTuple] = (
    lambda n, _: f"{type(n).__name__}:{n.name}:{int(getattr(n, 'bound', None) is not None)}"
    f":{int(getattr(n, 'default_value', None) is not None)}"
)


def _blake_digest(toks: Sequence[str]) -> str:
    return hashlib.blake2b("\0".join(toks).encode("utf-8"), digest_size=16).hexdigest()


def _serialize_ast(
    nodes: Sequence[ast.AST], local_names: frozenset[str], *, mode: int,
    loose_ast_floor: int = 0, dead_stmt_ids: frozenset[int] = frozenset(),
    scope_locals: Mapping[int, frozenset[str]] | None = None,
    scope_own_locals: Mapping[int, frozenset[str]] | None = None,
) -> tuple[str, str, int, list[str], list[tuple[int, int]]]:
    """Traverse AST read-only in one pass (mode: 0=strict, 1=loose, 2=strict+loose)."""
    d_toks, s_toks, s_spans, patches = [], [], [], []
    d_app, t_app, sp_app = d_toks.append, s_toks.append, s_spans.append
    n_cnt, want_loose, next_var_id = 0, mode != 0, [0]
    active_locals: frozenset[str] = local_names
    active_map: dict[str, str] = {}

    def _alias(name: str) -> str:
        if name not in active_locals:
            return name
        if (mapped := active_map.get(name)) is None:
            mapped = f"{_LOC_PREFIX}{next_var_id[0]}"
            next_var_id[0] += 1
            active_map[name] = mapped
        return mapped

    def _clean_len(stmts: Sequence[ast.stmt]) -> int:
        return sum(1 for s in stmts if not _is_dropped_stmt(s, dead_stmt_ids))

    def _span(node: ast.AST, fallback_ln: int) -> tuple[int, int]:
        ln = getattr(node, "lineno", fallback_ln)
        if isinstance(node, _HEADER_LINE_NODES):
            return (ln, ln)
        return (ln, getattr(node, "end_lineno", None) or ln)

    def _visit_opt(
        label: str, items: Sequence[ast.AST | None], close: bool = False, cur_ln: int = 1
    ) -> None:
        d_app(label)
        if want_loose and label in {"Dict", "Slice"}:
            t_app(label)
            sp_app((cur_ln, cur_ln))
        for item in items:
            if item is None:
                d_app("None")
            elif not _is_dropped_stmt(item, dead_stmt_ids):
                _visit(item, cur_ln)
        if close:
            d_app(")")

    def _visit_args(a: ast.arguments, cur_ln: int) -> None:
        nonlocal n_cnt
        n_cnt += 1
        d_app("ArgsSig")
        if want_loose:
            t_app("arguments")
            sp_app((cur_ln, cur_ln))
        for lb, seq in (("Defaults", a.defaults), ("KwDefaults", a.kw_defaults)):
            if seq:
                _visit_opt(lb, seq, cur_ln=cur_ln)
        for lb, seq in (
            ("PosOnly", a.posonlyargs), ("Args", a.args), ("KwOnly", a.kwonlyargs),
            ("VarArg", (a.vararg,) if a.vararg else ()), ("KwArg", (a.kwarg,) if a.kwarg else ()),
        ):
            d_app(lb)
            for arg in seq:
                n_cnt += 1
                d_app(f"Arg:{_alias(arg.arg)}")
                if want_loose:
                    arg_ln = getattr(arg, "lineno", cur_ln)
                    t_app("arg")
                    sp_app((arg_ln, arg_ln))
        d_app(")")

    def _enter_scope(node: ast.AST) -> tuple[frozenset[str], dict[str, str]]:
        nonlocal active_locals, active_map
        prev = (active_locals, active_map)
        if scope_locals is not None and (child_loc := scope_locals.get(id(node))) is not None:
            own = scope_own_locals.get(id(node), frozenset()) if scope_own_locals else frozenset()
            active_locals = child_loc
            active_map = {k: v for k, v in active_map.items() if k not in own}
        return prev

    def _visit_fn(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        nonlocal n_cnt, active_locals, active_map
        n_cnt += 1
        d_app(kind := type(fn).__name__)
        if want_loose:
            t_app(kind)
            sp_app((fn.lineno, fn.lineno))
        if fn.decorator_list:
            _visit_opt("Dec", fn.decorator_list, cur_ln=fn.lineno)
        prev = _enter_scope(fn)
        try:
            _visit_args(fn.args, fn.lineno)
            _visit_opt("Body", _strip_docstring(fn.body), close=True, cur_ln=fn.lineno)
        finally:
            active_locals, active_map = prev

    def _visit(node: ast.AST, cur_ln: int = 1) -> None:
        nonlocal n_cnt, active_locals, active_map
        cls, ln = type(node), getattr(node, "lineno", cur_ln)
        if cls is ast.Name and isinstance(node, ast.Name):
            n_cnt += 1 + int(node.ctx is not None)
            tok = _alias(node.id) if node.id in active_locals else f"Name:{node.id}"
            d_app(tok)
            if want_loose:
                t_app(tok)
                sp_app(_span(node, ln))
        elif cls is ast.Constant and isinstance(node, ast.Constant):
            n_cnt += 1
            val = node.value
            if want_loose:
                lit = "<ELLIPSIS>" if val is Ellipsis else _LITERAL_TAGS.get(type(val))
                t_app(ltok := f"Const:{lit or f'<{type(val).__name__}>'}")
                sp_app(_span(node, ln))
                if mode == 1:
                    d_app(ltok)
                    return
                patches.append((len(d_toks), ltok))
            d_app(f"Const:{type(val).__name__}:{val!r}")
        elif cls is ast.Attribute and isinstance(node, ast.Attribute):
            n_cnt += 1 + int(node.ctx is not None)
            d_app("Attribute")
            _visit(node.value, ln)
            d_toks.extend((tok := f"Attr:{node.attr}", ")"))
            if want_loose:
                t_app(tok)
                sp_app(_span(node, ln))
        elif cls is ast.AnnAssign and isinstance(node, ast.AnnAssign):
            if node.value is None:
                return
            n_cnt += 1
            d_app("Assign")
            if want_loose:
                t_app("Assign")
                sp_app((ln, ln))
            _visit(node.target, ln)
            _visit(node.value, ln)
            d_app(")")
        elif cls in _FUNCTION_DEF_NODES and isinstance(node, _FUNCTION_DEF_NODES):
            _visit_fn(node)
        elif cls is ast.Lambda and isinstance(node, ast.Lambda):
            n_cnt += 1
            d_app("Lambda")
            if want_loose:
                t_app("Lambda")
                sp_app((ln, ln))
            prev = _enter_scope(node)
            try:
                _visit_args(node.args, ln)
                _visit(node.body, ln)
            finally:
                active_locals, active_map = prev
            d_app(")")
        elif cls is ast.arguments and isinstance(node, ast.arguments):
            _visit_args(node, ln)
        elif cls is ast.Dict and isinstance(node, ast.Dict):
            n_cnt += 1
            pairs = [x for kv in zip(node.keys, node.values, strict=True) for x in kv]
            _visit_opt("Dict", pairs, bool(node.values), cur_ln=ln)
        elif cls is ast.Slice and isinstance(node, ast.Slice):
            n_cnt += 1
            _visit_opt("Slice", (node.lower, node.upper, node.step), close=True, cur_ln=ln)
        else:
            n_cnt += 1 + int(cls in _CTX_PARENT_TYPES and getattr(node, "ctx", None) is not None)
            if cls in (ast.If, ast.While, ast.For, ast.AsyncFor) and isinstance(
                node, (ast.If, ast.While, ast.For, ast.AsyncFor)
            ):
                d_app(f"{cls.__name__}:{_clean_len(node.body)}")
            elif cls in (ast.Try, ast.TryStar) and isinstance(node, (ast.Try, ast.TryStar)):
                c_b, c_h, c_o = _clean_len(node.body), len(node.handlers), _clean_len(node.orelse)
                d_app(f"{cls.__name__}:{c_b}:{c_h}:{c_o}")
            else:
                tf = _TAG_BUILDERS.get(cls)
                d_app(tf(node, _alias) if tf is not None else cls.__name__)
            if want_loose:
                t_app(cls.__name__)
                sp_app(_span(node, ln))
            before = len(d_toks)
            for fname in _AST_CHILD_FIELDS.get(cls, ()):
                val = getattr(node, fname)
                if type(val) is list:
                    for sub in val:
                        if sub is not None and not _is_dropped_stmt(sub, dead_stmt_ids):
                            _visit(sub, ln)
                elif val is not None:
                    _visit(val, ln)
            if len(d_toks) > before:
                d_app(")")

    for node in nodes:
        if not _is_dropped_stmt(node, dead_stmt_ids):
            _visit(node)
    first_h = _blake_digest(d_toks)
    if mode == 1:
        return "", first_h, n_cnt, s_toks, s_spans
    if mode == 2 and n_cnt >= loose_ast_floor:
        for idx, ltok in patches:
            d_toks[idx] = ltok
        return first_h, _blake_digest(d_toks), n_cnt, s_toks, s_spans
    return first_h, "", n_cnt, s_toks, s_spans


def _serialize_normalized(
    nodes: Sequence[ast.AST],
    local_names: frozenset[str],
    *,
    strip_literals: bool,
    dead_stmt_ids: frozenset[int] = frozenset(),
    scope_locals: Mapping[int, frozenset[str]] | None = None,
    scope_own_locals: Mapping[int, frozenset[str]] | None = None,
) -> tuple[str, int, list[str]]:
    sh, lh, cnt, toks, _ = _serialize_ast(
        nodes,
        local_names,
        mode=1 if strip_literals else 0,
        dead_stmt_ids=dead_stmt_ids,
        scope_locals=scope_locals,
        scope_own_locals=scope_own_locals,
    )
    return (lh if strip_literals else sh), cnt, toks


@lru_cache(maxsize=8192)
def _token_hash64(tok: str) -> int:
    return int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")


def _compute_shingles(
    tokens: Sequence[str],
) -> tuple[tuple[int, ...], tuple[tuple[int, int], ...], int]:
    """Build 5-token window-relative shingles (L0..L4) and sorted multiset counts."""
    n = len(tokens)
    if n < _SHINGLE_SIZE:
        return (), (), 0
    local_map: dict[str, int] = {}
    is_loc, base_ids = [], []
    for tok in tokens:
        if tok.startswith(_LOC_PREFIX):
            is_loc.append(local_map.setdefault(tok, len(local_map)))
            base_ids.append(0)
        else:
            is_loc.append(-1)
            base_ids.append(_token_hash64(tok))
    slot_ids = tuple(_token_hash64(s) for s in _LOCAL_SLOTS)
    mask, p1, p2 = 0xFFFFFFFFFFFFFFFF, 0x9E3779B97F4A7C15, 0xBF58476D1CE4E5B9
    seq: list[int] = []
    for i in range(n - _SHINGLE_SIZE + 1):
        seen, w = [], []
        for off in range(_SHINGLE_SIZE):
            if (lid := is_loc[i + off]) < 0:
                w.append(base_ids[i + off])
            else:
                if (slot := next((idx for idx, plid in enumerate(seen) if plid == lid), -1)) < 0:
                    slot = len(seen)
                    seen.append(lid)
                w.append(slot_ids[slot])
        h = (((w[0] * p1 + w[1]) & mask) * p2 + w[2]) & mask
        h = (((h * p1 + w[3]) & mask) * p2 + w[4]) & mask
        seq.append(h ^ (h >> 30))
    return tuple(seq), tuple(sorted(Counter(seq).items())), len(seq)


def _extract_file_functions(
    item: DiscoveredFile, *, config: HygieneConfig, warnings_sink: list[str] | None = None
) -> list[_ParsedFunc]:
    if item.file_path.name.endswith(("_pb2.py", "_pb2_grpc.py")):
        return []
    try:
        source = item.file_path.read_text(encoding="utf-8")
        head = "\n".join(source.splitlines()[:25])
        if _GEN_H_RE.search(head) or (_GEN_KW_RE.search(head) and _DNE_RE.search(head)):
            return []
        tree = ast.parse(source, filename=str(item.file_path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return []
    if not any(isinstance(s, _NESTED_DEF_NODES) for s in tree.body):
        return []
    sorted_code, fp_str = sorted(_extract_code_lines(source, tree=tree)), str(item.file_path)
    results, seen_ids, near_min = [], defaultdict(int), config.near_clone_min_lines
    directives = () if "codespine" not in source.lower() else parse_hygiene_directives(
        source, file_path=fp_str, warnings_sink=warnings_sink
    )
    min_ast = min(config.min_clone_lines, config.min_block_lines, near_min)
    loose_floor = min(max(12, config.min_clone_lines), near_min)
    ov_floor = min(config.advisory_func_lines, config.severe_func_lines)

    def _walk_scope(stmts: Sequence[ast.stmt], scope_parts: tuple[str, ...]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.ClassDef):
                _walk_scope(stmt.body, (*scope_parts, stmt.name))
                continue
            if not isinstance(stmt, _FUNCTION_DEF_NODES):
                continue
            qualname, end_ln = ".".join((*scope_parts, stmt.name)), stmt.end_lineno or stmt.lineno
            body_stmts = _strip_docstring(stmt.body)
            decs = getattr(body_stmts[0], "decorator_list", ()) if body_stmts else ()
            exec_sorted = tuple(sorted_code[
                bisect_left(sorted_code, decs[0].lineno if decs else body_stmts[0].lineno)
                : bisect_right(sorted_code, (b1 := body_stmts[-1]).end_lineno or b1.lineno)
            ]) if body_stmts else ()
            exec_ln = len(exec_sorted)
            locs_map, own_map, dead_ids = _analyze_function_scopes(stmt, body_stmts)
            locs = locs_map.get(id(stmt), frozenset())
            clone_stmts = _filter_clone_stmts(body_stmts, dead_ids)
            clone_ok = len(clone_stmts) > 1 or (
                len(clone_stmts) == 1 and isinstance(clone_stmts[0], _COMPOUND_STMT_NODES)
            )
            non_data, branches, depth = (
                len(frozenset(exec_sorted) - _collect_data_table_lines(body_stmts)),
                *_measure_branches_and_depth(body_stmts),
            ) if (exec_ln >= ov_floor or (exec_ln >= min_ast and clone_ok)) else (exec_ln, 0, 0)
            occ = seen_ids[base_id := f"{item.module_id}:{qualname}"]
            seen_ids[base_id] = occ + 1
            fn_id = base_id if occ == 0 else f"{base_id}#{stmt.lineno}"
            sh, lh, nodes, shingle_total = "", "", 0, 0
            shingles, shingle_seq, s_toks, s_spans = (), (), (), ()
            if exec_ln >= min_ast and clone_ok:
                flat_skip = _is_flat_simple_calls(clone_stmts, branches)
                mode = 0 if flat_skip else (2 if exec_ln >= loose_floor else 0)
                sh, lh, nodes, raw_toks, raw_spans = _serialize_ast(
                    (stmt,), locs, mode=mode,
                    loose_ast_floor=_MIN_LOOSE_AST_NODES, dead_stmt_ids=dead_ids,
                    scope_locals=locs_map, scope_own_locals=own_map,
                )
                if not flat_skip and exec_ln >= near_min and nodes >= _MIN_NEAR_AST_NODES:
                    shingle_seq, shingles, shingle_total = _compute_shingles(raw_toks)
                    s_toks, s_spans = tuple(raw_toks), tuple(raw_spans)
            hdr_ln = stmt.decorator_list[0].lineno if stmt.decorator_list else stmt.lineno
            results.append(_ParsedFunc(
                f"{fp_str}:{fn_id}:{stmt.lineno}", fn_id, fp_str, item.module_id, qualname,
                stmt.lineno, end_ln, end_ln - stmt.lineno + 1, exec_ln, non_data, branches,
                depth, exec_sorted, body_stmts, clone_stmts, dead_ids, locs, locs_map, own_map,
                sh, lh, nodes, shingles, shingle_total, shingle_seq, s_toks, s_spans,
                match_func_hygiene_suppressions(directives, fn_id, qualname, hdr_ln, stmt.lineno),
            ))
            _walk_scope(stmt.body, (*scope_parts, stmt.name))

    _walk_scope(tree.body, ())
    return results
