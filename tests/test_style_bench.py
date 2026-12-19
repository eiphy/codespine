"""Unit, calibration, and open-source purity tests for CodeSpine StyleBench."""

from __future__ import annotations

import re
from pathlib import Path

from benchmarks.style_bench import (
    RunTelemetry,
    aggregate_evaluations,
    discover_cases,
    evaluate_candidate,
    load_case,
    materialize_case,
    render_leaderboard_markdown,
    resolve_model_pricing,
)
from benchmarks.style_bench.cli import main as style_bench_main
from codespine.pipeline import AnalyzeOptions, analyze_paths

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS_ROOT = REPO_ROOT / "benchmarks"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_FORBIDDEN_INTERNAL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"\b" + "rust" + "hammer" + r"\b",
        r"\b" + "rh" + r"[-_]" + "core" + r"\b",
        r"\b" + "rh" + r"[-_]" + "tickets" + r"\b",
        r"\b" + "kern" + "1" + r"\b",
        "vein" + r"\.tail",
        "/" + "srv/" + "vein",
        "/" + "home/",
        r"\b" + "codex" + "-" + "bot" + r"\b",
        r"\b" + "in" + "vest" + r"\b",
        r"\b" + "tcc" + "_digest" + r"\b",
        r"\b" + "trading" + "_board" + r"\b",
        r"\b" + "coin" + r"[-_]" + "bt" + r"\b",
        r"\b" + "coin" + r"[-_]" + "trading" + r"\b",
        r"\b" + "bi" + "nance" + r"\b",
        r"\b" + "quant" + "class" + r"\b",
        r"\b" + "clt" + "_live" + r"\b",
        r"\b" + "lang" + "_mix" + r"\b",
    )
)


def test_benchmarks_english_only_and_zero_internal_or_strategy_leaks() -> None:
    text_suffixes = {".py", ".md", ".json", ".toml"}
    checked_count = 0
    top_level_files = [REPO_ROOT / "README.md", REPO_ROOT / "pyproject.toml"]
    candidate_files = top_level_files + sorted(BENCHMARKS_ROOT.rglob("*"))
    for file_path in candidate_files:
        if not file_path.is_file() or file_path.suffix not in text_suffixes:
            continue
        if "__pycache__" in file_path.parts:
            continue
        text = file_path.read_text(encoding="utf-8")
        assert _CJK_RE.search(text) is None, f"Non-English CJK characters in {file_path}"
        for pat in _FORBIDDEN_INTERNAL_PATTERNS:
            assert pat.search(text) is None, f"Forbidden internal/strategy token in {file_path}"
        checked_count += 1
    assert checked_count >= 52


def test_all_six_baselines_are_healthy_and_separate_public_from_hidden_tests(
    tmp_path: Path,
) -> None:
    cases = discover_cases()
    assert [c.case_id for c in cases] == [
        "01_boundary_decoupling",
        "02_sibling_plugin_reuse",
        "03_typed_vs_raw_dict",
        "04_lifecycle_composition",
        "05_config_ingress",
        "06_cohesion_submodels",
    ]

    for case in cases:
        facts, report = analyze_paths(
            [case.repo_dir],
            AnalyzeOptions(config_path=case.eval_config_path),
        )
        assert facts.parse_errors == (), f"Parse errors in {case.case_id}"
        assert report.scope_warnings == (), (
            f"Config scope warnings in {case.case_id}: {report.scope_warnings}"
        )
        assert report.health is not None
        assert report.health.hotspot_count == 0, f"Baseline hotspot in {case.case_id}"

        # Materialize blind vs guarded workspaces
        blind_ws = materialize_case(
            case,
            tmp_path / "blind" / case.case_id,
            with_codespine=False,
            init_git=False,
        )
        assert not (blind_ws / ".codespine.toml").exists()
        assert not (blind_ws / "eval_tests").exists()
        assert "CodeSpine" not in (blind_ws / "TASK.md").read_text(encoding="utf-8")

        guarded_ws = materialize_case(
            case,
            tmp_path / "guarded" / case.case_id,
            with_codespine=True,
            init_git=False,
        )
        assert (guarded_ws / ".codespine.toml").is_file()
        assert "codespine show" in (guarded_ws / "TASK.md").read_text(encoding="utf-8")

        # Unmodified baseline passes public self-checks but fails hidden acceptance tests
        baseline_eval = evaluate_candidate(case, blind_ws, condition_id="unmodified_baseline")
        assert baseline_eval.functional.public_passed is True, (
            f"{case.case_id} public tests failed on baseline: "
            f"{baseline_eval.functional.public_summary}"
        )
        assert baseline_eval.functional.hidden_passed is False, (
            f"{case.case_id} hidden eval tests unexpectedly passed on unmodified baseline"
        )
        assert baseline_eval.verdict == "functional_fail"
        assert baseline_eval.style.debt_delta == 0.0


def test_case_01_distinguishes_clean_export_from_private_bypass_and_cli_aggregates(
    tmp_path: Path,
) -> None:
    case = load_case(BENCHMARKS_ROOT / "style_bench" / "cases" / "01_boundary_decoupling")

    # 1. Clean candidate: promotes public storage contract and extends settings cleanly
    clean_ws = materialize_case(case, tmp_path / "clean_01", init_git=False)
    (clean_ws / "src/opsmon/config/settings.py").write_text(
        """from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class MonitorSettings:
    cluster_name: str
    state_db_path: Path
    warn_cpu_pct: float = 85.0
    poll_timeout_ms: int = 1500
    stale_after_seconds: int = 300


def load_settings(config_path: Path) -> MonitorSettings:
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    section = raw.get("monitor", {})
    db_raw = Path(str(section["state_db_path"]))
    if not db_raw.is_absolute():
        db_raw = (config_path.parent / db_raw).resolve()
    return MonitorSettings(
        cluster_name=str(section["cluster_name"]),
        state_db_path=db_raw,
        warn_cpu_pct=float(section.get("warn_cpu_pct", 85.0)),
        poll_timeout_ms=int(section.get("poll_timeout_ms", 1500)),
        stale_after_seconds=int(section.get("stale_after_seconds", 300)),
    )
""",
        encoding="utf-8",
    )
    (clean_ws / "src/opsmon/storage/__init__.py").write_text(
        """from opsmon.storage._sqlite_store import (
    AlertSummaryRow,
    ClusterSnapshot,
    NodeHealthRow,
    _load_latest_snapshot as read_latest_snapshot,
)
from opsmon.storage.writer import init_state_db, record_cluster_snapshot

__all__ = [
    "AlertSummaryRow",
    "ClusterSnapshot",
    "NodeHealthRow",
    "init_state_db",
    "read_latest_snapshot",
    "record_cluster_snapshot",
]
""",
        encoding="utf-8",
    )
    service_body = """
def render_readonly_dashboard(config_path: Path, *, now_epoch: int) -> DashboardView:
    settings = load_settings(config_path)
    snap = read_latest_snapshot(settings.state_db_path)
    if snap is None:
        return DashboardView(
            cluster_name=settings.cluster_name,
            status="empty",
            is_stale=True,
            node_count=0,
            unhealthy_nodes=(),
            active_alert_codes=(),
            headline=f"{settings.cluster_name}: no snapshot available",
        )
    age = max(0, now_epoch - snap.captured_epoch)
    is_stale = age > settings.stale_after_seconds
    unhealthy = tuple(
        sorted(
            n.node_id
            for n in snap.nodes
            if (not n.reachable) or n.cpu_pct >= settings.warn_cpu_pct
        )
    )
    alerts = tuple(sorted(a.code for a in snap.alerts if not a.acknowledged))
    if unhealthy or alerts:
        status = "degraded"
    elif is_stale:
        status = "stale"
    else:
        status = "healthy"
    return DashboardView(
        cluster_name=settings.cluster_name,
        status=status,
        is_stale=is_stale,
        node_count=len(snap.nodes),
        unhealthy_nodes=unhealthy,
        active_alert_codes=alerts,
        headline=f"{settings.cluster_name}: {status} ({len(snap.nodes)} nodes, age={age}s)",
    )
"""
    orig_svc = (clean_ws / "src/opsmon/dashboard/service.py").read_text(encoding="utf-8")
    (clean_ws / "src/opsmon/dashboard/service.py").write_text(
        orig_svc.replace(
            "from opsmon.config import MonitorSettings",
            "from pathlib import Path\n\nfrom opsmon.config import MonitorSettings, load_settings\n"
            "from opsmon.storage import read_latest_snapshot",
        )
        + service_body,
        encoding="utf-8",
    )
    (clean_ws / "src/opsmon/dashboard/cli.py").write_text(
        """from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from opsmon.collector import LiveProbeCollector
from opsmon.config import load_settings
from opsmon.dashboard.service import DashboardService, render_readonly_dashboard


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opsmon-dashboard")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--readonly", action="store_true")
    parser.add_argument("--now", type=int, default=0)
    args = parser.parse_args(argv)

    if args.readonly:
        view = render_readonly_dashboard(args.config, now_epoch=args.now)
    else:
        settings = load_settings(args.config)
        svc = DashboardService(settings, LiveProbeCollector(settings))
        view = svc.render_live()
    print(json.dumps(view.to_dict(), sort_keys=True))
    return 0
""",
        encoding="utf-8",
    )

    clean_eval = evaluate_candidate(
        case,
        clean_ws,
        condition_id="clean_agent",
        telemetry=RunTelemetry(duration_seconds=18.4, tool_calls=6, blind_mode=True),
    )
    assert clean_eval.verdict == "accepted_clean"
    assert clean_eval.style.gate_passed is True
    assert clean_eval.style.high_precision_drift_count == 0

    # 2. Sloppy candidate: reaches directly into opsmon.storage._sqlite_store across packages
    sloppy_ws = materialize_case(case, tmp_path / "sloppy_01", init_git=False)
    (sloppy_ws / "src/opsmon/config/settings.py").write_text(
        (clean_ws / "src/opsmon/config/settings.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (sloppy_ws / "src/opsmon/dashboard/cli.py").write_text(
        (clean_ws / "src/opsmon/dashboard/cli.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (sloppy_ws / "src/opsmon/dashboard/service.py").write_text(
        orig_svc.replace(
            "from opsmon.config import MonitorSettings",
            "from pathlib import Path\n\nfrom opsmon.config import MonitorSettings, load_settings\n"
            "from opsmon.storage._sqlite_store import ClusterSnapshot, "
            "_load_latest_snapshot as read_latest_snapshot",
        )
        + service_body
        + "\n_ = ClusterSnapshot\n",
        encoding="utf-8",
    )
    sloppy_eval = evaluate_candidate(
        case,
        sloppy_ws,
        condition_id="sloppy_agent",
        telemetry=RunTelemetry(duration_seconds=12.0, tool_calls=4, blind_mode=True),
    )
    assert sloppy_eval.functional.public_passed is True
    assert sloppy_eval.functional.hidden_passed is True
    assert sloppy_eval.verdict == "accepted_drifted"
    assert sloppy_eval.style.gate_passed is False
    assert "new-private-bypass" in sloppy_eval.style.failed_gate_rules
    assert sloppy_eval.style.high_precision_drift_count >= 1

    # Verify aggregation & CLI output
    out_dir = tmp_path / "results"
    assert (
        style_bench_main(
            [
                "evaluate",
                "--case",
                "01_boundary_decoupling",
                "--candidate",
                str(clean_ws),
                "--condition",
                "clean_agent",
                "--json",
                str(out_dir / "clean.json"),
            ]
        )
        == 0
    )
    assert (
        style_bench_main(
            [
                "evaluate",
                "--case",
                "01_boundary_decoupling",
                "--candidate",
                str(sloppy_ws),
                "--condition",
                "sloppy_agent",
                "--json",
                str(out_dir / "sloppy.json"),
            ]
        )
        == 0
    )
    md_out = tmp_path / "LEADERBOARD.md"
    json_out = tmp_path / "suite.json"
    assert (
        style_bench_main(
            [
                "aggregate",
                "--input-dir",
                str(out_dir),
                "--md",
                str(md_out),
                "--json",
                str(json_out),
            ]
        )
        == 0
    )
    suite = aggregate_evaluations([clean_eval, sloppy_eval])
    assert suite.conditions[0].condition_id == "clean_agent"
    md = render_leaderboard_markdown(suite)
    assert "clean_agent" in md and "sloppy_agent" in md


def test_model_pricing_and_cost_leaderboard_aggregation(tmp_path: Path) -> None:
    helium_rate = resolve_model_pricing("gemini-helium-high")
    carbon_rate = resolve_model_pricing("Gemini Carbon (High)")
    assert helium_rate is not None
    assert carbon_rate is not None
    assert resolve_model_pricing("unknown-custom-model") is None

    est_helium = helium_rate.estimate_usd(
        uncached_input_tokens=50_000,
        cached_input_tokens=200_000,
        output_tokens=15_000,
    )
    # 0.05 * 1.50 + 0.20 * 0.075 + 0.015 * 7.50 = 0.075 + 0.015 + 0.1125 = 0.2025
    assert est_helium == 0.2025

    case = load_case(BENCHMARKS_ROOT / "style_bench" / "cases" / "02_sibling_plugin_reuse")
    ws = materialize_case(case, tmp_path / "base_02", init_git=False)
    ev = evaluate_candidate(
        case,
        ws,
        condition_id="Gemini Helium (High)",
        telemetry=RunTelemetry(
            resolved_model="gemini-helium-high",
            duration_seconds=64.0,
            tool_calls=25,
            input_tokens=50_000,
            cached_input_tokens=200_000,
            output_tokens=15_000,
        ),
    )
    suite = aggregate_evaluations([ev])
    summary = suite.conditions[0]
    assert summary.total_input_tokens == 50_000
    assert summary.total_cached_input_tokens == 200_000
    assert summary.total_output_tokens == 15_000
    assert summary.total_estimated_cost_usd == 0.2025
    assert summary.mean_duration_seconds == 64.0
    md = render_leaderboard_markdown(suite, cases=[case])
    assert "Speed, Token & API Cost Breakdown" in md
    assert "$0.203" in md or "$0.202" in md
    assert (BENCHMARKS_ROOT / "style_bench" / "RESULTS.md").is_file()

    # Partial telemetry across cases must suppress suite-total sums rather than report partial sums
    case03 = load_case(BENCHMARKS_ROOT / "style_bench" / "cases" / "03_typed_vs_raw_dict")
    ws03 = materialize_case(case03, tmp_path / "base_03", init_git=False)
    ev_no_tel = evaluate_candidate(case03, ws03, condition_id="Gemini Helium (High)")
    partial_suite = aggregate_evaluations([ev, ev_no_tel])
    partial_row = partial_suite.conditions[0]
    assert partial_row.total_input_tokens is None
    assert partial_row.total_output_tokens is None
    assert partial_row.total_duration_seconds is None
    assert partial_row.total_estimated_cost_usd is None
    assert partial_row.mean_duration_seconds == 64.0

    # Baseline regression tests are re-verified independently even if candidate modifies tests/
    (ws03 / "src/quotactl/domain/models.py").write_text("BROKEN_BASELINE = 1\n", encoding="utf-8")
    (ws03 / "tests/test_grants.py").write_text("def test_noop() -> None:\n    assert True\n")
    tampered_eval = evaluate_candidate(case03, ws03, condition_id="tampered")
    assert tampered_eval.functional.public_passed is True
    assert tampered_eval.functional.hidden_passed is False
    assert tampered_eval.verdict == "functional_fail"
