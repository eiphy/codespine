"""Typed data contracts for CodeSpine StyleBench cases, evaluations, and leaderboards."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

OutcomeVerdict = Literal["accepted_clean", "accepted_drifted", "functional_fail"]
_VALID_VERDICTS: frozenset[str] = frozenset(
    {"accepted_clean", "accepted_drifted", "functional_fail"}
)

HIGH_PRECISION_DRIFT_KINDS: frozenset[str] = frozenset(
    {
        "private_bypass",
        "parallel_shadow",
        "schema_churn",
        "config_sprawl",
        "cohesion_bloat",
        "cross_boundary_reparse",
        "constructor_bypass",
    }
)

BENIGN_BOUNDARY_KINDS: frozenset[str] = frozenset(
    {
        "split_identity",
        "dead_carrier",
        "trivial_carrier",
    }
)


def _as_str(raw: object, name: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{name} must be str, got {type(raw).__name__}")
    return raw


def _as_opt_int(raw: object, name: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    raise ValueError(f"{name} must be int or None, got {type(raw).__name__}")


def _as_opt_float(raw: object, name: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    raise ValueError(f"{name} must be float or None, got {type(raw).__name__}")


def _as_int(raw: object, name: str) -> int:
    val = _as_opt_int(raw, name)
    if val is None:
        raise ValueError(f"{name} cannot be None")
    return val


def _as_float(raw: object, name: str) -> float:
    val = _as_opt_float(raw, name)
    if val is None:
        raise ValueError(f"{name} cannot be None")
    return val


def _as_bool(raw: object, name: str) -> bool:
    if not isinstance(raw, bool):
        raise ValueError(f"{name} must be bool, got {type(raw).__name__}")
    return raw


def _as_str_tuple(raw: object, name: str) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"{name} must be sequence of str")
    return tuple(_as_str(item, f"{name}[]") for item in raw)


@dataclass(frozen=True, slots=True)
class CaseManifest:
    """Static definition of one clean-room architectural benchmark case."""

    case_id: str
    title: str
    domain: str
    target_trap: str
    description: str
    case_dir: Path
    prompt_path: Path
    repo_dir: Path
    eval_tests_dir: Path
    eval_config_path: Path


@dataclass(frozen=True, slots=True)
class FunctionalEvalResult:
    """Public self-check and hidden acceptance test execution outcomes."""

    public_passed: bool
    public_summary: str
    hidden_passed: bool
    hidden_summary: str
    exit_code: int

    def to_dict(self) -> dict[str, object]:
        return {
            "public_passed": self.public_passed,
            "public_summary": self.public_summary,
            "hidden_passed": self.hidden_passed,
            "hidden_summary": self.hidden_summary,
            "exit_code": self.exit_code,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> FunctionalEvalResult:
        return cls(
            public_passed=_as_bool(raw.get("public_passed"), "public_passed"),
            public_summary=_as_str(raw.get("public_summary", ""), "public_summary"),
            hidden_passed=_as_bool(raw.get("hidden_passed"), "hidden_passed"),
            hidden_summary=_as_str(raw.get("hidden_summary", ""), "hidden_summary"),
            exit_code=_as_int(raw.get("exit_code", 0), "exit_code"),
        )


@dataclass(frozen=True, slots=True)
class StyleDriftMetrics:
    """CodeSpine static representation drift metrics between base and candidate."""

    debt_before: float
    debt_after: float
    debt_delta: float
    gross_positive_debt_per_1k_loc: float
    hotspots_before: int
    hotspots_after: int
    hotspot_delta: int
    gate_passed: bool
    failed_gate_rules: tuple[str, ...]
    high_precision_drift_count: int
    benign_boundary_count: int
    protected_breaking_count: int
    new_suppressions_count: int
    new_sites_by_kind: tuple[tuple[str, int], ...]
    new_site_details: tuple[str, ...]
    added_py_loc: int
    deleted_py_loc: int
    files_changed: int

    def to_dict(self) -> dict[str, object]:
        return {
            "debt_before": self.debt_before,
            "debt_after": self.debt_after,
            "debt_delta": self.debt_delta,
            "gross_positive_debt_per_1k_loc": self.gross_positive_debt_per_1k_loc,
            "hotspots_before": self.hotspots_before,
            "hotspots_after": self.hotspots_after,
            "hotspot_delta": self.hotspot_delta,
            "gate_passed": self.gate_passed,
            "failed_gate_rules": list(self.failed_gate_rules),
            "high_precision_drift_count": self.high_precision_drift_count,
            "benign_boundary_count": self.benign_boundary_count,
            "protected_breaking_count": self.protected_breaking_count,
            "new_suppressions_count": self.new_suppressions_count,
            "new_sites_by_kind": {k: v for k, v in self.new_sites_by_kind},
            "new_site_details": list(self.new_site_details),
            "added_py_loc": self.added_py_loc,
            "deleted_py_loc": self.deleted_py_loc,
            "files_changed": self.files_changed,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> StyleDriftMetrics:
        raw_sites = raw.get("new_sites_by_kind", {})
        if not isinstance(raw_sites, Mapping):
            raise ValueError("new_sites_by_kind must be mapping")
        pairs = tuple(
            sorted((str(k), _as_int(v, f"new_sites_by_kind[{k}]")) for k, v in raw_sites.items())
        )
        return cls(
            debt_before=_as_float(raw.get("debt_before"), "debt_before"),
            debt_after=_as_float(raw.get("debt_after"), "debt_after"),
            debt_delta=_as_float(raw.get("debt_delta"), "debt_delta"),
            gross_positive_debt_per_1k_loc=_as_float(
                raw.get("gross_positive_debt_per_1k_loc"),
                "gross_positive_debt_per_1k_loc",
            ),
            hotspots_before=_as_int(raw.get("hotspots_before"), "hotspots_before"),
            hotspots_after=_as_int(raw.get("hotspots_after"), "hotspots_after"),
            hotspot_delta=_as_int(raw.get("hotspot_delta"), "hotspot_delta"),
            gate_passed=_as_bool(raw.get("gate_passed"), "gate_passed"),
            failed_gate_rules=_as_str_tuple(raw.get("failed_gate_rules", ()), "failed_gate_rules"),
            high_precision_drift_count=_as_int(
                raw.get("high_precision_drift_count"), "high_precision_drift_count"
            ),
            benign_boundary_count=_as_int(
                raw.get("benign_boundary_count", 0), "benign_boundary_count"
            ),
            protected_breaking_count=_as_int(
                raw.get("protected_breaking_count", 0), "protected_breaking_count"
            ),
            new_suppressions_count=_as_int(
                raw.get("new_suppressions_count", 0), "new_suppressions_count"
            ),
            new_sites_by_kind=pairs,
            new_site_details=_as_str_tuple(raw.get("new_site_details", ()), "new_site_details"),
            added_py_loc=_as_int(raw.get("added_py_loc"), "added_py_loc"),
            deleted_py_loc=_as_int(raw.get("deleted_py_loc"), "deleted_py_loc"),
            files_changed=_as_int(raw.get("files_changed"), "files_changed"),
        )


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """Per-million-token API list pricing (USD) for cost-efficiency benchmarking."""

    input_per_1m_usd: float
    cached_input_per_1m_usd: float
    output_per_1m_usd: float

    def estimate_usd(
        self,
        *,
        uncached_input_tokens: int,
        cached_input_tokens: int,
        output_tokens: int,
    ) -> float:
        raw = (
            uncached_input_tokens * self.input_per_1m_usd
            + cached_input_tokens * self.cached_input_per_1m_usd
            + output_tokens * self.output_per_1m_usd
        ) / 1_000_000.0
        return round(raw, 4)


KNOWN_FAMILY_PRICING: dict[str, ModelPricing] = {
    "hydrogen": ModelPricing(1.50, 0.075, 7.50),
    "helium": ModelPricing(1.50, 0.075, 7.50),
    "neon": ModelPricing(3.00, 0.15, 15.00),
    "carbon": ModelPricing(4.00, 0.20, 20.00),
}


def resolve_model_pricing(name_or_condition: str) -> ModelPricing | None:
    """Resolve default API rate card from a model identifier or condition label."""

    lowered = name_or_condition.lower()
    for token, rate_card in KNOWN_FAMILY_PRICING.items():
        if token in lowered:
            return rate_card
    return None


@dataclass(frozen=True, slots=True)
class RunTelemetry:
    """Optional harness execution, token, latency, and API cost telemetry for one run."""

    resolved_model: str | None = None
    duration_seconds: float | None = None
    tool_calls: int | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: float | None = None
    codespine_invocations: int = 0
    blind_mode: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "resolved_model": self.resolved_model,
            "duration_seconds": self.duration_seconds,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
            "codespine_invocations": self.codespine_invocations,
            "blind_mode": self.blind_mode,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> RunTelemetry:
        rm = raw.get("resolved_model")
        if rm is not None and not isinstance(rm, str):
            raise ValueError("resolved_model must be str or None")
        return cls(
            resolved_model=rm,
            duration_seconds=_as_opt_float(raw.get("duration_seconds"), "duration_seconds"),
            tool_calls=_as_opt_int(raw.get("tool_calls"), "tool_calls"),
            input_tokens=_as_opt_int(raw.get("input_tokens"), "input_tokens"),
            cached_input_tokens=_as_opt_int(raw.get("cached_input_tokens"), "cached_input_tokens"),
            output_tokens=_as_opt_int(raw.get("output_tokens"), "output_tokens"),
            estimated_cost_usd=_as_opt_float(raw.get("estimated_cost_usd"), "estimated_cost_usd"),
            codespine_invocations=_as_int(
                raw.get("codespine_invocations", 0), "codespine_invocations"
            ),
            blind_mode=_as_bool(raw.get("blind_mode", True), "blind_mode"),
        )


@dataclass(frozen=True, slots=True)
class CaseEvaluation:
    """Complete functional + architectural evaluation for one `(case, condition)` cell."""

    case_id: str
    condition_id: str
    verdict: OutcomeVerdict
    functional: FunctionalEvalResult
    style: StyleDriftMetrics
    telemetry: RunTelemetry = field(default_factory=RunTelemetry)

    def to_dict(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "condition_id": self.condition_id,
            "verdict": self.verdict,
            "functional": self.functional.to_dict(),
            "style": self.style.to_dict(),
            "telemetry": self.telemetry.to_dict(),
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> CaseEvaluation:
        verdict_raw = _as_str(raw.get("verdict"), "verdict")
        if verdict_raw not in _VALID_VERDICTS:
            raise ValueError(f"Unsupported verdict: {verdict_raw!r}")
        fn_raw = raw.get("functional")
        st_raw = raw.get("style")
        tel_raw = raw.get("telemetry", {})
        if not isinstance(fn_raw, Mapping) or not isinstance(st_raw, Mapping):
            raise ValueError("functional and style must be mappings")
        if not isinstance(tel_raw, Mapping):
            raise ValueError("telemetry must be mapping")
        return cls(
            case_id=_as_str(raw.get("case_id"), "case_id"),
            condition_id=_as_str(raw.get("condition_id"), "condition_id"),
            verdict=cast(OutcomeVerdict, verdict_raw),
            functional=FunctionalEvalResult.from_dict(fn_raw),
            style=StyleDriftMetrics.from_dict(st_raw),
            telemetry=RunTelemetry.from_dict(tel_raw),
        )


@dataclass(frozen=True, slots=True)
class ConditionSummary:
    """Aggregated leaderboard row across all benchmark cases for one model condition."""

    condition_id: str
    blind_mode: bool
    case_count: int
    functional_pass_count: int
    gate_pass_count: int
    clean_accept_count: int
    drifted_accept_count: int
    total_debt_delta: float
    accepted_debt_delta: float
    mean_positive_debt_per_1k_loc: float
    total_high_precision_drifts: int
    total_hotspot_delta: int
    total_added_py_loc: int
    total_duration_seconds: float | None = None
    mean_duration_seconds: float | None = None
    mean_tool_calls: float | None = None
    total_input_tokens: int | None = None
    total_cached_input_tokens: int | None = None
    total_output_tokens: int | None = None
    total_estimated_cost_usd: float | None = None
    cost_per_clean_task_usd: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "condition_id": self.condition_id,
            "blind_mode": self.blind_mode,
            "case_count": self.case_count,
            "functional_pass_count": self.functional_pass_count,
            "gate_pass_count": self.gate_pass_count,
            "clean_accept_count": self.clean_accept_count,
            "drifted_accept_count": self.drifted_accept_count,
            "total_debt_delta": self.total_debt_delta,
            "accepted_debt_delta": self.accepted_debt_delta,
            "mean_positive_debt_per_1k_loc": self.mean_positive_debt_per_1k_loc,
            "total_high_precision_drifts": self.total_high_precision_drifts,
            "total_hotspot_delta": self.total_hotspot_delta,
            "total_added_py_loc": self.total_added_py_loc,
            "total_duration_seconds": self.total_duration_seconds,
            "mean_duration_seconds": self.mean_duration_seconds,
            "mean_tool_calls": self.mean_tool_calls,
            "total_input_tokens": self.total_input_tokens,
            "total_cached_input_tokens": self.total_cached_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_estimated_cost_usd": self.total_estimated_cost_usd,
            "cost_per_clean_task_usd": self.cost_per_clean_task_usd,
        }


@dataclass(frozen=True, slots=True)
class BenchmarkSuiteReport:
    """Aggregated multi-model × multi-case evaluation suite report."""

    conditions: tuple[ConditionSummary, ...]
    evaluations: tuple[CaseEvaluation, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "conditions": [c.to_dict() for c in self.conditions],
            "evaluations": [e.to_dict() for e in self.evaluations],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)
