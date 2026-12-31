"""Tests for v0.1.0 CLI ergonomics: default `.`, `--open`, `show`, `check`, and `init` guide."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import webbrowser
from pathlib import Path

import pytest

from codespine.cli import build_parser, main
from codespine.compare.gate import RECOMMENDED_GATE_RULES, GateRuleError, parse_fail_on_rules


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _write_sample_project(root: Path) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/domain/__init__.py": "",
        "pkg/domain/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    amount: float
    currency: str
""",
        "pkg/api/__init__.py": "",
        "pkg/api/service.py": """
from pkg.domain.models import Invoice

def format_invoice(inv: Invoice) -> str:
    return f"{inv.invoice_id}:{inv.amount}{inv.currency}"
""",
        "pkg/worker/__init__.py": "",
        "pkg/worker/runner.py": """
import os
from pkg.domain.models import Invoice

API_RETRY_URL = os.getenv("API_RETRY_URL", "https://example.invalid")

def process_invoice(inv: Invoice) -> float:
    return inv.amount

def main() -> None:
    inv = Invoice("inv-1", 10.0, "USD")
    process_invoice(inv)

if __name__ == "__main__":
    main()
""",
        "pkg/audit/__init__.py": "",
        "pkg/audit/ledger.py": """
import os
from pkg.domain.models import Invoice

API_RETRY_URL = os.getenv("API_RETRY_URL", "https://fallback.invalid")

def record_invoice(inv: Invoice) -> str:
    return inv.currency
""",
        "pkg/notify/__init__.py": "",
        "pkg/notify/mailer.py": """
from pkg.domain.models import Invoice

def notify_invoice(inv: Invoice) -> str:
    return inv.invoice_id
""",
        "pkg/report/__init__.py": "",
        "pkg/report/export.py": """
from pkg.domain.models import Invoice

def export_invoice(inv: Invoice) -> tuple[str, float]:
    return inv.invoice_id, inv.amount
""",
        "pkg/cli_entry/__init__.py": "",
        "pkg/cli_entry/app.py": """
from pkg.domain.models import Invoice

def cli_summary(inv: Invoice) -> str:
    return f"{inv.invoice_id}={inv.amount}"
""",
    }
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body.lstrip("\n"), encoding="utf-8")


def test_analyze_defaults_to_cwd_and_open_uses_temp_html(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    _write_sample_project(repo)
    monkeypatch.chdir(repo)

    rc_default = main(["analyze"])
    assert rc_default == 0
    default_out = capsys.readouterr().out
    assert "codespine summary:" in default_out
    assert "Healthy Spines (Protected)" in default_out

    opened_urls: list[str] = []
    temp_paths_created: list[Path] = []

    def _fake_open_ok(url: str) -> bool:
        opened_urls.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", _fake_open_ok)
    try:
        rc_open = main(["analyze", "--open"])
        assert rc_open == 0
        open_out = capsys.readouterr().out
        assert "html=" in open_out
        assert list(repo.rglob("*.html")) == []

        html_arg = open_out.split("html=", 1)[1].strip()
        temp_html = Path(html_arg)
        temp_paths_created.append(temp_html)
        assert temp_html.is_file()
        assert temp_html.name.startswith("codespine-report-")
        assert temp_html.suffix == ".html"
        assert temp_html.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
        assert 'id="codespine-data"' in temp_html.read_text(encoding="utf-8")
        assert opened_urls == [temp_html.resolve().as_uri()]

        explicit_html = tmp_path / "explicit" / "dash.html"
        rc_explicit = main(["analyze", "--html", str(explicit_html), "--open"])
        assert rc_explicit == 0
        assert explicit_html.is_file()
        assert opened_urls[-1] == explicit_html.resolve().as_uri()
        capsys.readouterr()

        monkeypatch.setattr(webbrowser, "open", lambda _url: False)
        rc_false = main(["analyze", "--open"])
        assert rc_false == 0
        cap_false = capsys.readouterr()
        temp_false = Path(cap_false.out.split("html=", 1)[1].strip())
        temp_paths_created.append(temp_false)
        assert str(temp_false.resolve()) in cap_false.err

        def _fake_open_err(_url: str) -> bool:
            raise webbrowser.Error("no display")

        monkeypatch.setattr(webbrowser, "open", _fake_open_err)
        rc_err = main(["analyze", "--open"])
        assert rc_err == 0
        cap_err = capsys.readouterr()
        temp_err = Path(cap_err.out.split("html=", 1)[1].strip())
        temp_paths_created.append(temp_err)
        assert str(temp_err.resolve()) in cap_err.err

        def _fake_open_oserror(_url: str) -> bool:
            raise OSError("xdg-open missing")

        monkeypatch.setattr(webbrowser, "open", _fake_open_oserror)
        rc_os = main(["analyze", "--open"])
        assert rc_os == 0
        cap_os = capsys.readouterr()
        temp_os = Path(cap_os.out.split("html=", 1)[1].strip())
        temp_paths_created.append(temp_os)
        assert str(temp_os.resolve()) in cap_os.err
    finally:
        for p in temp_paths_created:
            p.unlink(missing_ok=True)


def test_recommended_fail_on_preset_and_check_parser_help() -> None:
    assert RECOMMENDED_GATE_RULES == (
        "new-hotspot",
        "worse-hotspot",
        "new-shadow",
        "new-private-bypass",
        "new-exact-clone",
        "new-oversized-func",
    )
    assert parse_fail_on_rules("recommended") == RECOMMENDED_GATE_RULES
    assert parse_fail_on_rules("new-shadow,recommended,debt-increase") == (
        "new-shadow",
        "new-hotspot",
        "worse-hotspot",
        "new-private-bypass",
        "new-exact-clone",
        "new-oversized-func",
        "debt-increase",
    )
    with pytest.raises(GateRuleError) as exc_info:
        parse_fail_on_rules("bad-rule")
    assert "recommended" in str(exc_info.value)

    parser = build_parser()
    check_sub = next(
        action.choices["check"]
        for action in parser._actions
        if hasattr(action, "choices")
        and isinstance(action.choices, dict)
        and "check" in action.choices
    )
    fail_on_action = next(a for a in check_sub._actions if "--fail-on" in a.option_strings)
    assert fail_on_action.default == "recommended"
    assert fail_on_action.help is not None
    assert ",".join(RECOMMENDED_GATE_RULES) in fail_on_action.help


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable required")
def test_check_presets_latest_remote_main_and_error_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tmp_root = Path(tempfile.gettempdir())
    before_tmp = {p.name for p in tmp_root.glob("codespine_git_*")}

    bare_origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(bare_origin)], check=True, capture_output=True)

    repo = tmp_path / "work_repo"
    _init_git_repo(repo)
    _write_sample_project(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Initial baseline")
    base_sha = _git(repo, "rev-parse", "HEAD")
    short_base = _git(repo, "rev-parse", "--short", base_sha)
    _git(repo, "remote", "add", "origin", str(bare_origin))
    _git(repo, "push", "-u", "origin", "main")

    monkeypatch.chdir(repo)

    # 1. Clean working tree -> `codespine check` (default latest + recommended) passes in 1 line.
    rc_clean = main(["check"])
    assert rc_clean == 0
    out_clean = capsys.readouterr().out.strip()
    assert "\n" not in out_clean
    assert out_clean.startswith(f"codespine check (vs latest@{short_base}): PASS |")
    assert "0 new issues" in out_clean

    # 2. Uncommitted parallel shadow -> `codespine check` fails with exit code 1.
    shadow_file = repo / "pkg" / "api" / "shadow.py"
    shadow_file.write_text(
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
    rc_dirty = main(["check"])
    assert rc_dirty == 1
    out_dirty = capsys.readouterr().out
    assert f"codespine check (vs latest@{short_base}): FAIL |" in out_dirty
    assert "`new-shadow`" in out_dirty

    # 3. Branch `feat/demo` without upstream: commit shadow after pushing an earlier branch commit.
    shadow_file.unlink()
    _git(repo, "checkout", "-b", "feat/demo")
    (repo / "pkg" / "api" / "helper.py").write_text(
        "def ping() -> str:\n    return 'pong'\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add helper on feature branch")
    feat_base_sha = _git(repo, "rev-parse", "HEAD")
    short_feat_base = _git(repo, "rev-parse", "--short", feat_base_sha)

    # Without upstream, `--base remote` fails cleanly with exit code 2.
    rc_no_upstream = main(["check", "--base", "remote"])
    assert rc_no_upstream == 2
    assert "upstream" in capsys.readouterr().err.lower()

    # Push feature branch upstream, then commit a parallel shadow locally.
    _git(repo, "push", "-u", "origin", "feat/demo")
    shadow_file.write_text(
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
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Commit shadow DTO on feature branch")

    # `latest` vs HEAD is clean (PASS, exit 0), while `--base main` and `--base remote` catch it!
    assert main(["check"]) == 0
    assert "PASS |" in capsys.readouterr().out

    rc_main = main(["check", "--base", "main"])
    assert rc_main == 1
    out_main = capsys.readouterr().out
    assert f"codespine check (vs main@{short_base}): FAIL |" in out_main
    assert "`new-shadow`" in out_main

    rc_remote = main(["check", "--base", "remote"])
    assert rc_remote == 1
    out_remote = capsys.readouterr().out
    assert f"codespine check (vs remote:origin/feat/demo@{short_feat_base}): FAIL |" in out_remote
    assert "`new-shadow`" in out_remote

    # Deleting local `main` causes `--base main` to fall back to `origin/main`.
    _git(repo, "branch", "-D", "main")
    rc_origin_main = main(["check", "--base", "main"])
    assert rc_origin_main == 1
    assert f"codespine check (vs origin/main@{short_base}): FAIL |" in capsys.readouterr().out

    # Without `main` / `origin/main`, `--base main` falls back to `master`.
    _git(repo, "branch", "-f", "master", base_sha)
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    rc_master = main(["check", "--base", "main"])
    assert rc_master == 1
    assert f"codespine check (vs master@{short_base}): FAIL |" in capsys.readouterr().out

    # Explicit git ref `HEAD~1` and SHA prefix both work cleanly.
    rc_head_prev = main(["check", "--base", "HEAD~1"])
    assert rc_head_prev == 1
    assert f"codespine check (vs HEAD~1@{short_feat_base}): FAIL |" in capsys.readouterr().out

    # Explicit SHA prefix simplifies label to short SHA and writes optional artifacts.
    diff_md = tmp_path / "check.md"
    diff_json = tmp_path / "check.json"
    rc_sha = main(
        [
            "check",
            "--base",
            base_sha[:8],
            "--diff-md",
            str(diff_md),
            "--diff-json",
            str(diff_json),
        ]
    )
    assert rc_sha == 1
    out_sha = capsys.readouterr().out
    assert f"codespine check (vs {short_base}): FAIL |" in out_sha
    assert diff_md.is_file()
    assert diff_json.is_file()
    assert json.loads(diff_json.read_text(encoding="utf-8"))["gate_passed"] is False

    # Error exit code 2 cases + zero temp leak check.
    assert main(["check", "--md-token-budget", "50"]) == 2
    assert main(["check", "--fail-on", "unknown-rule"]) == 2
    assert main(["check", "--base", "missing-branch-xyz"]) == 2
    capsys.readouterr()

    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    (non_git / "mod.py").write_text("class Plain:\n    x: int\n", encoding="utf-8")
    assert main(["check", str(non_git)]) == 2
    assert "not inside a git repository" in capsys.readouterr().err

    after_tmp = {p.name for p in tmp_root.glob("codespine_git_*")}
    assert after_tmp == before_tmp


def test_show_overview_query_json_single_module_and_no_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "show_repo"
    _write_sample_project(repo)
    (repo / "pkg" / "local_only.py").write_text(
        """
from dataclasses import dataclass

@dataclass
class SoloDraft:
    draft_id: str
    title: str

def use_solo_draft() -> str:
    draft = SoloDraft(draft_id="d1", title="hello")
    return draft.title
""".lstrip(),
        encoding="utf-8",
    )
    (repo / "pkg" / "multi_shell.py").write_text(
        """
from dataclasses import dataclass

@dataclass
class Order:
    order_ref: str
    market_symbol: str
    trade_side: str
    venue_code: str
    account_tag: str
    qty: float

@dataclass
class OrderItem:
    item_id: str
    order_ref: str
""".lstrip(),
        encoding="utf-8",
    )
    (repo / "pkg" / "wire_dto.py").write_text(
        """
from dataclasses import dataclass
from pkg.multi_shell import Order

@dataclass
class OrderWireDto:  # codespine: ignore[PARALLEL_SHADOWS] -- Public wire DTO
    order_ref: str
    market_symbol: str
    trade_side: str
    venue_code: str
    account_tag: str
    quantity: float

def convert_order(ord_obj: Order) -> OrderWireDto:
    return OrderWireDto(
        order_ref=ord_obj.order_ref,
        market_symbol=ord_obj.market_symbol,
        trade_side=ord_obj.trade_side,
        venue_code=ord_obj.venue_code,
        account_tag=ord_obj.account_tag,
        quantity=ord_obj.qty,
    )
""".lstrip(),
        encoding="utf-8",
    )
    runner_file = repo / "pkg" / "worker" / "runner.py"
    replacement_block = (
        "    from pkg.local_only import use_solo_draft\n"
        "    from pkg.multi_shell import Order, OrderItem\n"
        "    from pkg.wire_dto import convert_order\n"
        "    use_solo_draft()\n"
        '    convert_order(Order("o1", "BTC", "BUY", "SG", "acct", 1.0))\n'
        '    _ = OrderItem("i1", "o1").item_id\n'
        '    inv = Invoice("inv-1", 10.0, "USD")'
    )
    runner_file.write_text(
        runner_file.read_text(encoding="utf-8").replace(
            '    inv = Invoice("inv-1", 10.0, "USD")',
            replacement_block,
        ),
        encoding="utf-8",
    )

    # 1. Cold-start overview mode (default `.` via chdir and explicit `-t`).
    monkeypatch.chdir(repo)
    rc_overview = main(["show"])
    assert rc_overview == 0
    out_overview = capsys.readouterr().out
    assert "Protected Core Contracts (HEALTHY_SPINE" in out_overview
    assert "Invoice" in out_overview
    assert "invoice_id" in out_overview
    assert "Entrypoints" in out_overview
    assert "Config Ingress" in out_overview
    assert "API_RETRY_URL" in out_overview
    assert "default_conflict" in out_overview

    rc_overview_json = main(["show", "-t", str(repo), "--json"])
    assert rc_overview_json == 0
    overview_data = json.loads(capsys.readouterr().out)
    assert "protected_core_contracts" in overview_data
    assert any(
        item["canonical_name"] == "Invoice" for item in overview_data["protected_core_contracts"]
    )

    # 2. Case-insensitive query mode on HEALTHY_SPINE concept.
    rc_query = main(["show", "invoice", "-t", str(repo)])
    assert rc_query == 0
    out_query = capsys.readouterr().out
    assert "[PROTECTED HEALTHY_SPINE]" in out_query
    assert "pkg/domain/models.py" in out_query
    assert "Producers" in out_query
    assert "Consumers" in out_query

    # 3. Single-module concept works by default (`min_modules=1` in query mode).
    rc_solo = main(["show", "SoloDraft", "-t", str(repo)])
    assert rc_solo == 0
    assert "SoloDraft" in capsys.readouterr().out

    rc_solo_filtered = main(["show", "SoloDraft", "-t", str(repo), "--min-modules", "2"])
    assert rc_solo_filtered == 0
    expected_miss = "No data concepts, config inputs, or hygiene findings matching 'SoloDraft'"
    assert expected_miss in capsys.readouterr().out

    # 3b. Multi-shell concept card & exact -> prefix -> substring ranking.
    rc_order = main(["show", "Order", "-t", str(repo), "--top", "1"])
    assert rc_order == 0
    out_order = capsys.readouterr().out
    assert "### `Order`" in out_order
    assert "Field Diff" in out_order
    assert "Suppressions" in out_order
    assert "Public wire DTO" in out_order
    assert "### `OrderItem`" not in out_order

    rc_sub = main(["show", "WireDto", "-t", str(repo)])
    assert rc_sub == 0
    assert "### `Order`" in capsys.readouterr().out

    rc_prefix_vs_sub = main(["show", "ord", "-t", str(repo), "--json"])
    assert rc_prefix_vs_sub == 0
    q_concepts = json.loads(capsys.readouterr().out)["concepts"]
    ranked_names = [item["canonical_name"] for item in q_concepts]
    assert ranked_names[0] == "Order"

    # 4. Also cover `ShowMarkdownRenderer` overview when hotspots and scattered config exist.
    from codespine.ir.boundary import ConfigIngressSummary
    from codespine.ir.report import (
        AnalysisReport,
        ConceptShell,
        DataConcept,
        FieldDiff,
        FrictionBreakdown,
        ReportSummary,
        ScanStats,
        SpineMetrics,
    )
    from codespine.renderers import ShowMarkdownRenderer

    hotspot_concept = DataConcept(
        concept_id="typed:pkg.HotOrder",
        canonical_name="HotOrder",
        primary_kind="typed",
        spine_score=80.0,
        spine_metrics=SpineMetrics(1, 2, 2, 6, 8, 9, 2, 6, 1),
        friction_score=42.0,
        friction_breakdown=FrictionBreakdown(25.0, 17.0, 0.0, 0.0),
        zone="refactor_hotspot",
        pattern_tags=("PARALLEL_SHADOWS", "PRIVATE_BYPASS"),
        aliases={"hot_order": 3},
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.HotOrder",
                name="HotOrder",
                detail_kind="dataclass",
                module_id="pkg",
                file_path="/repo/pkg/hot.py",
                line=5,
                fields=("order_id", "amount"),
                module_reach=6,
                ref_count=8,
            ),
        ),
        relations=(),
        field_diff=FieldDiff(
            shared_fields=("order_id", "amount"), shell_only_fields={}, rename_pairs=()
        ),
        producers=("pkg.make",),
        consumers=("pkg.use",),
        friction_sites=(),
    )
    synthetic = AnalysisReport(
        targets=("/repo",),
        stats=ScanStats(5, 5, 2, 4, 1, 0, 0, 0, 1),
        concepts=(hotspot_concept,),
        summary=ReportSummary(
            zone_counts={"refactor_hotspot": 1},
            top_hotspot_ids=("typed:pkg.HotOrder",),
            healthy_spine_ids=(),
        ),
        config_ingress=(
            ConfigIngressSummary(
                ingress_id="env_var:SCATTERED_KEY",
                source_kind="env_var",
                key="SCATTERED_KEY",
                status="scattered",
                modules=("pkg.a", "pkg.b"),
                default_values=(),
                crystallized_concept_ids=(),
                sites=("/repo/pkg/a.py:1", "/repo/pkg/b.py:2"),
            ),
        ),
    )
    overview_with_hotspot = ShowMarkdownRenderer().render(synthetic)
    assert "Refactor Hotspots (1)" in overview_with_hotspot
    assert "debt_per_module=" in overview_with_hotspot
    assert "HotOrder" in overview_with_hotspot
    assert "SCATTERED_KEY" in overview_with_hotspot
    assert "scattered" in overview_with_hotspot

    # 4. Query JSON payload & config_ingress matching.
    rc_qjson = main(["show", "Invoice", "-t", str(repo), "--json"])
    assert rc_qjson == 0
    qdata = json.loads(capsys.readouterr().out)
    assert qdata["query"] == "Invoice"
    assert qdata["match_count"] >= 1
    assert qdata["concepts"][0]["canonical_name"] == "Invoice"

    rc_cfg = main(["show", "API_RETRY_URL", "-t", str(repo)])
    assert rc_cfg == 0
    assert "API_RETRY_URL" in capsys.readouterr().out

    # 5. Missing concept exits 0 with clear message.
    rc_miss = main(["show", "NonExistentConceptXYZ", "-t", str(repo)])
    assert rc_miss == 0
    assert (
        "No data concepts, config inputs, or hygiene findings matching 'NonExistentConceptXYZ'"
        in capsys.readouterr().out
    )

    rc_miss_json = main(["show", "NonExistentConceptXYZ", "-t", str(repo), "--json"])
    assert rc_miss_json == 0
    assert json.loads(capsys.readouterr().out) == {
        "query": "NonExistentConceptXYZ",
        "match_count": 0,
        "concepts": [],
        "config_ingress": [],
        "hygiene_clones": [],
        "hygiene_oversized": [],
    }

    # 6. Invalid numeric flags exit 2.
    assert main(["show", "-t", str(repo), "--top", "0"]) == 2
    assert main(["show", "-t", str(repo), "--min-modules", "0"]) == 2
    capsys.readouterr()


def test_init_prints_agent_guide_and_print_agent_guide_is_side_effect_free(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    guide_only_dir = tmp_path / "guide_only"
    guide_only_dir.mkdir()
    rc_guide = main(["init", str(guide_only_dir), "--print-agent-guide"])
    assert rc_guide == 0
    assert not (guide_only_dir / ".codespine.toml").exists()
    guide_out = capsys.readouterr().out
    assert "CLAUDE.md" in guide_out
    assert "AGENTS.md" in guide_out
    assert "codespine show" in guide_out
    assert "codespine check" in guide_out

    init_dir = tmp_path / "init_proj"
    init_dir.mkdir()
    rc_init = main(["init", str(init_dir)])
    assert rc_init == 0
    init_out = capsys.readouterr().out
    first_line = init_out.splitlines()[0]
    assert first_line.startswith("wrote ")
    assert str(init_dir / ".codespine.toml") in first_line
    assert (init_dir / ".codespine.toml").is_file()
    assert "components" in init_out
    assert "CLAUDE.md" in init_out
    assert "AGENTS.md" in init_out
    assert "codespine show" in init_out
    assert "codespine check" in init_out
    assert "file:line" in init_out


def test_cli_version_flag_matches_package_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import codespine

    assert codespine.__version__ == "0.2.1"
    for flag in ("--version", "-V"):
        rc = main([flag])
        assert rc == 0
        assert capsys.readouterr().out.strip() == f"codespine {codespine.__version__}"
