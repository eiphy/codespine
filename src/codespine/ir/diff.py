"""DiffReport intermediate representation (`codespine-diff/v2`) for report comparison."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, cast

from codespine.ir._primitives import (
    expect_bool,
    expect_float,
    expect_int,
    expect_mapping,
    expect_seq,
    expect_str,
    expect_str_tuple,
)
from codespine.ir._report_items import (
    _CONCEPT_ZONES,
    _PATTERN_TAGS,
    _SHELL_KINDS,
    SUPPRESSIBLE_PATTERN_TAGS,
    ConceptZone,
    PatternTag,
    ShellKind,
)
from codespine.ir.health import HealthSummary
from codespine.ir.hygiene import (
    HYGIENE_SUPPRESSIBLE_TAGS,
    HygieneSuppressionTag,
)
from codespine.ir.hygiene import (
    CloneGroupDiff as CloneGroupDiff,
)
from codespine.ir.hygiene import (
    HygieneDiff as HygieneDiff,
)
from codespine.ir.hygiene import (
    OversizedFunction as OversizedFunction,
)
from codespine.ir.hygiene import (
    OversizedFunctionDelta as OversizedFunctionDelta,
)

DIFF_SCHEMA_VERSION = "codespine-diff/v2"

MatchKind = Literal["shell_overlap", "field_similarity"]
_MATCH_KINDS: frozenset[str] = frozenset({"shell_overlap", "field_similarity"})


def _expect_zone(value: object, field_name: str) -> ConceptZone:
    raw = expect_str(value, field_name)
    if raw not in _CONCEPT_ZONES:
        raise ValueError(f"{field_name} invalid: {raw!r}")
    return cast(ConceptZone, raw)


def _expect_tags(value: object, field_name: str) -> tuple[PatternTag, ...]:
    tags = expect_str_tuple(value, field_name)
    for tag in tags:
        if tag not in _PATTERN_TAGS:
            raise ValueError(f"{field_name} invalid tag: {tag!r}")
    return cast(tuple[PatternTag, ...], tags)


@dataclass(frozen=True, slots=True)
class ConceptDiffRef:
    """Compact concept summary used in added/removed/new-zombie diff lists."""

    concept_id: str
    canonical_name: str
    primary_kind: ShellKind
    zone: ConceptZone
    spine_score: float
    friction_score: float
    pattern_tags: tuple[PatternTag, ...] = ()
    location: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "primary_kind": self.primary_kind,
            "zone": self.zone,
            "spine_score": self.spine_score,
            "friction_score": self.friction_score,
            "pattern_tags": list(self.pattern_tags),
            "location": self.location,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConceptDiffRef:
        pk = expect_str(data.get("primary_kind"), "ConceptDiffRef.primary_kind")
        if pk not in _SHELL_KINDS:
            raise ValueError(f"ConceptDiffRef.primary_kind invalid: {pk!r}")
        return cls(
            concept_id=expect_str(data.get("concept_id"), "ConceptDiffRef.concept_id"),
            canonical_name=expect_str(data.get("canonical_name"), "ConceptDiffRef.canonical_name"),
            primary_kind=cast(ShellKind, pk),
            zone=_expect_zone(data.get("zone"), "ConceptDiffRef.zone"),
            spine_score=expect_float(data.get("spine_score"), "ConceptDiffRef.spine_score"),
            friction_score=expect_float(
                data.get("friction_score"), "ConceptDiffRef.friction_score"
            ),
            pattern_tags=_expect_tags(data.get("pattern_tags", ()), "ConceptDiffRef.pattern_tags"),
            location=expect_str(data.get("location", ""), "ConceptDiffRef.location"),
        )


@dataclass(frozen=True, slots=True)
class MovedConcept:
    """Concept matched across rename/relocation via shell overlap or field Jaccard."""

    base_concept_id: str
    head_concept_id: str
    base_name: str
    head_name: str
    match_kind: MatchKind
    similarity: float = 1.0

    def to_dict(self) -> dict[str, object]:
        return {
            "base_concept_id": self.base_concept_id,
            "head_concept_id": self.head_concept_id,
            "base_name": self.base_name,
            "head_name": self.head_name,
            "match_kind": self.match_kind,
            "similarity": self.similarity,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> MovedConcept:
        mk = expect_str(data.get("match_kind"), "MovedConcept.match_kind")
        if mk not in _MATCH_KINDS:
            raise ValueError(f"MovedConcept.match_kind invalid: {mk!r}")
        return cls(
            base_concept_id=expect_str(data.get("base_concept_id"), "MovedConcept.base_concept_id"),
            head_concept_id=expect_str(data.get("head_concept_id"), "MovedConcept.head_concept_id"),
            base_name=expect_str(data.get("base_name"), "MovedConcept.base_name"),
            head_name=expect_str(data.get("head_name"), "MovedConcept.head_name"),
            match_kind=cast(MatchKind, mk),
            similarity=expect_float(data.get("similarity", 1.0), "MovedConcept.similarity"),
        )


@dataclass(frozen=True, slots=True)
class ZoneTransition:
    """Concept whose health zone changed between base and head."""

    concept_id: str
    canonical_name: str
    from_zone: ConceptZone
    to_zone: ConceptZone
    base_friction: float
    head_friction: float

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "from_zone": self.from_zone,
            "to_zone": self.to_zone,
            "base_friction": self.base_friction,
            "head_friction": self.head_friction,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ZoneTransition:
        return cls(
            concept_id=expect_str(data.get("concept_id"), "ZoneTransition.concept_id"),
            canonical_name=expect_str(data.get("canonical_name"), "ZoneTransition.canonical_name"),
            from_zone=_expect_zone(data.get("from_zone"), "ZoneTransition.from_zone"),
            to_zone=_expect_zone(data.get("to_zone"), "ZoneTransition.to_zone"),
            base_friction=expect_float(data.get("base_friction"), "ZoneTransition.base_friction"),
            head_friction=expect_float(data.get("head_friction"), "ZoneTransition.head_friction"),
        )


@dataclass(frozen=True, slots=True)
class ConceptFrictionDelta:
    """Matched concept whose friction score changed, including 4-axis deltas."""

    concept_id: str
    canonical_name: str
    base_zone: ConceptZone
    head_zone: ConceptZone
    base_friction: float
    head_friction: float
    delta: float
    split_identity_delta: float
    contract_leak_delta: float
    schema_churn_delta: float
    cohesion_bloat_delta: float

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "base_zone": self.base_zone,
            "head_zone": self.head_zone,
            "base_friction": self.base_friction,
            "head_friction": self.head_friction,
            "delta": self.delta,
            "split_identity_delta": self.split_identity_delta,
            "contract_leak_delta": self.contract_leak_delta,
            "schema_churn_delta": self.schema_churn_delta,
            "cohesion_bloat_delta": self.cohesion_bloat_delta,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConceptFrictionDelta:
        return cls(
            concept_id=expect_str(data.get("concept_id"), "ConceptFrictionDelta.concept_id"),
            canonical_name=expect_str(
                data.get("canonical_name"), "ConceptFrictionDelta.canonical_name"
            ),
            base_zone=_expect_zone(data.get("base_zone"), "ConceptFrictionDelta.base_zone"),
            head_zone=_expect_zone(data.get("head_zone"), "ConceptFrictionDelta.head_zone"),
            base_friction=expect_float(
                data.get("base_friction"), "ConceptFrictionDelta.base_friction"
            ),
            head_friction=expect_float(
                data.get("head_friction"), "ConceptFrictionDelta.head_friction"
            ),
            delta=expect_float(data.get("delta"), "ConceptFrictionDelta.delta"),
            split_identity_delta=expect_float(
                data.get("split_identity_delta"), "ConceptFrictionDelta.split_identity_delta"
            ),
            contract_leak_delta=expect_float(
                data.get("contract_leak_delta"), "ConceptFrictionDelta.contract_leak_delta"
            ),
            schema_churn_delta=expect_float(
                data.get("schema_churn_delta"), "ConceptFrictionDelta.schema_churn_delta"
            ),
            cohesion_bloat_delta=expect_float(
                data.get("cohesion_bloat_delta"), "ConceptFrictionDelta.cohesion_bloat_delta"
            ),
        )


@dataclass(frozen=True, slots=True)
class DiffFrictionSite:
    """Normalized new or resolved friction site anchored to its owning concept."""

    concept_id: str
    canonical_name: str
    file_path: str
    line: int
    symbol: str
    kind: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "file_path": self.file_path,
            "line": self.line,
            "symbol": self.symbol,
            "kind": self.kind,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DiffFrictionSite:
        return cls(
            concept_id=expect_str(data.get("concept_id"), "DiffFrictionSite.concept_id"),
            canonical_name=expect_str(
                data.get("canonical_name"), "DiffFrictionSite.canonical_name"
            ),
            file_path=expect_str(data.get("file_path"), "DiffFrictionSite.file_path"),
            line=expect_int(data.get("line"), "DiffFrictionSite.line"),
            symbol=expect_str(data.get("symbol"), "DiffFrictionSite.symbol"),
            kind=expect_str(data.get("kind"), "DiffFrictionSite.kind"),
            detail=expect_str(data.get("detail"), "DiffFrictionSite.detail"),
        )


@dataclass(frozen=True, slots=True)
class ProtectedContractChange:
    """Field removal or rename on a concept that was HEALTHY_SPINE in base."""

    concept_id: str
    canonical_name: str
    removed_fields: tuple[str, ...] = ()
    added_fields: tuple[str, ...] = ()
    rename_pairs: tuple[tuple[str, str], ...] = ()
    removed_concept: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "removed_fields": list(self.removed_fields),
            "added_fields": list(self.added_fields),
            "rename_pairs": [[old, new] for old, new in self.rename_pairs],
            "removed_concept": self.removed_concept,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ProtectedContractChange:
        raw_pairs = expect_seq(data.get("rename_pairs", ()), "ProtectedContractChange.rename_pairs")
        pairs: list[tuple[str, str]] = []
        for idx, item in enumerate(raw_pairs):
            pair = expect_seq(item, f"ProtectedContractChange.rename_pairs[{idx}]")
            if len(pair) != 2:
                raise ValueError(
                    f"ProtectedContractChange.rename_pairs[{idx}] must have 2 elements"
                )
            pairs.append(
                (
                    expect_str(pair[0], f"ProtectedContractChange.rename_pairs[{idx}][0]"),
                    expect_str(pair[1], f"ProtectedContractChange.rename_pairs[{idx}][1]"),
                )
            )
        return cls(
            concept_id=expect_str(data.get("concept_id"), "ProtectedContractChange.concept_id"),
            canonical_name=expect_str(
                data.get("canonical_name"), "ProtectedContractChange.canonical_name"
            ),
            removed_fields=expect_str_tuple(
                data.get("removed_fields", ()), "ProtectedContractChange.removed_fields"
            ),
            added_fields=expect_str_tuple(
                data.get("added_fields", ()), "ProtectedContractChange.added_fields"
            ),
            rename_pairs=tuple(pairs),
            removed_concept=expect_bool(
                data.get("removed_concept", False), "ProtectedContractChange.removed_concept"
            ),
        )


@dataclass(frozen=True, slots=True)
class DiffSuppression:
    """Suppression entry introduced in head that was absent from base."""

    concept_id: str
    canonical_name: str
    tag: PatternTag | HygieneSuppressionTag
    reason: str
    source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "concept_id": self.concept_id,
            "canonical_name": self.canonical_name,
            "tag": self.tag,
            "reason": self.reason,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DiffSuppression:
        tag = expect_str(data.get("tag"), "DiffSuppression.tag")
        if tag not in SUPPRESSIBLE_PATTERN_TAGS and tag not in HYGIENE_SUPPRESSIBLE_TAGS:
            raise ValueError(f"DiffSuppression.tag invalid: {tag!r}")
        return cls(
            concept_id=expect_str(data.get("concept_id"), "DiffSuppression.concept_id"),
            canonical_name=expect_str(data.get("canonical_name"), "DiffSuppression.canonical_name"),
            tag=cast(PatternTag | HygieneSuppressionTag, tag),
            reason=expect_str(data.get("reason"), "DiffSuppression.reason"),
            source=expect_str(data.get("source"), "DiffSuppression.source"),
        )


@dataclass(frozen=True, slots=True)
class DiffReport:
    """Top-level comparison contract (`codespine-diff/v2`) emitted by compare engine."""

    schema_version: str = DIFF_SCHEMA_VERSION
    base_targets: tuple[str, ...] = ()
    head_targets: tuple[str, ...] = ()
    gate_passed: bool = True
    fail_on_rules: tuple[str, ...] = ()
    failed_rules: tuple[str, ...] = ()
    health_before: HealthSummary = field(default_factory=HealthSummary)
    health_after: HealthSummary = field(default_factory=HealthSummary)
    debt_delta: float = 0.0
    weighted_friction_delta: float = 0.0
    added_concepts: tuple[ConceptDiffRef, ...] = ()
    removed_concepts: tuple[ConceptDiffRef, ...] = ()
    moved_concepts: tuple[MovedConcept, ...] = ()
    zone_transitions: tuple[ZoneTransition, ...] = ()
    friction_deltas: tuple[ConceptFrictionDelta, ...] = ()
    new_friction_sites: tuple[DiffFrictionSite, ...] = ()
    resolved_friction_sites: tuple[DiffFrictionSite, ...] = ()
    protected_contract_changes: tuple[ProtectedContractChange, ...] = ()
    new_zombies: tuple[ConceptDiffRef, ...] = ()
    new_suppressions: tuple[DiffSuppression, ...] = ()
    hygiene_debt_delta: float = 0.0
    total_debt_delta: float = 0.0
    hygiene_diff: HygieneDiff = field(default_factory=HygieneDiff)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "base_targets": list(self.base_targets),
            "head_targets": list(self.head_targets),
            "gate_passed": self.gate_passed,
            "fail_on_rules": list(self.fail_on_rules),
            "failed_rules": list(self.failed_rules),
            "health_before": self.health_before.to_dict(),
            "health_after": self.health_after.to_dict(),
            "debt_delta": self.debt_delta,
            "weighted_friction_delta": self.weighted_friction_delta,
            "added_concepts": [item.to_dict() for item in self.added_concepts],
            "removed_concepts": [item.to_dict() for item in self.removed_concepts],
            "moved_concepts": [item.to_dict() for item in self.moved_concepts],
            "zone_transitions": [item.to_dict() for item in self.zone_transitions],
            "friction_deltas": [item.to_dict() for item in self.friction_deltas],
            "new_friction_sites": [item.to_dict() for item in self.new_friction_sites],
            "resolved_friction_sites": [item.to_dict() for item in self.resolved_friction_sites],
            "protected_contract_changes": [
                item.to_dict() for item in self.protected_contract_changes
            ],
            "new_zombies": [item.to_dict() for item in self.new_zombies],
            "new_suppressions": [item.to_dict() for item in self.new_suppressions],
            "hygiene_debt_delta": self.hygiene_debt_delta,
            "total_debt_delta": self.total_debt_delta,
            "hygiene_diff": self.hygiene_diff.to_dict(),
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DiffReport:
        schema_version = expect_str(data.get("schema_version"), "DiffReport.schema_version")
        if schema_version != DIFF_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported DiffReport schema_version: {schema_version!r} "
                f"(expected {DIFF_SCHEMA_VERSION!r})"
            )
        return cls(
            schema_version=schema_version,
            base_targets=expect_str_tuple(data.get("base_targets", ()), "DiffReport.base_targets"),
            head_targets=expect_str_tuple(data.get("head_targets", ()), "DiffReport.head_targets"),
            gate_passed=expect_bool(data.get("gate_passed", True), "DiffReport.gate_passed"),
            fail_on_rules=expect_str_tuple(
                data.get("fail_on_rules", ()), "DiffReport.fail_on_rules"
            ),
            failed_rules=expect_str_tuple(data.get("failed_rules", ()), "DiffReport.failed_rules"),
            health_before=HealthSummary.from_dict(
                expect_mapping(data.get("health_before", {}), "DiffReport.health_before")
            ),
            health_after=HealthSummary.from_dict(
                expect_mapping(data.get("health_after", {}), "DiffReport.health_after")
            ),
            debt_delta=expect_float(data.get("debt_delta", 0.0), "DiffReport.debt_delta"),
            weighted_friction_delta=expect_float(
                data.get("weighted_friction_delta", 0.0), "DiffReport.weighted_friction_delta"
            ),
            added_concepts=tuple(
                ConceptDiffRef.from_dict(expect_mapping(item, f"DiffReport.added_concepts[{idx}]"))
                for idx, item in enumerate(
                    expect_seq(data.get("added_concepts", ()), "DiffReport.added_concepts")
                )
            ),
            removed_concepts=tuple(
                ConceptDiffRef.from_dict(
                    expect_mapping(item, f"DiffReport.removed_concepts[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("removed_concepts", ()), "DiffReport.removed_concepts")
                )
            ),
            moved_concepts=tuple(
                MovedConcept.from_dict(expect_mapping(item, f"DiffReport.moved_concepts[{idx}]"))
                for idx, item in enumerate(
                    expect_seq(data.get("moved_concepts", ()), "DiffReport.moved_concepts")
                )
            ),
            zone_transitions=tuple(
                ZoneTransition.from_dict(
                    expect_mapping(item, f"DiffReport.zone_transitions[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("zone_transitions", ()), "DiffReport.zone_transitions")
                )
            ),
            friction_deltas=tuple(
                ConceptFrictionDelta.from_dict(
                    expect_mapping(item, f"DiffReport.friction_deltas[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("friction_deltas", ()), "DiffReport.friction_deltas")
                )
            ),
            new_friction_sites=tuple(
                DiffFrictionSite.from_dict(
                    expect_mapping(item, f"DiffReport.new_friction_sites[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("new_friction_sites", ()), "DiffReport.new_friction_sites")
                )
            ),
            resolved_friction_sites=tuple(
                DiffFrictionSite.from_dict(
                    expect_mapping(item, f"DiffReport.resolved_friction_sites[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(
                        data.get("resolved_friction_sites", ()),
                        "DiffReport.resolved_friction_sites",
                    )
                )
            ),
            protected_contract_changes=tuple(
                ProtectedContractChange.from_dict(
                    expect_mapping(item, f"DiffReport.protected_contract_changes[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(
                        data.get("protected_contract_changes", ()),
                        "DiffReport.protected_contract_changes",
                    )
                )
            ),
            new_zombies=tuple(
                ConceptDiffRef.from_dict(expect_mapping(item, f"DiffReport.new_zombies[{idx}]"))
                for idx, item in enumerate(
                    expect_seq(data.get("new_zombies", ()), "DiffReport.new_zombies")
                )
            ),
            new_suppressions=tuple(
                DiffSuppression.from_dict(
                    expect_mapping(item, f"DiffReport.new_suppressions[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("new_suppressions", ()), "DiffReport.new_suppressions")
                )
            ),
            hygiene_debt_delta=expect_float(
                data.get("hygiene_debt_delta", 0.0), "DiffReport.hygiene_debt_delta"
            ),
            total_debt_delta=expect_float(
                data.get(
                    "total_debt_delta",
                    round(
                        expect_float(data.get("debt_delta", 0.0), "DiffReport.debt_delta")
                        + expect_float(
                            data.get("hygiene_debt_delta", 0.0), "DiffReport.hygiene_debt_delta"
                        ),
                        2,
                    ),
                ),
                "DiffReport.total_debt_delta",
            ),
            hygiene_diff=(
                HygieneDiff.from_dict(expect_mapping(raw_hd, "DiffReport.hygiene_diff"))
                if (raw_hd := data.get("hygiene_diff")) is not None
                else HygieneDiff()
            ),
        )

    @classmethod
    def from_json(cls, raw: str) -> DiffReport:
        loaded = cast(object, json.loads(raw))
        return cls.from_dict(expect_mapping(loaded, "DiffReport"))
