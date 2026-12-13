"""Zero-dependency `.gitignore` matcher and repository-root peripheral directory filter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

MIGRATION_DIR_NAMES: frozenset[str] = frozenset({"migrations", "alembic"})

# Always-peripheral top-level directories skipped when scanning a project root that has a package.
PERIPHERAL_REPO_TOP_DIRS: frozenset[str] = frozenset(
    {
        "docs",
        "docs_src",
        "doc",
        "examples",
        "example",
        "samples",
        "tutorials",
        "benchmarks",
        "benchmark",
        "notebooks",
    }
)
# Top-level helper script directory skipped only when it is not itself an importable package.
NON_PKG_SCRIPT_TOP_DIRS: frozenset[str] = frozenset({"scripts"})


@dataclass(frozen=True, slots=True)
class _IgnoreRule:
    base_rel: str
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool


def _glob_to_regex(pattern: str, *, anchored: bool) -> re.Pattern[str]:
    out: list[str] = ["^" if anchored else "(?:^|.*/)"]
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < n:
                out.append(re.escape(pattern[i + 1]))
                i += 2
            else:
                out.append(r"\\")
                i += 1
            continue
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i == 0 and i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                    continue
                if i > 0 and pattern[i - 1] == "/" and i + 2 < n and pattern[i + 2] == "/":
                    # Replace already-emitted trailing '/' with zero-or-more directory segments.
                    if out and out[-1] == "/":
                        out.pop()
                    out.append("(?:/.*)?/")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        if ch == "?":
            out.append("[^/]")
            i += 1
            continue
        if ch == "[":
            j = i + 1
            if j < n and pattern[j] in {"!", "^"}:
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            for _ in range(n):
                if j >= n:
                    break
                if pattern[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if pattern[j] == "]":
                    break
                j += 1
            if j < n and pattern[j] == "]":
                inner = pattern[i + 1 : j]
                if inner.endswith("\\") and not inner.endswith("\\\\"):
                    inner += "\\"
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                elif inner.startswith("^"):
                    inner = "\\" + inner
                out.append(f"[{inner}]")
                i = j + 1
                continue
        if ch == "/":
            out.append("/")
            i += 1
            continue
        out.append(re.escape(ch))
        i += 1
    out.append("$")
    return re.compile("".join(out))


def _parse_gitignore_file(gitignore_path: Path, base_rel: str) -> list[_IgnoreRule]:
    try:
        lines = gitignore_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    rules: list[_IgnoreRule] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        while line.endswith(" ") and not line.endswith("\\ "):
            line = line[:-1]
        if not line or line.startswith("#"):
            continue
        negated = False
        if line.startswith("!"):
            negated = True
            line = line[1:]
        elif line.startswith(r"\#") or line.startswith(r"\!"):
            line = line[1:]
        dir_only = line.endswith("/")
        clean = line.rstrip("/")
        if not clean:
            continue
        anchored = "/" in clean
        clean = clean.lstrip("/")
        if not clean:
            continue
        try:
            compiled = _glob_to_regex(clean, anchored=anchored)
        except re.error:
            continue
        rules.append(
            _IgnoreRule(
                base_rel=base_rel,
                regex=compiled,
                negated=negated,
                dir_only=dir_only,
            )
        )
    return rules


class GitIgnoreMatcher:
    """Evaluates enclosing and nested `.gitignore` files relative to a scan root."""

    def __init__(self, scan_root: Path) -> None:
        self.scan_root = scan_root
        self._rules: list[_IgnoreRule] = []
        self._loaded_dirs: set[Path] = set()
        self._load_enclosing_repo_rules(scan_root)

    def _load_enclosing_repo_rules(self, target: Path) -> None:
        ancestors: list[Path] = []
        cur = target
        found_git = False
        for _ in range(len(target.parts) + 1):
            ancestors.append(cur)
            if (cur / ".git").exists():
                found_git = True
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        chain = list(reversed(ancestors)) if found_git else [target]
        self._anchor_root = chain[0]
        for directory in chain:
            self.load_dir(directory)

    def load_dir(self, directory: Path) -> None:
        if directory in self._loaded_dirs:
            return
        self._loaded_dirs.add(directory)
        gi = directory / ".gitignore"
        if not gi.is_file():
            return
        try:
            rel = directory.relative_to(self._anchor_root).as_posix()
        except ValueError:
            return
        base_rel = "" if rel == "." else rel
        self._rules.extend(_parse_gitignore_file(gi, base_rel))

    def _match_rel(self, rel_posix: str, *, is_dir: bool) -> bool:
        ignored = False
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                continue
            if rule.base_rel:
                prefix = f"{rule.base_rel}/"
                if not rel_posix.startswith(prefix):
                    continue
                sub_rel = rel_posix[len(prefix) :]
            else:
                sub_rel = rel_posix
            if rule.regex.search(sub_rel):
                ignored = not rule.negated
        return ignored

    def is_ignored(self, candidate: Path, *, is_dir: bool) -> bool:
        if not self._rules:
            return False
        try:
            rel_posix = candidate.relative_to(self._anchor_root).as_posix()
        except ValueError:
            return False
        if rel_posix == ".":
            return False
        parts = rel_posix.split("/")
        for depth in range(1, len(parts)):
            parent_rel = "/".join(parts[:depth])
            self.load_dir(self._anchor_root / parent_rel)
            if self._match_rel(parent_rel, is_dir=True):
                return True
        if is_dir:
            self.load_dir(candidate)
        return self._match_rel(rel_posix, is_dir=is_dir)


def root_has_primary_package(target_dir: Path, ignored_names: frozenset[str]) -> bool:
    """Return True when `target_dir` is a project root containing at least one primary package."""

    if (target_dir / "__init__.py").is_file():
        return False
    src_dir = target_dir / "src"
    if src_dir.is_dir() and not (src_dir / "__init__.py").is_file():
        try:
            for child in src_dir.iterdir():
                if child.name.startswith(".") or child.name in ignored_names:
                    continue
                if (child.is_dir() and (child / "__init__.py").is_file()) or (
                    child.is_file() and child.suffix == ".py"
                ):
                    return True
        except OSError:
            pass
    skip = ignored_names | PERIPHERAL_REPO_TOP_DIRS | NON_PKG_SCRIPT_TOP_DIRS | MIGRATION_DIR_NAMES
    try:
        for child in target_dir.iterdir():
            if child.name.startswith(".") or child.name in skip or child.name.endswith(".egg-info"):
                continue
            if child.is_dir() and (child / "__init__.py").is_file():
                return True
    except OSError:
        return False
    return False
