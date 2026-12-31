"""IR 2 implementation hygiene models and diff payloads for clones and oversized functions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from codespine.ir._primitives import (
    expect_float,
    expect_int,
    expect_mapping,
    expect_nonneg_int,
    expect_seq,
    expect_str,
)

CloneKind = Literal["exact_function", "exact_block", "structural_function", "near_function"]
HygieneSeverity = Literal["hard", "advisory"]
HygieneSuppressionTag = Literal["EXACT_CLONE", "OVERSIZED_FUNC"]

_CLONE_KINDS: frozenset[str] = frozenset(
    {"exact_function", "exact_block", "structural_function", "near_function"}
)
_EXACT_CLONE_KINDS: frozenset[str] = frozenset({"exact_function", "exact_block"})
_HYGIENE_SEVERITIES: frozenset[str] = frozenset({"hard", "advisory"})
HYGIENE_SUPPRESSIBLE_TAGS: frozenset[str] = frozenset({"EXACT_CLONE", "OVERSIZED_FUNC"})


def _expect_clone_kind(value: object, field_name: str) -> CloneKind:
    raw = expect_str(value, field_name)
    if raw not in _CLONE_KINDS:
        raise ValueError(f"{field_name} invalid: {raw!r}")
    return cast(CloneKind, raw)


def _expect_severity(value: object, field_name: str) -> HygieneSeverity:
    raw = expect_str(value, field_name)
    if raw not in _HYGIENE_SEVERITIES:
        raise ValueError(f"{field_name} invalid: {raw!r}")
    return cast(HygieneSeverity, raw)


def _expect_hygiene_suppression_tag(value: object, field_name: str) -> HygieneSuppressionTag:
    raw = expect_str(value, field_name)
    if raw not in HYGIENE_SUPPRESSIBLE_TAGS:
        raise ValueError(f"{field_name} invalid: {raw!r}")
    return cast(HygieneSuppressionTag, raw)


def _expect_opt_severity(value: object, field_name: str) -> HygieneSeverity | None:
    if value is None:
        return None
    return _expect_severity(value, field_name)


@dataclass(frozen=True, slots=True)
class CloneSite:
    """Single source occurrence belonging to a detected clone group."""

    file_path: str
    module_id: str
    symbol: str
    line: int
    end_line: int
    exec_lines: int

    def to_dict(self) -> dict[str, object]:
        return {
            "file_path": self.file_path,
            "module_id": self.module_id,
            "symbol": self.symbol,
            "line": self.line,
            "end_line": self.end_line,
            "exec_lines": self.exec_lines,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CloneSite:
        return cls(
            file_path=expect_str(data.get("file_path"), "CloneSite.file_path"),
            module_id=expect_str(data.get("module_id"), "CloneSite.module_id"),
            symbol=expect_str(data.get("symbol"), "CloneSite.symbol"),
            line=expect_nonneg_int(data.get("line"), "CloneSite.line"),
            end_line=expect_nonneg_int(data.get("end_line"), "CloneSite.end_line"),
            exec_lines=expect_nonneg_int(data.get("exec_lines"), "CloneSite.exec_lines"),
        )


@dataclass(frozen=True, slots=True)
class CloneGroup:
    """Cross-file AST clone cluster (exact function/block, structural, or near clone)."""

    group_id: str
    kind: CloneKind
    severity: HygieneSeverity
    exec_lines: int
    ast_nodes: int
    similarity: float
    sites: tuple[CloneSite, ...]
    block_kind: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "group_id": self.group_id,
            "kind": self.kind,
            "severity": self.severity,
            "exec_lines": self.exec_lines,
            "ast_nodes": self.ast_nodes,
            "similarity": self.similarity,
            "sites": [site.to_dict() for site in self.sites],
            "block_kind": self.block_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CloneGroup:
        return cls(
            group_id=expect_str(data.get("group_id"), "CloneGroup.group_id"),
            kind=_expect_clone_kind(data.get("kind"), "CloneGroup.kind"),
            severity=_expect_severity(data.get("severity"), "CloneGroup.severity"),
            exec_lines=expect_nonneg_int(data.get("exec_lines"), "CloneGroup.exec_lines"),
            ast_nodes=expect_nonneg_int(data.get("ast_nodes"), "CloneGroup.ast_nodes"),
            similarity=expect_float(data.get("similarity"), "CloneGroup.similarity"),
            sites=tuple(
                CloneSite.from_dict(expect_mapping(item, f"CloneGroup.sites[{idx}]"))
                for idx, item in enumerate(expect_seq(data.get("sites", ()), "CloneGroup.sites"))
            ),
            block_kind=expect_str(data.get("block_kind", ""), "CloneGroup.block_kind"),
        )


@dataclass(frozen=True, slots=True)
class OversizedFunction:
    """Function exceeding configured non-data line length and/or branch complexity bounds."""

    function_id: str
    file_path: str
    module_id: str
    qualname: str
    line: int
    end_line: int
    raw_lines: int
    exec_lines: int
    non_data_lines: int
    branches: int
    max_depth: int
    severity: HygieneSeverity

    def to_dict(self) -> dict[str, object]:
        return {
            "function_id": self.function_id,
            "file_path": self.file_path,
            "module_id": self.module_id,
            "qualname": self.qualname,
            "line": self.line,
            "end_line": self.end_line,
            "raw_lines": self.raw_lines,
            "exec_lines": self.exec_lines,
            "non_data_lines": self.non_data_lines,
            "branches": self.branches,
            "max_depth": self.max_depth,
            "severity": self.severity,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> OversizedFunction:
        return cls(
            function_id=expect_str(data.get("function_id"), "OversizedFunction.function_id"),
            file_path=expect_str(data.get("file_path"), "OversizedFunction.file_path"),
            module_id=expect_str(data.get("module_id"), "OversizedFunction.module_id"),
            qualname=expect_str(data.get("qualname"), "OversizedFunction.qualname"),
            line=expect_nonneg_int(data.get("line"), "OversizedFunction.line"),
            end_line=expect_nonneg_int(data.get("end_line"), "OversizedFunction.end_line"),
            raw_lines=expect_nonneg_int(data.get("raw_lines"), "OversizedFunction.raw_lines"),
            exec_lines=expect_nonneg_int(data.get("exec_lines"), "OversizedFunction.exec_lines"),
            non_data_lines=expect_nonneg_int(
                data.get("non_data_lines"), "OversizedFunction.non_data_lines"
            ),
            branches=expect_nonneg_int(data.get("branches"), "OversizedFunction.branches"),
            max_depth=expect_nonneg_int(data.get("max_depth"), "OversizedFunction.max_depth"),
            severity=_expect_severity(data.get("severity"), "OversizedFunction.severity"),
        )


@dataclass(frozen=True, slots=True)
class HygieneSuppression:
    """Audited inline suppression applied to a hygiene clone or oversized finding."""

    target_id: str
    symbol: str
    tag: HygieneSuppressionTag
    reason: str
    source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "target_id": self.target_id,
            "symbol": self.symbol,
            "tag": self.tag,
            "reason": self.reason,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> HygieneSuppression:
        return cls(
            target_id=expect_str(data.get("target_id"), "HygieneSuppression.target_id"),
            symbol=expect_str(data.get("symbol"), "HygieneSuppression.symbol"),
            tag=_expect_hygiene_suppression_tag(data.get("tag"), "HygieneSuppression.tag"),
            reason=expect_str(data.get("reason"), "HygieneSuppression.reason"),
            source=expect_str(data.get("source"), "HygieneSuppression.source"),
        )


@dataclass(frozen=True, slots=True)
class HygieneSummary:
    """Aggregated implementation hygiene counters and deterministic hygiene debt score."""

    hygiene_debt: float = 0.0
    exact_clone_count: int = 0
    structural_clone_count: int = 0
    oversized_function_count: int = 0
    severe_oversized_count: int = 0
    suppressed_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "hygiene_debt": self.hygiene_debt,
            "exact_clone_count": self.exact_clone_count,
            "structural_clone_count": self.structural_clone_count,
            "oversized_function_count": self.oversized_function_count,
            "severe_oversized_count": self.severe_oversized_count,
            "suppressed_count": self.suppressed_count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> HygieneSummary:
        return cls(
            hygiene_debt=expect_float(
                data.get("hygiene_debt", 0.0), "HygieneSummary.hygiene_debt"
            ),
            exact_clone_count=expect_nonneg_int(
                data.get("exact_clone_count", 0), "HygieneSummary.exact_clone_count"
            ),
            structural_clone_count=expect_nonneg_int(
                data.get("structural_clone_count", 0), "HygieneSummary.structural_clone_count"
            ),
            oversized_function_count=expect_nonneg_int(
                data.get("oversized_function_count", 0), "HygieneSummary.oversized_function_count"
            ),
            severe_oversized_count=expect_nonneg_int(
                data.get("severe_oversized_count", 0), "HygieneSummary.severe_oversized_count"
            ),
            suppressed_count=expect_nonneg_int(
                data.get("suppressed_count", 0), "HygieneSummary.suppressed_count"
            ),
        )


def compute_hygiene_summary(
    clones: Sequence[CloneGroup],
    oversized_functions: Sequence[OversizedFunction],
    suppressions: Sequence[HygieneSuppression] = (),
) -> HygieneSummary:
    """Compute HygieneSummary deterministically from clone groups and oversized functions."""

    clone_debt = 0.0
    exact_count = 0
    structural_count = 0
    for group in clones:
        if group.kind in _EXACT_CLONE_KINDS:
            weight = 0.25
            exact_count += 1
        else:
            weight = 0.10
            structural_count += 1
        extra_copies = max(0, len(group.sites) - 1)
        clone_debt += extra_copies * group.exec_lines * weight

    func_debt = 0.0
    severe_count = 0
    for fn in oversized_functions:
        if fn.severity == "hard":
            severe_count += 1
        func_debt += max(0, fn.non_data_lines - 250) * 0.05 + max(0, fn.branches - 15) * 0.20

    return HygieneSummary(
        hygiene_debt=round(clone_debt + func_debt, 2),
        exact_clone_count=exact_count,
        structural_clone_count=structural_count,
        oversized_function_count=len(oversized_functions),
        severe_oversized_count=severe_count,
        suppressed_count=len(suppressions),
    )


@dataclass(frozen=True, slots=True)
class HygieneReport:
    """Top-level implementation hygiene findings attached to AnalysisReport."""

    summary: HygieneSummary = field(default_factory=HygieneSummary)
    clones: tuple[CloneGroup, ...] = ()
    oversized_functions: tuple[OversizedFunction, ...] = ()
    suppressions: tuple[HygieneSuppression, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "summary": self.summary.to_dict(),
            "clones": [group.to_dict() for group in self.clones],
            "oversized_functions": [fn.to_dict() for fn in self.oversized_functions],
            "suppressions": [sup.to_dict() for sup in self.suppressions],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> HygieneReport:
        clones = tuple(
            CloneGroup.from_dict(expect_mapping(item, f"HygieneReport.clones[{idx}]"))
            for idx, item in enumerate(expect_seq(data.get("clones", ()), "HygieneReport.clones"))
        )
        oversized = tuple(
            OversizedFunction.from_dict(
                expect_mapping(item, f"HygieneReport.oversized_functions[{idx}]")
            )
            for idx, item in enumerate(
                expect_seq(data.get("oversized_functions", ()), "HygieneReport.oversized_functions")
            )
        )
        suppressions = tuple(
            HygieneSuppression.from_dict(
                expect_mapping(item, f"HygieneReport.suppressions[{idx}]")
            )
            for idx, item in enumerate(
                expect_seq(data.get("suppressions", ()), "HygieneReport.suppressions")
            )
        )
        raw_summary = data.get("summary")
        summary = (
            HygieneSummary.from_dict(expect_mapping(raw_summary, "HygieneReport.summary"))
            if raw_summary is not None
            else compute_hygiene_summary(clones, oversized, suppressions)
        )
        return cls(
            summary=summary,
            clones=clones,
            oversized_functions=oversized,
            suppressions=suppressions,
        )


@dataclass(frozen=True, slots=True)
class CloneGroupDiff:
    """Delta entry for a new clone group or an existing group gaining new copy sites."""

    group_id: str
    kind: CloneKind
    severity: HygieneSeverity
    exec_lines: int
    similarity: float
    new_sites: tuple[CloneSite, ...]
    existing_sites: tuple[CloneSite, ...]
    block_kind: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "group_id": self.group_id,
            "kind": self.kind,
            "severity": self.severity,
            "exec_lines": self.exec_lines,
            "similarity": self.similarity,
            "new_sites": [site.to_dict() for site in self.new_sites],
            "existing_sites": [site.to_dict() for site in self.existing_sites],
            "block_kind": self.block_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CloneGroupDiff:
        return cls(
            group_id=expect_str(data.get("group_id"), "CloneGroupDiff.group_id"),
            kind=_expect_clone_kind(data.get("kind"), "CloneGroupDiff.kind"),
            severity=_expect_severity(data.get("severity"), "CloneGroupDiff.severity"),
            exec_lines=expect_nonneg_int(data.get("exec_lines"), "CloneGroupDiff.exec_lines"),
            similarity=expect_float(data.get("similarity"), "CloneGroupDiff.similarity"),
            new_sites=tuple(
                CloneSite.from_dict(expect_mapping(item, f"CloneGroupDiff.new_sites[{idx}]"))
                for idx, item in enumerate(
                    expect_seq(data.get("new_sites", ()), "CloneGroupDiff.new_sites")
                )
            ),
            existing_sites=tuple(
                CloneSite.from_dict(expect_mapping(item, f"CloneGroupDiff.existing_sites[{idx}]"))
                for idx, item in enumerate(
                    expect_seq(data.get("existing_sites", ()), "CloneGroupDiff.existing_sites")
                )
            ),
            block_kind=expect_str(data.get("block_kind", ""), "CloneGroupDiff.block_kind"),
        )


@dataclass(frozen=True, slots=True)
class OversizedFunctionDelta:
    """Delta entry for newly oversized, worsened, or improved functions."""

    function_id: str
    file_path: str
    qualname: str
    line: int
    base_non_data_lines: int
    head_non_data_lines: int
    line_delta: int
    base_branches: int
    head_branches: int
    max_depth: int
    base_severity: HygieneSeverity | None
    head_severity: HygieneSeverity

    def to_dict(self) -> dict[str, object]:
        return {
            "function_id": self.function_id,
            "file_path": self.file_path,
            "qualname": self.qualname,
            "line": self.line,
            "base_non_data_lines": self.base_non_data_lines,
            "head_non_data_lines": self.head_non_data_lines,
            "line_delta": self.line_delta,
            "base_branches": self.base_branches,
            "head_branches": self.head_branches,
            "max_depth": self.max_depth,
            "base_severity": self.base_severity,
            "head_severity": self.head_severity,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> OversizedFunctionDelta:
        return cls(
            function_id=expect_str(data.get("function_id"), "OversizedFunctionDelta.function_id"),
            file_path=expect_str(data.get("file_path"), "OversizedFunctionDelta.file_path"),
            qualname=expect_str(data.get("qualname"), "OversizedFunctionDelta.qualname"),
            line=expect_nonneg_int(data.get("line"), "OversizedFunctionDelta.line"),
            base_non_data_lines=expect_nonneg_int(
                data.get("base_non_data_lines", 0), "OversizedFunctionDelta.base_non_data_lines"
            ),
            head_non_data_lines=expect_nonneg_int(
                data.get("head_non_data_lines", 0), "OversizedFunctionDelta.head_non_data_lines"
            ),
            line_delta=expect_int(data.get("line_delta", 0), "OversizedFunctionDelta.line_delta"),
            base_branches=expect_nonneg_int(
                data.get("base_branches", 0), "OversizedFunctionDelta.base_branches"
            ),
            head_branches=expect_nonneg_int(
                data.get("head_branches", 0), "OversizedFunctionDelta.head_branches"
            ),
            max_depth=expect_nonneg_int(
                data.get("max_depth", 0), "OversizedFunctionDelta.max_depth"
            ),
            base_severity=_expect_opt_severity(
                data.get("base_severity"), "OversizedFunctionDelta.base_severity"
            ),
            head_severity=_expect_severity(
                data.get("head_severity"), "OversizedFunctionDelta.head_severity"
            ),
        )


@dataclass(frozen=True, slots=True)
class HygieneDiff:
    """Incremental clone and oversized-function deltas computed between base and head."""

    new_clones: tuple[CloneGroupDiff, ...] = ()
    worsened_clones: tuple[CloneGroupDiff, ...] = ()
    resolved_clone_count: int = 0
    new_oversized: tuple[OversizedFunctionDelta, ...] = ()
    worsened_oversized: tuple[OversizedFunctionDelta, ...] = ()
    resolved_oversized: tuple[OversizedFunction, ...] = ()
    improved_oversized: tuple[OversizedFunctionDelta, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "new_clones": [item.to_dict() for item in self.new_clones],
            "worsened_clones": [item.to_dict() for item in self.worsened_clones],
            "resolved_clone_count": self.resolved_clone_count,
            "new_oversized": [item.to_dict() for item in self.new_oversized],
            "worsened_oversized": [item.to_dict() for item in self.worsened_oversized],
            "resolved_oversized": [item.to_dict() for item in self.resolved_oversized],
            "improved_oversized": [item.to_dict() for item in self.improved_oversized],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> HygieneDiff:
        return cls(
            new_clones=tuple(
                CloneGroupDiff.from_dict(expect_mapping(item, f"HygieneDiff.new_clones[{idx}]"))
                for idx, item in enumerate(
                    expect_seq(data.get("new_clones", ()), "HygieneDiff.new_clones")
                )
            ),
            worsened_clones=tuple(
                CloneGroupDiff.from_dict(
                    expect_mapping(item, f"HygieneDiff.worsened_clones[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("worsened_clones", ()), "HygieneDiff.worsened_clones")
                )
            ),
            resolved_clone_count=expect_nonneg_int(
                data.get("resolved_clone_count", 0), "HygieneDiff.resolved_clone_count"
            ),
            new_oversized=tuple(
                OversizedFunctionDelta.from_dict(
                    expect_mapping(item, f"HygieneDiff.new_oversized[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(data.get("new_oversized", ()), "HygieneDiff.new_oversized")
                )
            ),
            worsened_oversized=tuple(
                OversizedFunctionDelta.from_dict(
                    expect_mapping(item, f"HygieneDiff.worsened_oversized[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(
                        data.get("worsened_oversized", ()), "HygieneDiff.worsened_oversized"
                    )
                )
            ),
            resolved_oversized=tuple(
                OversizedFunction.from_dict(
                    expect_mapping(item, f"HygieneDiff.resolved_oversized[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(
                        data.get("resolved_oversized", ()), "HygieneDiff.resolved_oversized"
                    )
                )
            ),
            improved_oversized=tuple(
                OversizedFunctionDelta.from_dict(
                    expect_mapping(item, f"HygieneDiff.improved_oversized[{idx}]")
                )
                for idx, item in enumerate(
                    expect_seq(
                        data.get("improved_oversized", ()), "HygieneDiff.improved_oversized"
                    )
                )
            ),
        )
