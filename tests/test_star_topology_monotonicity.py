"""Tests for star-topology parallel clustering monotonicity and recommended --fail-on defaults."""

from __future__ import annotations

from pathlib import Path

import pytest

from codespine import AnalyzeOptions, analyze_paths, compare_reports
from codespine.cli import build_parser, main

RECOMMENDED_FAIL_ON = (
    "new-hotspot,worse-hotspot,new-shadow,new-private-bypass,new-exact-clone,new-oversized-func"
)


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def _concept_by_shell(report, shell_name: str):
    for concept in report.concepts:
        if concept.canonical_name == shell_name or any(
            sh.name == shell_name for sh in concept.shells
        ):
            return concept
    raise AssertionError(
        f"Shell {shell_name!r} not found in {[c.canonical_name for c in report.concepts]}"
    )


def _build_star_files(*, third_class_name: str | None) -> dict[str, str]:
    files = {
        "core_pkg/__init__.py": "",
        "core_pkg/record.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class CoreRunRecord:
    run_token: str
    queue_lane: str
    dispatch_epoch: int
    batch_window: int
    target_cluster: str
    worker_group: str
    shard_index: int
    retry_budget: int
    memory_mb: int
    cpu_cores: int
    timeout_sec: int
    trace_anchor: str
""",
        "worker_pkg/__init__.py": "",
        "worker_pkg/slot.py": """
from dataclasses import dataclass
from core_pkg.record import CoreRunRecord

@dataclass(frozen=True)
class WorkerSlotRecord:
    run_token: str
    queue_lane: str
    dispatch_epoch: int
    batch_window: int
    target_cluster: str
    worker_group: str
    shard_index: int
    retry_budget: int
    memory_mb: int
    cpu_cores: int
    timeout_ms: int
    slot_lease: str

def build_worker_slot(rec: CoreRunRecord) -> WorkerSlotRecord:
    return WorkerSlotRecord(
        run_token=rec.run_token,
        queue_lane=rec.queue_lane,
        dispatch_epoch=rec.dispatch_epoch,
        batch_window=rec.batch_window,
        target_cluster=rec.target_cluster,
        worker_group=rec.worker_group,
        shard_index=rec.shard_index,
        retry_budget=rec.retry_budget,
        memory_mb=rec.memory_mb,
        cpu_cores=rec.cpu_cores,
        timeout_ms=rec.timeout_sec,
        slot_lease="default",
    )
""",
        "app_alpha/__init__.py": "",
        "app_alpha/runner.py": """
from core_pkg.record import CoreRunRecord

def dispatch_core(rec: CoreRunRecord) -> str:
    return f"{rec.run_token}:{rec.queue_lane}:{rec.trace_anchor}"
""",
        "app_beta/__init__.py": "",
        "app_beta/auditor.py": """
from core_pkg.record import CoreRunRecord

def audit_core(rec: CoreRunRecord) -> int:
    return rec.dispatch_epoch + rec.retry_budget
""",
        "app_gamma/__init__.py": "",
        "app_gamma/metrics.py": """
from core_pkg.record import CoreRunRecord
from worker_pkg.slot import WorkerSlotRecord, build_worker_slot

def record_slot(rec: CoreRunRecord) -> WorkerSlotRecord:
    return build_worker_slot(rec)
""",
    }
    if third_class_name is not None:
        files["proj_pkg/__init__.py"] = ""
        files["proj_pkg/projection.py"] = f"""
from dataclasses import dataclass
from core_pkg.record import CoreRunRecord

@dataclass(frozen=True)
class {third_class_name}:
    run_token: str
    queue_lane: str
    dispatch_epoch: int
    batch_window: int
    target_cluster: str
    timeout_sec: int
    trace_anchor: str

def to_run_projection(rec: CoreRunRecord) -> {third_class_name}:
    return {third_class_name}(
        run_token=rec.run_token,
        queue_lane=rec.queue_lane,
        dispatch_epoch=rec.dispatch_epoch,
        batch_window=rec.batch_window,
        target_cluster=rec.target_cluster,
        timeout_sec=rec.timeout_sec,
        trace_anchor=rec.trace_anchor,
    )
"""
    return files


@pytest.mark.parametrize("third_name", ["AlphaRunProjection", "ZetaRunProjection"])
def test_star_topology_lexical_invariance_and_diff_monotonicity(
    tmp_path: Path,
    third_name: str,
) -> None:
    base_dir = _write_tree(tmp_path / "base", _build_star_files(third_class_name=None))
    head_dir = _write_tree(tmp_path / "head", _build_star_files(third_class_name=third_name))

    _, base_report = analyze_paths([base_dir], AnalyzeOptions(min_modules=2))
    _, head_report = analyze_paths([head_dir], AnalyzeOptions(min_modules=2))

    base_core = _concept_by_shell(base_report, "CoreRunRecord")
    assert base_core.zone == "refactor_hotspot"
    assert {sh.name for sh in base_core.shells} == {"CoreRunRecord", "WorkerSlotRecord"}
    assert ("timeout_sec", "timeout_ms") in base_core.field_diff.rename_pairs

    head_core = _concept_by_shell(head_report, "CoreRunRecord")
    assert {sh.name for sh in head_core.shells} == {
        "CoreRunRecord",
        "WorkerSlotRecord",
        third_name,
    }
    assert ("timeout_sec", "timeout_ms") in head_core.field_diff.rename_pairs
    assert "SCHEMA_CHURN" in head_core.pattern_tags
    assert head_core.friction_breakdown.split_identity > base_core.friction_breakdown.split_identity
    assert head_core.friction_score > base_core.friction_score

    diff = compare_reports(base_report, head_report, fail_on=RECOMMENDED_FAIL_ON)
    assert diff.debt_delta > 0.0
    assert diff.resolved_friction_sites == ()
    assert diff.gate_passed is False
    assert "new-shadow" in diff.failed_rules

    base_json = tmp_path / "base.json"
    head_json = tmp_path / "head.json"
    base_json.write_text(base_report.to_json(), encoding="utf-8")
    head_json.write_text(head_report.to_json(), encoding="utf-8")
    rc = main(["diff", str(base_json), str(head_json), "--fail-on", RECOMMENDED_FAIL_ON])
    assert rc == 1


def test_star_topology_alpha_and_zeta_produce_identical_scores(tmp_path: Path) -> None:
    base_dir = _write_tree(tmp_path / "base", _build_star_files(third_class_name=None))
    alpha_dir = _write_tree(
        tmp_path / "alpha", _build_star_files(third_class_name="AlphaRunProjection")
    )
    zeta_dir = _write_tree(
        tmp_path / "zeta", _build_star_files(third_class_name="ZetaRunProjection")
    )

    _, base_report = analyze_paths([base_dir], AnalyzeOptions(min_modules=2))
    _, alpha_report = analyze_paths([alpha_dir], AnalyzeOptions(min_modules=2))
    _, zeta_report = analyze_paths([zeta_dir], AnalyzeOptions(min_modules=2))

    alpha_core = _concept_by_shell(alpha_report, "CoreRunRecord")
    zeta_core = _concept_by_shell(zeta_report, "CoreRunRecord")
    assert alpha_core.friction_score == zeta_core.friction_score
    assert alpha_core.friction_breakdown == zeta_core.friction_breakdown
    assert alpha_core.spine_score == zeta_core.spine_score
    assert alpha_core.field_diff.rename_pairs == zeta_core.field_diff.rename_pairs

    alpha_diff = compare_reports(base_report, alpha_report, fail_on=RECOMMENDED_FAIL_ON)
    zeta_diff = compare_reports(base_report, zeta_report, fail_on=RECOMMENDED_FAIL_ON)
    assert alpha_diff.debt_delta == zeta_diff.debt_delta
    assert alpha_diff.failed_rules == zeta_diff.failed_rules


def _build_heterogeneous_bridge_files(*, include_b: bool, suppress_b: bool) -> dict[str, str]:
    files = {
        "god_pkg/__init__.py": "",
        "god_pkg/context.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class GodOrderContext:
    order_ref: str
    ledger_book: str
    clearing_hub: str
    trade_venue: str
    retry_policy: str
    queue_shard: str
    dead_letter_topic: str
    backoff_ms: int
""",
        "sub_a_pkg/__init__.py": "",
        "sub_a_pkg/model.py": """
from dataclasses import dataclass
from god_pkg.context import GodOrderContext

@dataclass(frozen=True)
class SubContextA:
    order_ref: str
    ledger_book: str
    clearing_hub: str
    trade_venue: str

def to_sub_a(ctx: GodOrderContext) -> SubContextA:
    return SubContextA(
        order_ref=ctx.order_ref,
        ledger_book=ctx.ledger_book,
        clearing_hub=ctx.clearing_hub,
        trade_venue=ctx.trade_venue,
    )

def to_god_from_a(sub: SubContextA) -> GodOrderContext:
    return GodOrderContext(
        order_ref=sub.order_ref,
        ledger_book=sub.ledger_book,
        clearing_hub=sub.clearing_hub,
        trade_venue=sub.trade_venue,
        retry_policy="default",
        queue_shard="s0",
        dead_letter_topic="dlq",
        backoff_ms=100,
    )
""",
        "use_a_pkg/__init__.py": "",
        "use_a_pkg/consumer.py": """
from sub_a_pkg.model import SubContextA

def read_sub_a(sub: SubContextA) -> str:
    return f"{sub.order_ref}:{sub.ledger_book}"
""",
    }
    if include_b:
        suppress_comment = (
            "  # codespine: ignore[PARALLEL_SHADOWS] -- Intentional retry slice boundary"
            if suppress_b
            else ""
        )
        files["sub_b_pkg/__init__.py"] = ""
        files["sub_b_pkg/model.py"] = f"""
from dataclasses import dataclass
from god_pkg.context import GodOrderContext

@dataclass(frozen=True)
class SubContextB:{suppress_comment}
    retry_policy: str
    queue_shard: str
    dead_letter_topic: str
    backoff_ms: int

def to_sub_b(ctx: GodOrderContext) -> SubContextB:
    return SubContextB(
        retry_policy=ctx.retry_policy,
        queue_shard=ctx.queue_shard,
        dead_letter_topic=ctx.dead_letter_topic,
        backoff_ms=ctx.backoff_ms,
    )

def to_god_from_b(sub: SubContextB) -> GodOrderContext:
    return GodOrderContext(
        order_ref="none",
        ledger_book="none",
        clearing_hub="none",
        trade_venue="none",
        retry_policy=sub.retry_policy,
        queue_shard=sub.queue_shard,
        dead_letter_topic=sub.dead_letter_topic,
        backoff_ms=sub.backoff_ms,
    )
"""
        for idx in range(1, 5):
            files[f"use_b_{idx}/__init__.py"] = ""
            files[f"use_b_{idx}/reader.py"] = f"""
from sub_b_pkg.model import SubContextB

def read_sub_b_{idx}(sub: SubContextB) -> str:
    return f"{{sub.retry_policy}}:{{sub.queue_shard}}:{{sub.dead_letter_topic}}:{{sub.backoff_ms}}"
"""
    return files


def test_heterogeneous_bridge_isolation_anti_bleach_and_suppression(tmp_path: Path) -> None:
    base_dir = _write_tree(
        tmp_path / "base",
        _build_heterogeneous_bridge_files(include_b=False, suppress_b=False),
    )
    head_dir = _write_tree(
        tmp_path / "head",
        _build_heterogeneous_bridge_files(include_b=True, suppress_b=False),
    )
    sup_dir = _write_tree(
        tmp_path / "suppressed",
        _build_heterogeneous_bridge_files(include_b=True, suppress_b=True),
    )

    _, base_report = analyze_paths([base_dir], AnalyzeOptions(min_modules=2))
    _, head_report = analyze_paths([head_dir], AnalyzeOptions(min_modules=2))
    _, sup_report = analyze_paths([sup_dir], AnalyzeOptions(min_modules=2))

    # Anti-snowball isolation: SubContextA and SubContextB must never share a cluster.
    for concept in head_report.concepts:
        sh_names = {sh.name for sh in concept.shells}
        assert not ({"SubContextA", "SubContextB"} <= sh_names)

    god_cluster = _concept_by_shell(head_report, "GodOrderContext")
    assert {sh.name for sh in god_cluster.shells} == {"GodOrderContext", "SubContextA"}

    # Unmerged parallel branch retains PARALLEL_SHADOWS friction and cannot be bleached.
    sub_b = _concept_by_shell(head_report, "SubContextB")
    assert sub_b.spine_score >= 60.0
    assert sub_b.zone != "healthy_spine"
    assert "HEALTHY_SPINE" not in sub_b.pattern_tags
    assert "PARALLEL_SHADOWS" in sub_b.pattern_tags
    assert sub_b.friction_breakdown.split_identity >= 12.0
    assert sub_b.friction_score >= 12.0
    expected_overlap = "Parallel shadow overlapping `god_pkg.context.GodOrderContext`"
    assert any(
        site.kind == "parallel_shadow" and expected_overlap in site.detail
        for site in sub_b.friction_sites
    )

    diff = compare_reports(base_report, head_report, fail_on=RECOMMENDED_FAIL_ON)
    assert diff.debt_delta > 0.0
    assert diff.gate_passed is False
    assert "new-shadow" in diff.failed_rules

    # Inline PARALLEL_SHADOWS suppression clears split_identity and parallel_shadow sites.
    sub_b_sup = _concept_by_shell(sup_report, "SubContextB")
    assert "PARALLEL_SHADOWS" not in sub_b_sup.pattern_tags
    assert sub_b_sup.friction_breakdown.split_identity == 0.0
    assert sub_b_sup.friction_score == 0.0
    assert all(site.kind != "parallel_shadow" for site in sub_b_sup.friction_sites)
    assert any(sup.tag == "PARALLEL_SHADOWS" for sup in sub_b_sup.suppressions)


def test_recommended_fail_on_guardrail_aligned_in_cli_and_readme() -> None:
    parser = build_parser()
    for subcmd in ("analyze", "diff"):
        subparser = next(
            action.choices[subcmd]
            for action in parser._actions
            if hasattr(action, "choices")
            and isinstance(action.choices, dict)
            and subcmd in action.choices
        )
        fail_on_action = next(a for a in subparser._actions if "--fail-on" in a.option_strings)
        assert fail_on_action.help is not None
        assert RECOMMENDED_FAIL_ON in fail_on_action.help

    readme_text = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    assert f"--fail-on {RECOMMENDED_FAIL_ON}" in readme_text
    assert "--fail-on new-hotspot,new-shadow\n" not in readme_text
    assert "--fail-on new-hotspot,new-shadow,new-private-bypass" not in readme_text
