"""Python AST extraction of module entrypoints and configuration ingress sites."""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from codespine.ir import (
    ConfigReadFact,
    ConfigSourceKind,
    DynamicImportFact,
    EntrypointFact,
    TypeRole,
)
from codespine.parsers._python_types import (
    decorator_tails,
    dotted_name,
    is_serialization_method_name,
)

HANDLER_DECORATOR_TAILS: frozenset[str] = frozenset(
    {
        "get",
        "post",
        "put",
        "delete",
        "patch",
        "route",
        "api_route",
        "websocket",
        "command",
        "task",
        "shared_task",
        "periodic_task",
        "cron",
        "dag",
    }
)

_CONFIG_PATH_RE = re.compile(
    r"^(?:[A-Za-z0-9_./-]+\.(?:ya?ml|json|toml|ini|cfg|conf|env)"
    r"|(?:[A-Za-z0-9_.-]+/)*\.env(?:\.[A-Za-z0-9_.-]+)?)$"
)
_CONFIG_FILE_LOADERS: frozenset[tuple[str, str]] = frozenset(
    {
        ("tomllib", "load"),
        ("tomllib", "loads"),
        ("tomli", "load"),
        ("tomli", "loads"),
        ("yaml", "safe_load"),
        ("yaml", "load"),
        ("yaml", "full_load"),
        ("json", "load"),
        ("json", "loads"),
    }
)
_DOTENV_NAMES: frozenset[str] = frozenset({"load_dotenv", "dotenv_values"})
_CLICK_TYPER_CONFIG_CALLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("click", "option"),
        ("click", "argument"),
        ("typer", "Option"),
        ("typer", "Argument"),
    }
)
_SIMPLE_CAST_NAMES: frozenset[str] = frozenset({"str", "int", "float", "bool", "Path"})
_CONFIGPARSER_CLASSES: frozenset[str] = frozenset(
    {"ConfigParser", "RawConfigParser", "SafeConfigParser"}
)


@dataclass(slots=True)
class _ScanCtx:
    scope_prefix: str
    enclosing_symbol: str
    enclosing_class_qname: str | None = None
    in_serial: bool = False
    path_vars: dict[str, str] = field(default_factory=dict)
    configparser_vars: set[str] = field(default_factory=set)
    with_anchor: str | None = None
    allow_handler_ep: bool = False

    def child(
        self,
        *,
        scope_prefix: str | None = None,
        enclosing_symbol: str | None = None,
        enclosing_class_qname: str | None = None,
        in_serial: bool | None = None,
        with_anchor: str | None = None,
        allow_handler_ep: bool = False,
        isolate_locals: bool = False,
    ) -> _ScanCtx:
        return _ScanCtx(
            scope_prefix=scope_prefix if scope_prefix is not None else self.scope_prefix,
            enclosing_symbol=(
                enclosing_symbol if enclosing_symbol is not None else self.enclosing_symbol
            ),
            enclosing_class_qname=(
                enclosing_class_qname
                if enclosing_class_qname is not None
                else self.enclosing_class_qname
            ),
            in_serial=self.in_serial if in_serial is None else in_serial,
            path_vars=dict(self.path_vars) if isolate_locals else self.path_vars,
            configparser_vars=(
                set(self.configparser_vars) if isolate_locals else self.configparser_vars
            ),
            with_anchor=with_anchor,
            allow_handler_ep=allow_handler_ep,
        )


def _is_main_guard_test(test: ast.AST) -> bool:
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    if isinstance(left, ast.Name) and left.id == "__name__":
        return isinstance(right, ast.Constant) and right.value == "__main__"
    if isinstance(right, ast.Name) and right.id == "__name__":
        return isinstance(left, ast.Constant) and left.value == "__main__"
    return False


def _collect_main_guard_target(stmts: list[ast.stmt], local_funcs: Mapping[str, str]) -> str:
    called_locals: set[str] = set()

    def _walk_stmt(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, ast.Call):
            callee = dotted_name(node.func)
            if callee and "." not in callee and callee in local_funcs:
                called_locals.add(callee)
        for child in ast.iter_child_nodes(node):
            _walk_stmt(child)

    for stmt in stmts:
        _walk_stmt(stmt)
    return next(iter(called_locals)) if len(called_locals) == 1 else "<module>"


def collect_main_guard_synthetic(
    tree: ast.Module,
    *,
    module_id: str,
    file_path: Path,
    local_funcs: Mapping[str, str],
) -> tuple[EntrypointFact | None, ast.FunctionDef | None]:
    """Extract `if __name__ == "__main__":` entrypoint and synthetic call-flow function."""

    guard_stmts: list[ast.stmt] = []
    first_line: int | None = None
    first_col = 0
    for stmt in tree.body:
        if isinstance(stmt, ast.If) and _is_main_guard_test(stmt.test):
            if first_line is None:
                first_line = stmt.lineno
                first_col = stmt.col_offset
            guard_stmts.extend(stmt.body)

    if first_line is None or not guard_stmts:
        return None, None

    ep = EntrypointFact(
        entrypoint_id=f"main_guard:{module_id}",
        name=module_id,
        kind="main_guard",
        module_id=module_id,
        symbol=_collect_main_guard_target(guard_stmts, local_funcs),
        file_path=str(file_path),
        line=first_line,
    )
    synth_fn = ast.FunctionDef(
        name="__main_guard__",
        args=ast.arguments(
            posonlyargs=[],
            args=[],
            vararg=None,
            kwonlyargs=[],
            kw_defaults=[],
            kwarg=None,
            defaults=[],
        ),
        body=guard_stmts,
        decorator_list=[],
        returns=None,
        type_params=[],
        lineno=first_line,
        col_offset=first_col,
    )
    return ep, synth_fn


def _literal_repr(expr: ast.AST) -> str | None:
    try:
        value: object = ast.literal_eval(expr)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return repr(value)
    return None


def _extract_str_constant(expr: ast.AST | None) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        val = expr.value.strip()
        return val if val else None
    return None


def _extract_config_path_from_expr(expr: ast.AST, path_vars: Mapping[str, str]) -> str | None:
    if isinstance(expr, ast.Name) and expr.id in path_vars:
        return path_vars[expr.id]
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        val = expr.value.strip()
        if len(val) <= 200 and "\n" not in val and _CONFIG_PATH_RE.match(val):
            return val
        return None
    for child in ast.iter_child_nodes(expr):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if (found := _extract_config_path_from_expr(child, path_vars)) is not None:
            return found
    return None


_COMPOUND_BLOCK_FIELDS: frozenset[str] = frozenset(
    {"body", "orelse", "finalbody", "handlers", "cases"}
)


def _extract_stmt_header_anchor(stmt: ast.stmt, path_vars: Mapping[str, str]) -> str | None:
    for field_name, child in ast.iter_fields(stmt):
        if field_name in _COMPOUND_BLOCK_FIELDS:
            continue
        if isinstance(child, list):
            for elt in child:
                if isinstance(elt, ast.AST) and (
                    found := _extract_config_path_from_expr(elt, path_vars)
                ):
                    return found
        elif isinstance(child, ast.AST) and (
            found := _extract_config_path_from_expr(child, path_vars)
        ):
            return found
    return None


def _is_os_environ(node: ast.AST, import_map: Mapping[str, str]) -> bool:
    if dotted_name(node) == "os.environ":
        return True
    if isinstance(node, ast.Name) and import_map.get(node.id) in {"os.environ", "os"}:
        return node.id == "environ" or import_map.get(node.id) == "os.environ"
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and import_map.get(node.value.id) == "os"
    )


def _resolve_import_head(raw: str, import_map: Mapping[str, str]) -> str:
    head, sep, tail = raw.partition(".")
    if head in import_map:
        mapped = import_map[head]
        return f"{mapped}.{tail}" if sep else mapped
    return raw


def _extract_env_call(
    call: ast.Call,
    import_map: Mapping[str, str],
) -> tuple[str, bool, str | None] | None:
    raw = dotted_name(call.func)
    if not raw:
        return None
    resolved = _resolve_import_head(raw, import_map)
    is_getenv = raw == "getenv" or resolved == "os.getenv"
    is_environ_method = (
        isinstance(call.func, ast.Attribute)
        and call.func.attr in {"get", "setdefault"}
        and _is_os_environ(call.func.value, import_map)
    )
    if not (is_getenv or is_environ_method):
        return None

    key_expr = (
        call.args[0]
        if call.args
        else next((kw.value for kw in call.keywords if kw.arg == "key"), None)
    )
    key = _extract_str_constant(key_expr) or "<dynamic_env>"
    default_expr = (
        call.args[1]
        if len(call.args) >= 2
        else next((kw.value for kw in call.keywords if kw.arg == "default"), None)
    )
    if default_expr is None:
        return key, False, None
    return key, True, _literal_repr(default_expr)


def _match_config_file_call(
    call: ast.Call,
    *,
    import_map: Mapping[str, str],
    ctx: _ScanCtx,
    stmt_anchor: str | None,
) -> str | None:
    raw = dotted_name(call.func)
    if not raw:
        return None
    resolved = _resolve_import_head(raw, import_map)
    parts = resolved.split(".")
    tail = parts[-1]
    mod_head = parts[0] if len(parts) >= 2 else ""
    call_anchor = _extract_config_path_from_expr(call, ctx.path_vars) or stmt_anchor

    if (mod_head, tail) in _CONFIG_FILE_LOADERS:
        # Without a resolvable path anchor the loader name is not a configuration key.
        return call_anchor

    if tail in _DOTENV_NAMES and (len(parts) == 1 or "dotenv" in mod_head):
        return call_anchor

    if isinstance(call.func, ast.Attribute) and call.func.attr == "read":
        recv = call.func.value
        if isinstance(recv, ast.Name) and recv.id in ctx.configparser_vars:
            return call_anchor
        if isinstance(recv, ast.Call):
            ctor_raw = _resolve_import_head(dotted_name(recv.func) or "", import_map)
            if ctor_raw.split(".")[-1] in _CONFIGPARSER_CLASSES:
                return call_anchor
    return None


def _match_cli_args_call(call: ast.Call, import_map: Mapping[str, str]) -> str | None:
    raw = dotted_name(call.func)
    if not raw:
        return None
    resolved = _resolve_import_head(raw, import_map)
    parts = resolved.split(".")
    tail = parts[-1]
    if tail == "ArgumentParser" and (
        resolved == "argparse.ArgumentParser" or raw == "ArgumentParser"
    ):
        return "argparse.ArgumentParser"
    if len(parts) >= 2 and (parts[-2], tail) in _CLICK_TYPER_CONFIG_CALLS:
        first_str = _extract_str_constant(call.args[0]) if call.args else None
        return first_str or f"{parts[-2]}.{tail}"
    return None


def _direct_cast_target(expr: ast.AST, target_var: str | None) -> str | None:
    if target_var is not None and isinstance(
        expr, (ast.Call, ast.Subscript, ast.Attribute, ast.BoolOp)
    ):
        return target_var
    return None


def _is_direct_wrapper_call(call: ast.Call) -> bool:
    raw = dotted_name(call.func) or ""
    return raw.split(".")[-1] in _SIMPLE_CAST_NAMES and len(call.args) == 1


def _match_dynamic_import_call(
    node: ast.Call,
    *,
    import_map: Mapping[str, str],
    module_id: str,
    package_id: str,
) -> DynamicImportFact | None:
    raw = dotted_name(node.func)
    if not raw:
        return None
    resolved = _resolve_import_head(raw, import_map)
    tail = resolved.split(".")[-1]
    if tail == "import_module" and (resolved == "importlib.import_module" or raw == tail):
        is_literal, target = _literal_module_target(
            node, module_id=module_id, package_id=package_id
        )
        return DynamicImportFact("import_module", target if is_literal else None, node.lineno)
    if raw == "__import__":
        is_literal, target = _literal_module_target(
            node, module_id=module_id, package_id=package_id
        )
        return DynamicImportFact("__import__", target if is_literal else None, node.lineno)
    if tail == "spec_from_file_location":
        return DynamicImportFact("spec_from_file_location", None, node.lineno)
    return None


def extract_module_entrypoints_and_configs(
    tree: ast.Module,
    *,
    file_path: Path,
    module_id: str,
    exported_symbols: tuple[str, ...],
    import_map: Mapping[str, str],
    type_roles: Mapping[str, TypeRole],
    main_guard_ep: EntrypointFact | None,
    package_id: str = "",
) -> tuple[tuple[EntrypointFact, ...], tuple[ConfigReadFact, ...], tuple[DynamicImportFact, ...]]:
    """Extract EntrypointFacts, ConfigReadFacts, and DynamicImportFacts in one AST pass."""

    entrypoints: dict[str, EntrypointFact] = {}
    if file_path.name == "__main__.py":
        ep_id = f"module_main:{module_id}"
        entrypoints[ep_id] = EntrypointFact(
            ep_id, module_id, "module_main", module_id, "<module>", str(file_path), 1
        )
    if main_guard_ep is not None:
        entrypoints[main_guard_ep.entrypoint_id] = main_guard_ep
    if (
        file_path.name == "__init__.py"
        and module_id != "__init__"
        and exported_symbols
        and all(seg and not seg.startswith("_") for seg in module_id.split("."))
    ):
        ep_id = f"public_export:{module_id}"
        entrypoints[ep_id] = EntrypointFact(
            ep_id, module_id, "public_export", module_id, "__all__", str(file_path), 1
        )

    config_reads: list[ConfigReadFact] = []
    seen_reads: set[tuple[ConfigSourceKind, str, bool, str | None, str, str | None, int]] = set()
    dyn_imports: dict[tuple[str, str | None, int], DynamicImportFact] = {}

    def _add_read(
        kind: ConfigSourceKind,
        key: str,
        line: int,
        ctx: _ScanCtx,
        *,
        has_default: bool = False,
        default_repr: str | None = None,
        target_var: str | None = None,
        enclosing_override: str | None = None,
    ) -> None:
        enc = enclosing_override or ctx.enclosing_symbol
        sig = (kind, key, has_default, default_repr, enc, target_var, line)
        if sig not in seen_reads:
            seen_reads.add(sig)
            config_reads.append(
                ConfigReadFact(kind, key, has_default, default_repr, enc, target_var, line)
            )

    def _scan_expr(
        expr: ast.AST,
        ctx: _ScanCtx,
        *,
        target_var: str | None = None,
        stmt_anchor: str | None = None,
    ) -> None:
        if isinstance(expr, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(expr, ast.Subscript) and isinstance(expr.ctx, ast.Load):
            if _is_os_environ(expr.value, import_map):
                key = _extract_str_constant(expr.slice) or "<dynamic_env>"
                _add_read("env_var", key, expr.lineno, ctx, target_var=target_var)
        elif isinstance(expr, ast.Attribute):
            raw = dotted_name(expr)
            if raw and _resolve_import_head(raw, import_map) == "sys.argv":
                _add_read("cli_args", "sys.argv", expr.lineno, ctx, target_var=target_var)
                return
        elif isinstance(expr, ast.Call):
            if (
                dyn_hit := _match_dynamic_import_call(
                    expr, import_map=import_map, module_id=module_id, package_id=package_id
                )
            ) is not None:
                dyn_imports[(dyn_hit.call, dyn_hit.target, dyn_hit.line)] = dyn_hit
            if (env_hit := _extract_env_call(expr, import_map)) is not None:
                key, has_def, def_repr = env_hit
                _add_read(
                    "env_var",
                    key,
                    expr.lineno,
                    ctx,
                    has_default=has_def,
                    default_repr=def_repr,
                    target_var=target_var,
                )
            elif (
                not ctx.in_serial
                and (
                    cfg_key := _match_config_file_call(
                        expr, import_map=import_map, ctx=ctx, stmt_anchor=stmt_anchor
                    )
                )
                is not None
            ):
                _add_read("config_file", cfg_key, expr.lineno, ctx, target_var=target_var)
            elif (cli_key := _match_cli_args_call(expr, import_map)) is not None:
                _add_read("cli_args", cli_key, expr.lineno, ctx, target_var=target_var)

            child_target = target_var if _is_direct_wrapper_call(expr) else None
            _scan_expr(expr.func, ctx, stmt_anchor=stmt_anchor)
            for arg in expr.args:
                _scan_expr(arg, ctx, target_var=child_target, stmt_anchor=stmt_anchor)
            for kw in expr.keywords:
                _scan_expr(kw.value, ctx, stmt_anchor=stmt_anchor)
            return
        elif isinstance(expr, ast.BoolOp):
            for val in expr.values:
                _scan_expr(val, ctx, target_var=target_var, stmt_anchor=stmt_anchor)
            return

        for child in ast.iter_child_nodes(expr):
            _scan_expr(child, ctx, stmt_anchor=stmt_anchor)

    def _scan_stmts(stmts: list[ast.stmt], ctx: _ScanCtx) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.ClassDef):
                cls_qname = f"{ctx.scope_prefix}.{stmt.name}"
                for dec in stmt.decorator_list:
                    _scan_expr(dec, ctx)
                for base in stmt.bases:
                    _scan_expr(base, ctx)
                for kw in stmt.keywords:
                    _scan_expr(kw.value, ctx)
                base_tails = {
                    name.split(".")[-1] for b in stmt.bases if (name := dotted_name(b)) is not None
                }
                if "BaseSettings" in base_tails:
                    _add_read(
                        "settings_class",
                        stmt.name,
                        stmt.lineno,
                        ctx,
                        enclosing_override=cls_qname,
                    )
                _scan_stmts(
                    stmt.body,
                    ctx.child(
                        scope_prefix=cls_qname,
                        enclosing_symbol=cls_qname,
                        enclosing_class_qname=cls_qname,
                        in_serial=False,
                        allow_handler_ep=(type_roles.get(cls_qname) != "data"),
                        isolate_locals=True,
                    ),
                )
                continue

            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_qname = f"{ctx.scope_prefix}.{stmt.name}"
                if ctx.allow_handler_ep and (
                    decorator_tails(stmt.decorator_list) & HANDLER_DECORATOR_TAILS
                ):
                    ep_id = f"handler_decorator:{fn_qname}"
                    rel_sym = fn_qname.removeprefix(f"{module_id}.")
                    entrypoints[ep_id] = EntrypointFact(
                        ep_id,
                        rel_sym,
                        "handler_decorator",
                        module_id,
                        rel_sym,
                        str(file_path),
                        stmt.lineno,
                    )
                fn_ctx = ctx.child(
                    scope_prefix=fn_qname,
                    enclosing_symbol=fn_qname,
                    in_serial=(
                        ctx.enclosing_class_qname is not None
                        and is_serialization_method_name(stmt.name)
                    ),
                    isolate_locals=True,
                )
                for dec in stmt.decorator_list:
                    _scan_expr(dec, fn_ctx)
                for default_expr in [*stmt.args.defaults, *stmt.args.kw_defaults]:
                    if default_expr is not None:
                        _scan_expr(default_expr, fn_ctx)
                _scan_stmts(stmt.body, fn_ctx)
                continue

            if (
                ctx.enclosing_symbol == "<module>"
                and isinstance(stmt, ast.If)
                and _is_main_guard_test(stmt.test)
            ):
                _scan_stmts(
                    stmt.body,
                    ctx.child(
                        enclosing_symbol=f"{module_id}.__main_guard__",
                        with_anchor=ctx.with_anchor,
                        isolate_locals=True,
                    ),
                )
                _scan_stmts(stmt.orelse, ctx.child(with_anchor=ctx.with_anchor))
                continue

            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
            ):
                var_name = stmt.targets[0].id
                if (pv := _extract_config_path_from_expr(stmt.value, ctx.path_vars)) is not None:
                    ctx.path_vars[var_name] = pv
                if isinstance(stmt.value, ast.Call):
                    ctor = _resolve_import_head(dotted_name(stmt.value.func) or "", import_map)
                    if ctor.split(".")[-1] in _CONFIGPARSER_CLASSES:
                        ctx.configparser_vars.add(var_name)
                anchor = (
                    _extract_config_path_from_expr(stmt.value, ctx.path_vars) or ctx.with_anchor
                )
                _scan_expr(
                    stmt.value,
                    ctx,
                    target_var=_direct_cast_target(stmt.value, var_name),
                    stmt_anchor=anchor,
                )
                continue

            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
                var_name = stmt.target.id
                if (pv := _extract_config_path_from_expr(stmt.value, ctx.path_vars)) is not None:
                    ctx.path_vars[var_name] = pv
                anchor = (
                    _extract_config_path_from_expr(stmt.value, ctx.path_vars) or ctx.with_anchor
                )
                _scan_expr(
                    stmt.value,
                    ctx,
                    target_var=_direct_cast_target(stmt.value, var_name),
                    stmt_anchor=anchor,
                )
                continue

            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                item_anchor = ctx.with_anchor
                for item in stmt.items:
                    if (
                        found := _extract_config_path_from_expr(item.context_expr, ctx.path_vars)
                    ) is not None:
                        item_anchor = found
                    opt_var = (
                        item.optional_vars.id if isinstance(item.optional_vars, ast.Name) else None
                    )
                    _scan_expr(item.context_expr, ctx, target_var=opt_var, stmt_anchor=item_anchor)
                _scan_stmts(stmt.body, ctx.child(with_anchor=item_anchor))
                continue

            if isinstance(stmt, ast.Match):
                _scan_expr(stmt.subject, ctx)
                for case in stmt.cases:
                    if case.guard is not None:
                        _scan_expr(case.guard, ctx)
                    _scan_stmts(case.body, ctx.child(with_anchor=ctx.with_anchor))
                continue

            anchor = _extract_stmt_header_anchor(stmt, ctx.path_vars) or ctx.with_anchor
            for field_name, child in ast.iter_fields(stmt):
                if field_name in {"body", "orelse", "finalbody", "handlers", "cases"}:
                    continue
                if isinstance(child, list):
                    for elt in child:
                        if isinstance(elt, ast.AST):
                            _scan_expr(elt, ctx, stmt_anchor=anchor)
                elif isinstance(child, ast.AST):
                    _scan_expr(child, ctx, stmt_anchor=anchor)
            for attr in ("body", "orelse", "finalbody"):
                if isinstance(sub := getattr(stmt, attr, None), list) and sub:
                    _scan_stmts(sub, ctx.child(with_anchor=ctx.with_anchor))
            if isinstance(stmt, (ast.Try, ast.TryStar)):
                for handler in stmt.handlers:
                    if handler.type is not None:
                        _scan_expr(handler.type, ctx)
                    _scan_stmts(handler.body, ctx.child(with_anchor=ctx.with_anchor))

    _scan_stmts(
        tree.body,
        _ScanCtx(scope_prefix=module_id, enclosing_symbol="<module>", allow_handler_ep=True),
    )

    sorted_eps = tuple(
        sorted(
            entrypoints.values(),
            key=lambda ep: (ep.entrypoint_id, ep.module_id, ep.line, ep.symbol),
        )
    )
    sorted_reads = tuple(
        sorted(
            config_reads,
            key=lambda cr: (cr.line, cr.source_kind, cr.key, cr.enclosing_symbol),
        )
    )
    sorted_dyn = tuple(
        dyn_imports[key] for key in sorted(dyn_imports, key=lambda k: (k[2], k[0], k[1] or ""))
    )
    return sorted_eps, sorted_reads, sorted_dyn


def _literal_module_target(
    call: ast.Call, *, module_id: str, package_id: str
) -> tuple[bool, str | None]:
    """Return `(is_literal, absolute_module)` for `import_module`/`__import__` arguments."""

    name_expr = (
        call.args[0]
        if call.args
        else next((kw.value for kw in call.keywords if kw.arg == "name"), None)
    )
    raw = _extract_str_constant(name_expr)
    if raw is None:
        return False, None
    if not raw.startswith("."):
        return True, raw
    pkg_expr = (
        call.args[1]
        if len(call.args) >= 2
        else next((kw.value for kw in call.keywords if kw.arg == "package"), None)
    )
    anchor = _extract_str_constant(pkg_expr)
    if isinstance(pkg_expr, ast.Name) and pkg_expr.id in {"__name__", "__package__"}:
        anchor = module_id if pkg_expr.id == "__name__" else package_id
    if not anchor:
        return False, None
    level = len(raw) - len(raw.lstrip("."))
    base = anchor.split(".")
    base = base[: len(base) - (level - 1)] if level - 1 < len(base) else []
    rest = raw.lstrip(".")
    return True, ".".join([*base, rest] if rest else base) or None


def extract_dynamic_imports(
    tree: ast.Module,
    *,
    import_map: Mapping[str, str],
    module_id: str,
    package_id: str,
) -> tuple[DynamicImportFact, ...]:
    """Extract literal and computed `import_module` / `__import__` / spec-loader call sites."""

    found: dict[tuple[str, str | None, int], DynamicImportFact] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (
            fact := _match_dynamic_import_call(
                node, import_map=import_map, module_id=module_id, package_id=package_id
            )
        ):
            found[(fact.call, fact.target, fact.line)] = fact
    return tuple(found[key] for key in sorted(found, key=lambda k: (k[2], k[0], k[1] or "")))
