"""Rendering-agnostic AnalysisReport intermediate representation (IR 2)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, cast

from codespine.ir._primitives import (
    expect_float as _expect_float,
)
from codespine.ir._primitives import (
    expect_int_map as _expect_int_map,
)
from codespine.ir._primitives import (
    expect_mapping as _expect_mapping,
)
from codespine.ir._primitives import (
    expect_seq as _expect_seq,
)
from codespine.ir._primitives import (
    expect_str as _expect_str,
)
from codespine.ir._primitives import (
    expect_str_tuple as _expect_str_tuple,
)
from codespine.ir._primitives import (
    sorted_int_map as _sorted_int_map,
)
from codespine.ir._report_items import (
    _CONCEPT_ZONES,
    _PATTERN_TAGS,
    _SHELL_FLOW_PATTERNS,
    _SHELL_KINDS,
)
from codespine.ir._report_items import (
    SUPPRESSIBLE_PATTERN_TAGS as SUPPRESSIBLE_PATTERN_TAGS,
)
from codespine.ir._report_items import (
    AppliedSuppression as AppliedSuppression,
)
from codespine.ir._report_items import (
    ConceptRelation as ConceptRelation,
)
from codespine.ir._report_items import (
    ConceptShell as ConceptShell,
)
from codespine.ir._report_items import (
    ConceptZone as ConceptZone,
)
from codespine.ir._report_items import (
    FieldDiff as FieldDiff,
)
from codespine.ir._report_items import (
    FieldUsageSummary as FieldUsageSummary,
)
from codespine.ir._report_items import (
    FrictionBreakdown as FrictionBreakdown,
)
from codespine.ir._report_items import (
    FrictionSite as FrictionSite,
)
from codespine.ir._report_items import (
    PatternTag as PatternTag,
)
from codespine.ir._report_items import (
    RelationDirection as RelationDirection,
)
from codespine.ir._report_items import (
    RelationKind as RelationKind,
)
from codespine.ir._report_items import (
    ReportSummary as ReportSummary,
)
from codespine.ir._report_items import (
    ScanStats as ScanStats,
)
from codespine.ir._report_items import (
    ShellFlow as ShellFlow,
)
from codespine.ir._report_items import (
    ShellFlowDirection as ShellFlowDirection,
)
from codespine.ir._report_items import (
    ShellFlowPattern as ShellFlowPattern,
)
from codespine.ir._report_items import (
    ShellKind as ShellKind,
)
from codespine.ir._report_items import (
    SpineMetrics as SpineMetrics,
)
from codespine.ir.boundary import ConfigIngressSummary, EntrypointSummary
from codespine.ir.facts import ParseError
from codespine.ir.health import HealthSummary, compute_health_summary
from codespine.ir.hygiene import HygieneReport

REPORT_SCHEMA_VERSION = "codespine-report/v5"
ComponentMode = Literal["explicit", "none"]
_COMPONENT_MODES: frozenset[str] = frozenset({"explicit", "none"})


@dataclass(frozen=True, slots=True)
class DataConcept:
    """Analyzed core data concept with spine score, 4-axis friction, shells, and relations."""

    concept_id: str
    canonical_name: str
    primary_kind: ShellKind
    spine_score: float
    spine_metrics: SpineMetrics
    friction_score: float
    friction_breakdown: FrictionBreakdown
    zone: ConceptZone
    pattern_tags: tuple[PatternTag, ...]
    aliases: dict[str, int]
    shells: tuple[ConceptShell, ...]
    relations: tuple[ConceptRelation, ...]
    field_diff: FieldDiff
    producers: tuple[str, ...]
    consumers: tuple[str, ...]
    friction_sites: tuple[FrictionSite, ...]
    reachable_entrypoints: tuple[str, ...] = ()
    field_usage: FieldUsageSummary = field(default_factory=FieldUsageSummary)
    shell_flow_pattern: ShellFlowPattern = "single_shell"
    shell_flows: tuple[ShellFlow, ...] = ()
    suppressions: tuple[AppliedSuppression, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "primary_kind": self.primary_kind,
            "spine_score": self.spine_score,
            "spine_metrics": self.spine_metrics.to_dict(),
            "friction_score": self.friction_score,
            "friction_breakdown": self.friction_breakdown.to_dict(),
            "zone": self.zone,
            "pattern_tags": list(self.pattern_tags),
            "aliases": _sorted_int_map(self.aliases),
            "shells": [shell.to_dict() for shell in self.shells],
            "relations": [rel.to_dict() for rel in self.relations],
            "field_diff": self.field_diff.to_dict(),
            "producers": list(self.producers),
            "consumers": list(self.consumers),
            "friction_sites": [site.to_dict() for site in self.friction_sites],
            "reachable_entrypoints": list(self.reachable_entrypoints),
            "field_usage": self.field_usage.to_dict(),
            "shell_flow_pattern": self.shell_flow_pattern,
            "shell_flows": [flow.to_dict() for flow in self.shell_flows],
            "suppressions": [sup.to_dict() for sup in self.suppressions],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DataConcept:
        primary_kind = _expect_str(data.get("primary_kind"), "DataConcept.primary_kind")
        if primary_kind not in _SHELL_KINDS:
            raise ValueError(f"DataConcept.primary_kind invalid: {primary_kind!r}")
        zone = _expect_str(data.get("zone"), "DataConcept.zone")
        if zone not in _CONCEPT_ZONES:
            raise ValueError(f"DataConcept.zone invalid: {zone!r}")
        raw_tags = _expect_str_tuple(data.get("pattern_tags", ()), "DataConcept.pattern_tags")
        for tag in raw_tags:
            if tag not in _PATTERN_TAGS:
                raise ValueError(f"DataConcept.pattern_tags invalid: {tag!r}")
        flow_pattern = _expect_str(
            data.get("shell_flow_pattern", "single_shell"), "DataConcept.shell_flow_pattern"
        )
        if flow_pattern not in _SHELL_FLOW_PATTERNS:
            raise ValueError(f"DataConcept.shell_flow_pattern invalid: {flow_pattern!r}")
        raw_usage = data.get("field_usage")
        field_usage = (
            FieldUsageSummary.from_dict(_expect_mapping(raw_usage, "DataConcept.field_usage"))
            if raw_usage is not None
            else FieldUsageSummary()
        )
        return cls(
            concept_id=_expect_str(data.get("concept_id"), "DataConcept.concept_id"),
            canonical_name=_expect_str(data.get("canonical_name"), "DataConcept.canonical_name"),
            primary_kind=cast(ShellKind, primary_kind),
            spine_score=_expect_float(data.get("spine_score"), "DataConcept.spine_score"),
            spine_metrics=SpineMetrics.from_dict(
                _expect_mapping(data.get("spine_metrics"), "DataConcept.spine_metrics")
            ),
            friction_score=_expect_float(data.get("friction_score"), "DataConcept.friction_score"),
            friction_breakdown=FrictionBreakdown.from_dict(
                _expect_mapping(data.get("friction_breakdown"), "DataConcept.friction_breakdown")
            ),
            zone=cast(ConceptZone, zone),
            pattern_tags=cast(tuple[PatternTag, ...], raw_tags),
            aliases=_expect_int_map(data.get("aliases", {}), "DataConcept.aliases"),
            shells=tuple(
                ConceptShell.from_dict(_expect_mapping(item, f"DataConcept.shells[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("shells", ()), "DataConcept.shells")
                )
            ),
            relations=tuple(
                ConceptRelation.from_dict(_expect_mapping(item, f"DataConcept.relations[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("relations", ()), "DataConcept.relations")
                )
            ),
            field_diff=FieldDiff.from_dict(
                _expect_mapping(data.get("field_diff"), "DataConcept.field_diff")
            ),
            producers=_expect_str_tuple(data.get("producers", ()), "DataConcept.producers"),
            consumers=_expect_str_tuple(data.get("consumers", ()), "DataConcept.consumers"),
            friction_sites=tuple(
                FrictionSite.from_dict(_expect_mapping(item, f"DataConcept.friction_sites[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("friction_sites", ()), "DataConcept.friction_sites")
                )
            ),
            reachable_entrypoints=_expect_str_tuple(
                data.get("reachable_entrypoints", ()), "DataConcept.reachable_entrypoints"
            ),
            field_usage=field_usage,
            shell_flow_pattern=cast(ShellFlowPattern, flow_pattern),
            shell_flows=tuple(
                ShellFlow.from_dict(_expect_mapping(item, f"DataConcept.shell_flows[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("shell_flows", ()), "DataConcept.shell_flows")
                )
            ),
            suppressions=tuple(
                AppliedSuppression.from_dict(
                    _expect_mapping(item, f"DataConcept.suppressions[{idx}]")
                )
                for idx, item in enumerate(
                    _expect_seq(data.get("suppressions", ()), "DataConcept.suppressions")
                )
            ),
        )


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    """Top-level IR 2 contract consumed by all output renderers."""

    schema_version: str = REPORT_SCHEMA_VERSION
    targets: tuple[str, ...] = ()
    stats: ScanStats = ScanStats(0, 0, 0, 0, 0, 0, 0, 0, 0)
    parse_errors: tuple[ParseError, ...] = ()
    concepts: tuple[DataConcept, ...] = ()
    summary: ReportSummary = field(default_factory=lambda: ReportSummary({}, (), (), (), ()))
    entrypoints: tuple[EntrypointSummary, ...] = ()
    config_ingress: tuple[ConfigIngressSummary, ...] = ()
    scope_warnings: tuple[str, ...] = ()
    health: HealthSummary | None = None
    component_mode: ComponentMode = "none"
    hygiene: HygieneReport = field(default_factory=HygieneReport)

    def __post_init__(self) -> None:
        if self.health is None:
            object.__setattr__(
                self,
                "health",
                compute_health_summary(
                    self.concepts,
                    module_count=self.stats.module_count,
                    hygiene=self.hygiene.summary,
                ),
            )

    def to_dict(self) -> dict[str, object]:
        resolved_health = (
            self.health
            if self.health is not None
            else compute_health_summary(
                self.concepts,
                module_count=self.stats.module_count,
                hygiene=self.hygiene.summary,
            )
        )
        return {
            "schema_version": self.schema_version,
            "targets": list(self.targets),
            "stats": self.stats.to_dict(),
            "parse_errors": [err.to_dict() for err in self.parse_errors],
            "concepts": [concept.to_dict() for concept in self.concepts],
            "summary": self.summary.to_dict(),
            "entrypoints": [ep.to_dict() for ep in self.entrypoints],
            "config_ingress": [ci.to_dict() for ci in self.config_ingress],
            "scope_warnings": list(self.scope_warnings),
            "health": resolved_health.to_dict(),
            "component_mode": self.component_mode,
            "hygiene": self.hygiene.to_dict(),
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> AnalysisReport:
        schema_version = _expect_str(data.get("schema_version"), "AnalysisReport.schema_version")
        if schema_version != REPORT_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported AnalysisReport schema_version: {schema_version!r} "
                f"(expected {REPORT_SCHEMA_VERSION!r})"
            )
        concepts = tuple(
            DataConcept.from_dict(_expect_mapping(item, f"AnalysisReport.concepts[{idx}]"))
            for idx, item in enumerate(
                _expect_seq(data.get("concepts", ()), "AnalysisReport.concepts")
            )
        )
        stats = ScanStats.from_dict(_expect_mapping(data.get("stats"), "AnalysisReport.stats"))
        raw_hygiene = data.get("hygiene")
        hygiene = (
            HygieneReport.from_dict(_expect_mapping(raw_hygiene, "AnalysisReport.hygiene"))
            if raw_hygiene is not None
            else HygieneReport()
        )
        raw_health = data.get("health")
        health = (
            HealthSummary.from_dict(_expect_mapping(raw_health, "AnalysisReport.health"))
            if raw_health is not None
            else compute_health_summary(
                concepts,
                module_count=stats.module_count,
                hygiene=hygiene.summary,
            )
        )
        component_mode = _expect_str(
            data.get("component_mode", "none"), "AnalysisReport.component_mode"
        )
        if component_mode not in _COMPONENT_MODES:
            raise ValueError(f"AnalysisReport.component_mode invalid: {component_mode!r}")
        return cls(
            schema_version=schema_version,
            targets=_expect_str_tuple(data.get("targets", ()), "AnalysisReport.targets"),
            stats=stats,
            parse_errors=tuple(
                ParseError.from_dict(_expect_mapping(item, f"AnalysisReport.parse_errors[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("parse_errors", ()), "AnalysisReport.parse_errors")
                )
            ),
            concepts=concepts,
            summary=ReportSummary.from_dict(
                _expect_mapping(data.get("summary"), "AnalysisReport.summary")
            ),
            entrypoints=tuple(
                EntrypointSummary.from_dict(
                    _expect_mapping(item, f"AnalysisReport.entrypoints[{idx}]")
                )
                for idx, item in enumerate(
                    _expect_seq(data.get("entrypoints", ()), "AnalysisReport.entrypoints")
                )
            ),
            config_ingress=tuple(
                ConfigIngressSummary.from_dict(
                    _expect_mapping(item, f"AnalysisReport.config_ingress[{idx}]")
                )
                for idx, item in enumerate(
                    _expect_seq(data.get("config_ingress", ()), "AnalysisReport.config_ingress")
                )
            ),
            scope_warnings=_expect_str_tuple(
                data.get("scope_warnings", ()), "AnalysisReport.scope_warnings"
            ),
            health=health,
            component_mode=cast(ComponentMode, component_mode),
            hygiene=hygiene,
        )

    @classmethod
    def from_json(cls, raw: str) -> AnalysisReport:
        loaded = cast(object, json.loads(raw))
        return cls.from_dict(_expect_mapping(loaded, "AnalysisReport"))
