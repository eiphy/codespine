"""Codebase-level representation health summary derived from IR 2 DataConcepts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from codespine.ir._primitives import expect_float, expect_nonneg_int


class ConceptHealthView(Protocol):
    """Minimal structural view of a scored DataConcept for HealthSummary calculation."""

    @property
    def zone(self) -> str: ...

    @property
    def friction_score(self) -> float: ...

    @property
    def spine_score(self) -> float: ...

    @property
    def suppressions(self) -> tuple[object, ...]: ...


class HygieneSummaryView(Protocol):
    """Minimal structural view of HygieneSummary for unified HealthSummary aggregation."""

    @property
    def hygiene_debt(self) -> float: ...

    @property
    def exact_clone_count(self) -> int: ...

    @property
    def structural_clone_count(self) -> int: ...

    @property
    def oversized_function_count(self) -> int: ...

    @property
    def severe_oversized_count(self) -> int: ...

    @property
    def suppressed_count(self) -> int: ...


@dataclass(frozen=True, slots=True)
class HealthSummary:
    """Aggregated codebase data-representation and implementation-hygiene debt metrics."""

    representation_debt: float = 0.0
    weighted_mean_friction: float = 0.0
    hotspot_count: int = 0
    local_friction_count: int = 0
    healthy_spine_count: int = 0
    normal_count: int = 0
    zombie_count: int = 0
    suppressed_count: int = 0
    debt_per_module: float = 0.0
    hygiene_debt: float = 0.0
    total_debt: float = 0.0
    total_debt_per_module: float = 0.0
    exact_clone_count: int = 0
    structural_clone_count: int = 0
    oversized_function_count: int = 0
    severe_oversized_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "representation_debt": self.representation_debt,
            "debt_per_module": self.debt_per_module,
            "weighted_mean_friction": self.weighted_mean_friction,
            "hotspot_count": self.hotspot_count,
            "local_friction_count": self.local_friction_count,
            "healthy_spine_count": self.healthy_spine_count,
            "normal_count": self.normal_count,
            "zombie_count": self.zombie_count,
            "suppressed_count": self.suppressed_count,
            "hygiene_debt": self.hygiene_debt,
            "total_debt": self.total_debt,
            "total_debt_per_module": self.total_debt_per_module,
            "exact_clone_count": self.exact_clone_count,
            "structural_clone_count": self.structural_clone_count,
            "oversized_function_count": self.oversized_function_count,
            "severe_oversized_count": self.severe_oversized_count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> HealthSummary:
        rep_debt = expect_float(
            data.get("representation_debt", 0.0), "HealthSummary.representation_debt"
        )
        hygiene_debt = expect_float(data.get("hygiene_debt", 0.0), "HealthSummary.hygiene_debt")
        total_debt = expect_float(
            data.get("total_debt", round(rep_debt + hygiene_debt, 2)),
            "HealthSummary.total_debt",
        )
        return cls(
            representation_debt=rep_debt,
            weighted_mean_friction=expect_float(
                data.get("weighted_mean_friction", 0.0), "HealthSummary.weighted_mean_friction"
            ),
            hotspot_count=expect_nonneg_int(
                data.get("hotspot_count", 0), "HealthSummary.hotspot_count"
            ),
            local_friction_count=expect_nonneg_int(
                data.get("local_friction_count", 0), "HealthSummary.local_friction_count"
            ),
            healthy_spine_count=expect_nonneg_int(
                data.get("healthy_spine_count", 0), "HealthSummary.healthy_spine_count"
            ),
            normal_count=expect_nonneg_int(
                data.get("normal_count", 0), "HealthSummary.normal_count"
            ),
            zombie_count=expect_nonneg_int(
                data.get("zombie_count", 0), "HealthSummary.zombie_count"
            ),
            suppressed_count=expect_nonneg_int(
                data.get("suppressed_count", 0), "HealthSummary.suppressed_count"
            ),
            debt_per_module=expect_float(
                data.get("debt_per_module", 0.0), "HealthSummary.debt_per_module"
            ),
            hygiene_debt=hygiene_debt,
            total_debt=total_debt,
            total_debt_per_module=expect_float(
                data.get("total_debt_per_module", 0.0), "HealthSummary.total_debt_per_module"
            ),
            exact_clone_count=expect_nonneg_int(
                data.get("exact_clone_count", 0), "HealthSummary.exact_clone_count"
            ),
            structural_clone_count=expect_nonneg_int(
                data.get("structural_clone_count", 0), "HealthSummary.structural_clone_count"
            ),
            oversized_function_count=expect_nonneg_int(
                data.get("oversized_function_count", 0), "HealthSummary.oversized_function_count"
            ),
            severe_oversized_count=expect_nonneg_int(
                data.get("severe_oversized_count", 0), "HealthSummary.severe_oversized_count"
            ),
        )


def compute_health_summary(
    concepts: Sequence[ConceptHealthView],
    *,
    module_count: int = 0,
    hygiene: HygieneSummaryView | None = None,
) -> HealthSummary:
    """Compute HealthSummary deterministically from DataConcepts and optional hygiene metrics."""

    active = [c for c in concepts if c.zone != "zombie"]
    representation_debt = round(
        sum(float(c.friction_score) * float(c.spine_score) / 100.0 for c in active),
        2,
    )
    debt_per_module = round(representation_debt / module_count, 2) if module_count > 0 else 0.0
    if active:
        total_weight = sum(max(1.0, float(c.spine_score)) for c in active)
        weighted_sum = sum(float(c.friction_score) * max(1.0, float(c.spine_score)) for c in active)
        weighted_mean_friction = round(weighted_sum / total_weight, 2)
    else:
        weighted_mean_friction = 0.0

    hotspot_count = sum(1 for c in concepts if c.zone == "refactor_hotspot")
    local_friction_count = sum(1 for c in concepts if c.zone == "local_friction")
    healthy_spine_count = sum(1 for c in concepts if c.zone == "healthy_spine")
    normal_count = sum(1 for c in concepts if c.zone == "normal")
    zombie_count = sum(1 for c in concepts if c.zone == "zombie")
    suppressed_count = sum(1 for c in concepts if bool(c.suppressions)) + (
        hygiene.suppressed_count if hygiene is not None else 0
    )

    hygiene_debt = round(float(hygiene.hygiene_debt), 2) if hygiene is not None else 0.0
    total_debt = round(representation_debt + hygiene_debt, 2)
    total_debt_per_module = round(total_debt / module_count, 2) if module_count > 0 else 0.0

    return HealthSummary(
        representation_debt=representation_debt,
        weighted_mean_friction=weighted_mean_friction,
        hotspot_count=hotspot_count,
        local_friction_count=local_friction_count,
        healthy_spine_count=healthy_spine_count,
        normal_count=normal_count,
        zombie_count=zombie_count,
        suppressed_count=suppressed_count,
        debt_per_module=debt_per_module,
        hygiene_debt=hygiene_debt,
        total_debt=total_debt,
        total_debt_per_module=total_debt_per_module,
        exact_clone_count=hygiene.exact_clone_count if hygiene is not None else 0,
        structural_clone_count=hygiene.structural_clone_count if hygiene is not None else 0,
        oversized_function_count=hygiene.oversized_function_count if hygiene is not None else 0,
        severe_oversized_count=hygiene.severe_oversized_count if hygiene is not None else 0,
    )
