"""Pure-stdlib static AST implementation hygiene engine (clones and function complexity)."""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import io
import re
import tokenize
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from codespine.analysis._models import is_test_module
from codespine.config import HygieneConfig
from codespine.discovery import DiscoveredFile
from codespine.ir.hygiene import (
    CloneGroup,
    CloneSite,
    HygieneReport,
    HygieneSeverity,
    OversizedFunction,
    compute_hygiene_summary,
)

_SKIP_TOKENS = frozenset({
    tokenize.ENCODING, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
    tokenize.DEDENT, tokenize.COMMENT, tokenize.ENDMARKER,
})
_STR_SPAN_TOKENS = frozenset(
    t for t in (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", None)) if t is not None
)
_NESTED_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_FUNCTION_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPOUND_BLOCK_NODES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.With, ast.AsyncWith,
)
_COMPOUND_STMT_NODES = (*_COMPOUND_BLOCK_NODES, ast.Match)
_COMPLEX_EXPR_NODES = (
    ast.Call, ast.Lambda, ast.IfExp, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)
_DATA_LITERAL_NODES = (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict)
_GEN_KW_RE = re.compile(r"\b(?:auto-?gen(?:erated)?|generated)\b", re.I)
_DNE_RE = re.compile(r"\b(?:do\s+not|don't)\s+edit\b", re.I)
_GEN_H_RE = re.compile(r"#\s*(?:generated\s+by\s+datamodel-codegen|code\s+generated\s+by)\b", re.I)
_LITERAL_TAGS: dict[type[object], str] = {
    type(None): "<NONE>", bool: "<BOOL>", int: "<INT>", float: "<FLOAT>",
    str: "<STR>", bytes: "<BYTES>",
}
_MIN_FUNCTION_AST_NODES, _MIN_BLOCK_AST_NODES, _DATA_TABLE_MIN_SPAN = 40, 50, 8
_MIN_LOOSE_AST_NODES, _MIN_NEAR_AST_NODES, _MIN_NEAR_SHINGLES = 45, 55, 15
_MAX_SHINGLE_BUCKET, _SLIDING_WINDOW_SIZE, _SHINGLE_SIZE, _MAX_BLOCK_COVERAGE = 25, 6, 5, 0.85
_STORE_DEL, _EXCLUDED_SELF_PARAMS = (ast.Store, ast.Del), frozenset({"self", "cls"})
_CTX_PARENT_TYPES = frozenset({ast.Subscript, ast.Starred, ast.List, ast.Tuple})
_StmtShape = tuple[type[ast.AST], type[ast.AST] | None, int]
_CompoundSig = tuple[type[ast.AST], tuple[_StmtShape, ...], int]
_WinSig = tuple[_StmtShape, ...]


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
    local_names: frozenset[str]
    strict_hash: str
    loose_hash: str
    ast_nodes: int
    shingles: frozenset[int]


def _strip_docstring(body: Sequence[ast.stmt]) -> tuple[ast.stmt, ...]:
    if body and isinstance(f := body[0], ast.Expr) and isinstance(f.value, ast.Constant):
        if isinstance(f.value.value, str):
            return tuple(body[1:])
    return tuple(body)


def _stmt_shape(stmt: ast.stmt) -> _StmtShape:
    if isinstance(val := getattr(stmt, "value", None), ast.Call):
        return (type(stmt), type(val.func), len(val.args) + len(val.keywords))
    vcls = type(val) if isinstance(val, ast.AST) else None
    body = (
        _strip_docstring(stmt.body) if isinstance(stmt, _FUNCTION_DEF_NODES)
        else getattr(stmt, "body", ())
    )
    return (type(stmt), vcls, len(body))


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
        fnmatch.fnmatch(item.file_path.name, p) or any(
            fnmatch.fnmatch(r, p) or PurePosixPath(r).match(p) or r.startswith(f"{p}/")
            for r in rels
        )
        for raw in exclude_globs if (p := raw.rstrip("/") if raw not in {"/", ""} else raw)
    )


def _tokenize_code_lines(source: str) -> set[int]:
    lines: set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type not in _SKIP_TOKENS:
                s_ln, e_ln = tok.start[0], tok.end[0]
                lines.update(range(s_ln, e_ln + 1)) if (
                    tok.type in _STR_SPAN_TOKENS and e_ln > s_ln
                ) else lines.add(s_ln)
    except (tokenize.TokenError, IndentationError):
        return {
            i for i, ln in enumerate(source.splitlines(), 1)
            if ln.strip() and not ln.lstrip().startswith("#")
        }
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
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)) else 0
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
                _walk_stmts(orelse, depth if (
                    isinstance(stmt, ast.If) and len(orelse) == 1 and isinstance(orelse[0], ast.If)
                ) else depth + 1)
            _walk_stmts(getattr(stmt, "finalbody", ()), depth + 1)

    _walk_stmts(body, 0)
    return branches, max_depth


def _collect_local_names(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef, body_stmts: Sequence[ast.stmt]
) -> frozenset[str]:
    a = fn_node.args
    locals_set = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if x}
    non_local, stack, child_map = set(), list(body_stmts), _AST_CHILD_FIELDS
    while stack:
        cls = type(node := stack.pop())
        if node is None or cls is ast.Constant or cls in _NESTED_DEF_NODES:
            continue
        if cls is ast.Name and isinstance(node, ast.Name):
            if isinstance(node.ctx, _STORE_DEL):
                locals_set.add(node.id)
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            non_local.update(node.names)
            continue
        if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            locals_set.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            locals_set.add(node.rest)
        for fname in child_map.get(cls, ()):
            if type(val := getattr(node, fname)) is list:
                stack.extend(val)
            elif val is not None:
                stack.append(val)
    return frozenset(locals_set - non_local - _EXCLUDED_SELF_PARAMS)


def _count_lines_in_range(sorted_lines: Sequence[int], start_ln: int, end_ln: int) -> int:
    return 0 if end_ln < start_ln else (
        bisect_right(sorted_lines, end_ln) - bisect_left(sorted_lines, start_ln)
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
    ast.AnnAssign: lambda n, _: f"AnnA:{int(n.value is not None)}:{n.simple}",
    ast.MatchSingleton: lambda n, _: f"MSing:{n.value!r}",
    ast.MatchAs: lambda n, af: f"MAs:{int(n.pattern is not None)}:{af(n.name) if n.name else ''}",
    ast.MatchStar: lambda n, af: f"MStar:{af(n.name)}" if n.name else "MStar",
    ast.MatchMapping: lambda n, af: f"MMap:{len(n.keys)}:{af(n.rest) if n.rest else ''}",
    ast.MatchClass: lambda n, _: f"MCls:{len(n.patterns)}:{','.join(n.kwd_attrs)}",
    ast.match_case: lambda n, _: f"MCase:{int(n.guard is not None)}",
    ast.Global: lambda n, _: f"Global:{','.join(n.names)}",
    ast.Nonlocal: lambda n, _: f"Nonlocal:{','.join(n.names)}",
}
for _c in (ast.If, ast.While, ast.For, ast.AsyncFor):
    _TAG_BUILDERS[_c] = lambda n, _: f"{type(n).__name__}:{len(n.body)}"
_TAG_BUILDERS[ast.Try] = _TAG_BUILDERS[ast.TryStar] = lambda n, _: (
    f"{type(n).__name__}:{len(n.body)}:{len(n.handlers)}:{len(n.orelse)}"
)
_TAG_BUILDERS[ast.TypeVar] = _TAG_BUILDERS[ast.ParamSpec] = _TAG_BUILDERS[ast.TypeVarTuple] = (
    lambda n, _: (
        f"{type(n).__name__}:{n.name}:{int(getattr(n, 'bound', None) is not None)}"
        f":{int(getattr(n, 'default_value', None) is not None)}"
    )
)


def _blake_digest(toks: Sequence[str]) -> str:
    return hashlib.blake2b("\0".join(toks).encode("utf-8"), digest_size=16).hexdigest()


def _serialize_ast(
    nodes: Sequence[ast.AST], local_names: frozenset[str], *, mode: int, loose_ast_floor: int = 0
) -> tuple[str, str, int, list[str]]:
    """Traverse AST read-only in one pass (mode: 0=strict, 1=loose, 2=strict+loose)."""
    d_toks, s_toks, patches, var_map = [], [], [], {}
    d_app, t_app, n_cnt, want_loose = d_toks.append, s_toks.append, 0, mode != 0

    def _alias(name: str) -> str:
        return name if name not in local_names else (
            var_map.get(name) or var_map.setdefault(name, f"V{len(var_map)}")
        )

    def _visit_opt(label: str, items: Sequence[ast.AST | None], close: bool = False) -> None:
        d_app(label)
        if want_loose and label in {"Dict", "Slice"}:
            t_app(label)
        for item in items:
            d_app("None") if item is None else _visit(item)
        if close:
            d_app(")")

    def _visit_args(a: ast.arguments) -> None:
        nonlocal n_cnt
        n_cnt += 1
        d_app("ArgsSig")
        if want_loose:
            t_app("arguments")
        for lb, seq in (("Defaults", a.defaults), ("KwDefaults", a.kw_defaults)):
            if seq:
                _visit_opt(lb, seq)
        for lb, seq in (
            ("PosOnly", a.posonlyargs), ("Args", a.args), ("KwOnly", a.kwonlyargs),
            ("VarArg", (a.vararg,) if a.vararg else ()), ("KwArg", (a.kwarg,) if a.kwarg else ()),
        ):
            d_app(lb)
            for arg in seq:
                n_cnt += 1
                d_app(f"Arg:{_alias(arg.arg)}")
                if want_loose:
                    t_app("arg")
        d_app(")")

    def _visit_fn(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        nonlocal n_cnt
        n_cnt += 1
        d_app(kind := type(fn).__name__)
        if want_loose:
            t_app(kind)
        if fn.decorator_list:
            _visit_opt("Dec", fn.decorator_list)
        _visit_args(fn.args)
        _visit_opt("Body", _strip_docstring(fn.body), close=True)

    def _visit(node: ast.AST) -> None:
        nonlocal n_cnt
        cls = type(node)
        if cls is ast.Name and isinstance(node, ast.Name):
            n_cnt += 1 + int(node.ctx is not None)
            d_app(tok := f"Name:{_alias(node.id)}")
            if want_loose:
                t_app(tok)
        elif cls is ast.Constant and isinstance(node, ast.Constant):
            n_cnt += 1
            val = node.value
            if want_loose:
                lit = "<ELLIPSIS>" if val is Ellipsis else _LITERAL_TAGS.get(type(val))
                t_app(ltok := f"Const:{lit or f'<{type(val).__name__}>'}")
                if mode == 1:
                    d_app(ltok)
                    return
                patches.append((len(d_toks), ltok))
            d_app(f"Const:{type(val).__name__}:{val!r}")
        elif cls is ast.Attribute and isinstance(node, ast.Attribute):
            n_cnt += 1 + int(node.ctx is not None)
            d_app("Attribute")
            _visit(node.value)
            d_toks.extend((tok := f"Attr:{node.attr}", ")"))
            if want_loose:
                t_app(tok)
        elif cls in _FUNCTION_DEF_NODES and isinstance(node, _FUNCTION_DEF_NODES):
            _visit_fn(node)
        elif cls is ast.arguments and isinstance(node, ast.arguments):
            _visit_args(node)
        elif cls is ast.Dict and isinstance(node, ast.Dict):
            n_cnt += 1
            pairs = [x for kv in zip(node.keys, node.values, strict=True) for x in kv]
            _visit_opt("Dict", pairs, bool(node.values))
        elif cls is ast.Slice and isinstance(node, ast.Slice):
            n_cnt += 1
            _visit_opt("Slice", (node.lower, node.upper, node.step), close=True)
        else:
            n_cnt += 1 + int(cls in _CTX_PARENT_TYPES and getattr(node, "ctx", None) is not None)
            d_app(tf(node, _alias) if (tf := _TAG_BUILDERS.get(cls)) is not None else cls.__name__)
            if want_loose:
                t_app(cls.__name__)
            before = len(d_toks)
            for fname in _AST_CHILD_FIELDS.get(cls, ()):
                if type(val := getattr(node, fname)) is list:
                    for sub in val:
                        if sub is not None:
                            _visit(sub)
                elif val is not None:
                    _visit(val)
            if len(d_toks) > before:
                d_app(")")

    for node in nodes:
        _visit(node)
    first_h = _blake_digest(d_toks)
    if mode == 1:
        return "", first_h, n_cnt, s_toks
    if mode == 2 and n_cnt >= loose_ast_floor:
        for idx, ltok in patches:
            d_toks[idx] = ltok
        return first_h, _blake_digest(d_toks), n_cnt, s_toks
    return first_h, "", n_cnt, s_toks


def _serialize_normalized(
    nodes: Sequence[ast.AST], local_names: frozenset[str], *, strip_literals: bool
) -> tuple[str, int, list[str]]:
    sh, lh, cnt, toks = _serialize_ast(nodes, local_names, mode=1 if strip_literals else 0)
    return (lh if strip_literals else sh), cnt, toks


@lru_cache(maxsize=8192)
def _token_hash64(tok: str) -> int:
    return int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")


def _compute_shingles(tokens: Sequence[str]) -> frozenset[int]:
    if (n := len(tokens)) < _SHINGLE_SIZE:
        return frozenset()
    ids = [_token_hash64(t) for t in tokens]
    out, mask, p1, p2 = set(), 0xFFFFFFFFFFFFFFFF, 0x9E3779B97F4A7C15, 0xBF58476D1CE4E5B9
    for i in range(n - _SHINGLE_SIZE + 1):
        h = (((ids[i] * p1 + ids[i + 1]) & mask) * p2 + ids[i + 2]) & mask
        h = (((h * p1 + ids[i + 3]) & mask) * p2 + ids[i + 4]) & mask
        out.add(h ^ (h >> 30))
    return frozenset(out)


def _extract_file_functions(item: DiscoveredFile, *, config: HygieneConfig) -> list[_ParsedFunc]:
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
    sorted_code, fp_str = sorted(_tokenize_code_lines(source)), str(item.file_path)
    results, seen_ids, near_min = [], defaultdict(int), config.near_clone_min_lines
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
            non_data, branches, depth = (
                len(frozenset(exec_sorted) - _collect_data_table_lines(body_stmts)),
                *_measure_branches_and_depth(body_stmts),
            ) if (exec_ln := len(exec_sorted)) >= ov_floor else (exec_ln, 0, 0)
            occ = seen_ids[base_id := f"{item.module_id}:{qualname}"]
            seen_ids[base_id] = occ + 1
            fn_id = base_id if occ == 0 else f"{base_id}#{stmt.lineno}"
            locs, sh, lh, nodes, shingles = frozenset(), "", "", 0, frozenset()
            clone_ok = len(body_stmts) > 1 or (
                len(body_stmts) == 1 and isinstance(body_stmts[0], _COMPOUND_STMT_NODES)
            )
            if exec_ln >= min_ast and clone_ok:
                locs = _collect_local_names(stmt, body_stmts)
                sh, lh, nodes, toks = _serialize_ast(
                    (stmt,), locs, mode=2 if exec_ln >= loose_floor else 0,
                    loose_ast_floor=_MIN_LOOSE_AST_NODES,
                )
                if exec_ln >= near_min and nodes >= _MIN_NEAR_AST_NODES:
                    shingles = _compute_shingles(toks)
            results.append(_ParsedFunc(
                f"{fp_str}:{fn_id}:{stmt.lineno}", fn_id, fp_str, item.module_id, qualname,
                stmt.lineno, end_ln, end_ln - stmt.lineno + 1, exec_ln, non_data, branches, depth,
                exec_sorted, body_stmts, locs, sh, lh, nodes, shingles,
            ))
            _walk_scope(stmt.body, (*scope_parts, stmt.name))

    _walk_scope(tree.body, ())
    return results


def _classify_oversized(
    funcs: Sequence[_ParsedFunc], config: HygieneConfig
) -> tuple[OversizedFunction, ...]:
    out, adv_ln, sev_ln = [], config.advisory_func_lines, config.severe_func_lines
    for fn in funcs:
        many_b, ndl = fn.branches >= config.min_func_branches, fn.non_data_lines
        if (sev := (
            "hard" if ndl >= sev_ln and many_b
            else "advisory" if (ndl >= adv_ln and many_b) or ndl >= sev_ln else None
        )) is not None:
            out.append(OversizedFunction(
                fn.function_id, fn.file_path, fn.module_id, fn.qualname, fn.line, fn.end_line,
                fn.raw_lines, fn.exec_lines, ndl, fn.branches, fn.max_depth, sev,
            ))
    return tuple(sorted(out, key=lambda f: (
        0 if f.severity == "hard" else 1, -f.non_data_lines, -f.branches, f.function_id, f.file_path
    )))


def _sort_sites(sites: Sequence[CloneSite]) -> tuple[CloneSite, ...]:
    return tuple(sorted(
        sites, key=lambda s: (s.file_path, s.line, s.end_line, s.symbol, s.module_id)
    ))


def _func_sites(funcs: Sequence[_ParsedFunc]) -> tuple[CloneSite, ...]:
    return _sort_sites([
        CloneSite(m.file_path, m.module_id, m.qualname, m.line, m.end_line, m.exec_lines)
        for m in funcs
    ])


def _group_clone_functions(
    funcs: Sequence[_ParsedFunc], *, min_exec: int, min_ast: int,
    get_hash: Callable[[_ParsedFunc], str], kind: str, gate_lines: int | None = None,
    require_strict_diff: bool = False,
) -> tuple[list[CloneGroup], dict[str, str]]:
    by_hash: dict[str, list[_ParsedFunc]] = defaultdict(list)
    for fn in funcs:
        if fn.exec_lines >= min_exec and fn.ast_nodes >= min_ast and (h := get_hash(fn)):
            by_hash[h].append(fn)
    groups, fn_to_group = [], {}
    for d in sorted(by_hash):
        ms = by_hash[d]
        if len({m.file_path for m in ms}) < 2 or (
            require_strict_diff and len({m.strict_hash for m in ms}) < 2
        ):
            continue
        gid, min_m = f"{kind}:{d[:16]}", min(m.exec_lines for m in ms)
        sev: HygieneSeverity = "hard" if gate_lines and min_m >= gate_lines else "advisory"
        groups.append(CloneGroup(
            gid, kind, sev, min_m, min(m.ast_nodes for m in ms), 1.0, _func_sites(ms)
        ))
        fn_to_group.update({m.func_key: gid for m in ms})
    return groups, fn_to_group


def _walk_compound_blocks(
    stmt: ast.stmt, *, fn: _ParsedFunc, max_blk: float, min_blk: int,
    by_sig: dict[_CompoundSig, list[tuple[_ParsedFunc, ast.stmt, int, int]]],
) -> None:
    if (cls := type(stmt)) in _NESTED_DEF_NODES:
        return
    if cls in _COMPOUND_BLOCK_NODES and isinstance(stmt, _COMPOUND_BLOCK_NODES):
        s_end = stmt.end_lineno or stmt.lineno
        if (blk_ex := _count_lines_in_range(fn.exec_lines_sorted, stmt.lineno, s_end)) < min_blk:
            return
        if blk_ex < max_blk:
            shapes = tuple(_stmt_shape(s) for s in stmt.body)
            by_sig[(cls, shapes, len(getattr(stmt, "orelse", ())))].append(
                (fn, stmt, s_end, blk_ex)
            )
    elif cls is not ast.Match or _count_lines_in_range(
        fn.exec_lines_sorted, stmt.lineno, stmt.end_lineno or stmt.lineno
    ) < min_blk:
        return
    for seq in (
        *(getattr(stmt, a, ()) for a in ("body", "orelse", "finalbody")),
        *(g.body for g in (*getattr(stmt, "handlers", ()), *getattr(stmt, "cases", ()))),
    ):
        for child in seq:
            _walk_compound_blocks(child, fn=fn, max_blk=max_blk, min_blk=min_blk, by_sig=by_sig)


def _cands_from_block_hashes(
    by_hash: Mapping[str, Sequence[tuple[CloneSite, int, str]]],
) -> list[tuple[str, int, int, str, tuple[CloneSite, ...]]]:
    return [
        (f"exact_block:{d[:16]}", min(s.exec_lines for s in sites), min(n for _, n, _ in es),
         es[0][2], sites)
        for d in sorted(by_hash) for es in (by_hash[d],)
        if len({s.file_path for s, _, _ in es}) >= 2
        for sites in (_sort_sites([s for s, _, _ in es]),)
    ]


def _merge_sliding_windows(
    windows: Sequence[tuple[str, str, int, str]], fn_by_key: Mapping[str, _ParsedFunc]
) -> list[tuple[str, int, int, str, tuple[CloneSite, ...]]]:
    by_hash: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    for fk, fp, s_idx, digest in windows:
        by_hash[digest].append((fk, fp, s_idx))
    pairs: dict[tuple[str, str], set[tuple[int, int]]] = defaultdict(set)
    for occs in by_hash.values():
        if len({fp for _, fp, _ in occs}) >= 2:
            ordered = sorted(occs, key=lambda o: (o[0], o[2]))
            for i, (fk_a, fp_a, sa) in enumerate(ordered):
                for fk_b, fp_b, sb in ordered[i + 1 :]:
                    if fp_a != fp_b and fk_a != fk_b:
                        pairs[(fk_a, fk_b)].add((sa, sb))
    merged: set[tuple[str, int, int]] = set()
    for (fk_a, fk_b), pset in pairs.items():
        for sa, sb in sorted(pset):
            if (sa - 1, sb - 1) in pset:
                continue
            run = 1
            while (sa + run, sb + run) in pset:
                run += 1
            span = _SLIDING_WINDOW_SIZE + run - 1
            merged.update(((fk_a, sa, sa + span), (fk_b, sb, sb + span)))
    grouped: dict[str, list[tuple[CloneSite, int, str]]] = defaultdict(list)
    for fk, s_idx, e_idx in sorted(merged):
        stmts = (fn := fn_by_key[fk]).body_stmts[s_idx:e_idx]
        s_ln, e_ln = stmts[0].lineno, stmts[-1].end_lineno or stmts[-1].lineno
        d, nodes, _ = _serialize_normalized(stmts, fn.local_names, strip_literals=False)
        grouped[d].append((
            CloneSite(
                fn.file_path, fn.module_id, fn.qualname, s_ln, e_ln,
                _count_lines_in_range(fn.exec_lines_sorted, s_ln, e_ln),
            ),
            nodes + 1, "Window",
        ))
    return _cands_from_block_hashes(grouped)


def _detect_exact_block_clones(
    funcs: Sequence[_ParsedFunc], exact_fn_groups: Sequence[CloneGroup], config: HygieneConfig
) -> list[CloneGroup]:
    cmp_sigs: dict[_CompoundSig, list[tuple[_ParsedFunc, ast.stmt, int, int]]] = defaultdict(list)
    win_sigs: dict[_WinSig, list[tuple[_ParsedFunc, int, tuple[ast.stmt, ...]]]] = defaultdict(list)
    min_blk, gate_ln = config.min_block_lines, config.exact_clone_gate_lines
    for fn in funcs:
        if (max_blk := _MAX_BLOCK_COVERAGE * max(1, fn.exec_lines)) <= min_blk:
            continue
        for stmt in fn.body_stmts:
            _walk_compound_blocks(stmt, fn=fn, max_blk=max_blk, min_blk=min_blk, by_sig=cmp_sigs)
        body, shapes = fn.body_stmts, None
        for idx in range(max(0, len(body) - _SLIDING_WINDOW_SIZE + 1)):
            w = body[idx : idx + _SLIDING_WINDOW_SIZE]
            e_ln = w[-1].end_lineno or w[-1].lineno
            if min_blk <= _count_lines_in_range(fn.exec_lines_sorted, w[0].lineno, e_ln) < max_blk:
                shapes = shapes or tuple(_stmt_shape(s) for s in body)
                win_sigs[shapes[idx : idx + _SLIDING_WINDOW_SIZE]].append((fn, idx, w))
    cmp_hash: dict[str, list[tuple[CloneSite, int, str]]] = defaultdict(list)
    for es in cmp_sigs.values():
        if len({e[0].file_path for e in es}) < 2:
            continue
        for fn, stmt, s_end, blk_ex in es:
            d, nodes, _ = _serialize_normalized((stmt,), fn.local_names, strip_literals=False)
            if nodes >= _MIN_BLOCK_AST_NODES:
                cmp_hash[d].append((
                    CloneSite(fn.file_path, fn.module_id, fn.qualname, stmt.lineno, s_end, blk_ex),
                    nodes, type(stmt).__name__,
                ))
    windows = [
        (fn.func_key, fn.file_path, idx, d)
        for es in win_sigs.values() if len({e[0].file_path for e in es}) >= 2
        for fn, idx, win_stmts in es
        for d, w_n, _ in (_serialize_normalized(win_stmts, fn.local_names, strip_literals=False),)
        if w_n + 1 >= _MIN_BLOCK_AST_NODES
    ]
    cands = sorted([
        *_cands_from_block_hashes(cmp_hash),
        *_merge_sliding_windows(windows, {f.func_key: f for f in funcs}),
    ], key=lambda c: (-c[1], -c[2], c[0]))
    retained: list[CloneGroup] = []
    for gid, exec_ln, ast_n, bkind, sites in cands:
        if not any(
            all(any(
                s.file_path == o.file_path and o.line <= s.line and s.end_line <= o.end_line
                for o in g.sites
            ) for s in sites) for g in (*exact_fn_groups, *retained)
        ):
            sev: HygieneSeverity = "hard" if exec_ln >= gate_ln else "advisory"
            retained.append(CloneGroup(gid, "exact_block", sev, exec_ln, ast_n, 1.0, sites, bkind))
    return retained


def _detect_structural_and_near_clones(
    funcs: Sequence[_ParsedFunc], exact_fn_to_group: Mapping[str, str], config: HygieneConfig
) -> list[CloneGroup]:
    structural_groups, fn_to_structural = _group_clone_functions(
        funcs, min_exec=max(12, config.min_clone_lines), min_ast=_MIN_LOOSE_AST_NODES,
        get_hash=lambda f: f.loose_hash, kind="structural_function", require_strict_diff=True,
    )
    near_cands = [
        fn for fn in funcs if fn.exec_lines >= config.near_clone_min_lines
        and fn.ast_nodes >= _MIN_NEAR_AST_NODES and len(fn.shingles) >= _MIN_NEAR_SHINGLES
    ]
    inverted: dict[int, list[int]] = defaultdict(list)
    for idx, fn in enumerate(near_cands):
        for sh in fn.shingles:
            inverted[sh].append(idx)
    fps, shift = [fn.file_path for fn in near_cands], max(1, len(near_cands).bit_length())
    key_mask, pair_counts, capped = (1 << shift) - 1, defaultdict(int), [0] * len(near_cands)
    for posting in inverted.values():
        if (plen := len(posting)) > _MAX_SHINGLE_BUCKET:
            for idx in posting:
                capped[idx] += 1
        elif plen >= 2:
            for pos in range(plen - 1):
                fp_i, base = fps[i := posting[pos]], i << shift
                for k in range(pos + 1, plen):
                    if fp_i != fps[posting[k]]:
                        pair_counts[base | posting[k]] += 1
    sim, edges = config.near_clone_similarity, []
    for pkey, count in pair_counts.items():
        fa, fb = near_cands[i := pkey >> shift], near_cands[j := pkey & key_mask]
        la, lb = len(fa.shingles), len(fb.shingles)
        min_l, max_l = (la, lb) if la <= lb else (lb, la)
        upper = min(min_l, count + min(capped[i], capped[j]))
        if min_l / max_l < sim or upper / (la + lb - upper) < sim:
            continue
        fk_a, fk_b = fa.func_key, fb.func_key
        if ((g := exact_fn_to_group.get(fk_a)) and g == exact_fn_to_group.get(fk_b)) or (
            (g := fn_to_structural.get(fk_a)) and g == fn_to_structural.get(fk_b)
        ):
            continue
        if (inter := len(fa.shingles & fb.shingles)) and (jacc := inter / (la + lb - inter)) >= sim:
            edges.append((i, j, jacc))
    adj: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for i, j, jacc in sorted(edges):
        adj[i].append((j, jacc))
        adj[j].append((i, jacc))
    visited: set[int] = set()
    near_groups: list[CloneGroup] = []
    for start in sorted(adj):
        if start in visited:
            continue
        stack, comp, jaccs = [start], [], []
        visited.add(start)
        while stack:
            comp.append(cur := stack.pop())
            for nbr, jacc in adj[cur]:
                if cur < nbr:
                    jaccs.append(jacc)
                if nbr not in visited:
                    visited.add(nbr)
                    stack.append(nbr)
        members = [near_cands[idx] for idx in comp]
        if len({m.file_path for m in members}) >= 2:
            near_groups.append(CloneGroup(
                f"near_function:{min(m.loose_hash for m in members)[:16]}", "near_function",
                "advisory", min(m.exec_lines for m in members), min(m.ast_nodes for m in members),
                round(sum(jaccs) / len(jaccs), 4) if jaccs else 0.0, _func_sites(members),
            ))
    return [*structural_groups, *near_groups]


def analyze_hygiene(
    files: Sequence[DiscoveredFile], *, config: HygieneConfig, base_dir: Path | None = None
) -> HygieneReport:
    """Analyze Python source files for AST clones and oversized/high-complexity functions."""
    if not config.enabled:
        return HygieneReport()
    all_funcs = [
        fn for item in files
        if item.language == "python" and item.file_path.suffix == ".py" and not (
            is_test_module(str(item.file_path), item.module_id)
            or (n := item.file_path.name) == "conftest.py" or n.startswith("test_")
            or n.endswith("_test.py") or _matches_hygiene_exclude(item, config.exclude, base_dir)
        )
        for fn in _extract_file_functions(item, config=config)
    ]
    oversized = _classify_oversized(all_funcs, config)
    exact_fn_groups, exact_fn_to_group = _group_clone_functions(
        all_funcs, min_exec=config.min_clone_lines, min_ast=_MIN_FUNCTION_AST_NODES,
        get_hash=lambda f: f.strict_hash, kind="exact_function",
        gate_lines=config.exact_clone_gate_lines,
    )
    all_clones = tuple(sorted((
        *exact_fn_groups,
        *_detect_exact_block_clones(all_funcs, exact_fn_groups, config),
        *_detect_structural_and_near_clones(all_funcs, exact_fn_to_group, config),
    ), key=lambda g: (0 if g.severity == "hard" else 1, -g.exec_lines, g.kind, g.group_id)))
    return HygieneReport(compute_hygiene_summary(all_clones, oversized), all_clones, oversized)
