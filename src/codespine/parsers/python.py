"""Static Python AST extractor producing language-agnostic CodeFacts (IR 1)."""

from __future__ import annotations

import ast
import keyword
import re
from collections.abc import Mapping
from pathlib import Path

from codespine.ir.boundary import BEHAVIOR_CLASS_SUFFIXES
from codespine.ir.facts import (
    FunctionFact,
    ImportFact,
    ModuleFacts,
    ParseError,
    TypeFact,
    TypeKind,
    TypeRole,
    assign_component_hierarchy,
    is_single_private,
)
from codespine.parsers._python_aliases import (
    extract_pydantic_field_aliases,
    is_pydantic_model_class,
    is_pydantic_model_config_stmt,
)
from codespine.parsers._python_body import extract_function_fact
from codespine.parsers._python_comments import extract_inline_suppressions
from codespine.parsers._python_entrypoints import (
    collect_main_guard_synthetic,
    extract_module_entrypoints_and_configs,
)
from codespine.parsers._python_module import (
    count_intra_file_type_refs,
    extract_exported_symbols,
)
from codespine.parsers._python_types import (
    collect_enum_names,
    collect_exception_names,
    decorator_tails,
    dotted_name,
    extract_class_bases,
    extract_module_anchors,
    extract_type_refs,
    has_data_model_marker,
    is_django_model_class,
    is_orm_model_class,
    is_serialization_method_name,
    is_sqlalchemy_declarative_base_call,
)

__all__ = ["PythonAstExtractor", "assign_component_hierarchy"]

_ABSTRACT_DECORATORS: frozenset[str] = frozenset(
    {"abstractmethod", "abstractproperty", "abstractclassmethod", "abstractstaticmethod"}
)
_SQLALCHEMY_BASE_NAMES: frozenset[str] = frozenset({"DeclarativeBase", "DeclarativeBaseNoMeta"})
_SQLALCHEMY_INTERNAL_ATTRS: frozenset[str] = frozenset({"metadata", "registry"})
_NESTED_ORM_META_NAMES: frozenset[str] = frozenset({"Meta", "Config"})


def _is_same_package(source_module: str, current_package_id: str) -> bool:
    if not source_module or source_module == current_package_id:
        return True
    parent, sep, _ = source_module.rpartition(".")
    return bool(sep and parent == current_package_id)


def _resolve_relative_module(package_id: str, level: int, module: str | None) -> str:
    pkg_parts = package_id.split(".") if package_id else []
    climb = max(0, level - 1)
    base_parts = pkg_parts[: len(pkg_parts) - climb] if climb < len(pkg_parts) else []
    if module:
        return ".".join([*base_parts, module]) if base_parts else module
    return ".".join(base_parts)


def _is_stub_body(stmts: list[ast.stmt]) -> bool:
    for stmt in stmts:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis or isinstance(stmt.value.value, str):
                continue
        if isinstance(stmt, ast.Raise) and stmt.exc is not None:
            exc_name = dotted_name(stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc)
            if exc_name and exc_name.split(".")[-1] == "NotImplementedError":
                continue
        return False
    return True


def _is_pure_abstract_abc(node: ast.ClassDef) -> bool:
    base_tails = {
        name.split(".")[-1] for base in node.bases if (name := dotted_name(base)) is not None
    }
    has_abc_meta = any(
        kw.arg == "metaclass" and (dotted_name(kw.value) or "").split(".")[-1] == "ABCMeta"
        for kw in node.keywords
    )
    if "ABC" not in base_tails and not has_abc_meta:
        return False

    methods = [
        stmt
        for stmt in node.body
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not (stmt.name.startswith("__") and stmt.name.endswith("__"))
    ]
    if not methods:
        return False
    for method in methods:
        decs = decorator_tails(method.decorator_list)
        if decs & _ABSTRACT_DECORATORS:
            continue
        if not _is_stub_body(method.body):
            return False
    return True


def _is_true_assignment(stmt: ast.stmt, name: str) -> bool:
    if isinstance(stmt, ast.Assign):
        return (
            isinstance(stmt.value, ast.Constant)
            and stmt.value.value is True
            and any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets)
        )
    if isinstance(stmt, ast.AnnAssign):
        return (
            isinstance(stmt.target, ast.Name)
            and stmt.target.id == name
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is True
        )
    return False


def _is_abstract_orm_base(node: ast.ClassDef, import_map: Mapping[str, str] | None) -> bool:
    if not is_orm_model_class(node, import_map):
        return False
    for stmt in node.body:
        if _is_true_assignment(stmt, "__abstract__"):
            return True
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            if any(_is_true_assignment(meta_stmt, "abstract") for meta_stmt in stmt.body):
                return True
    return False


def _is_sqlalchemy_direct_base(node: ast.ClassDef) -> bool:
    return any(
        (name := dotted_name(base)) is not None and name.split(".")[-1] in _SQLALCHEMY_BASE_NAMES
        for base in node.bases
    )


def _is_manager_call(value: ast.AST | None) -> bool:
    if not isinstance(value, ast.Call):
        return False
    raw = dotted_name(value.func)
    return bool(raw and raw.split(".")[-1].endswith("Manager"))


def _classify_class_kind(node: ast.ClassDef, import_map: Mapping[str, str]) -> TypeKind:
    if "dataclass" in decorator_tails(node.decorator_list):
        return "record"
    base_tails = {
        name.split(".")[-1] for base in node.bases if (name := dotted_name(base)) is not None
    }
    if "Protocol" in base_tails or _is_pure_abstract_abc(node):
        return "interface"
    if "TypedDict" in base_tails:
        return "mapping_schema"
    return "record" if has_data_model_marker(node, import_map) else "class"


def _self_attr_name(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return node.attr
    return None


def _type_param_names(node: ast.AST) -> frozenset[str]:
    return frozenset(
        tp.name
        for tp in getattr(node, "type_params", ())
        if hasattr(tp, "name") and isinstance(tp.name, str)
    )


def _extract_class_fields_and_props(
    node: ast.ClassDef,
    *,
    import_map: dict[str, str],
    local_types: dict[str, str],
    typevar_names: frozenset[str],
    self_class_qname: str,
    type_aliases: Mapping[str, tuple[ast.expr, frozenset[str]]] | None = None,
) -> tuple[tuple[str, ...], set[str], tuple[str, ...], dict[str, tuple[str, ...]]]:
    raw_fields: list[str] = []
    seen_raw: set[str] = set()
    prop_names: set[str] = set()
    public_props: list[str] = []
    serial_methods: list[str] = []
    field_type_refs: dict[str, tuple[str, ...]] = {}
    is_django = is_django_model_class(node, import_map)
    is_sa_base = _is_sqlalchemy_direct_base(node)

    def _add_raw(field_name: str) -> None:
        if field_name.startswith("__") and field_name.endswith("__"):
            return
        if field_name not in seen_raw:
            seen_raw.add(field_name)
            raw_fields.append(field_name)

    def _add_refs(field_name: str, ann: ast.AST | None, *, overwrite: bool = True) -> None:
        if (
            ann is None
            or (field_name.startswith("__") and field_name.endswith("__"))
            or (not overwrite and field_name in field_type_refs)
        ):
            return
        refs, _ = extract_type_refs(
            ann,
            import_map=import_map,
            local_types=local_types,
            typevar_names=typevar_names,
            self_class_qname=self_class_qname,
            type_aliases=type_aliases,
        )
        if refs:
            field_type_refs[field_name] = refs

    is_pydantic = is_pydantic_model_class(node, import_map)
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            ann_name = dotted_name(stmt.annotation)
            if ann_name and ann_name.split(".")[-1] == "ClassVar":
                continue
            if is_pydantic_model_config_stmt(
                stmt, is_pydantic_model=is_pydantic, import_map=import_map
            ):
                continue
            if stmt.target.id == "objects" and (is_django or _is_manager_call(stmt.value)):
                continue
            _add_raw(stmt.target.id)
            _add_refs(stmt.target.id, stmt.annotation)
        elif isinstance(stmt, ast.Assign):
            if is_pydantic_model_config_stmt(
                stmt, is_pydantic_model=is_pydantic, import_map=import_map
            ):
                continue
            is_mgr = _is_manager_call(stmt.value)
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and not tgt.id.isupper():
                    if tgt.id == "objects" and (is_django or is_mgr):
                        continue
                    if is_sa_base and tgt.id in _SQLALCHEMY_INTERNAL_ATTRS:
                        continue
                    _add_raw(tgt.id)
        elif isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
            init_anns = {
                a.arg: a.annotation
                for a in [*stmt.args.posonlyargs, *stmt.args.args, *stmt.args.kwonlyargs]
                if a.annotation is not None
            }
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Assign):
                    for tgt in sub.targets:
                        if (attr := _self_attr_name(tgt)) is not None:
                            _add_raw(attr)
                            if isinstance(sub.value, ast.Name):
                                _add_refs(attr, init_anns.get(sub.value.id), overwrite=False)
                elif (
                    isinstance(sub, ast.AnnAssign)
                    and (attr := _self_attr_name(sub.target)) is not None
                ):
                    _add_raw(attr)
                    _add_refs(attr, sub.annotation)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if is_serialization_method_name(stmt.name) and stmt.name not in serial_methods:
                serial_methods.append(stmt.name)
            if decorator_tails(stmt.decorator_list) & {"property", "cached_property"}:
                prop_names.add(stmt.name)
                if not stmt.name.startswith("_") and stmt.name not in public_props:
                    public_props.append(stmt.name)
                    _add_refs(stmt.name, stmt.returns, overwrite=False)

    merged = list(raw_fields)
    merged_seen = set(raw_fields)
    for prop in public_props:
        if prop not in merged_seen:
            merged_seen.add(prop)
            merged.append(prop)
    final_fields = tuple(fname for fname in merged if not is_single_private(fname))
    return final_fields, prop_names, tuple(serial_methods), field_type_refs


def _is_property_accessor_decorator(dec: ast.expr, prop_names: set[str]) -> bool:
    return (
        isinstance(dec, ast.Attribute)
        and dec.attr in {"setter", "deleter", "getter"}
        and isinstance(dec.value, ast.Name)
        and dec.value.id in prop_names
    )


def _count_behavior_methods(node: ast.ClassDef, prop_names: set[str]) -> tuple[int, bool, bool]:
    """Return `(instance_method_count, has_non_serial_method, has_public_behavior_method)`."""

    instance_count = 0
    has_any_non_serial = False
    has_public = False
    for stmt in node.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if stmt.name.startswith("__") and stmt.name.endswith("__"):
            continue
        if is_serialization_method_name(stmt.name):
            continue
        decs = decorator_tails(stmt.decorator_list)
        if decs & {"property", "cached_property"}:
            continue
        if any(_is_property_accessor_decorator(d, prop_names) for d in stmt.decorator_list):
            continue
        has_any_non_serial = True
        has_public = has_public or not stmt.name.startswith("_")
        if decs & {"classmethod", "staticmethod"}:
            continue
        instance_count += 1
    return instance_count, has_any_non_serial, has_public


def _extract_call_schema_type(
    stmt: ast.stmt,
    import_map: Mapping[str, str] | None = None,
) -> tuple[str, TypeKind, tuple[str, ...]] | None:
    if not (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and isinstance(stmt.value, ast.Call)
    ):
        return None
    call = stmt.value
    if is_sqlalchemy_declarative_base_call(call, import_map):
        return stmt.targets[0].id, "record", ()
    tail = (dotted_name(call.func) or "").split(".")[-1]
    if tail not in {"namedtuple", "NamedTuple", "TypedDict"}:
        return None
    kw_names = {"fields"} if tail == "TypedDict" else {"field_names", "fields"}
    fields_expr = (
        call.args[1]
        if len(call.args) >= 2
        else next((kw.value for kw in call.keywords if kw.arg in kw_names), None)
    )
    if tail == "TypedDict":
        keys = (
            k.value
            for k in (fields_expr.keys if isinstance(fields_expr, ast.Dict) else ())
            if isinstance(k, ast.Constant)
            and isinstance(k.value, str)
            and k.value
            and not k.value.startswith("_")
        )
        return stmt.targets[0].id, "mapping_schema", tuple(dict.fromkeys(keys))

    raw_names: list[str] = []
    if isinstance(fields_expr, ast.Constant) and isinstance(fields_expr.value, str):
        raw_names = [tok for tok in re.split(r"[\s,]+", fields_expr.value.strip()) if tok]
    elif isinstance(fields_expr, (ast.List, ast.Tuple)):
        for elt in fields_expr.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                raw_names.append(elt.value.strip())
            elif (
                isinstance(elt, (ast.Tuple, ast.List))
                and len(elt.elts) == 2
                and isinstance(elt.elts[0], ast.Constant)
                and isinstance(elt.elts[0].value, str)
            ):
                raw_names.append(elt.elts[0].value.strip())
    valid = (
        f
        for f in raw_names
        if f.isidentifier() and not keyword.iskeyword(f) and not f.startswith("_")
    )
    return stmt.targets[0].id, "record", tuple(dict.fromkeys(valid))


def _classify_class_role(
    node: ast.ClassDef,
    *,
    kind: TypeKind,
    fields: tuple[str, ...],
    has_non_serial_method: bool,
    has_public_behavior_method: bool,
    exception_names: set[str],
    enum_names: set[str],
    import_map: Mapping[str, str] | None = None,
) -> tuple[TypeRole, bool]:
    if node.name in exception_names:
        return "exception", False
    if kind == "interface" or node.name in enum_names:
        return "interface", False
    if not fields or _is_abstract_orm_base(node, import_map):
        return "behavior", False
    structural_behavior = kind == "class" and has_public_behavior_method
    if node.name.endswith(BEHAVIOR_CLASS_SUFFIXES) and (kind == "class" or has_non_serial_method):
        return "behavior", not structural_behavior
    if structural_behavior:
        return "behavior", False
    return "data", False


class PythonAstExtractor:
    """Static Python AST extractor implementing FactExtractor."""

    @property
    def language(self) -> str:
        return "python"

    @property
    def extensions(self) -> tuple[str, ...]:
        return (".py",)

    def extract_file(
        self,
        file_path: Path,
        *,
        module_id: str,
        package_id: str,
    ) -> tuple[ModuleFacts | None, ParseError | None]:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            return None, ParseError(file_path=str(file_path), message=str(exc), line=1)

        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError as exc:
            return None, ParseError(
                file_path=str(file_path), message=exc.msg or str(exc), line=exc.lineno or 1
            )

        imports: list[ImportFact] = []
        import_map: dict[str, str] = {}
        local_types: dict[str, str] = {}
        local_funcs: dict[str, str] = {}
        typevar_names: set[str] = set()
        exception_names = collect_exception_names(tree)
        enum_names = collect_enum_names(tree)
        exported_symbols = extract_exported_symbols(tree, is_init=(file_path.name == "__init__.py"))

        def _record_import(stmt: ast.Import | ast.ImportFrom, *, set_map: bool) -> None:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    local_name = alias.asname or alias.name.split(".")[0]
                    target_mod = alias.name if alias.asname else alias.name.split(".")[0]
                    if set_map:
                        import_map[local_name] = target_mod
                    else:
                        import_map.setdefault(local_name, target_mod)
                    seg_priv = any(is_single_private(seg) for seg in alias.name.split("."))
                    is_priv = seg_priv and not _is_same_package(alias.name, package_id)
                    imports.append(
                        ImportFact(alias.name, alias.name, alias.asname, is_priv, stmt.lineno)
                    )
                return
            src_mod = (
                _resolve_relative_module(package_id, stmt.level, stmt.module)
                if stmt.level > 0
                else (stmt.module or "")
            )
            same_pkg = _is_same_package(src_mod, package_id)
            mod_priv = any(is_single_private(seg) for seg in src_mod.split(".") if seg)
            for alias in stmt.names:
                sym = alias.name
                if sym != "*":
                    local_name = alias.asname or sym
                    mapped = f"{src_mod}.{sym}" if src_mod else sym
                    if set_map:
                        import_map[local_name] = mapped
                    else:
                        import_map.setdefault(local_name, mapped)
                is_priv = sym != "*" and (is_single_private(sym) or mod_priv) and not same_pkg
                imports.append(ImportFact(src_mod, sym, alias.asname, is_priv, stmt.lineno))

        top_import_ids: set[int] = set()
        type_aliases: dict[str, tuple[ast.expr, frozenset[str]]] = {}
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                top_import_ids.add(id(stmt))
                _record_import(stmt, set_map=True)
            elif (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.Call)
                and (dotted_name(stmt.value.func) or "").split(".")[-1] in {"TypeVar", "ParamSpec"}
            ):
                typevar_names.add(stmt.targets[0].id)
            elif isinstance(stmt, ast.TypeAlias) and isinstance(stmt.name, ast.Name):
                type_aliases[stmt.name.id] = (stmt.value, _type_param_names(stmt))
            elif isinstance(stmt, ast.ClassDef):
                local_types[stmt.name] = f"{module_id}.{stmt.name}"
            elif (call_schema := _extract_call_schema_type(stmt, import_map)) is not None:
                local_types[call_schema[0]] = f"{module_id}.{call_schema[0]}"
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                local_funcs[stmt.name] = f"{module_id}.{stmt.name}"

        nested_imports = sorted(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, (ast.Import, ast.ImportFrom)) and id(n) not in top_import_ids
            ),
            key=lambda n: n.lineno,
        )
        for stmt in nested_imports:
            _record_import(stmt, set_map=False)
        anchors, fn_anchors = extract_module_anchors(tree, import_map=import_map)

        types: list[TypeFact] = []
        type_roles: dict[str, TypeRole] = {}
        type_kinds: dict[str, TypeKind] = {}
        functions: list[FunctionFact] = []
        tv_frozen = frozenset(typevar_names)

        def _collect_block(
            stmts: list[ast.stmt],
            *,
            scope_prefix: str,
            enclosing_class_qname: str | None,
            block_tvs: frozenset[str] = tv_frozen,
        ) -> None:
            for stmt in stmts:
                if isinstance(stmt, ast.ClassDef):
                    if (
                        enclosing_class_qname is not None
                        and scope_prefix == enclosing_class_qname
                        and type_kinds.get(enclosing_class_qname) == "record"
                        and stmt.name in _NESTED_ORM_META_NAMES
                    ):
                        continue
                    qname = f"{scope_prefix}.{stmt.name}"
                    local_types.setdefault(stmt.name, qname)
                    kind = _classify_class_kind(stmt, import_map)
                    type_kinds[qname] = kind
                    cls_tv = block_tvs | _type_param_names(stmt)
                    fields, prop_names, serial_methods, field_refs = (
                        _extract_class_fields_and_props(
                            stmt,
                            import_map=import_map,
                            local_types=local_types,
                            typevar_names=cls_tv,
                            self_class_qname=qname,
                            type_aliases=type_aliases,
                        )
                    )
                    method_count, has_non_serial, has_public = _count_behavior_methods(
                        stmt, prop_names
                    )
                    role, suffix_only = _classify_class_role(
                        stmt,
                        kind=kind,
                        fields=fields,
                        has_non_serial_method=has_non_serial,
                        has_public_behavior_method=has_public,
                        exception_names=exception_names,
                        enum_names=enum_names,
                        import_map=import_map,
                    )
                    bases = extract_class_bases(
                        stmt, import_map=import_map, local_types=local_types
                    )
                    field_aliases = extract_pydantic_field_aliases(
                        stmt, fields, import_map=import_map
                    )
                    type_roles[qname] = role
                    types.append(
                        TypeFact(
                            qualified_name=qname,
                            name=stmt.name,
                            kind=kind,
                            fields=fields,
                            is_private=is_single_private(stmt.name),
                            line=stmt.lineno,
                            role=role,
                            method_count=method_count,
                            serialization_methods=serial_methods,
                            field_type_refs=field_refs,
                            bases=bases,
                            suffix_behavior_only=suffix_only,
                            field_aliases=field_aliases,
                        )
                    )
                    _collect_block(
                        stmt.body,
                        scope_prefix=qname,
                        enclosing_class_qname=qname,
                        block_tvs=cls_tv,
                    )
                elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{scope_prefix}.{stmt.name}"
                    functions.append(
                        extract_function_fact(
                            stmt,
                            qualified_name=qname,
                            import_map=import_map,
                            local_types=local_types,
                            local_funcs=local_funcs,
                            typevar_names=block_tvs,
                            enclosing_class_qname=enclosing_class_qname,
                            anchor_refs=fn_anchors.get(id(stmt), ()),
                            type_aliases=type_aliases,
                        )
                    )
                    _collect_block(
                        stmt.body,
                        scope_prefix=qname,
                        enclosing_class_qname=enclosing_class_qname,
                        block_tvs=block_tvs | _type_param_names(stmt),
                    )
                elif (call_schema := _extract_call_schema_type(stmt, import_map)) is not None:
                    cname, kind, fields = call_schema
                    qname = f"{scope_prefix}.{cname}"
                    local_types.setdefault(cname, qname)
                    role: TypeRole = "data" if fields else "behavior"
                    type_roles[qname] = role
                    type_kinds[qname] = kind
                    types.append(
                        TypeFact(
                            qualified_name=qname,
                            name=cname,
                            kind=kind,
                            fields=fields,
                            is_private=is_single_private(cname),
                            line=stmt.lineno,
                            role=role,
                        )
                    )

        _collect_block(tree.body, scope_prefix=module_id, enclosing_class_qname=None)
        main_guard_ep, main_guard_fn = collect_main_guard_synthetic(
            tree,
            module_id=module_id,
            file_path=file_path,
            local_funcs=local_funcs,
        )
        if main_guard_fn is not None:
            functions.append(
                extract_function_fact(
                    main_guard_fn,
                    qualified_name=f"{module_id}.__main_guard__",
                    import_map=import_map,
                    local_types=local_types,
                    local_funcs=local_funcs,
                    typevar_names=tv_frozen,
                    enclosing_class_qname=None,
                    type_aliases=type_aliases,
                )
            )
        entrypoints, config_reads, dynamic_imports = extract_module_entrypoints_and_configs(
            tree,
            file_path=file_path,
            module_id=module_id,
            exported_symbols=exported_symbols,
            import_map=import_map,
            type_roles=type_roles,
            main_guard_ep=main_guard_ep,
            package_id=package_id,
        )
        suppressions = extract_inline_suppressions(source)
        intra_refs = count_intra_file_type_refs(tree, {t.name for t in types})
        root_scope = module_id.split(".")[0]
        pkg_parts = [part for part in package_id.split(".") if part]
        default_component = root_scope if len(pkg_parts) <= 1 else ".".join(pkg_parts[:2])
        return (
            ModuleFacts(
                module_id=module_id,
                package_id=package_id,
                root_scope=root_scope,
                component_id=default_component,
                file_path=str(file_path),
                language="python",
                exported_symbols=exported_symbols,
                entrypoints=entrypoints,
                config_reads=config_reads,
                imports=tuple(imports),
                types=tuple(types),
                functions=tuple(functions),
                schema_anchors=tuple(anchors),
                intra_file_type_refs=intra_refs,
                dynamic_imports=dynamic_imports,
                suppressions=suppressions,
            ),
            None,
        )
