"""Target path discovery, filtering, and module/package identity derivation."""

from __future__ import annotations

import fnmatch
import os
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from codespine._gitignore import (
    MIGRATION_DIR_NAMES,
    NON_PKG_SCRIPT_TOP_DIRS,
    PERIPHERAL_REPO_TOP_DIRS,
    GitIgnoreMatcher,
    root_has_primary_package,
)
from codespine.ir.boundary import EntrypointFact
from codespine.ir.facts import ModuleFacts

DEFAULT_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "build",
        "dist",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".eggs",
        "node_modules",
        ".tox",
    }
)
_TEST_DIR_NAMES: frozenset[str] = frozenset({"tests", "test", "testing"})
_EXTENSION_TO_LANGUAGE: dict[str, str] = {".py": "python"}


class TargetPathError(ValueError):
    """Raised when an input target path is missing, unreadable, or unsupported."""


@dataclass(frozen=True, slots=True)
class DiscoveredFile:
    """Normalized source file scheduled for frontend fact extraction."""

    root: Path
    file_path: Path
    module_id: str
    package_id: str
    language: str


def _is_ignored_dir(name: str, *, include_tests: bool, skip_migrations: bool = True) -> bool:
    if name.startswith(".") or name in DEFAULT_IGNORED_DIRS or name.endswith(".egg-info"):
        return True
    if skip_migrations and name in MIGRATION_DIR_NAMES:
        return True
    return not include_tests and name in _TEST_DIR_NAMES


def _is_test_filename(name: str) -> bool:
    return name == "conftest.py" or name.startswith("test_") or name.endswith("_test.py")


def _rel_to_base(path: Path, base_dir: Path | None) -> str | None:
    if base_dir is None:
        return None
    try:
        return path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return None


def _matches_exclude(
    rel_posix: str,
    filename: str,
    exclude_globs: Sequence[str],
    *,
    alt_rel_posix: str | None = None,
) -> bool:
    candidates = [rel_posix]
    if alt_rel_posix is not None and alt_rel_posix != rel_posix:
        candidates.append(alt_rel_posix)
    for raw_pattern in exclude_globs:
        pattern = raw_pattern.rstrip("/") if raw_pattern not in {"/", ""} else raw_pattern
        if not pattern:
            continue
        if fnmatch.fnmatch(filename, pattern):
            return True
        for rel in candidates:
            if fnmatch.fnmatch(rel, pattern) or PurePosixPath(rel).match(pattern):
                return True
            if rel.startswith(f"{pattern}/"):
                return True
    return False


_GEN_HEADER_LINE_LIMIT = 25
_GEN_KEYWORD_RE = re.compile(r"\b(?:auto-?gen(?:erated)?|generated)\b", re.IGNORECASE)
_DO_NOT_EDIT_RE = re.compile(r"\b(?:do\s+not|don't)\s+edit\b", re.IGNORECASE)
_GEN_TOOL_HEADER_RE = re.compile(
    r"#\s*(?:generated\s+by\s+datamodel-codegen|code\s+generated\s+by)\b",
    re.IGNORECASE,
)


def _is_generated_source(file_path: Path) -> bool:
    if file_path.name.endswith(("_pb2.py", "_pb2_grpc.py")):
        return True
    lines: list[str] = []
    try:
        with file_path.open("r", encoding="utf-8", errors="ignore") as handle:
            for _ in range(_GEN_HEADER_LINE_LIMIT):
                line = handle.readline()
                if not line:
                    break
                lines.append(line)
    except OSError:
        return False
    if not lines:
        return False
    head = "".join(lines)
    if _GEN_TOOL_HEADER_RE.search(head):
        return True
    return bool(_GEN_KEYWORD_RE.search(head) and _DO_NOT_EDIT_RE.search(head))


def _derive_module_and_package(root: Path, file_path: Path) -> tuple[str, str]:
    rel = file_path.relative_to(root)
    parts = list(rel.parts)
    if len(parts) >= 2 and parts[0] == "src" and not (root / "src" / "__init__.py").is_file():
        parts = parts[1:]

    stem = Path(parts[-1]).stem
    dir_parts = parts[:-1]
    if stem == "__init__":
        mod_parts = dir_parts if dir_parts else ["__init__"]
        pkg_parts = dir_parts
    else:
        mod_parts = [*dir_parts, stem]
        pkg_parts = dir_parts

    module_id = ".".join(mod_parts)
    package_id = ".".join(pkg_parts) if pkg_parts else module_id
    return module_id, package_id


def _validate_target(raw_path: Path) -> Path:
    try:
        exists = raw_path.exists()
    except OSError as exc:
        raise TargetPathError(f"Cannot access target path {raw_path}: {exc}") from exc
    if not exists:
        raise TargetPathError(f"Target path does not exist: {raw_path}")
    resolved = raw_path.resolve()
    if not os.access(resolved, os.R_OK):
        raise TargetPathError(f"Target path is not readable: {raw_path}")
    if resolved.is_dir():
        return resolved
    if resolved.is_file():
        if resolved.suffix not in _EXTENSION_TO_LANGUAGE:
            raise TargetPathError(f"Unsupported source file type for {raw_path} (supported: .py)")
        return resolved
    raise TargetPathError(f"Target path must be a readable directory or .py file: {raw_path}")


def _resolve_package_import_root(target: Path) -> Path:
    root = target
    while root.parent != root and (root / "__init__.py").is_file():
        root = root.parent
    return root


def _resolve_single_file_root(target: Path) -> Path:
    return _resolve_package_import_root(target.parent)


def discover_files(
    paths: Sequence[Path],
    *,
    exclude: Sequence[str] = (),
    include_tests: bool = False,
    include_generated: bool = False,
    extensions: Sequence[str] = (".py",),
    warnings: list[str] | None = None,
    skip_peripheral_dirs: bool = True,
    config_base_dir: Path | None = None,
) -> tuple[tuple[Path, ...], tuple[DiscoveredFile, ...]]:
    """Validate targets and return normalized roots and discovered source files.

    When `warnings` is given, human-readable scope warnings (skipped vendored package copies,
    zero-file targets with their cause, project-subtree scans) are appended to it.
    """

    if not paths:
        raise TargetPathError("At least one target path is required.")

    supported = frozenset(extensions)
    validated_roots: list[Path] = []
    discovered: list[DiscoveredFile] = []
    seen_files: set[Path] = set()
    sink: list[str] = warnings if warnings is not None else []
    targets: list[Path] = []

    for raw in paths:
        target = _validate_target(raw)
        targets.append(target)
        if target.is_file():
            root = _resolve_single_file_root(target)
            gi_matcher = GitIgnoreMatcher(target.parent)
            validated_roots.append(root)
            rel_posix = target.relative_to(root).as_posix()
            rel_parent_parts = target.relative_to(root).parent.parts
            test_parts = (*rel_parent_parts, *target.parent.parts[-2:])
            if not include_tests and (
                _is_test_filename(target.name)
                or any(part in _TEST_DIR_NAMES for part in test_parts)
            ):
                sink.append(f"no Python files discovered for {target}: test file (--include-tests)")
                continue
            if _matches_exclude(
                rel_posix,
                target.name,
                exclude,
                alt_rel_posix=_rel_to_base(target, config_base_dir),
            ):
                sink.append(f"no Python files discovered for {target}: matched --exclude")
                continue
            if gi_matcher.is_ignored(target, is_dir=False):
                sink.append(f"no Python files discovered for {target}: ignored by .gitignore")
                continue
            if not include_generated and _is_generated_source(target):
                sink.append(f"no Python files discovered for {target}: generated source")
                continue
            if target not in seen_files and target.suffix in supported:
                seen_files.add(target)
                module_id, package_id = _derive_module_and_package(root, target)
                lang = _EXTENSION_TO_LANGUAGE.get(target.suffix, "unknown")
                discovered.append(
                    DiscoveredFile(
                        root=root,
                        file_path=target,
                        module_id=module_id,
                        package_id=package_id,
                        language=lang,
                    )
                )
            continue

        import_root = _resolve_package_import_root(target)
        validated_roots.append(import_root)
        gi_matcher = GitIgnoreMatcher(target)
        has_primary_pkg = root_has_primary_package(target, DEFAULT_IGNORED_DIRS | _TEST_DIR_NAMES)
        primary_pkgs = primary_package_dirs(target, DEFAULT_IGNORED_DIRS | _TEST_DIR_NAMES)
        target_matched = 0
        for dirpath_str, dirnames, filenames in os.walk(target, followlinks=False):
            dirpath = Path(dirpath_str)
            gi_matcher.load_dir(dirpath)
            rel_dir = dirpath.relative_to(target)
            is_top_dir = rel_dir == Path(".")
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                if _is_ignored_dir(
                    dname, include_tests=include_tests, skip_migrations=skip_peripheral_dirs
                ):
                    continue
                child_dir = dirpath / dname
                if skip_peripheral_dirs and has_primary_pkg and is_top_dir:
                    if dname in PERIPHERAL_REPO_TOP_DIRS:
                        continue
                    if (
                        dname in NON_PKG_SCRIPT_TOP_DIRS
                        and not (child_dir / "__init__.py").is_file()
                    ):
                        continue
                rel_child = (rel_dir / dname).as_posix()
                if _matches_exclude(
                    rel_child,
                    dname,
                    exclude,
                    alt_rel_posix=_rel_to_base(child_dir, config_base_dir),
                ):
                    continue
                if gi_matcher.is_ignored(child_dir, is_dir=True):
                    continue
                if (copy_of := vendored_copy_of(child_dir, target, primary_pkgs)) is not None:
                    sink.append(
                        f"skipped vendored copy of package `{dname}` at {child_dir} "
                        f"(primary package: {copy_of})"
                    )
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                fpath = dirpath / fname
                if fpath.suffix not in supported:
                    continue
                if not include_tests and _is_test_filename(fname):
                    continue
                rel_file = (rel_dir / fname).as_posix()
                if _matches_exclude(
                    rel_file,
                    fname,
                    exclude,
                    alt_rel_posix=_rel_to_base(fpath, config_base_dir),
                ):
                    continue
                if gi_matcher.is_ignored(fpath, is_dir=False):
                    continue
                if not include_generated and _is_generated_source(fpath):
                    continue
                target_matched += 1
                resolved_file = fpath.resolve()
                if resolved_file in seen_files:
                    continue
                seen_files.add(resolved_file)
                module_id, package_id = _derive_module_and_package(import_root, fpath)
                lang = _EXTENSION_TO_LANGUAGE.get(fpath.suffix, "unknown")
                discovered.append(
                    DiscoveredFile(
                        root=import_root,
                        file_path=resolved_file,
                        module_id=module_id,
                        package_id=package_id,
                        language=lang,
                    )
                )
        if target_matched == 0:
            sink.append(
                f"no Python files discovered for {target}: "
                + diagnose_empty_target(
                    target,
                    gi_matcher,
                    include_tests=include_tests,
                    exclude=exclude,
                    skip_peripheral_dirs=skip_peripheral_dirs,
                    config_base_dir=config_base_dir,
                )
            )

    for target in targets:
        if (
            target.is_dir()
            and (
                note := describe_subtree_scope(
                    target, targets, skip_peripheral_dirs=skip_peripheral_dirs
                )
            )
            is not None
        ):
            sink.append(note)
    unique_roots = tuple(dict.fromkeys(validated_roots))
    discovered.sort(key=lambda item: (item.module_id, str(item.file_path)))
    return unique_roots, tuple(discovered)


_DIAGNOSE_FILE_LIMIT = 20_000


def _package_entries(pkg_dir: Path) -> set[str]:
    try:
        return {
            child.name.removesuffix(".py")
            for child in pkg_dir.iterdir()
            if child.name not in {"__init__.py", "__pycache__"}
            and not child.name.startswith(".")
            and (child.suffix == ".py" or child.is_dir())
        }
    except OSError:
        return set()


def primary_package_dirs(target: Path, ignored_names: frozenset[str]) -> dict[str, Path]:
    """Map top-level importable package names of a scan root (or `src/`) to their directories."""

    pkgs: dict[str, Path] = {}
    if (target / "__init__.py").is_file():
        pkgs[target.name] = target
    for base in (target, target / "src"):
        try:
            children = sorted(base.iterdir()) if base.is_dir() else []
        except OSError:
            children = []
        for child in children:
            if child.name.startswith(".") or child.name in ignored_names:
                continue
            if child.is_dir() and (child / "__init__.py").is_file():
                pkgs.setdefault(child.name, child)
    return pkgs


def vendored_copy_of(child_dir: Path, target: Path, primary: dict[str, Path]) -> Path | None:
    """Return the primary package a nested same-named package directory duplicates, if any.

    A nested directory named like a primary package `P` is a vendored copy when it is itself an
    importable package, does not lie inside an enclosing package (subpackage `outer_pkg.common`),
    has no `pyproject.toml` marking an independent sub-project between the scan root and the copy,
    and shares at least half of its modules/sub-packages with `P`.
    """

    main = primary.get(child_dir.name)
    if main is None or main == child_dir or not (child_dir / "__init__.py").is_file():
        return None
    if child_dir.parent == target or child_dir.parent == target / "src":
        return None
    cur = child_dir
    for _ in range(len(child_dir.parts)):
        if cur == target or target not in cur.parents:
            break
        if (cur / "pyproject.toml").is_file():
            return None
        if cur != child_dir and (cur / "__init__.py").is_file():
            return None
        cur = cur.parent
    copy_entries = _package_entries(child_dir)
    shared = copy_entries & _package_entries(main)
    if shared and len(shared) * 2 >= len(copy_entries):
        return main
    return None


def _dir_contains_py(root_dir: Path) -> bool:
    for _dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        if any(fname.endswith(".py") for fname in filenames):
            return True
    return False


def diagnose_empty_target(
    target: Path,
    gi_matcher: GitIgnoreMatcher,
    *,
    include_tests: bool,
    exclude: Sequence[str],
    skip_peripheral_dirs: bool = True,
    config_base_dir: Path | None = None,
) -> str:
    """Explain why a directory target produced zero discovered Python files."""

    if gi_matcher.is_ignored(target, is_dir=True):
        return "the target lies inside a directory ignored by .gitignore"
    reasons: dict[str, int] = {}
    seen = 0
    pruned_default_dirs: list[Path] = []
    for dirpath_str, dirnames, filenames in os.walk(target, followlinks=False):
        dirpath = Path(dirpath_str)
        gi_matcher.load_dir(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in DEFAULT_IGNORED_DIRS or dname.endswith(".egg-info"):
                if dname != ".git":
                    pruned_default_dirs.append(dirpath / dname)
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs
        rel_parts = dirpath.relative_to(target).parts
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            seen += 1
            if any(
                p in DEFAULT_IGNORED_DIRS
                or p.endswith(".egg-info")
                or (skip_peripheral_dirs and p in MIGRATION_DIR_NAMES)
                for p in rel_parts
            ):
                reason = "inside default-ignored directories (venv/build/cache)"
            elif any(part.startswith(".") for part in rel_parts):
                reason = "inside hidden directories"
            elif not include_tests and (
                _is_test_filename(fname) or any(p in _TEST_DIR_NAMES for p in rel_parts)
            ):
                reason = "test files (use --include-tests)"
            elif _matches_exclude(
                Path(*rel_parts, fname).as_posix(),
                fname,
                exclude,
                alt_rel_posix=_rel_to_base(dirpath / fname, config_base_dir),
            ):
                reason = "matched --exclude"
            elif gi_matcher.is_ignored(dirpath / fname, is_dir=False):
                reason = "ignored by .gitignore"
            else:
                reason = "skipped as peripheral or generated sources"
            reasons[reason] = reasons.get(reason, 0) + 1
        if seen >= _DIAGNOSE_FILE_LIMIT:
            break
    if not reasons:
        if any(_dir_contains_py(d) for d in pruned_default_dirs):
            return "all .py files lie inside default-ignored directories (venv/build/cache)"
        return "no .py files exist under the target"
    detail = ", ".join(f"{count} {reason}" for reason, count in sorted(reasons.items()))
    return f"all {seen} .py file(s) were excluded ({detail})"


def _find_project_root(target: Path) -> Path | None:
    if (target / "pyproject.toml").is_file():
        return None
    cur = target
    for _ in range(len(target.parts)):
        if cur.parent == cur:
            return None
        cur = cur.parent
        if (cur / "pyproject.toml").is_file():
            return cur
        if (cur / ".git").exists():
            return None
    return None


def describe_subtree_scope(
    target: Path,
    targets: Sequence[Path],
    *,
    skip_peripheral_dirs: bool = True,
) -> str | None:
    """Warn when `target` is a project subtree whose project root has uncovered Python code."""

    project_root = _find_project_root(target)
    if project_root is None:
        return None
    covered = [t for t in targets if t == project_root or project_root in t.parents]
    gi_matcher = GitIgnoreMatcher(project_root)
    has_primary_pkg = root_has_primary_package(project_root, DEFAULT_IGNORED_DIRS | _TEST_DIR_NAMES)
    for dirpath_str, dirnames, filenames in os.walk(project_root, followlinks=False):
        dirpath = Path(dirpath_str)
        gi_matcher.load_dir(dirpath)
        if any(dirpath == c or c in dirpath.parents for c in covered):
            dirnames[:] = []
            continue
        is_top = dirpath == project_root
        dirnames[:] = [
            d
            for d in sorted(dirnames)
            if not _is_ignored_dir(d, include_tests=False, skip_migrations=skip_peripheral_dirs)
            and not (
                skip_peripheral_dirs
                and is_top
                and has_primary_pkg
                and d in PERIPHERAL_REPO_TOP_DIRS
            )
            and not ((dirpath / d) / "pyproject.toml").is_file()
            and not gi_matcher.is_ignored(dirpath / d, is_dir=True)
        ]
        for fname in sorted(filenames):
            if is_top and fname == "setup.py":
                continue
            fpath = dirpath / fname
            if (
                fname.endswith(".py")
                and not _is_test_filename(fname)
                and not gi_matcher.is_ignored(fpath, is_dir=False)
            ):
                return (
                    f"scan target {target} is a subtree of project {project_root}, which has "
                    f"Python code outside the scan scope (e.g. {fpath}); entrypoints there are "
                    "not visible, so unreachable/zombie findings may be incomplete"
                )
    return None


def _find_script_symbol_line(mod: ModuleFacts, symbol: str) -> int:
    if not symbol or symbol == "<module>":
        return 1
    head = symbol.split(".", 1)[0]
    for fn in mod.functions:
        if fn.qualified_name == f"{mod.module_id}.{symbol}" or fn.name in {symbol, head}:
            return fn.line
    for tf in mod.types:
        if tf.qualified_name == f"{mod.module_id}.{symbol}" or tf.name in {symbol, head}:
            return tf.line
    return 1


def _iter_pyproject_candidates(raw_root: Path) -> list[Path]:
    resolved_root = raw_root.resolve()
    bases = [raw_root]
    pkg_root = _resolve_package_import_root(resolved_root)
    if pkg_root != resolved_root:
        bases.append(pkg_root)
    candidates: list[Path] = []
    for base in bases:
        candidates.append(base / "pyproject.toml")
        if base.name == "src":
            candidates.append(base.parent / "pyproject.toml")
    return candidates


def discover_project_scripts(
    roots: Sequence[Path],
    modules: Sequence[ModuleFacts],
) -> tuple[EntrypointFact, ...]:
    """Parse `[project.scripts]` / `[project.gui-scripts]` mapped to discovered modules."""

    mod_by_id = {mod.module_id: mod for mod in modules}
    if not mod_by_id:
        return ()

    pyproject_paths: list[Path] = []
    seen_pyprojects: set[Path] = set()
    for raw_root in roots:
        if not raw_root.is_dir():
            continue
        candidate = next((c for c in _iter_pyproject_candidates(raw_root) if c.is_file()), None)
        if candidate is None:
            continue
        resolved = candidate.resolve()
        if resolved not in seen_pyprojects:
            seen_pyprojects.add(resolved)
            pyproject_paths.append(resolved)

    found: dict[str, EntrypointFact] = {}
    for pyproject_path in pyproject_paths:
        try:
            raw_text = pyproject_path.read_text(encoding="utf-8")
            parsed = tomllib.loads(raw_text)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        project_section = parsed.get("project")
        if not isinstance(project_section, dict):
            continue
        for table_key in ("scripts", "gui-scripts"):
            scripts_table = project_section.get(table_key)
            if not isinstance(scripts_table, dict):
                continue
            for script_name, raw_spec in sorted(scripts_table.items()):
                if not isinstance(script_name, str) or not isinstance(raw_spec, str):
                    continue
                spec = raw_spec.strip()
                if not spec or ":" not in spec:
                    continue
                mod_part, _, sym_part = spec.partition(":")
                mod_id = mod_part.strip()
                symbol = sym_part.split("[", 1)[0].strip() or "<module>"
                mod = mod_by_id.get(mod_id)
                if mod is None:
                    continue
                ep_id = f"cli_script:{script_name}"
                if ep_id in found:
                    continue
                found[ep_id] = EntrypointFact(
                    entrypoint_id=ep_id,
                    name=script_name,
                    kind="cli_script",
                    module_id=mod.module_id,
                    symbol=symbol,
                    file_path=mod.file_path,
                    line=_find_script_symbol_line(mod, symbol),
                )

    return tuple(
        sorted(found.values(), key=lambda ep: (ep.entrypoint_id, ep.module_id, ep.line, ep.symbol))
    )
