"""Focused tests for CLI flags, multi-root scanning, error handling, and public API."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from codespine import AnalyzeOptions, analyze_paths
from codespine._git_snapshot import (
    GitSnapshotError,
    _extract_archive_to_dir,
    checkout_git_snapshot,
)
from codespine.cli import main


def test_cli_multi_root_outputs_and_parse_error_tolerance(tmp_path: Path, capsys) -> None:
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    (repo_a / "pkg_a").mkdir(parents=True)
    (repo_b / "pkg_b").mkdir(parents=True)
    (repo_a / "tests").mkdir(parents=True)

    (repo_a / "pkg_a" / "models.py").write_text(
        "from dataclasses import dataclass\n\n@dataclass\nclass Trade:\n"
        "    sym: str\n    qty: float\n",
        encoding="utf-8",
    )
    (repo_b / "pkg_b" / "use.py").write_text(
        "from pkg_a.models import Trade\n\ndef handle(trade: Trade) -> str:\n"
        "    return trade.sym\n",
        encoding="utf-8",
    )
    (repo_a / "pkg_a" / "broken.py").write_text("def oops(:\n    pass\n", encoding="utf-8")
    (repo_a / "tests" / "test_ignore.py").write_text(
        "from dataclasses import dataclass\n\n@dataclass\nclass TestOnly:\n    x: int\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out" / "nested"
    rc = main(
        [
            "analyze",
            str(repo_a),
            str(repo_b),
            "--html",
            str(out_dir / "report.html"),
            "--md",
            str(out_dir / "report.md"),
            "--json",
            str(out_dir / "report.json"),
            "--facts-json",
            str(out_dir / "facts.json"),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "parse_errors=1" in captured.out
    assert "entrypoints=" in captured.out
    assert "config_inputs=" in captured.out
    assert "zombies=" in captured.out

    report_data = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    facts_data = json.loads((out_dir / "facts.json").read_text(encoding="utf-8"))
    assert report_data["stats"]["parse_error_count"] == 1
    assert report_data["schema_version"] == "codespine-report/v5"
    assert facts_data["schema_version"] == "codespine-facts/v4"
    type_names = {t["name"] for m in facts_data["modules"] for t in m["types"]}
    assert "Trade" in type_names
    assert "TestOnly" not in type_names
    assert (out_dir / "report.html").is_file()
    assert (out_dir / "report.md").is_file()


def test_cli_terminal_summary_and_exit_code_2_on_invalid_inputs(tmp_path: Path, capsys) -> None:
    rc_missing = main(["analyze", str(tmp_path / "does_not_exist")])
    assert rc_missing == 2
    assert "does not exist" in capsys.readouterr().err

    rc_bad_top = main(["analyze", str(tmp_path), "--top", "0"])
    assert rc_bad_top == 2
    assert "top must be >= 1" in capsys.readouterr().err

    src = tmp_path / "single.py"
    src.write_text("class Solo:\n    x: int\n", encoding="utf-8")
    rc_ok = main(["analyze", str(src), "--min-modules", "1"])
    assert rc_ok == 0
    out = capsys.readouterr().out
    assert "codespine summary:" in out
    assert "entrypoints=" in out
    assert "config_inputs=" in out
    assert "zones:" in out
    assert "excluded_non_data=" in out
    assert "local_friction=" in out
    assert "zombie=" in out
    assert "Zombie Model Candidates" in out


def test_public_api_exclude_and_include_tests(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pkg" / "keep.py").write_text("class Keep:\n    a: int\n", encoding="utf-8")
    (tmp_path / "pkg" / "skip_me.py").write_text("class Skip:\n    b: int\n", encoding="utf-8")
    (tmp_path / "tests" / "test_extra.py").write_text(
        "class Extra:\n    c: int\n", encoding="utf-8"
    )

    facts_excl, _ = analyze_paths(
        [tmp_path],
        AnalyzeOptions(exclude=("*skip_me.py",), include_tests=True, min_modules=1),
    )
    names = {t.name for m in facts_excl.modules for t in m.types}
    assert "Keep" in names
    assert "Extra" in names
    assert "Skip" not in names


def test_cli_md_token_budget_flag(tmp_path: Path, capsys) -> None:
    (tmp_path / "pkg_a").mkdir()
    (tmp_path / "pkg_b").mkdir()
    (tmp_path / "pkg_a" / "m.py").write_text(
        "from dataclasses import dataclass\n\n@dataclass\nclass Alpha:\n    a: str\n    b: int\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg_b" / "n.py").write_text(
        "from pkg_a.m import Alpha\n\ndef read_alpha(x: Alpha) -> str:\n    return x.a\n",
        encoding="utf-8",
    )

    md_out = tmp_path / "brief.md"
    rc = main(["analyze", str(tmp_path), "--md", str(md_out), "--md-token-budget", "300"])
    assert rc == 0
    assert md_out.is_file()
    assert len(md_out.read_text(encoding="utf-8")) <= 300 * 4 + 300

    rc_bad = main(["analyze", str(tmp_path), "--md-token-budget", "50"])
    assert rc_bad == 2
    assert "md_token_budget must be >= 100" in capsys.readouterr().err


def test_self_scan_entrypoints_and_zero_hotspots() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    src_dir = repo_root / "src"
    facts, report = analyze_paths([src_dir], AnalyzeOptions(min_modules=2))
    ep_ids = {ep.entrypoint_id for ep in facts.entrypoints}
    assert {"cli_script:codespine", "main_guard:codespine.cli", "public_export:codespine"} <= ep_ids
    zc = report.summary.zone_counts
    assert zc.get("refactor_hotspot", 0) == 0
    assert zc.get("local_friction", 0) == 0
    assert zc.get("zombie", 0) == 0

    by_id = {ep.entrypoint_id: ep for ep in report.entrypoints}
    cli_ep = by_id["cli_script:codespine"]
    assert "typed:codespine.pipeline.AnalyzeOptions" in cli_ep.config_concept_ids
    core_names = {
        next(c.canonical_name for c in report.concepts if c.concept_id == cid)
        for cid in cli_ep.core_concept_ids
    }
    assert {"CodeFacts", "AnalysisReport"} <= core_names


def test_cli_bundle_dir_standalone_combined_and_error(tmp_path: Path, capsys) -> None:
    (tmp_path / "pkg_a").mkdir()
    (tmp_path / "pkg_b").mkdir()
    (tmp_path / "pkg_a" / "models.py").write_text(
        "from dataclasses import dataclass\n\n@dataclass\nclass Item:\n    k: str\n    v: int\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg_b" / "use.py").write_text(
        "from pkg_a.models import Item\n\ndef read_item(it: Item) -> str:\n    return it.k\n",
        encoding="utf-8",
    )

    bundle_dir = tmp_path / "bundle"
    rc = main(["analyze", str(tmp_path), "--bundle-dir", str(bundle_dir)])
    assert rc == 0
    out = capsys.readouterr().out
    assert f"bundle-dir={bundle_dir}" in out
    assert "codespine summary:" not in out
    assert (bundle_dir / "index.json").is_file()
    idx = json.loads((bundle_dir / "index.json").read_text(encoding="utf-8"))
    assert idx["schema_version"] == "codespine-bundle-index/v1"
    assert len(idx["healthy_concepts"]) == 1
    assert (bundle_dir / idx["healthy_concepts"][0]["detail_path"]).is_file()

    # Combined mode with --html, --md, --json, and --bundle-dir simultaneously
    combo_dir = tmp_path / "combo"
    rc_combo = main(
        [
            "analyze",
            str(tmp_path),
            "--html",
            str(combo_dir / "report.html"),
            "--md",
            str(combo_dir / "report.md"),
            "--json",
            str(combo_dir / "report.json"),
            "--bundle-dir",
            str(combo_dir / "bundle"),
        ]
    )
    assert rc_combo == 0
    combo_out = capsys.readouterr().out
    assert f"json={combo_dir / 'report.json'}" in combo_out
    assert f"bundle-dir={combo_dir / 'bundle'}" in combo_out
    assert f"md={combo_dir / 'report.md'}" in combo_out
    assert f"html={combo_dir / 'report.html'}" in combo_out
    assert (combo_dir / "report.html").is_file()
    assert (combo_dir / "report.md").is_file()
    assert (combo_dir / "report.json").is_file()
    assert (combo_dir / "bundle" / "index.json").is_file()

    bad_file = tmp_path / "not_a_dir"
    bad_file.write_text("file", encoding="utf-8")
    rc_err = main(["analyze", str(tmp_path), "--bundle-dir", str(bad_file)])
    assert rc_err == 2
    assert "failed writing output artifact" in capsys.readouterr().err


def test_checkout_git_snapshot_skips_non_source_assets_and_validates_unsafe_tar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "snap_repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "assets").mkdir(parents=True)
    (repo / "bench").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".codespine.toml").write_text('preset = "default"\n', encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    (repo / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nFAKE")
    (repo / "bench" / "huge.json").write_text('{"k": 1}\n', encoding="utf-8")
    (repo / "docs" / "notes.md").write_text("# readme\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True)

    with checkout_git_snapshot((repo,), "main") as snap:
        root = snap.snapshot_root
        assert (root / "pkg" / "mod.py").is_file()
        assert (root / ".codespine.toml").is_file()
        assert (root / "pyproject.toml").is_file()
        assert (root / ".gitignore").is_file()
        assert not (root / "assets" / "logo.png").exists()
        assert not (root / "bench" / "huge.json").exists()
        assert not (root / "docs" / "notes.md").exists()

    # Non-Python unsafe tar entries (e.g. traversal .png) must still fail full member validation.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:") as tf:
        info = tarfile.TarInfo("../../evil.png")
        payload = b"bad"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    raw_tar = buf.getvalue()

    def _fake_git_archive(cmd, stdout=None, stderr=None, check=False):
        if stdout is not None:
            stdout.write(raw_tar)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr("codespine._git_snapshot.subprocess.run", _fake_git_archive)
    dest = tmp_path / "unsafe_dest"
    dest.mkdir()
    with pytest.raises(GitSnapshotError, match="Path traversal"):
        _extract_archive_to_dir(repo, "main", dest)
