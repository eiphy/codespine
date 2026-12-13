"""Module-level export surface and intra-file type reference counting for Python."""

from __future__ import annotations

import ast

from codespine.parsers._python_types import dotted_name


def extract_exported_symbols(tree: ast.Module, *, is_init: bool) -> tuple[str, ...]:
    """Return explicit `__all__` names, else top-level public definitions (and re-exports)."""

    has_explicit_all = False
    explicit_all: list[str] = []
    seen_all: set[str] = set()

    def _add_all_name(val: str) -> None:
        if val and val not in seen_all:
            seen_all.add(val)
            explicit_all.append(val)

    def _collect_str_seq(expr: ast.AST | None) -> None:
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    _add_all_name(elt.value)

    for stmt in tree.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == "__all__":
                has_explicit_all = True
                _collect_str_seq(stmt.value)
        elif isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets):
                has_explicit_all = True
                _collect_str_seq(stmt.value)
        elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == "__all__":
                has_explicit_all = True
                _collect_str_seq(stmt.value)
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "__all__"
            ):
                if call.func.attr == "append" and call.args:
                    arg0 = call.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        has_explicit_all = True
                        _add_all_name(arg0.value)
                elif call.func.attr == "extend" and call.args:
                    has_explicit_all = True
                    _collect_str_seq(call.args[0])

    if has_explicit_all:
        return tuple(explicit_all)

    exported: list[str] = []
    seen: set[str] = set()

    def _add_pub(name: str) -> None:
        if name and not name.startswith("_") and name not in seen:
            seen.add(name)
            exported.append(name)

    for stmt in tree.body:
        if is_init:
            if isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name != "*":
                        _add_pub(alias.asname or alias.name)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    _add_pub(alias.asname or alias.name.split(".")[0])
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            _add_pub(stmt.name)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            _add_pub(stmt.target.id)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    _add_pub(tgt.id)

    return tuple(exported)


def count_intra_file_type_refs(tree: ast.Module, defined_names: set[str]) -> dict[str, int]:
    """Count same-file references to each locally defined type name (excluding self-bases)."""

    counts: dict[str, int] = {name: 0 for name in sorted(defined_names)}
    if not defined_names:
        return counts

    def _bump(name: str, *, skip_name: str | None = None) -> None:
        if name in counts and name != skip_name:
            counts[name] += 1

    def _visit_annotation(ann: ast.AST | None, *, skip_name: str | None = None) -> None:
        if ann is None:
            return
        if isinstance(ann, ast.Constant):
            if isinstance(ann.value, str):
                try:
                    parsed = ast.parse(ann.value, mode="eval").body
                except SyntaxError:
                    return
                _visit_annotation(parsed, skip_name=skip_name)
            return
        if isinstance(ann, ast.Name):
            _bump(ann.id, skip_name=skip_name)
            return
        if isinstance(ann, ast.Subscript):
            tail = (dotted_name(ann.value) or "").split(".")[-1]
            if tail == "Literal":
                return
            _visit_annotation(ann.value, skip_name=skip_name)
            _visit_annotation(ann.slice, skip_name=skip_name)
            return
        for child in ast.iter_child_nodes(ann):
            _visit_annotation(child, skip_name=skip_name)

    def _collect_all_exports(expr: ast.AST | None) -> None:
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    _bump(elt.value)

    def _visit(node: ast.AST, *, current_class: str | None = None) -> None:
        if isinstance(node, ast.ClassDef):
            for dec in node.decorator_list:
                _visit(dec, current_class=node.name)
            for base in node.bases:
                _visit_annotation(base, skip_name=node.name)
            for kw in node.keywords:
                _visit(kw.value, current_class=node.name)
            for stmt in node.body:
                _visit(stmt, current_class=node.name)
            return

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                _visit(dec, current_class=current_class)
            all_args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            if node.args.vararg:
                all_args.append(node.args.vararg)
            if node.args.kwarg:
                all_args.append(node.args.kwarg)
            for arg in all_args:
                if current_class is not None and arg.arg in {"self", "cls"}:
                    continue
                _visit_annotation(arg.annotation)
            _visit_annotation(node.returns)
            for default in (*node.args.defaults, *(d for d in node.args.kw_defaults if d)):
                _visit(default, current_class=current_class)
            for stmt in node.body:
                _visit(stmt, current_class=current_class)
            return

        if isinstance(node, ast.AnnAssign):
            _visit_annotation(node.annotation)
            if isinstance(node.target, ast.Name) and node.target.id == "__all__":
                _collect_all_exports(node.value)
            else:
                _visit(node.target, current_class=current_class)
                if node.value is not None:
                    _visit(node.value, current_class=current_class)
            return

        if isinstance(node, ast.Assign):
            is_all = any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
            if is_all:
                _collect_all_exports(node.value)
                return
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "__all__":
                _collect_all_exports(node.value)
                return
        elif isinstance(node, ast.Call):
            callee = dotted_name(node.func) or ""
            tail = callee.split(".")[-1]
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "__all__"
            ):
                if tail == "append" and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        _bump(arg0.value)
                elif tail == "extend" and node.args:
                    _collect_all_exports(node.args[0])
            elif tail == "cast" and len(node.args) >= 1:
                _visit_annotation(node.args[0])
                for extra in node.args[1:]:
                    _visit(extra, current_class=current_class)
                for kw in node.keywords:
                    _visit(kw.value, current_class=current_class)
                return

        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Store):
                _bump(node.id)
            return

        for child in ast.iter_child_nodes(node):
            _visit(child, current_class=current_class)

    _visit(tree, current_class=None)
    return counts
