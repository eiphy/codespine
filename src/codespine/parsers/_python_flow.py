"""Static flow-analysis helpers for Python serialization sinks, iter unpacking, and closures."""

from __future__ import annotations

import ast
from collections.abc import Callable, Sequence

from codespine.ir.facts import AttrAccessFact, CarrierKind, FlowEdge, KeyAccessFact
from codespine.parsers._python_aliases import extract_col_aliases as extract_col_aliases
from codespine.parsers._python_types import dotted_name

_SERIALIZATION_SINKS_2: frozenset[str] = frozenset(
    (
        "json.dumps json.dump yaml.safe_dump yaml.dump yaml.safe_dump_all yaml.dump_all "
        "orjson.dumps ujson.dumps simplejson.dumps simplejson.dump tomli_w.dumps tomli_w.dump "
        "toml.dumps toml.dump pickle.dumps pickle.dump msgpack.packb msgpack.pack "
        "pprint.pformat pprint.pprint DictWriter.writerow DictWriter.writerows"
    ).split()
)
_SERIALIZATION_TAIL_METHODS: frozenset[str] = frozenset({"writerow", "writerows"})
_SERIALIZATION_DATA_KWS: frozenset[str] = frozenset({"obj", "data", "row", "rows"})
_SERIAL_PASSTHROUGH_BUILTINS: frozenset[str] = frozenset(
    {"dict", "list", "tuple", "set", "frozenset", "sorted", "reversed", "cast"}
)
_ITER_WRAPPER_BUILTINS: frozenset[str] = frozenset(
    {"sorted", "reversed", "iter", "list", "tuple", "set", "frozenset"}
)
_LAMBDA_ITER_KEY_BUILTINS: frozenset[str] = frozenset({"sorted", "min", "max"})
_LAMBDA_ITER_ARG_BUILTINS: frozenset[str] = frozenset({"filter", "map"})
BUILTIN_OR_LITERAL_NAMES: frozenset[str] = frozenset(
    (
        "True False None dict Dict list List tuple Tuple set Set frozenset FrozenSet "
        "Optional Union Annotated Literal Mapping MutableMapping Sequence MutableSequence "
        "Callable Type type Any str int float bool bytes object"
    ).split()
)


def target_name(node: ast.AST) -> str | None:
    """Return `name` or `obj.attr` for simple variable/attribute targets."""

    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def is_static_index_slice(node: ast.AST) -> bool:
    """Return True for integer/boolean/slice literal subscripts."""

    if isinstance(node, ast.Slice):
        return True
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, int, bool))
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, bool))
    )


def infer_carrier_hint(
    annotation: ast.AST | None,
    value: ast.AST | None = None,
) -> CarrierKind | None:
    """Infer mapping vs table carrier hint from annotation or literal/constructor RHS."""

    if annotation is not None:
        raw = dotted_name(annotation)
        tail = raw.split(".")[-1] if raw else ""
        if tail in {"dict", "Dict", "Mapping", "MutableMapping"}:
            return "mapping"
        if tail in {"DataFrame", "LazyFrame", "Series"}:
            return "table"
    if isinstance(value, ast.Dict):
        return "mapping"
    if isinstance(value, ast.Call):
        callee = dotted_name(value.func)
        tail = callee.split(".")[-1] if callee else ""
        if tail in {"dict", "asdict", "to_dict", "model_dump"}:
            return "mapping"
        if tail in {"DataFrame", "LazyFrame", "read_parquet", "read_csv", "scan_parquet"}:
            return "table"
    return None


def _collect_ordered_target_names(node: ast.AST, dest: list[str], seen: set[str]) -> None:
    if isinstance(node, ast.Starred):
        _collect_ordered_target_names(node.value, dest, seen)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            _collect_ordered_target_names(elt, dest, seen)
    elif (ref := target_name(node)) is not None and ref != "_" and ref not in seen:
        seen.add(ref)
        dest.append(ref)


def extract_unpack_return_edges(
    targets: Sequence[ast.expr],
    value: ast.AST,
    line: int,
    *,
    resolve_callee: Callable[[ast.AST], str],
    is_trackable_head: Callable[[str], bool],
) -> list[FlowEdge]:
    """Emit `unpack_ret` FlowEdges when tuple/list assignment unpacks a call result."""

    if not isinstance(value, ast.Call) or not any(
        isinstance(t, (ast.Tuple, ast.List)) for t in targets
    ):
        return []
    callee = resolve_callee(value.func)
    if not callee or callee == "<call>" or callee.startswith("<expr>."):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for t in targets:
        if isinstance(t, (ast.Tuple, ast.List)):
            _collect_ordered_target_names(t, names, seen)
    source = f"<ret:{callee}>"
    return [
        FlowEdge(source=source, target=tgt, line=line, kind="unpack_ret")
        for tgt in names
        if _is_valid_container_ref(tgt, is_trackable_head)
    ]


def is_mod_format_binop(expr: ast.BinOp) -> bool:
    """Return True when `BinOp` may represent string/bytes `%` formatting."""

    if not isinstance(expr.op, ast.Mod):
        return False
    if isinstance(expr.left, ast.Constant) and not isinstance(expr.left.value, (str, bytes)):
        return False
    return True


def _valid_mapping_ref(
    expr: ast.AST,
    *,
    is_trackable_ref: Callable[[str], bool],
) -> str | None:
    ref = target_name(expr)
    if ref is None or ref in BUILTIN_OR_LITERAL_NAMES or not is_trackable_ref(ref):
        return None
    return ref


def extract_mod_format_var(
    expr: ast.BinOp, *, is_trackable_ref: Callable[[str], bool]
) -> str | None:
    """Return variable name consumed by `tmpl % mapping_var`, or None."""

    return (
        _valid_mapping_ref(expr.right, is_trackable_ref=is_trackable_ref)
        if is_mod_format_binop(expr)
        else None
    )


def extract_call_dynamic_read_vars(
    call: ast.Call, *, is_trackable_ref: Callable[[str], bool]
) -> list[str]:
    """Return trackable mapping vars consumed via `.format_map(d)` or `func(**d)`."""

    found: list[str] = []
    if isinstance(call.func, ast.Attribute) and call.func.attr == "format_map" and call.args:
        if (ref := _valid_mapping_ref(call.args[0], is_trackable_ref=is_trackable_ref)) is not None:
            found.append(ref)
    for kw in call.keywords:
        if kw.arg is None and (
            ref := _valid_mapping_ref(kw.value, is_trackable_ref=is_trackable_ref)
        ):
            found.append(ref)
    return found


def collect_target_var_names(target: ast.AST, dest: set[str]) -> None:
    """Collect bare variable names bound by an assignment, loop, or with target."""

    if isinstance(target, ast.Name):
        dest.add(target.id)
    elif isinstance(target, ast.Starred):
        collect_target_var_names(target.value, dest)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            collect_target_var_names(elt, dest)


def _is_valid_container_ref(ref: str, is_trackable_head: Callable[[str], bool]) -> bool:
    if ref in BUILTIN_OR_LITERAL_NAMES:
        return False
    head = ref.split(".", 1)[0]
    return head not in BUILTIN_OR_LITERAL_NAMES and is_trackable_head(head)


def _matches_serialization_sink(name: str | None) -> bool:
    if not name:
        return False
    parts = name.split(".")
    if len(parts) >= 2 and ".".join(parts[-2:]) in _SERIALIZATION_SINKS_2:
        return True
    return parts[-1] in _SERIALIZATION_TAIL_METHODS


def serialization_sink_data_roots(call: ast.Call, callee: str) -> tuple[ast.AST, ...]:
    """Return AST data argument roots when `call` invokes a known serialization sink."""

    if not (
        _matches_serialization_sink(callee) or _matches_serialization_sink(dotted_name(call.func))
    ):
        return ()
    roots: list[ast.AST] = []
    if call.args:
        roots.append(call.args[0])
    for kw in call.keywords:
        if kw.arg in _SERIALIZATION_DATA_KWS:
            roots.append(kw.value)
    return tuple(roots)


def is_serial_passthrough_call(call: ast.Call) -> bool:
    """Return True for container/cast wrappers that forward serialized values directly."""

    raw = dotted_name(call.func) or ""
    return raw.split(".")[-1] in _SERIAL_PASSTHROUGH_BUILTINS


def serial_child_context(expr: ast.AST, child: ast.AST, *, in_serial_root: bool) -> bool:
    """Return True when `child` inherits serialization sink status inside `expr`."""

    if not in_serial_root:
        return False
    if isinstance(expr, ast.Dict):
        return child not in expr.keys
    if isinstance(expr, ast.IfExp):
        return child is not expr.test
    if isinstance(expr, ast.DictComp):
        return child is expr.value
    if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return child is expr.elt
    return isinstance(expr, (ast.List, ast.Tuple, ast.Set, ast.BoolOp))


def extract_serialized_vars_from_call(
    call: ast.Call,
    *,
    callee: str,
    is_trackable_head: Callable[[str], bool],
) -> list[str]:
    """Extract trackable variable names flowing into an external serialization sink call."""

    roots = serialization_sink_data_roots(call, callee)
    if not roots:
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _add(var_ref: str) -> None:
        if var_ref not in seen:
            seen.add(var_ref)
            found.append(var_ref)

    def _walk(expr: ast.AST, comp_bound: frozenset[str]) -> None:
        if isinstance(expr, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return
        if isinstance(expr, ast.Name):
            if (
                expr.id not in comp_bound
                and expr.id not in BUILTIN_OR_LITERAL_NAMES
                and is_trackable_head(expr.id)
            ):
                _add(expr.id)
            return
        if isinstance(expr, ast.Attribute):
            if (tname := target_name(expr)) is not None:
                head = tname.split(".", 1)[0]
                if (
                    head not in comp_bound
                    and head not in BUILTIN_OR_LITERAL_NAMES
                    and is_trackable_head(head)
                ):
                    _add(tname)
                return
            _walk(expr.value, comp_bound)
            return
        if isinstance(expr, ast.Call):
            raw_callee = dotted_name(expr.func) or ""
            tail = raw_callee.split(".")[-1]
            if isinstance(expr.func, ast.Attribute):
                recv = expr.func.value
                if not (isinstance(recv, ast.Name) and not is_trackable_head(recv.id)):
                    _walk(recv, comp_bound)
            start_idx = 1 if (tail == "cast" and len(expr.args) >= 2) else 0
            for arg in expr.args[start_idx:]:
                _walk(arg, comp_bound)
            for kw in expr.keywords:
                _walk(kw.value, comp_bound)
            return
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            scoped = set(comp_bound)
            for comp in expr.generators:
                _walk(comp.iter, frozenset(scoped))
                collect_target_var_names(comp.target, scoped)
                for cond in comp.ifs:
                    _walk(cond, frozenset(scoped))
            comp_frozen = frozenset(scoped)
            if isinstance(expr, ast.DictComp):
                _walk(expr.key, comp_frozen)
                _walk(expr.value, comp_frozen)
            else:
                _walk(expr.elt, comp_frozen)
            return
        for child in ast.iter_child_nodes(expr):
            _walk(child, comp_bound)

    for root in roots:
        _walk(root, frozenset())
    return found


def _unwrap_iter_source(
    expr: ast.AST, *, is_trackable_head: Callable[[str], bool]
) -> tuple[str, str] | None:
    if isinstance(expr, ast.Call):
        tail = (dotted_name(expr.func) or "").split(".")[-1]
        if isinstance(expr.func, ast.Name):
            if tail in _ITER_WRAPPER_BUILTINS and expr.args:
                return _unwrap_iter_source(expr.args[0], is_trackable_head=is_trackable_head)
            if tail == "cast" and len(expr.args) >= 2:
                return _unwrap_iter_source(expr.args[1], is_trackable_head=is_trackable_head)
            if tail == "enumerate" and expr.args:
                inner = _unwrap_iter_source(expr.args[0], is_trackable_head=is_trackable_head)
                if inner and inner[1] in {"elem", "items"}:
                    return inner[0], ("indexed" if inner[1] == "elem" else "indexed_items")
            return None
        if isinstance(expr.func, ast.Attribute):
            recv = target_name(expr.func.value)
            if recv is None or not _is_valid_container_ref(recv, is_trackable_head):
                return None
            if tail in {"values", "items"} and not expr.args and not expr.keywords:
                return recv, ("elem" if tail == "values" else "items")
            if tail == "get" and (expr.args or expr.keywords):
                return recv, "elem"
        return None
    ref = target_name(expr)
    return (ref, "elem") if (ref and _is_valid_container_ref(ref, is_trackable_head)) else None


def _bind_iter_target(source_ref: str, shape: str, target: ast.AST) -> list[tuple[str, str]]:
    val_node: ast.AST | None = None
    if shape == "elem":
        val_node = target
    elif (
        shape in {"indexed", "items"}
        and isinstance(target, (ast.Tuple, ast.List))
        and len(target.elts) == 2
    ):
        val_node = target.elts[1]
    elif (
        shape == "indexed_items"
        and isinstance(target, (ast.Tuple, ast.List))
        and len(target.elts) == 2
    ):
        pair = target.elts[1]
        if isinstance(pair, (ast.Tuple, ast.List)) and len(pair.elts) == 2:
            val_node = pair.elts[1]
    if isinstance(val_node, ast.Name) and val_node.id != "_":
        return [(source_ref, val_node.id)]
    return []


def extract_iter_edges(
    iter_expr: ast.AST,
    target: ast.AST,
    line: int,
    *,
    is_trackable_head: Callable[[str], bool],
) -> list[FlowEdge]:
    """Emit `iter_elem` FlowEdges for loop/comprehension iteration targets."""

    if (unwrapped := _unwrap_iter_source(iter_expr, is_trackable_head=is_trackable_head)) is None:
        return []
    return [
        FlowEdge(s, t, line, kind="iter_elem") for s, t in _bind_iter_target(*unwrapped, target)
    ]


def _single_lambda_arg(lam: ast.Lambda) -> str | None:
    args = [*lam.args.posonlyargs, *lam.args.args]
    if (
        len(args) != 1
        or lam.args.kwonlyargs
        or lam.args.vararg is not None
        or lam.args.kwarg is not None
    ):
        return None
    name = args[0].arg
    return None if name == "_" else name


def extract_lambda_iter_edges(
    call: ast.Call,
    *,
    is_trackable_head: Callable[[str], bool],
) -> tuple[list[FlowEdge], list[str]]:
    """Emit `iter_elem` edges for `sorted`/`min`/`max`/`filter`/`map` single-arg lambdas."""

    if not isinstance(call.func, ast.Name):
        return [], []
    fn_name = call.func.id
    lam: ast.Lambda | None = None
    iter_expr: ast.AST | None = None
    if fn_name in _LAMBDA_ITER_KEY_BUILTINS and len(call.args) == 1:
        key_val = next((kw.value for kw in call.keywords if kw.arg == "key"), None)
        if isinstance(key_val, ast.Lambda):
            lam = key_val
            iter_expr = call.args[0]
    elif fn_name in _LAMBDA_ITER_ARG_BUILTINS and len(call.args) == 2:
        if isinstance(call.args[0], ast.Lambda):
            lam = call.args[0]
            iter_expr = call.args[1]
    if lam is None or iter_expr is None:
        return [], []
    arg_name = _single_lambda_arg(lam)
    if arg_name is None:
        return [], []
    unwrapped = _unwrap_iter_source(iter_expr, is_trackable_head=is_trackable_head)
    if unwrapped is None or unwrapped[1] != "elem":
        return [], []
    return [FlowEdge(unwrapped[0], arg_name, lam.lineno, kind="iter_elem")], [arg_name]


def extract_single_elem_edges(
    ret_var: str,
    value: ast.AST,
    line: int,
    *,
    is_trackable_head: Callable[[str], bool],
) -> list[FlowEdge]:
    """Emit `iter_elem` edges for `x = container[idx]` and `x = mapping.get(k)` assignments."""

    if "." in ret_var or ret_var in {"_", "<return>"}:
        return []
    edges: list[FlowEdge] = []

    def _visit(expr: ast.AST) -> None:
        if isinstance(expr, ast.IfExp):
            _visit(expr.body)
            _visit(expr.orelse)
            return
        if isinstance(expr, ast.BoolOp):
            for branch in expr.values:
                _visit(branch)
            return
        if isinstance(expr, ast.Subscript) and not isinstance(expr.slice, ast.Slice):
            if (src := target_name(expr.value)) is not None and _is_valid_container_ref(
                src, is_trackable_head
            ):
                edges.append(FlowEdge(src, ret_var, line, kind="iter_elem"))
            return
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "get"
            and (expr.args or expr.keywords)
        ):
            if (src := target_name(expr.func.value)) is not None and _is_valid_container_ref(
                src, is_trackable_head
            ):
                edges.append(FlowEdge(src, ret_var, line, kind="iter_elem"))

    _visit(value)
    return edges


def collect_scope_bound_names(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Collect variables lexically bound by a function (excluding `nonlocal` declarations)."""

    bound: set[str] = set()
    nonlocal_names: set[str] = set()

    for arg in [*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs]:
        bound.add(arg.arg)
    if fn_node.args.vararg is not None:
        bound.add(fn_node.args.vararg.arg)
    if fn_node.args.kwarg is not None:
        bound.add(fn_node.args.kwarg.arg)

    def _visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            return
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Nonlocal):
            nonlocal_names.update(node.names)
            return
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                collect_target_var_names(tgt, bound)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            collect_target_var_names(node.target, bound)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            collect_target_var_names(node.target, bound)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    collect_target_var_names(item.optional_vars, bound)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    bound.add(alias.asname or alias.name)
        for child in ast.iter_child_nodes(node):
            _visit(child)

    for stmt in fn_node.body:
        _visit(stmt)
    return bound - nonlocal_names


def iter_nested_closure_scopes(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, frozenset[str], set[str]]]:
    """Return `(nested_fn, shadowed_names, own_bound)` in lexical order, stopping at ClassDef."""

    found: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, frozenset[str], set[str]]] = []

    def _walk(node: ast.AST, shadowed: frozenset[str]) -> None:
        if isinstance(node, ast.ClassDef):
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            own_bound = collect_scope_bound_names(node)
            next_shadowed = shadowed | own_bound
            found.append((node, next_shadowed, own_bound))
            for stmt in node.body:
                _walk(stmt, next_shadowed)
            return
        for child in ast.iter_child_nodes(node):
            _walk(child, shadowed)

    for stmt in fn_node.body:
        _walk(stmt, frozenset())
    return found


def collect_closure_free_var_facts(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    outer_visible: frozenset[str],
    scan_closure: Callable[
        [ast.FunctionDef | ast.AsyncFunctionDef, frozenset[str], set[str]],
        tuple[list[KeyAccessFact], list[AttrAccessFact], list[str]],
    ],
) -> tuple[list[KeyAccessFact], list[AttrAccessFact], list[str]]:
    """Collect unshadowed free-variable key/attr/serialization accesses from nested closures."""

    merged_keys: list[KeyAccessFact] = []
    merged_attrs: list[AttrAccessFact] = []
    merged_ser: list[str] = []
    seen_ser: set[str] = set()
    for nested_fn, shadowed, own_bound in iter_nested_closure_scopes(fn_node):
        keys, attrs, ser_vars = scan_closure(nested_fn, shadowed, own_bound)
        for ka in keys:
            head = ka.var_name.split(".", 1)[0]
            if head in outer_visible and head not in shadowed:
                merged_keys.append(ka)
        for aa in attrs:
            head = aa.var_name.split(".", 1)[0]
            if head in outer_visible and head not in shadowed:
                merged_attrs.append(aa)
        for sv in ser_vars:
            head = sv.split(".", 1)[0]
            if (sv.startswith("<ret:") or (head in outer_visible and head not in shadowed)) and (
                sv not in seen_ser
            ):
                seen_ser.add(sv)
                merged_ser.append(sv)
    return merged_keys, merged_attrs, merged_ser


def collect_table_columns(call: ast.Call) -> list[str]:
    """Extract literal column names and `col(...)` string literals from table calls."""

    cols: list[str] = []
    seen: set[str] = set()

    def _add(col: str) -> None:
        if col and col not in seen:
            seen.add(col)
            cols.append(col)

    def _scan_arg(expr: ast.AST) -> None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            _add(expr.value)
            return
        if isinstance(expr, (ast.List, ast.Tuple)):
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    _add(elt.value)
        for sub in ast.walk(expr):
            if (
                isinstance(sub, ast.Call)
                and (dotted_name(sub.func) or "").split(".")[-1] == "col"
                and sub.args
                and isinstance(sub.args[0], ast.Constant)
                and isinstance(sub.args[0].value, str)
            ):
                _add(sub.args[0].value)

    for arg in call.args:
        _scan_arg(arg)
    for kw in call.keywords:
        _scan_arg(kw.value)
    return cols


def extract_dict_literal_ops(
    node: ast.Dict,
    target_var: str,
    line: int,
) -> tuple[list[FlowEdge], tuple[str, ...], bool]:
    """Extract dict-spread FlowEdges, literal string keys, and dynamic-key flag."""

    edges: list[FlowEdge] = []
    str_keys: list[str] = []
    has_dyn = False
    for k, v in zip(node.keys, node.values, strict=True):
        if k is None:
            if (spread := target_name(v)) is not None:
                edges.append(FlowEdge(spread, target_var, line))
        elif isinstance(k, ast.Constant) and isinstance(k.value, str):
            str_keys.append(k.value)
        else:
            has_dyn = True
    return edges, tuple(str_keys), has_dyn


def extract_dict_str_pairs(node: ast.AST) -> list[tuple[str, str]]:
    """Extract `(str_key, str_val)` pairs from a dict literal."""

    if not isinstance(node, ast.Dict):
        return []
    return [
        (k.value, v.value)
        for k, v in zip(node.keys, node.values, strict=True)
        if isinstance(k, ast.Constant)
        and isinstance(k.value, str)
        and isinstance(v, ast.Constant)
        and isinstance(v.value, str)
    ]


_MAPPING_LOOKUP_ATTRS: frozenset[str] = frozenset(
    {"get", "pop", "setdefault", "items", "values", "keys"}
)


def extract_single_attr_source(
    expr: ast.AST,
    *,
    is_trackable_head: Callable[[str], bool],
    derived_attr_sources: dict[str, tuple[str, str]],
    blocked_derived_vars: set[str],
) -> tuple[str, str] | None:
    """Return `(var, attr)` when `expr` is a 1-to-1 scalar pass-through of one attribute."""

    sources: set[tuple[str, str]] = set()
    invalidated = False

    def _visit(node: ast.AST) -> None:
        nonlocal invalidated
        if invalidated or isinstance(node, ast.JoinedStr):
            return
        if isinstance(node, ast.Subscript):
            invalidated = True
            return
        if isinstance(node, ast.IfExp):
            _visit(node.body)
            _visit(node.orelse)
            return
        if isinstance(node, ast.BoolOp):
            for val in node.values:
                _visit(val)
            return
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            vname, attr = node.value.id, node.attr
            if not (attr.startswith("__") and attr.endswith("__")) and is_trackable_head(vname):
                sources.add((vname, attr))
            return
        if isinstance(node, ast.Name):
            if node.id in derived_attr_sources and node.id not in blocked_derived_vars:
                sources.add(derived_attr_sources[node.id])
            return
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in _MAPPING_LOOKUP_ATTRS:
                    invalidated = True
                    return
                _visit(node.func.value)
            for arg in node.args:
                _visit(arg)
            for kw in node.keywords:
                _visit(kw.value)
            return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(expr)
    return next(iter(sources)) if (not invalidated and len(sources) == 1) else None


def _subscript_root_name(node: ast.Subscript) -> str | None:
    cur: ast.AST = node.value
    for _ in range(16):
        if not isinstance(cur, ast.Subscript):
            break
        cur = cur.value
    return target_name(cur)


def extract_container_escape_edges(
    targets: Sequence[ast.expr],
    value: ast.AST,
    line: int,
    *,
    is_trackable_var: Callable[[str], bool],
    is_return: bool = False,
) -> list[FlowEdge]:
    """Emit `<sub:...>` FlowEdges for deep subscript stores and container literal wrapping."""

    edges = [
        FlowEdge(src_v, f"<sub:{tb}:{line}>", line)
        for t in targets
        if (src_v := target_name(value))
        and is_trackable_var(src_v)
        and isinstance(t, ast.Subscript)
        and (tb := _subscript_root_name(t))
    ]
    escaped_vars: list[str] = []

    def _walk_box(node: ast.AST, *, inside_box: bool, top_ret: bool = False) -> None:
        if isinstance(node, ast.Starred):
            _walk_box(node.value, inside_box=inside_box)
        elif isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            box = True if not isinstance(node, ast.Tuple) else (not top_ret)
            for elt in node.elts:
                _walk_box(elt, inside_box=box)
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values, strict=True):
                if k is not None and v is not None:
                    _walk_box(v, inside_box=True)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            _walk_box(node.elt, inside_box=True)
        elif isinstance(node, ast.DictComp):
            _walk_box(node.value, inside_box=True)
        elif inside_box and (vn := target_name(node)) and is_trackable_var(vn):
            escaped_vars.append(vn)

    _walk_box(value, inside_box=False, top_ret=is_return)
    edges.extend(
        FlowEdge(vn, f"<sub:lit:{line}:{idx}>", line)
        for idx, vn in enumerate(dict.fromkeys(escaped_vars))
    )
    return edges
