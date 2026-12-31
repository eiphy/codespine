"""Read-only git archive snapshot extraction for baseline comparison."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class GitSnapshotError(ValueError):
    """Raised when resolving or unpacking a git baseline snapshot fails."""


@dataclass(frozen=True)
class GitSnapshot:
    """Resolved temporary checkout extracted from a git baseline ref."""

    repo_root: Path
    snapshot_root: Path
    git_ref: str
    resolved_tree: str
    mapped_targets: tuple[Path, ...]


def _run_git(cwd: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    if shutil.which("git") is None:
        raise GitSnapshotError("`git` executable was not found in PATH.")
    try:
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise GitSnapshotError(f"Failed to invoke git in {cwd}: {exc}") from exc


def _validate_git_ref(git_ref: str, *, flag_name: str = "--git-base") -> str:
    ref = git_ref.strip()
    if not ref:
        raise GitSnapshotError(f"`{flag_name}` ref must not be empty.")
    if ref.startswith("-"):
        raise GitSnapshotError(f"Invalid git ref {git_ref!r}: leading '-' is not allowed.")
    if any(ch.isspace() or ord(ch) < 32 for ch in ref):
        raise GitSnapshotError(f"Invalid git ref {git_ref!r}: whitespace or control characters.")
    return ref


def _nearest_existing_dir(path: Path) -> Path:
    resolved = path.resolve()
    current = resolved
    while not current.exists():
        parent = current.parent
        if parent == current:
            break
        current = parent
    if current.is_file():
        return current.parent
    if current.is_dir():
        return current
    raise GitSnapshotError(f"Target path has no existing directory ancestor: {path}")


def _resolve_repo_root(targets: tuple[Path, ...]) -> tuple[Path, tuple[PurePosixPath, ...]]:
    if not targets:
        raise GitSnapshotError("At least one target path is required for `--git-base`.")
    repo_root: Path | None = None
    rel_targets: list[PurePosixPath] = []
    for target in targets:
        probe_dir = _nearest_existing_dir(target)
        proc = _run_git(probe_dir, ["rev-parse", "--show-toplevel"])
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            msg = f"Target {target} is not inside a git repository"
            if detail:
                msg = f"{msg}: {detail}"
            raise GitSnapshotError(msg)
        current_root = Path(proc.stdout.decode("utf-8", errors="replace").strip()).resolve()
        if repo_root is None:
            repo_root = current_root
        elif current_root != repo_root:
            raise GitSnapshotError(
                f"All `--git-base` targets must belong to the same git repository "
                f"({repo_root} vs {current_root})."
            )
        resolved_target = target.resolve()
        try:
            rel = resolved_target.relative_to(repo_root)
        except ValueError as exc:
            raise GitSnapshotError(
                f"Target {target} resolves outside git repository root {repo_root}."
            ) from exc
        rel_targets.append(PurePosixPath(rel.as_posix()))
    assert repo_root is not None
    return repo_root, tuple(rel_targets)


_MAIN_REF_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("refs/heads/main", "main"),
    ("refs/remotes/origin/main", "origin/main"),
    ("refs/heads/master", "master"),
    ("refs/remotes/origin/master", "origin/master"),
)


def _rev_parse_verify(repo_root: Path, object_spec: str) -> str | None:
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", object_spec])
    if proc.returncode != 0:
        return None
    sha = proc.stdout.decode("utf-8", errors="replace").strip()
    return sha or None


def _short_sha(repo_root: Path, full_sha: str) -> str:
    proc = _run_git(repo_root, ["rev-parse", "--short", full_sha])
    if proc.returncode == 0:
        short = proc.stdout.decode("utf-8", errors="replace").strip()
        if short:
            return short
    return full_sha[:7]


def resolve_git_base_ref(targets: tuple[Path, ...], base_spec: str) -> tuple[str, str]:
    """Resolve a semantic preset (`latest`, `remote`, `main`) or git ref to `(sha, label)`."""

    spec = _validate_git_ref(base_spec, flag_name="--base")
    repo_root, _ = _resolve_repo_root(targets)

    if spec == "latest":
        head_sha = _rev_parse_verify(repo_root, "HEAD^{commit}")
        if head_sha is None:
            raise GitSnapshotError(
                f"Repository {repo_root} has no HEAD commit yet; cannot resolve 'latest' baseline."
            )
        return head_sha, f"latest@{_short_sha(repo_root, head_sha)}"

    if spec == "remote":
        up_proc = _run_git(
            repo_root,
            ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
        )
        upstream_name = (
            up_proc.stdout.decode("utf-8", errors="replace").strip()
            if up_proc.returncode == 0
            else ""
        )
        if not upstream_name:
            raise GitSnapshotError(
                f"Current branch in {repo_root} has no upstream tracking branch configured; "
                "pass `--base main` or an explicit git ref."
            )
        upstream_sha = _rev_parse_verify(repo_root, f"{upstream_name}^{{commit}}")
        if upstream_sha is None:
            raise GitSnapshotError(
                f"Upstream tracking ref {upstream_name!r} could not be resolved to a commit "
                f"in {repo_root}; try `git fetch` or pass `--base main`."
            )
        return upstream_sha, f"remote:{upstream_name}@{_short_sha(repo_root, upstream_sha)}"

    if spec == "main":
        matched_ref: tuple[str, str] | None = None
        for full_ref, short_branch in _MAIN_REF_CANDIDATES:
            if _rev_parse_verify(repo_root, f"{full_ref}^{{commit}}") is not None:
                matched_ref = (full_ref, short_branch)
                break
        if matched_ref is None:
            raise GitSnapshotError(
                f"No main/master branch ref found in {repo_root}; "
                "pass an explicit `--base <git-ref>`."
            )
        full_ref, short_branch = matched_ref
        if _rev_parse_verify(repo_root, "HEAD^{commit}") is None:
            raise GitSnapshotError(
                f"Repository {repo_root} has no valid HEAD commit to merge-base "
                f"against {short_branch!r}."
            )
        mb_proc = _run_git(repo_root, ["merge-base", "HEAD", full_ref])
        base_sha = (
            mb_proc.stdout.decode("utf-8", errors="replace").strip()
            if mb_proc.returncode == 0
            else ""
        )
        if not base_sha:
            raise GitSnapshotError(
                f"Failed to compute `git merge-base` between HEAD and {short_branch!r} "
                f"in {repo_root}."
            )
        return base_sha, f"{short_branch}@{_short_sha(repo_root, base_sha)}"

    resolved_sha = _rev_parse_verify(repo_root, f"{spec}^{{commit}}")
    if resolved_sha is None:
        resolved_sha = _rev_parse_verify(repo_root, f"{spec}^{{tree}}")
    if resolved_sha is None:
        raise GitSnapshotError(f"Unknown git ref {spec!r} in repository {repo_root}.")

    short_sha = _short_sha(repo_root, resolved_sha)
    is_sha_prefix = (
        len(spec) >= 4
        and all(ch in "0123456789abcdefABCDEF" for ch in spec)
        and resolved_sha.lower().startswith(spec.lower())
    )
    label = short_sha if is_sha_prefix else f"{spec}@{short_sha}"
    return resolved_sha, label


def _verify_git_tree(repo_root: Path, ref: str) -> str:
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}"])
    if proc.returncode != 0:
        raise GitSnapshotError(f"Unknown git ref {ref!r} in repository {repo_root}.")
    tree_sha = proc.stdout.decode("utf-8", errors="replace").strip()
    if not tree_sha:
        raise GitSnapshotError(f"Unable to resolve git tree for ref {ref!r}.")
    return tree_sha


def _validate_tar_member(member: tarfile.TarInfo, dest_root: Path) -> bool:
    """Validate tar member path/type before extraction; return False to skip pax headers."""
    if member.type in {tarfile.XHDTYPE, tarfile.XGLTYPE}:
        return False
    raw_name = member.name
    if not raw_name or raw_name in {".", "./"}:
        return False
    if raw_name.startswith("/") or raw_name.startswith("\\") or "\x00" in raw_name:
        raise GitSnapshotError(f"Unsafe archive entry path {raw_name!r} in git snapshot.")
    pure = PurePosixPath(raw_name)
    if pure.is_absolute() or ".." in pure.parts or any("\\" in part for part in pure.parts):
        raise GitSnapshotError(f"Path traversal in archive entry {raw_name!r}.")
    if member.isdev() or member.isfifo():
        raise GitSnapshotError(f"Unsupported special file entry {raw_name!r} in archive.")
    member_dest = (dest_root / Path(*pure.parts)).resolve()
    try:
        member_dest.relative_to(dest_root)
    except ValueError as exc:
        raise GitSnapshotError(f"Archive entry {raw_name!r} escapes snapshot root.") from exc
    if member.issym() or member.islnk():
        link_raw = member.linkname
        if not link_raw or link_raw.startswith("/") or link_raw.startswith("\\"):
            raise GitSnapshotError(
                f"Unsafe archive link target {link_raw!r} for entry {raw_name!r}."
            )
        link_base = member_dest.parent if member.issym() else dest_root
        resolved_link = (link_base / link_raw).resolve()
        try:
            resolved_link.relative_to(dest_root)
        except ValueError as exc:
            raise GitSnapshotError(
                f"Archive link target {link_raw!r} for {raw_name!r} escapes snapshot root."
            ) from exc
    return True


_SNAPSHOT_CONFIG_NAMES = frozenset({".codespine.toml", "pyproject.toml", ".gitignore"})


def _should_extract_snapshot_member(member: tarfile.TarInfo) -> bool:
    if member.isdir():
        return True
    return member.name.endswith(".py") or (
        PurePosixPath(member.name).name in _SNAPSHOT_CONFIG_NAMES
    )


def _extract_archive_to_dir(repo_root: Path, ref: str, dest_root: Path) -> None:
    if shutil.which("git") is None:
        raise GitSnapshotError("`git` executable was not found in PATH.")
    with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as spool:
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "archive", "--format=tar", ref],
                stdout=spool,
                stderr=subprocess.PIPE,
                check=False,
            )
        except OSError as exc:
            raise GitSnapshotError(f"Failed to archive git ref {ref!r}: {exc}") from exc
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise GitSnapshotError(
                f"`git archive` failed for ref {ref!r} in {repo_root}"
                + (f": {detail}" if detail else ".")
            )
        spool.seek(0)
        resolved_dest = dest_root.resolve()
        try:
            with tarfile.open(fileobj=spool, mode="r:") as tf:
                members = tf.getmembers()
                safe_members = [
                    member for member in members if _validate_tar_member(member, resolved_dest)
                ]
                for member in safe_members:
                    if not _should_extract_snapshot_member(member):
                        continue
                    rel_parts = PurePosixPath(member.name).parts
                    if len(rel_parts) > 1 and not member.isdir():
                        (resolved_dest.joinpath(*rel_parts[:-1])).mkdir(
                            parents=True, exist_ok=True
                        )
                    tf.extract(member, path=resolved_dest, set_attrs=False, filter="data")
        except (tarfile.TarError, OSError) as exc:
            if isinstance(exc, GitSnapshotError):
                raise
            raise GitSnapshotError(f"Failed to extract git archive for {ref!r}: {exc}") from exc


@contextmanager
def checkout_git_snapshot(targets: tuple[Path, ...], git_ref: str) -> Iterator[GitSnapshot]:
    """Extract a read-only git archive snapshot for *targets* at *git_ref* and always clean up."""

    ref = _validate_git_ref(git_ref)
    repo_root, rel_targets = _resolve_repo_root(targets)
    resolved_tree = _verify_git_tree(repo_root, ref)
    with tempfile.TemporaryDirectory(prefix="codespine_git_") as tmp_dir:
        snap_name = repo_root.name or "repo"
        snap_root = (Path(tmp_dir) / snap_name).resolve()
        snap_root.mkdir(parents=True, exist_ok=True)
        _extract_archive_to_dir(repo_root, ref, snap_root)
        mapped = tuple(
            snap_root if rel == PurePosixPath(".") else snap_root / Path(*rel.parts)
            for rel in rel_targets
        )
        yield GitSnapshot(
            repo_root=repo_root,
            snapshot_root=snap_root,
            git_ref=ref,
            resolved_tree=resolved_tree,
            mapped_targets=mapped,
        )
