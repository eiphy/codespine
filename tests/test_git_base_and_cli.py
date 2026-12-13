"""End-to-end tests for `--git-base`, `--baseline`, `codespine diff`, and CLI exit codes."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from codespine.cli import main
from codespine.ir.diff import DIFF_SCHEMA_VERSION


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _write_pkg_baseline(repo: Path) -> Path:
    pkg = repo / "pkg"
    (pkg / "domain").mkdir(parents=True)
    (pkg / "api").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "domain" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "api" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "domain" / "models.py").write_text(
        """
from dataclasses import dataclass

@dataclass
class Invoice:
    invoice_id: str
    amount: float
    currency: str
""".lstrip(),
        encoding="utf-8",
    )
    (pkg / "api" / "service.py").write_text(
        """
from pkg.domain.models import Invoice

def format_invoice(inv: Invoice) -> str:
    return f"{inv.invoice_id}:{inv.amount}{inv.currency}"
""".lstrip(),
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Baseline commit")
    return pkg


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable required")
def test_git_base_self_compare_pass_and_shadow_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tmp_root = Path(tempfile.gettempdir())
    before_tmp = {p.name for p in tmp_root.glob("codespine_git_*")}

    repo = tmp_path / "sample_repo"
    _init_git_repo(repo)
    pkg = _write_pkg_baseline(repo)

    # 1. Unchanged repo vs HEAD -> single-line PASS, exit code 0, zero temp dir leak.
    rc_clean = main(
        ["analyze", str(pkg), "--min-modules", "1", "--git-base", "HEAD", "--fail-on", "any"]
    )
    assert rc_clean == 0
    out_clean = capsys.readouterr().out.strip()
    assert "\n" not in out_clean
    assert out_clean.startswith("codespine diff: PASS |")
    assert "+0.00" in out_clean
    assert "0 new issues" in out_clean
    after_tmp = {p.name for p in tmp_root.glob("codespine_git_*")}
    assert after_tmp == before_tmp

    # 2. Introduce parallel dataclass shadow in workspace -> gate `new-shadow` fails (exit code 1).
    (pkg / "api" / "shadow.py").write_text(
        """
from dataclasses import dataclass
from pkg.domain.models import Invoice

@dataclass
class InvoiceDto:
    invoice_id: str
    amount: float
    currency: str

def to_dto(inv: Invoice) -> InvoiceDto:
    return InvoiceDto(inv.invoice_id, inv.amount, inv.currency)
""".lstrip(),
        encoding="utf-8",
    )

    diff_md_path = tmp_path / "out" / "diff.md"
    diff_json_path = tmp_path / "out" / "diff.json"
    rc_fail = main(
        [
            "analyze",
            str(pkg),
            "--min-modules",
            "1",
            "--git-base",
            "HEAD",
            "--fail-on",
            "new-shadow",
            "--diff-md",
            str(diff_md_path),
            "--diff-json",
            str(diff_json_path),
        ]
    )
    assert rc_fail == 1
    out_fail = capsys.readouterr().out
    assert "codespine diff: FAIL |" in out_fail
    assert "`new-shadow`" in out_fail
    assert "parallel_shadow" in out_fail
    assert diff_md_path.is_file()
    assert diff_json_path.is_file()
    diff_payload = json.loads(diff_json_path.read_text(encoding="utf-8"))
    assert diff_payload["schema_version"] == DIFF_SCHEMA_VERSION
    assert diff_payload["gate_passed"] is False
    assert diff_payload["failed_rules"] == ["new-shadow"]

    # 3. Working-tree suppression added uncommitted shows REVIEW REQUIRED in diff.
    (pkg / "api" / "shadow.py").write_text(
        """
from dataclasses import dataclass
from pkg.domain.models import Invoice

@dataclass
class InvoiceDto:  # codespine: ignore[PARALLEL_SHADOWS] -- Public wire DTO
    invoice_id: str
    amount: float
    currency: str

def to_dto(inv: Invoice) -> InvoiceDto:
    return InvoiceDto(inv.invoice_id, inv.amount, inv.currency)
""".lstrip(),
        encoding="utf-8",
    )
    rc_sup = main(["analyze", str(pkg), "--min-modules", "1", "--git-base", "HEAD"])
    assert rc_sup == 0
    out_sup = capsys.readouterr().out
    assert "REVIEW REQUIRED" in out_sup
    assert "Public wire DTO" in out_sup

    # 4. Brand-new target file not present in HEAD works cleanly.
    new_only = repo / "fresh_pkg" / "new_mod.py"
    new_only.parent.mkdir(parents=True)
    new_only.write_text(
        "from dataclasses import dataclass\n\n@dataclass\nclass BrandNew:\n    x: int\n",
        encoding="utf-8",
    )
    rc_brand_new = main(["analyze", str(new_only), "--min-modules", "1", "--git-base", "HEAD"])
    assert rc_brand_new == 0

    after_tmp_end = {p.name for p in tmp_root.glob("codespine_git_*")}
    assert after_tmp_end == before_tmp


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable required")
def test_diff_command_baseline_flag_and_exit_code_2_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    pkg = _write_pkg_baseline(repo)

    base_json = tmp_path / "base.json"
    head_json = tmp_path / "head.json"
    assert main(["analyze", str(pkg), "--min-modules", "1", "--json", str(base_json)]) == 0
    capsys.readouterr()

    # Add a shadow module in head
    (pkg / "api" / "shadow.py").write_text(
        """
from dataclasses import dataclass
from pkg.domain.models import Invoice

@dataclass
class InvoiceShadow:
    invoice_id: str
    amount: float
    currency: str
""".lstrip(),
        encoding="utf-8",
    )
    assert main(["analyze", str(pkg), "--min-modules", "1", "--json", str(head_json)]) == 0
    capsys.readouterr()

    # `codespine diff` pass vs fail
    diff_md = tmp_path / "diff.md"
    diff_json = tmp_path / "diff.json"
    assert main(["diff", str(base_json), str(base_json), "--fail-on", "any"]) == 0
    assert "codespine diff: PASS |" in capsys.readouterr().out

    rc_diff_fail = main(
        [
            "diff",
            str(base_json),
            str(head_json),
            "--fail-on",
            "new-shadow",
            "--md",
            str(diff_md),
            "--json",
            str(diff_json),
        ]
    )
    assert rc_diff_fail == 1
    assert "codespine diff: FAIL |" in capsys.readouterr().out
    assert diff_md.is_file()
    assert diff_json.is_file()

    # `--baseline` gate failure on analyze
    rc_base_fail = main(
        [
            "analyze",
            str(pkg),
            "--min-modules",
            "1",
            "--baseline",
            str(base_json),
            "--fail-on",
            "any",
        ]
    )
    assert rc_base_fail == 1

    # Error exit code 2 cases
    assert main(["diff", str(base_json), str(head_json), "--fail-on", "invalid-rule"]) == 2
    assert main(["diff", str(tmp_path / "missing.json"), str(head_json)]) == 2
    assert main(["diff", str(base_json), str(head_json), "--md-token-budget", "10"]) == 2
    assert (
        main(
            [
                "analyze",
                str(pkg),
                "--baseline",
                str(base_json),
                "--git-base",
                "HEAD",
            ]
        )
        == 2
    )
    assert main(["analyze", str(pkg), "--fail-on", "any"]) == 2
    assert main(["analyze", str(pkg), "--git-base", "nonexistent-ref-xyz"]) == 2
    assert main(["analyze", str(pkg), "--git-base", "--exec=evil"]) == 2

    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    (non_git / "m.py").write_text("class A:\n    x: int\n", encoding="utf-8")
    assert main(["analyze", str(non_git), "--git-base", "HEAD"]) == 2
