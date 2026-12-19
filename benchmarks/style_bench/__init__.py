"""CodeSpine StyleBench: evaluating coding agents on architectural discipline."""

from __future__ import annotations

from benchmarks.style_bench.evaluator import (
    aggregate_evaluations,
    discover_cases,
    evaluate_candidate,
    load_case,
    materialize_case,
    render_leaderboard_markdown,
)
from benchmarks.style_bench.models import (
    BENIGN_BOUNDARY_KINDS,
    HIGH_PRECISION_DRIFT_KINDS,
    KNOWN_FAMILY_PRICING,
    BenchmarkSuiteReport,
    CaseEvaluation,
    CaseManifest,
    ConditionSummary,
    FunctionalEvalResult,
    ModelPricing,
    OutcomeVerdict,
    RunTelemetry,
    StyleDriftMetrics,
    resolve_model_pricing,
)

__all__ = [
    "BENIGN_BOUNDARY_KINDS",
    "HIGH_PRECISION_DRIFT_KINDS",
    "KNOWN_FAMILY_PRICING",
    "BenchmarkSuiteReport",
    "CaseEvaluation",
    "CaseManifest",
    "ConditionSummary",
    "FunctionalEvalResult",
    "ModelPricing",
    "OutcomeVerdict",
    "RunTelemetry",
    "StyleDriftMetrics",
    "aggregate_evaluations",
    "discover_cases",
    "evaluate_candidate",
    "load_case",
    "materialize_case",
    "render_leaderboard_markdown",
    "resolve_model_pricing",
]
