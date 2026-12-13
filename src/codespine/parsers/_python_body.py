"""Function-body AST extraction helpers for Python."""

from __future__ import annotations

import ast

from codespine.ir.facts import (
    AccessKind,
    AnchorFact,
    AttrAccessFact,
    AttrAccessMode,
    CallBinding,
    CarrierKind,
    ConversionFact,
    FieldMapFact,
    FlowEdge,
    FunctionFact,
    KeyAccessFact,
    ParamFact,
    RenameFact,
)
from codespine.parsers._python_flow import (
    BUILTIN_OR_LITERAL_NAMES,
    collect_closure_free_var_facts,
    extract_call_dynamic_read_vars,
    extract_container_escape_edges,
    extract_iter_edges,
    extract_lambda_iter_edges,
    extract_mod_format_var,
    extract_serialized_vars_from_call,
    extract_single_attr_source,
    extract_single_elem_edges,
    extract_unpack_return_edges,
    infer_carrier_hint,
    is_mod_format_binop,
    is_serial_passthrough_call,
    is_static_index_slice,
    serial_child_context,
    serialization_sink_data_roots,
)
from codespine.parsers._python_flow import collect_table_columns as _collect_table_columns
from codespine.parsers._python_flow import collect_target_var_names as _collect_target_var_names
from codespine.parsers._python_flow import extract_col_aliases as _extract_col_aliases
from codespine.parsers._python_flow import extract_dict_literal_ops as _extract_dict_literal_ops
from codespine.parsers._python_flow import extract_dict_str_pairs as _extract_dict_str_pairs
from codespine.parsers._python_flow import target_name as _target_name
from codespine.parsers._python_types import (
    dotted_name,
    extract_anchors,
    extract_type_refs,
    is_classmethod_or_staticmethod,
    is_direct_type_annotation,
    is_serialization_method_name,
)

_TABLE_CALL_METHODS: frozenset[str] = frozenset(
    {"select", "drop", "with_columns", "sort", "group_by", "groupby", "filter"}
)
_CHAINABLE_CARRIER_METHODS: frozenset[str] = _TABLE_CALL_METHODS | frozenset(
    {"rename", "copy", "clone", "assign", "pipe", "astype", "cast"}
)
_MAPPING_ACCESS_METHODS: frozenset[str] = frozenset({"get", "pop", "setdefault"})
_RECORD_TO_MAPPING_METHODS: frozenset[str] = frozenset({"to_dict", "model_dump", "dict"})
_MAPPING_TO_RECORD_METHODS: frozenset[str] = frozenset({"from_dict", "model_validate"})
_CONSTRUCTOR_PREFIXES: tuple[str, ...] = ("from_", "load_", "build_", "parse_")
_CONTAINER_CALL_BUILTINS: frozenset[str] = frozenset({"dict", "list", "tuple", "set"})


def _expr_var_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Subscript):
        return _target_name(node.value)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _CHAINABLE_CARRIER_METHODS
    ):
        return _expr_var_name(node.func.value)
    return _target_name(node)


def _return_carrier_var(node: ast.AST) -> str | None:
    if isinstance(node, ast.Subscript):
        return None
    return _expr_var_name(node)


class _FunctionBodyScanner:
    """Walks one function body (skipping nested defs/classes) to collect flows and carrier ops."""

    def __init__(
        self,
        *,
        import_map: dict[str, str],
        local_types: dict[str, str],
        local_funcs: dict[str, str],
        typevar_names: frozenset[str],
        enclosing_class_qname: str | None,
        carrier_hints: dict[str, CarrierKind],
        local_vars: set[str],
        in_serialization_method: bool,
        var_types: dict[str, str] | None = None,
        kwarg_param_name: str | None = None,
    ) -> None:
        self.import_map = import_map
        self.local_types = local_types
        self.local_funcs = local_funcs
        self.typevar_names = typevar_names
        self.enclosing_class_qname = enclosing_class_qname
        self.carrier_hints = carrier_hints
        self.local_vars = local_vars
        self.in_serialization_method = in_serialization_method
        self.var_types: dict[str, str] = var_types if var_types is not None else {}
        self.kwarg_param_name = kwarg_param_name
        self.rebound_vars: set[str] = set()
        self.assignments: list[FlowEdge] = []
        self.calls: list[CallBinding] = []
        self.key_accesses: list[KeyAccessFact] = []
        self.renames: list[RenameFact] = []
        self.roundtrips: list[ConversionFact] = []
        self.attr_accesses: list[AttrAccessFact] = []
        self.field_mappings: list[FieldMapFact] = []
        self.serialized_vars: list[str] = []
        self._serialized_seen: set[str] = set()
        self.derived_attr_sources: dict[str, tuple[str, str]] = {}
        self.blocked_derived_vars: set[str] = set()

    def _add_serialized_var(self, var_ref: str) -> None:
        if var_ref not in self._serialized_seen:
            self._serialized_seen.add(var_ref)
            self.serialized_vars.append(var_ref)

    def _add_key_access(
        self,
        var_name: str,
        keys: tuple[str, ...],
        line: int,
        *,
        access_kind: AccessKind,
        has_dynamic_key: bool = False,
        carrier_kind: CarrierKind | None = None,
    ) -> None:
        hint = carrier_kind or self.carrier_hints.get(var_name, "mapping")
        self.key_accesses.append(
            KeyAccessFact(var_name, keys, hint, line, access_kind, has_dynamic_key)
        )

    def _finalize_target_assign(
        self, ret_var: str, value: ast.AST, line: int, annotation: ast.AST | None = None
    ) -> None:
        if (hint := infer_carrier_hint(annotation, value)) is not None:
            self.carrier_hints[ret_var] = hint
        self._record_value_assign(ret_var, value, line)
        self.assignments.extend(
            extract_single_elem_edges(
                ret_var, value, line, is_trackable_head=self._is_trackable_var
            )
        )
        if "." not in ret_var:
            self._update_derived_source(ret_var, value)

    def resolve_callee(self, func_node: ast.AST) -> str:
        if isinstance(func_node, ast.Attribute) and dotted_name(func_node.value) is None:
            return f"<expr>.{func_node.attr}"
        raw = dotted_name(func_node)
        if not raw:
            return "<call>"
        head, sep, tail = raw.partition(".")
        if not sep:
            if head == "cls" and self.enclosing_class_qname:
                return self.enclosing_class_qname
            return (
                self.local_funcs.get(head)
                or self.local_types.get(head)
                or self.import_map.get(head)
                or raw
            )
        if head in {"cls", "self"} and self.enclosing_class_qname:
            return f"{self.enclosing_class_qname}.{tail}"
        if head in self.local_types:
            return f"{self.local_types[head]}.{tail}"
        if head in self.var_types:
            return f"{self.var_types[head]}.{tail}"
        if head in self.import_map:
            return f"{self.import_map[head]}.{tail}"
        return raw

    def _record_escape_edges(
        self,
        targets: tuple[ast.expr, ...] | list[ast.expr],
        value: ast.AST,
        line: int,
        *,
        is_ret: bool = False,
    ) -> None:
        self.assignments.extend(
            extract_container_escape_edges(
                targets, value, line, is_trackable_var=self._is_trackable_var, is_return=is_ret
            )
        )

    def _is_trackable_var(self, var_name: str) -> bool:
        if var_name in self.local_vars:
            return True
        return (
            var_name not in self.import_map
            and var_name not in self.local_types
            and var_name not in self.local_funcs
        )

    def _is_trackable_ref(self, var_ref: str) -> bool:
        if (
            var_ref in {"self", "cls", "_"}
            or var_ref in self.local_types
            or var_ref in self.local_funcs
            or var_ref in self.import_map
        ):
            return False
        return self._is_trackable_var(var_ref.split(".", 1)[0])

    def _extract_single_attr_source(self, expr: ast.AST) -> tuple[str, str] | None:
        return extract_single_attr_source(
            expr,
            is_trackable_head=self._is_trackable_var,
            derived_attr_sources=self.derived_attr_sources,
            blocked_derived_vars=self.blocked_derived_vars,
        )

    def _update_derived_source(self, target_var: str, value: ast.AST) -> None:
        src = self._extract_single_attr_source(value)
        if src is None:
            self.derived_attr_sources.pop(target_var, None)
            self.blocked_derived_vars.add(target_var)
            return
        if target_var in self.blocked_derived_vars:
            return
        prev = self.derived_attr_sources.get(target_var)
        if prev is not None and prev != src:
            self.derived_attr_sources.pop(target_var, None)
            self.blocked_derived_vars.add(target_var)
            return
        self.derived_attr_sources[target_var] = src

    def _record_attr_call(
        self, call: ast.Call, recv: str, tail: str, return_var: str | None
    ) -> None:
        if tail in _MAPPING_ACCESS_METHODS and call.args:
            first = call.args[0]
            ak: AccessKind = "write" if tail == "setdefault" else "read"
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                self._add_key_access(recv, (first.value,), call.lineno, access_kind=ak)
            else:
                self._add_key_access(recv, (), call.lineno, access_kind=ak, has_dynamic_key=True)
        elif tail in {"items", "values", "keys"} and not call.args and not call.keywords:
            if self._is_trackable_ref(recv):
                self._add_key_access(
                    recv, (), call.lineno, access_kind="read", has_dynamic_key=True
                )
        elif tail == "update":
            write_keys: list[str] = []
            has_dyn = False
            if call.args and isinstance(call.args[0], ast.Dict):
                edges, d_keys, has_dyn = _extract_dict_literal_ops(call.args[0], recv, call.lineno)
                self.assignments.extend(edges)
                write_keys.extend(d_keys)
            for kw in call.keywords:
                if kw.arg is not None:
                    write_keys.append(kw.arg)
            if write_keys or has_dyn:
                self._add_key_access(
                    recv,
                    tuple(write_keys),
                    call.lineno,
                    access_kind="write",
                    has_dynamic_key=has_dyn,
                )
        elif tail in _TABLE_CALL_METHODS:
            if cols := _collect_table_columns(call):
                self._add_key_access(
                    recv, tuple(cols), call.lineno, access_kind="read", carrier_kind="table"
                )
            self.renames.extend(_extract_col_aliases(call, recv))
        elif tail == "rename":
            mapping_node = (
                call.args[0]
                if call.args
                else next((kw.value for kw in call.keywords if kw.arg == "columns"), None)
            )
            if mapping_node is not None:
                for old_k, new_k in _extract_dict_str_pairs(mapping_node):
                    self.renames.append(RenameFact(recv, old_k, new_k, call.lineno))
        elif tail in _RECORD_TO_MAPPING_METHODS and not self.in_serialization_method:
            self.roundtrips.append(
                ConversionFact(recv, "record", return_var or "", "mapping", tail, call.lineno)
            )
        elif tail in _MAPPING_TO_RECORD_METHODS and call.args and not self.in_serialization_method:
            src = _target_name(call.args[0]) or ""
            self.roundtrips.append(
                ConversionFact(src, "mapping", return_var or recv, "record", tail, call.lineno)
            )

        if (
            return_var
            and tail in _CHAINABLE_CARRIER_METHODS
            and recv not in {"self", "cls"}
            and recv not in self.local_types
            and recv not in self.import_map
        ):
            self.assignments.append(FlowEdge(recv, return_var, call.lineno))
            if recv in self.carrier_hints:
                self.carrier_hints.setdefault(return_var, self.carrier_hints[recv])

    def _record_call(
        self, call: ast.Call, return_var: str | None, *, in_serial_ret: bool = False
    ) -> None:
        callee = self.resolve_callee(call.func)
        tail = callee.split(".")[-1]
        if in_serial_ret and callee != "<call>" and not callee.startswith("<expr>."):
            self._add_serialized_var(f"<ret:{callee}>")
        if isinstance(call.func, ast.Attribute):
            recv = _expr_var_name(call.func.value)
            if recv:
                self._record_attr_call(call, recv, tail, return_var)
        for sv in extract_serialized_vars_from_call(
            call, callee=callee, is_trackable_head=self._is_trackable_var
        ):
            self._add_serialized_var(sv)
        for dv in extract_call_dynamic_read_vars(call, is_trackable_ref=self._is_trackable_ref):
            self._add_key_access(dv, (), call.lineno, access_kind="read", has_dynamic_key=True)
        if (
            isinstance(call.func, ast.Name)
            and call.func.id not in self.import_map
            and call.func.id not in self.local_types
            and call.func.id not in self.local_funcs
            and call.func.id not in self.local_vars
        ):
            lam_edges, lam_vars = extract_lambda_iter_edges(
                call, is_trackable_head=self._is_trackable_var
            )
            self.assignments.extend(lam_edges)
            self.local_vars.update(lam_vars)
        if tail == "asdict" and call.args and not self.in_serialization_method:
            src = _expr_var_name(call.args[0]) or ""
            if src:
                self.roundtrips.append(
                    ConversionFact(
                        src, "record", return_var or "", "mapping", "asdict", call.lineno
                    )
                )
        for kw in call.keywords:
            if kw.arg is None and not self.in_serialization_method:
                if (
                    self.kwarg_param_name is not None
                    and isinstance(kw.value, ast.Name)
                    and kw.value.id == self.kwarg_param_name
                    and kw.value.id not in self.rebound_vars
                ):
                    continue
                src = _expr_var_name(kw.value) or "<expr>"
                tgt = return_var if (return_var and return_var != "<return>") else callee
                self.roundtrips.append(
                    ConversionFact(src, "mapping", tgt, "record", "**unpack", call.lineno)
                )

        dst_type = callee if callee != "<call>" and callee not in _CONTAINER_CALL_BUILTINS else None
        cand_maps: list[tuple[tuple[str, str], str]] = []
        dsts_by_src: dict[tuple[str, str], set[str]] = {}
        for kw in call.keywords:
            if kw.arg is None:
                continue
            src_pair = self._extract_single_attr_source(kw.value)
            if src_pair is not None:
                cand_maps.append((src_pair, kw.arg))
                dsts_by_src.setdefault(src_pair, set()).add(kw.arg)
        for src_pair, dst_field in cand_maps:
            if len(dsts_by_src[src_pair]) == 1:
                self.field_mappings.append(
                    FieldMapFact(
                        src_var=src_pair[0],
                        src_field=src_pair[1],
                        dst_type=dst_type,
                        dst_field=dst_field,
                        line=call.lineno,
                    )
                )

        bound = False
        for idx, arg in enumerate(call.args):
            if (arg_var := _target_name(arg)) is not None:
                bound = True
                self.calls.append(CallBinding(callee, arg_var, None, idx, return_var, call.lineno))
        for idx, kw in enumerate(call.keywords):
            if (arg_var := _target_name(kw.value)) is not None:
                bound = True
                self.calls.append(
                    CallBinding(
                        callee, arg_var, kw.arg, len(call.args) + idx, return_var, call.lineno
                    )
                )
        if not bound:
            self.calls.append(CallBinding(callee, "", None, -1, return_var, call.lineno))

    def _record_value_assign(self, ret_var: str, value: ast.AST, line: int) -> None:
        if isinstance(value, ast.IfExp):
            self._record_value_assign(ret_var, value.body, line)
            self._record_value_assign(ret_var, value.orelse, line)
            return
        if isinstance(value, ast.BoolOp):
            for branch in value.values:
                self._record_value_assign(ret_var, branch, line)
            return
        if (src_name := _target_name(value)) is not None:
            self.assignments.append(FlowEdge(src_name, ret_var, line))
        elif isinstance(value, ast.Dict):
            edges, str_keys, has_dyn = _extract_dict_literal_ops(value, ret_var, line)
            self.assignments.extend(edges)
            if str_keys or has_dyn:
                self._add_key_access(
                    ret_var,
                    str_keys,
                    line,
                    access_kind="write",
                    has_dynamic_key=has_dyn,
                    carrier_kind="mapping",
                )
        elif isinstance(value, ast.Call):
            callee = self.resolve_callee(value.func)
            if (
                callee in self.local_types.values()
                or callee in self.import_map.values()
                or callee == self.enclosing_class_qname
            ):
                self.assignments.append(FlowEdge(callee, ret_var, line))
                if "." not in ret_var:
                    self.var_types[ret_var] = callee

    def visit_stmt(self, stmt: ast.AST) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                _collect_target_var_names(t, self.local_vars)
                _collect_target_var_names(t, self.rebound_vars)
                if isinstance(t, (ast.Subscript, ast.Attribute, ast.Tuple, ast.List)):
                    self.scan_expr(t, direct_return_var=None)
            tgt_names = [n for t in stmt.targets if (n := _target_name(t)) is not None]
            ret_var = tgt_names[0] if len(tgt_names) == 1 else None
            self._record_escape_edges(stmt.targets, stmt.value, stmt.lineno)
            if ret_var:
                self._finalize_target_assign(ret_var, stmt.value, stmt.lineno)
            else:
                self.assignments.extend(
                    extract_unpack_return_edges(
                        stmt.targets,
                        stmt.value,
                        stmt.lineno,
                        resolve_callee=self.resolve_callee,
                        is_trackable_head=self._is_trackable_var,
                    )
                )
            self.scan_expr(stmt.value, direct_return_var=ret_var)
            return
        if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            _collect_target_var_names(stmt.target, self.local_vars)
            _collect_target_var_names(stmt.target, self.rebound_vars)
            if isinstance(stmt.target, (ast.Subscript, ast.Attribute)):
                self.scan_expr(stmt.target, direct_return_var=None)
            self._record_escape_edges((stmt.target,), stmt.value, stmt.lineno)
            ret_var = _target_name(stmt.target)
            if ret_var:
                refs, _ = extract_type_refs(
                    stmt.annotation,
                    import_map=self.import_map,
                    local_types=self.local_types,
                    typevar_names=self.typevar_names,
                    self_class_qname=self.enclosing_class_qname,
                )
                for ref in refs:
                    self.assignments.append(FlowEdge(ref, ret_var, stmt.lineno))
                if (
                    "." not in ret_var
                    and len(refs) == 1
                    and is_direct_type_annotation(stmt.annotation)
                ):
                    self.var_types[ret_var] = refs[0]
                self._finalize_target_assign(ret_var, stmt.value, stmt.lineno, stmt.annotation)
            self.scan_expr(stmt.value, direct_return_var=ret_var)
            return
        if isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Subscript):
                self._record_subscript_access(stmt.target, access_kind="read")
                self._record_subscript_access(stmt.target, access_kind="write")
                self.scan_expr(stmt.target.value, direct_return_var=None)
                self.scan_expr(stmt.target.slice, direct_return_var=None)
            else:
                self.scan_expr(stmt.target, direct_return_var=None)
            self.scan_expr(stmt.value, direct_return_var=None)
            return
        if isinstance(stmt, ast.Delete):
            for t in stmt.targets:
                self.scan_expr(t, direct_return_var=None)
            return
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                self._record_escape_edges((), stmt.value, stmt.lineno, is_ret=True)
                if (rv := _return_carrier_var(stmt.value)) is not None:
                    self.assignments.append(FlowEdge(rv, "<return>", stmt.lineno))
                elif isinstance(stmt.value, ast.Tuple):
                    for elt in stmt.value.elts:
                        if (rv := _return_carrier_var(elt)) is not None:
                            self.assignments.append(FlowEdge(rv, "<return>", stmt.lineno))
                elif isinstance(stmt.value, ast.Dict):
                    self._record_value_assign("<return>", stmt.value, stmt.lineno)
                self.scan_expr(stmt.value, direct_return_var="<return>")
            return
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                ret_var: str | None = None
                if item.optional_vars is not None:
                    _collect_target_var_names(item.optional_vars, self.local_vars)
                    if isinstance(item.optional_vars, ast.Name) and item.optional_vars.id != "_":
                        ret_var = item.optional_vars.id
                    else:
                        self.scan_expr(item.optional_vars, direct_return_var=None)
                if ret_var is not None:
                    self._record_value_assign(ret_var, item.context_expr, stmt.lineno)
                self.scan_expr(item.context_expr, direct_return_var=ret_var)
            for body_stmt in stmt.body:
                self.visit_stmt(body_stmt)
            return
        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            _collect_target_var_names(stmt.target, self.local_vars)
            self.assignments.extend(
                extract_iter_edges(
                    stmt.iter, stmt.target, stmt.lineno, is_trackable_head=self._is_trackable_var
                )
            )
        elif isinstance(stmt, ast.ExceptHandler) and stmt.name:
            self.local_vars.add(stmt.name)
        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, ast.expr):
                self.scan_expr(child, direct_return_var=None)
            else:
                self.visit_stmt(child)

    def _record_subscript_access(self, expr: ast.Subscript, *, access_kind: AccessKind) -> None:
        if (var_name := _target_name(expr.value)) is None:
            return
        head = var_name.split(".", 1)[0]
        tail = var_name.rsplit(".", 1)[-1]
        if (
            var_name in BUILTIN_OR_LITERAL_NAMES
            or var_name in self.local_types
            or var_name in self.local_funcs
            or var_name in self.import_map
            or (head in self.import_map and tail in BUILTIN_OR_LITERAL_NAMES)
        ):
            return
        hint = self.carrier_hints.get(var_name, "unknown")
        if isinstance(expr.slice, ast.Constant) and isinstance(expr.slice.value, str):
            self._add_key_access(
                var_name,
                (expr.slice.value,),
                expr.lineno,
                access_kind=access_kind,
                carrier_kind=hint,
            )
        elif not is_static_index_slice(expr.slice):
            self._add_key_access(
                var_name,
                (),
                expr.lineno,
                access_kind=access_kind,
                has_dynamic_key=True,
                carrier_kind=hint,
            )

    def scan_expr(
        self, expr: ast.AST, *, direct_return_var: str | None, in_serial_root: bool = False
    ) -> None:
        if isinstance(expr, ast.Call):
            callee = self.resolve_callee(expr.func)
            data_roots = serialization_sink_data_roots(expr, callee)
            pass_serial = in_serial_root and is_serial_passthrough_call(expr)
            in_serial_ret = (
                in_serial_root and direct_return_var is None and not pass_serial and not data_roots
            )
            self._record_call(expr, direct_return_var, in_serial_ret=in_serial_ret)
            root_ids = {id(n) for n in data_roots}
            if isinstance(expr.func, ast.Attribute):
                self.scan_expr(expr.func.value, direct_return_var=None)
            elif not isinstance(expr.func, ast.Name):
                self.scan_expr(expr.func, direct_return_var=None)
            is_fmt_map = isinstance(expr.func, ast.Attribute) and expr.func.attr == "format_map"
            for idx, arg in enumerate(expr.args):
                c_ser = (
                    id(arg) in root_ids
                    or (is_fmt_map and idx == 0)
                    or (pass_serial and not (callee.split(".")[-1] == "cast" and idx == 0))
                )
                self.scan_expr(arg, direct_return_var=None, in_serial_root=c_ser)
            for kw in expr.keywords:
                c_ser = id(kw.value) in root_ids or pass_serial or kw.arg is None
                self.scan_expr(kw.value, direct_return_var=None, in_serial_root=c_ser)
            return
        if isinstance(expr, ast.BinOp) and is_mod_format_binop(expr):
            mv = extract_mod_format_var(expr, is_trackable_ref=self._is_trackable_ref)
            if mv is not None:
                self._add_key_access(mv, (), expr.lineno, access_kind="read", has_dynamic_key=True)
            self.scan_expr(
                expr.left,
                direct_return_var=None,
                in_serial_root=serial_child_context(expr, expr.left, in_serial_root=in_serial_root),
            )
            right_ser = in_serial_root or not isinstance(expr.right, (ast.Constant, ast.Tuple))
            self.scan_expr(expr.right, direct_return_var=None, in_serial_root=right_ser)
            return
        if (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and not (expr.attr.startswith("__") and expr.attr.endswith("__"))
            and self._is_trackable_var(expr.value.id)
        ):
            mode: AttrAccessMode = (
                "mutate" if isinstance(expr.ctx, (ast.Store, ast.Del)) else "read"
            )
            self.attr_accesses.append(AttrAccessFact(expr.value.id, expr.attr, mode, expr.lineno))
            return
        if isinstance(expr, ast.Subscript):
            ak: AccessKind = "write" if isinstance(expr.ctx, (ast.Store, ast.Del)) else "read"
            self._record_subscript_access(expr, access_kind=ak)
        elif isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for comp in expr.generators:
                _collect_target_var_names(comp.target, self.local_vars)
                self.assignments.extend(
                    extract_iter_edges(
                        comp.iter,
                        comp.target,
                        getattr(comp.target, "lineno", expr.lineno),
                        is_trackable_head=self._is_trackable_var,
                    )
                )
        elif isinstance(expr, ast.NamedExpr):
            _collect_target_var_names(expr.target, self.local_vars)
        for child in ast.iter_child_nodes(expr):
            keep = serial_child_context(expr, child, in_serial_root=in_serial_root)
            self.scan_expr(child, direct_return_var=None, in_serial_root=keep)


def extract_function_fact(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    qualified_name: str,
    import_map: dict[str, str],
    local_types: dict[str, str],
    local_funcs: dict[str, str],
    typevar_names: frozenset[str],
    enclosing_class_qname: str | None,
    anchor_refs: tuple[AnchorFact, ...] | None = None,
) -> FunctionFact:
    """Extract parameter/return refs, field ops, anchors, and carrier flows for one function."""

    local_tvs = set(typevar_names)
    for tp in getattr(fn_node, "type_params", ()):
        if hasattr(tp, "name"):
            local_tvs.add(tp.name)
    tv_frozen = frozenset(local_tvs)

    carrier_hints: dict[str, CarrierKind] = {}
    var_types: dict[str, str] = {}
    params: list[ParamFact] = []
    local_vars: set[str] = set()
    all_args = [*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs]
    if fn_node.args.vararg:
        all_args.append(fn_node.args.vararg)
    if fn_node.args.kwarg:
        all_args.append(fn_node.args.kwarg)

    for arg in all_args:
        local_vars.add(arg.arg)
        if arg.arg in {"self", "cls"} and enclosing_class_qname and arg.annotation is None:
            params.append(ParamFact(arg.arg, (enclosing_class_qname,), False))
            continue
        refs, is_gen = extract_type_refs(
            arg.annotation,
            import_map=import_map,
            local_types=local_types,
            typevar_names=tv_frozen,
            self_class_qname=enclosing_class_qname,
        )
        params.append(ParamFact(arg.arg, refs, is_gen))
        if len(refs) == 1 and is_direct_type_annotation(arg.annotation):
            var_types[arg.arg] = refs[0]
        if (hint := infer_carrier_hint(arg.annotation)) is not None:
            carrier_hints[arg.arg] = hint

    return_refs, _ = extract_type_refs(
        fn_node.returns,
        import_map=import_map,
        local_types=local_types,
        typevar_names=tv_frozen,
        self_class_qname=enclosing_class_qname,
    )
    clean_name = fn_node.name.lstrip("_")
    ctor_for: str | None = None
    if not is_serialization_method_name(fn_node.name) and clean_name.startswith(
        _CONSTRUCTOR_PREFIXES
    ):
        if fn_node.returns is not None:
            ctor_for = return_refs[0] if return_refs else None
        elif enclosing_class_qname is not None and is_classmethod_or_staticmethod(fn_node):
            ctor_for = enclosing_class_qname

    in_serial = enclosing_class_qname is not None and is_serialization_method_name(fn_node.name)
    kwarg_name = fn_node.args.kwarg.arg if fn_node.args.kwarg is not None else None
    scanner = _FunctionBodyScanner(
        import_map=import_map,
        local_types=local_types,
        local_funcs=local_funcs,
        typevar_names=tv_frozen,
        enclosing_class_qname=enclosing_class_qname,
        carrier_hints=carrier_hints,
        local_vars=local_vars,
        in_serialization_method=in_serial,
        var_types=var_types,
        kwarg_param_name=kwarg_name,
    )
    for body_stmt in fn_node.body:
        scanner.visit_stmt(body_stmt)

    outer_visible = frozenset(scanner.local_vars)

    def _scan_closure(
        nested_fn: ast.FunctionDef | ast.AsyncFunctionDef,
        shadowed: frozenset[str],
        own_bound: set[str],
    ) -> tuple[list[KeyAccessFact], list[AttrAccessFact], list[str]]:
        inner = _FunctionBodyScanner(
            import_map=import_map,
            local_types=local_types,
            local_funcs=local_funcs,
            typevar_names=tv_frozen,
            enclosing_class_qname=enclosing_class_qname,
            carrier_hints={k: v for k, v in scanner.carrier_hints.items() if k not in shadowed},
            local_vars=set(outer_visible - shadowed) | own_bound,
            in_serialization_method=in_serial,
            var_types={k: v for k, v in scanner.var_types.items() if k not in shadowed},
            kwarg_param_name=kwarg_name if kwarg_name not in shadowed else None,
        )
        for nested_stmt in nested_fn.body:
            inner.visit_stmt(nested_stmt)
        return inner.key_accesses, inner.attr_accesses, inner.serialized_vars

    c_keys, c_attrs, c_ser = collect_closure_free_var_facts(
        fn_node, outer_visible=outer_visible, scan_closure=_scan_closure
    )
    seen_keys, seen_attrs = set(scanner.key_accesses), set(scanner.attr_accesses)
    for ka in c_keys:
        if ka not in seen_keys:
            seen_keys.add(ka)
            scanner.key_accesses.append(ka)
    for aa in c_attrs:
        if aa not in seen_attrs:
            seen_attrs.add(aa)
            scanner.attr_accesses.append(aa)
    for sv in c_ser:
        scanner._add_serialized_var(sv)

    resolved_anchors = (
        anchor_refs
        if anchor_refs is not None
        else tuple(extract_anchors(fn_node, skip_nested_defs=True, import_map=import_map))
    )

    return FunctionFact(
        qualified_name=qualified_name,
        name=fn_node.name,
        line=fn_node.lineno,
        is_constructor_for=ctor_for,
        params=tuple(params),
        return_type_refs=return_refs,
        assignments=tuple(scanner.assignments),
        calls=tuple(scanner.calls),
        key_accesses=tuple(scanner.key_accesses),
        renames=tuple(scanner.renames),
        roundtrips=tuple(scanner.roundtrips),
        attr_accesses=tuple(scanner.attr_accesses),
        field_mappings=tuple(scanner.field_mappings),
        anchor_refs=resolved_anchors,
        serialized_vars=tuple(scanner.serialized_vars),
    )
