"""Leaf IR 2 report dataclasses extracted to keep `ir/report.py` modular and < 800 lines."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from codespine.ir._primitives import (
    expect_float as _expect_float,
)
from codespine.ir._primitives import (
    expect_int as _expect_int,
)
from codespine.ir._primitives import (
    expect_int_map as _expect_int_map,
)
from codespine.ir._primitives import (
    expect_nonneg_int as _expect_nonneg_int,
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
    expect_tuple_map as _expect_tuple_map,
)
from codespine.ir._primitives import (
    sorted_int_map as _sorted_int_map,
)
from codespine.ir._primitives import (
    sorted_tuple_map as _sorted_tuple_map,
)

ShellKind = Literal["typed", "carrier", "anchor"]
ShellFlowDirection = Literal["unidirectional", "bidirectional"]
ShellFlowPattern = Literal[
    "single_shell",
    "unidirectional",
    "bidirectional",
    "multi_hop",
    "disconnected",
]
ConceptZone = Literal["refactor_hotspot", "healthy_spine", "local_friction", "normal", "zombie"]
RelationKind = Literal["layered_projection"]
RelationDirection = Literal["outbound", "inbound"]
PatternTag = Literal[
    "PARALLEL_SHADOWS",
    "SCHEMA_CHURN",
    "PRIVATE_BYPASS",
    "CONSTRUCTOR_BYPASS",
    "CROSS_BOUNDARY_REPARSE",
    "COHESION_BLOAT",
    "CONFIG_SPRAWL",
    "UNREACHABLE_ISLAND",
    "ZOMBIE_MODEL",
    "DEAD_CARRIER",
    "TRIVIAL_CARRIER",
    "HEALTHY_SPINE",
]

_SHELL_KINDS: frozenset[str] = frozenset({"typed", "carrier", "anchor"})
_SHELL_FLOW_DIRECTIONS: frozenset[str] = frozenset({"unidirectional", "bidirectional"})
_SHELL_FLOW_PATTERNS: frozenset[str] = frozenset(
    {"single_shell", "unidirectional", "bidirectional", "multi_hop", "disconnected"}
)
_CONCEPT_ZONES: frozenset[str] = frozenset(
    {"refactor_hotspot", "healthy_spine", "local_friction", "normal", "zombie"}
)
_RELATION_KINDS: frozenset[str] = frozenset({"layered_projection"})
_RELATION_DIRECTIONS: frozenset[str] = frozenset({"outbound", "inbound"})
_PATTERN_TAGS: frozenset[str] = frozenset(
    {
        "PARALLEL_SHADOWS",
        "SCHEMA_CHURN",
        "PRIVATE_BYPASS",
        "CONSTRUCTOR_BYPASS",
        "CROSS_BOUNDARY_REPARSE",
        "COHESION_BLOAT",
        "CONFIG_SPRAWL",
        "UNREACHABLE_ISLAND",
        "ZOMBIE_MODEL",
        "DEAD_CARRIER",
        "TRIVIAL_CARRIER",
        "HEALTHY_SPINE",
    }
)
SUPPRESSIBLE_PATTERN_TAGS: frozenset[str] = _PATTERN_TAGS - {"HEALTHY_SPINE"}


@dataclass(frozen=True, slots=True)
class ScanStats:
    """High-level scan volume and error counters."""

    file_count: int
    module_count: int
    type_count: int
    function_count: int
    concept_count: int
    parse_error_count: int
    excluded_non_data_types: int = 0
    entrypoint_count: int = 0
    config_input_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "file_count": self.file_count,
            "module_count": self.module_count,
            "type_count": self.type_count,
            "function_count": self.function_count,
            "concept_count": self.concept_count,
            "parse_error_count": self.parse_error_count,
            "excluded_non_data_types": self.excluded_non_data_types,
            "entrypoint_count": self.entrypoint_count,
            "config_input_count": self.config_input_count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ScanStats:
        return cls(
            file_count=_expect_nonneg_int(data.get("file_count"), "ScanStats.file_count"),
            module_count=_expect_nonneg_int(data.get("module_count"), "ScanStats.module_count"),
            type_count=_expect_nonneg_int(data.get("type_count"), "ScanStats.type_count"),
            function_count=_expect_nonneg_int(
                data.get("function_count"), "ScanStats.function_count"
            ),
            concept_count=_expect_nonneg_int(data.get("concept_count"), "ScanStats.concept_count"),
            parse_error_count=_expect_nonneg_int(
                data.get("parse_error_count"), "ScanStats.parse_error_count"
            ),
            excluded_non_data_types=_expect_nonneg_int(
                data.get("excluded_non_data_types", 0), "ScanStats.excluded_non_data_types"
            ),
            entrypoint_count=_expect_nonneg_int(
                data.get("entrypoint_count", 0), "ScanStats.entrypoint_count"
            ),
            config_input_count=_expect_nonneg_int(
                data.get("config_input_count", 0), "ScanStats.config_input_count"
            ),
        )


@dataclass(frozen=True, slots=True)
class SpineMetrics:
    """Structural centrality metrics backing spine_score."""

    root_scope_reach: int
    component_reach: int
    package_reach: int
    module_reach: int
    function_touch_count: int
    boundary_edge_count: int
    producer_count: int
    consumer_count: int
    entrypoint_reach: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "root_scope_reach": self.root_scope_reach,
            "component_reach": self.component_reach,
            "package_reach": self.package_reach,
            "module_reach": self.module_reach,
            "function_touch_count": self.function_touch_count,
            "boundary_edge_count": self.boundary_edge_count,
            "producer_count": self.producer_count,
            "consumer_count": self.consumer_count,
            "entrypoint_reach": self.entrypoint_reach,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> SpineMetrics:
        return cls(
            root_scope_reach=_expect_nonneg_int(
                data.get("root_scope_reach"), "SpineMetrics.root_scope_reach"
            ),
            component_reach=_expect_nonneg_int(
                data.get("component_reach"), "SpineMetrics.component_reach"
            ),
            package_reach=_expect_nonneg_int(
                data.get("package_reach"), "SpineMetrics.package_reach"
            ),
            module_reach=_expect_nonneg_int(data.get("module_reach"), "SpineMetrics.module_reach"),
            function_touch_count=_expect_nonneg_int(
                data.get("function_touch_count"), "SpineMetrics.function_touch_count"
            ),
            boundary_edge_count=_expect_nonneg_int(
                data.get("boundary_edge_count"), "SpineMetrics.boundary_edge_count"
            ),
            producer_count=_expect_nonneg_int(
                data.get("producer_count"), "SpineMetrics.producer_count"
            ),
            consumer_count=_expect_nonneg_int(
                data.get("consumer_count"), "SpineMetrics.consumer_count"
            ),
            entrypoint_reach=_expect_nonneg_int(
                data.get("entrypoint_reach", 0), "SpineMetrics.entrypoint_reach"
            ),
        )


@dataclass(frozen=True, slots=True)
class FrictionBreakdown:
    """Explainable 4-axis active friction sub-scores plus informational alias entropy."""

    split_identity: float
    contract_leak: float
    schema_churn: float
    cohesion_bloat: float = 0.0
    alias_entropy: float = 0.0

    def to_dict(self) -> dict[str, object]:
        return {
            "split_identity": self.split_identity,
            "contract_leak": self.contract_leak,
            "schema_churn": self.schema_churn,
            "cohesion_bloat": self.cohesion_bloat,
            "alias_entropy": self.alias_entropy,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FrictionBreakdown:
        return cls(
            split_identity=_expect_float(
                data.get("split_identity"), "FrictionBreakdown.split_identity"
            ),
            contract_leak=_expect_float(
                data.get("contract_leak"), "FrictionBreakdown.contract_leak"
            ),
            schema_churn=_expect_float(data.get("schema_churn"), "FrictionBreakdown.schema_churn"),
            cohesion_bloat=_expect_float(
                data.get("cohesion_bloat", 0.0), "FrictionBreakdown.cohesion_bloat"
            ),
            alias_entropy=_expect_float(
                data.get("alias_entropy", 0.0), "FrictionBreakdown.alias_entropy"
            ),
        )


@dataclass(frozen=True, slots=True)
class ConceptShell:
    """One polymorphic shell (typed, carrier, or anchor) belonging to a DataConcept."""

    shell_kind: ShellKind
    identifier: str
    name: str
    detail_kind: str
    module_id: str
    file_path: str
    line: int
    fields: tuple[str, ...]
    module_reach: int = 0
    ref_count: int = 0
    modules: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "shell_kind": self.shell_kind,
            "identifier": self.identifier,
            "name": self.name,
            "detail_kind": self.detail_kind,
            "module_id": self.module_id,
            "file_path": self.file_path,
            "line": self.line,
            "fields": list(self.fields),
            "module_reach": self.module_reach,
            "ref_count": self.ref_count,
            "modules": list(self.modules),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConceptShell:
        shell_kind = _expect_str(data.get("shell_kind"), "ConceptShell.shell_kind")
        if shell_kind not in _SHELL_KINDS:
            raise ValueError(f"ConceptShell.shell_kind invalid: {shell_kind!r}")
        return cls(
            shell_kind=cast(ShellKind, shell_kind),
            identifier=_expect_str(data.get("identifier"), "ConceptShell.identifier"),
            name=_expect_str(data.get("name"), "ConceptShell.name"),
            detail_kind=_expect_str(data.get("detail_kind"), "ConceptShell.detail_kind"),
            module_id=_expect_str(data.get("module_id"), "ConceptShell.module_id"),
            file_path=_expect_str(data.get("file_path"), "ConceptShell.file_path"),
            line=_expect_int(data.get("line"), "ConceptShell.line"),
            fields=_expect_str_tuple(data.get("fields", ()), "ConceptShell.fields"),
            module_reach=_expect_nonneg_int(
                data.get("module_reach", 0), "ConceptShell.module_reach"
            ),
            ref_count=_expect_nonneg_int(data.get("ref_count", 0), "ConceptShell.ref_count"),
            modules=_expect_str_tuple(data.get("modules", ()), "ConceptShell.modules"),
        )


@dataclass(frozen=True, slots=True)
class ShellFlow:
    """Directed or bidirectional conversion edge between two shells inside one DataConcept."""

    source_shell: str
    target_shell: str
    direction: ShellFlowDirection
    via_symbols: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "source_shell": self.source_shell,
            "target_shell": self.target_shell,
            "direction": self.direction,
            "via_symbols": list(self.via_symbols),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ShellFlow:
        direction = _expect_str(data.get("direction"), "ShellFlow.direction")
        if direction not in _SHELL_FLOW_DIRECTIONS:
            raise ValueError(f"ShellFlow.direction invalid: {direction!r}")
        return cls(
            source_shell=_expect_str(data.get("source_shell"), "ShellFlow.source_shell"),
            target_shell=_expect_str(data.get("target_shell"), "ShellFlow.target_shell"),
            direction=cast(ShellFlowDirection, direction),
            via_symbols=_expect_str_tuple(data.get("via_symbols", ()), "ShellFlow.via_symbols"),
        )


@dataclass(frozen=True, slots=True)
class ConceptRelation:
    """Directed lineage edge between two distinct DataConcepts without friction penalty."""

    target_concept_id: str
    target_name: str
    kind: RelationKind
    direction: RelationDirection
    via_symbol: str

    def to_dict(self) -> dict[str, object]:
        return {
            "target_concept_id": self.target_concept_id,
            "target_name": self.target_name,
            "kind": self.kind,
            "direction": self.direction,
            "via_symbol": self.via_symbol,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConceptRelation:
        kind = _expect_str(data.get("kind"), "ConceptRelation.kind")
        if kind not in _RELATION_KINDS:
            raise ValueError(f"ConceptRelation.kind invalid: {kind!r}")
        direction = _expect_str(data.get("direction"), "ConceptRelation.direction")
        if direction not in _RELATION_DIRECTIONS:
            raise ValueError(f"ConceptRelation.direction invalid: {direction!r}")
        return cls(
            target_concept_id=_expect_str(
                data.get("target_concept_id"), "ConceptRelation.target_concept_id"
            ),
            target_name=_expect_str(data.get("target_name"), "ConceptRelation.target_name"),
            kind=cast(RelationKind, kind),
            direction=cast(RelationDirection, direction),
            via_symbol=_expect_str(data.get("via_symbol"), "ConceptRelation.via_symbol"),
        )


@dataclass(frozen=True, slots=True)
class FieldDiff:
    """Field comparison and rename mapping across shells in one concept."""

    shared_fields: tuple[str, ...]
    shell_only_fields: dict[str, tuple[str, ...]]
    rename_pairs: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "shared_fields": list(self.shared_fields),
            "shell_only_fields": _sorted_tuple_map(self.shell_only_fields),
            "rename_pairs": [[old, new] for old, new in self.rename_pairs],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FieldDiff:
        raw_pairs = _expect_seq(data.get("rename_pairs", ()), "FieldDiff.rename_pairs")
        pairs: list[tuple[str, str]] = []
        for idx, item in enumerate(raw_pairs):
            pair_seq = _expect_seq(item, f"FieldDiff.rename_pairs[{idx}]")
            if len(pair_seq) != 2:
                raise ValueError(f"FieldDiff.rename_pairs[{idx}] must have 2 elements")
            pairs.append(
                (
                    _expect_str(pair_seq[0], f"FieldDiff.rename_pairs[{idx}][0]"),
                    _expect_str(pair_seq[1], f"FieldDiff.rename_pairs[{idx}][1]"),
                )
            )
        return cls(
            shared_fields=_expect_str_tuple(
                data.get("shared_fields", ()), "FieldDiff.shared_fields"
            ),
            shell_only_fields=_expect_tuple_map(
                data.get("shell_only_fields", {}), "FieldDiff.shell_only_fields"
            ),
            rename_pairs=tuple(pairs),
        )


@dataclass(frozen=True, slots=True)
class FrictionSite:
    """Exact source location and explanation for one detected friction signal."""

    file_path: str
    line: int
    symbol: str
    kind: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {
            "file_path": self.file_path,
            "line": self.line,
            "symbol": self.symbol,
            "kind": self.kind,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FrictionSite:
        return cls(
            file_path=_expect_str(data.get("file_path"), "FrictionSite.file_path"),
            line=_expect_int(data.get("line"), "FrictionSite.line"),
            symbol=_expect_str(data.get("symbol"), "FrictionSite.symbol"),
            kind=_expect_str(data.get("kind"), "FrictionSite.kind"),
            detail=_expect_str(data.get("detail"), "FrictionSite.detail"),
        )


@dataclass(frozen=True, slots=True)
class FieldUsageSummary:
    """Field and carrier-key usage/redundancy summary for one DataConcept."""

    unused_fields: tuple[str, ...] = ()
    serialized_only_fields: tuple[str, ...] = ()
    low_use_fields: tuple[str, ...] = ()
    write_only_keys: tuple[str, ...] = ()
    unbacked_read_keys: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "unused_fields": list(self.unused_fields),
            "serialized_only_fields": list(self.serialized_only_fields),
            "low_use_fields": list(self.low_use_fields),
            "write_only_keys": list(self.write_only_keys),
            "unbacked_read_keys": list(self.unbacked_read_keys),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FieldUsageSummary:
        return cls(
            unused_fields=_expect_str_tuple(
                data.get("unused_fields", ()), "FieldUsageSummary.unused_fields"
            ),
            serialized_only_fields=_expect_str_tuple(
                data.get("serialized_only_fields", ()),
                "FieldUsageSummary.serialized_only_fields",
            ),
            low_use_fields=_expect_str_tuple(
                data.get("low_use_fields", ()), "FieldUsageSummary.low_use_fields"
            ),
            write_only_keys=_expect_str_tuple(
                data.get("write_only_keys", ()), "FieldUsageSummary.write_only_keys"
            ),
            unbacked_read_keys=_expect_str_tuple(
                data.get("unbacked_read_keys", ()), "FieldUsageSummary.unbacked_read_keys"
            ),
        )


@dataclass(frozen=True, slots=True)
class AppliedSuppression:
    """Audited suppression record applied to one PatternTag of a DataConcept."""

    tag: PatternTag
    reason: str
    source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "tag": self.tag,
            "reason": self.reason,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> AppliedSuppression:
        tag = _expect_str(data.get("tag"), "AppliedSuppression.tag")
        if tag not in SUPPRESSIBLE_PATTERN_TAGS:
            raise ValueError(f"AppliedSuppression.tag invalid: {tag!r}")
        reason = _expect_str(data.get("reason"), "AppliedSuppression.reason")
        if not reason.strip():
            raise ValueError("AppliedSuppression.reason must be non-empty")
        return cls(
            tag=cast(PatternTag, tag),
            reason=reason,
            source=_expect_str(data.get("source"), "AppliedSuppression.source"),
        )


@dataclass(frozen=True, slots=True)
class ReportSummary:
    """Pre-aggregated zone counts and highlighted concept IDs."""

    zone_counts: dict[str, int]
    top_hotspot_ids: tuple[str, ...]
    healthy_spine_ids: tuple[str, ...]
    local_friction_ids: tuple[str, ...] = ()
    zombie_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "zone_counts": _sorted_int_map(self.zone_counts),
            "top_hotspot_ids": list(self.top_hotspot_ids),
            "healthy_spine_ids": list(self.healthy_spine_ids),
            "local_friction_ids": list(self.local_friction_ids),
            "zombie_ids": list(self.zombie_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ReportSummary:
        return cls(
            zone_counts=_expect_int_map(data.get("zone_counts", {}), "ReportSummary.zone_counts"),
            top_hotspot_ids=_expect_str_tuple(
                data.get("top_hotspot_ids", ()), "ReportSummary.top_hotspot_ids"
            ),
            healthy_spine_ids=_expect_str_tuple(
                data.get("healthy_spine_ids", ()), "ReportSummary.healthy_spine_ids"
            ),
            local_friction_ids=_expect_str_tuple(
                data.get("local_friction_ids", ()), "ReportSummary.local_friction_ids"
            ),
            zombie_ids=_expect_str_tuple(data.get("zombie_ids", ()), "ReportSummary.zombie_ids"),
        )
