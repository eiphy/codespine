"""TOML corpus loader, staging evaluator, metrics aggregator, and baseline comparator."""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Literal, cast

from codespine.ir._report_items import _CONCEPT_ZONES, _PATTERN_TAGS
from codespine.ir.report import AnalysisReport, DataConcept
from codespine.pipeline import AnalyzeOptions, analyze_paths

EVAL_SCHEMA_VERSION = "codespine-corpus-eval/v1"

CaseCategory = Literal["oss_pattern", "rule_pair", "zone", "known_gap"]
MatchBy = Literal["canonical_name", "shell_name", "concept_id"]
TagExpect = Literal["present", "absent"]
AssertionStatus = Literal["active", "known_gap"]
AssertionKind = Literal["tag", "zone", "summary_bound"]

_CATEGORIES = frozenset({"oss_pattern", "rule_pair", "zone", "known_gap"})
_MATCH_BY = frozenset({"canonical_name", "shell_name", "concept_id"})
_EXPECT = frozenset({"present", "absent"})
_STATUS = frozenset({"active", "known_gap"})
_KINDS = frozenset({"tag", "zone", "summary_bound"})
_ORDERED_TAGS = tuple(sorted(_PATTERN_TAGS))
_ORDERED_ZONES = tuple(sorted(_CONCEPT_ZONES))

_CASE_KEYS = frozenset(
    {
        "id",
        "title",
        "category",
        "description",
        "inspired_by",
        "min_modules",
        "exclude",
        "include_tests",
        "allow_parse_errors",
        "tag_assertions",
        "zone_assertions",
        "summary_bounds",
    }
)
_TAG_KEYS = frozenset({"concept", "match_by", "tag", "expect", "status", "rationale"})
_ZONE_KEYS = frozenset({"concept", "match_by", "expected_zone", "status", "rationale"})
_BOUND_KEYS = frozenset({"max_hotspots", "max_zombies", "min_healthy_spines"})
_PAIR_KEYS = frozenset({"id", "title", "description", "min_modules", "pair_checks"})
_CHECK_KEYS = frozenset(
    {
        "concept",
        "match_by",
        "expected_multi_tags",
        "expected_multi_zone",
        "expected_flat_tags",
        "expected_flat_zone",
        "max_spine_delta",
        "flat_status",
        "rationale",
    }
)


def _as_map(val: object, ctx: str) -> Mapping[str, object]:
    if not isinstance(val, Mapping):
        raise ValueError(f"{ctx} must be a mapping")
    return cast(Mapping[str, object], val)


def _as_seq(val: object, ctx: str) -> Sequence[object]:
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes, bytearray)):
        raise ValueError(f"{ctx} must be a list/sequence")
    return val


def _as_str(val: object, ctx: str, *, nonempty: bool = False) -> str:
    if not isinstance(val, str):
        raise ValueError(f"{ctx} must be a string")
    return (val.strip() or _raise(f"{ctx} must be a non-empty string")) if nonempty else val


def _as_bool(val: object, ctx: str) -> bool:
    if type(val) is not bool:
        raise ValueError(f"{ctx} must be a boolean")
    return val


def _as_int(val: object, ctx: str, *, minimum: int = 0) -> int:
    if type(val) is not int or val < minimum:
        raise ValueError(f"{ctx} must be an integer >= {minimum}")
    return val


def _as_float(val: object, ctx: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f"{ctx} must be a finite number")
    return float(val)


def _as_str_tuple(val: object, ctx: str, *, nonempty: bool = False) -> tuple[str, ...]:
    return tuple(
        _as_str(x, f"{ctx}[{i}]", nonempty=nonempty) for i, x in enumerate(_as_seq(val, ctx))
    )


def _raise(msg: str) -> str:
    raise ValueError(msg)


def _req(data: Mapping[str, object], key: str, ctx: str) -> object:
    if key not in data:
        raise ValueError(f"{ctx}: missing required key {key!r}")
    return data[key]


def _check_keys(data: Mapping[str, object], allowed: frozenset[str], ctx: str) -> None:
    if unknown := sorted(set(data) - allowed):
        raise ValueError(f"{ctx}: unknown key(s): {', '.join(unknown)}")


def _check_exact_keys(data: Mapping[str, object], expected: frozenset[str], ctx: str) -> None:
    _check_keys(data, expected, ctx)
    if missing := sorted(expected - set(data)):
        raise ValueError(f"{ctx}: missing required key(s): {', '.join(missing)}")


def _enum_str(val: object, allowed: frozenset[str], ctx: str, label: str = "value") -> str:
    text = _as_str(val, ctx, nonempty=True)
    if text not in allowed:
        raise ValueError(f"{ctx} invalid {label}: {text!r}")
    return text


def _opt_float(val: object, ctx: str) -> float | None:
    return None if val is None else _as_float(val, ctx)


def _opt_str(val: object, ctx: str) -> str | None:
    return None if val is None else _as_str(val, ctx)


def _json_value(val: object) -> object:
    if isinstance(val, tuple):
        return [_json_value(x) for x in val]
    if isinstance(val, Mapping):
        return {k: _json_value(val[k]) for k in sorted(val)}
    if hasattr(val, "to_dict"):
        return val.to_dict()
    return val


@dataclass(frozen=True, slots=True)
class SummaryBounds:
    """Optional report-level count guards for zero-false-positive library cases."""

    max_hotspots: int | None = None
    max_zombies: int | None = None
    min_healthy_spines: int | None = None


@dataclass(frozen=True, slots=True)
class TagAssertion:
    """Expected presence (TP) or absence (FP guard) of one PatternTag on a concept."""

    concept: str
    match_by: MatchBy
    tag: str
    expect: TagExpect
    status: AssertionStatus
    rationale: str


@dataclass(frozen=True, slots=True)
class ZoneAssertion:
    """Expected quadrant/zone assignment for one matched concept."""

    concept: str
    match_by: MatchBy
    expected_zone: str
    status: AssertionStatus
    rationale: str


@dataclass(frozen=True, slots=True)
class CorpusCase:
    """One self-contained miniature repository and its labeled expectations."""

    case_id: str
    title: str
    category: CaseCategory
    description: str
    source_dir: Path
    inspired_by: str = ""
    min_modules: int = 1
    exclude: tuple[str, ...] = ()
    include_tests: bool = False
    allow_parse_errors: bool = False
    tag_assertions: tuple[TagAssertion, ...] = ()
    zone_assertions: tuple[ZoneAssertion, ...] = ()
    summary_bounds: SummaryBounds | None = None


@dataclass(frozen=True, slots=True)
class PairCheck:
    """Expected multi-subpackage vs flat-package behavior for one shared concept."""

    concept: str
    match_by: MatchBy
    expected_multi_tags: tuple[str, ...]
    expected_multi_zone: str
    expected_flat_tags: tuple[str, ...]
    expected_flat_zone: str
    max_spine_delta: float
    flat_status: AssertionStatus
    rationale: str


@dataclass(frozen=True, slots=True)
class TopologyPair:
    """Logically equivalent multi-subpackage and flat-package layout pair."""

    pair_id: str
    title: str
    description: str
    multi_dir: Path
    flat_dir: Path
    min_modules: int = 1
    checks: tuple[PairCheck, ...] = ()


@dataclass(frozen=True, slots=True)
class AssertionOutcome:
    """Serializable evaluation result for one tag, zone, or summary-bound assertion."""

    case_id: str
    assertion_kind: AssertionKind
    concept: str
    match_by: str
    target: str
    expect: str
    status: AssertionStatus
    passed: bool
    actual: str
    rationale: str

    def key(self) -> tuple[str, str, str, str, str, str]:
        return (
            self.case_id,
            self.assertion_kind,
            self.concept,
            self.match_by,
            self.target,
            self.expect,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            f.name: _json_value(getattr(self, f.name))
            for f in sorted(fields(self), key=lambda x: x.name)
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> AssertionOutcome:
        ctx = "AssertionOutcome"
        _check_exact_keys(raw, frozenset(f.name for f in fields(cls)), ctx)
        return cls(
            case_id=_as_str(raw["case_id"], f"{ctx}.case_id"),
            assertion_kind=cast(
                AssertionKind, _enum_str(raw["assertion_kind"], _KINDS, f"{ctx}.assertion_kind")
            ),
            concept=_as_str(raw["concept"], f"{ctx}.concept"),
            match_by=_as_str(raw["match_by"], f"{ctx}.match_by"),
            target=_as_str(raw["target"], f"{ctx}.target"),
            expect=_as_str(raw["expect"], f"{ctx}.expect"),
            status=cast(AssertionStatus, _enum_str(raw["status"], _STATUS, f"{ctx}.status")),
            passed=_as_bool(raw["passed"], f"{ctx}.passed"),
            actual=_as_str(raw["actual"], f"{ctx}.actual"),
            rationale=_as_str(raw["rationale"], f"{ctx}.rationale"),
        )


@dataclass(frozen=True, slots=True)
class CaseEvaluation:
    """Aggregated evaluation output for one CorpusCase (free of local temp paths)."""

    case_id: str
    category: str
    parse_error_count: int
    allow_parse_errors: bool
    concept_count: int
    zone_counts: dict[str, int]
    tag_outcomes: tuple[AssertionOutcome, ...]
    zone_outcomes: tuple[AssertionOutcome, ...]
    bound_outcomes: tuple[AssertionOutcome, ...]

    def all_outcomes(self) -> tuple[AssertionOutcome, ...]:
        return (*self.tag_outcomes, *self.zone_outcomes, *self.bound_outcomes)

    def has_unexpected_parse_errors(self) -> bool:
        return self.parse_error_count > 0 and not self.allow_parse_errors

    def to_dict(self) -> dict[str, object]:
        return {
            f.name: _json_value(getattr(self, f.name))
            for f in sorted(fields(self), key=lambda x: x.name)
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> CaseEvaluation:
        ctx = "CaseEvaluation"
        _check_exact_keys(raw, frozenset(f.name for f in fields(cls)), ctx)
        zc = _as_map(raw["zone_counts"], f"{ctx}.zone_counts")
        return cls(
            case_id=_as_str(raw["case_id"], f"{ctx}.case_id"),
            category=_as_str(raw["category"], f"{ctx}.category"),
            parse_error_count=_as_int(raw["parse_error_count"], f"{ctx}.parse_error_count"),
            allow_parse_errors=_as_bool(raw["allow_parse_errors"], f"{ctx}.allow_parse_errors"),
            concept_count=_as_int(raw["concept_count"], f"{ctx}.concept_count"),
            zone_counts={
                _as_str(k, "zone_counts key"): _as_int(zc[k], f"zone_counts[{k!r}]")
                for k in sorted(zc)
            },
            tag_outcomes=_parse_outcomes(raw["tag_outcomes"], f"{ctx}.tag_outcomes"),
            zone_outcomes=_parse_outcomes(raw["zone_outcomes"], f"{ctx}.zone_outcomes"),
            bound_outcomes=_parse_outcomes(raw["bound_outcomes"], f"{ctx}.bound_outcomes"),
        )


@dataclass(frozen=True, slots=True)
class TopologyPairOutcome:
    """Comparison outcome for one concept across multi-subpackage and flat-package trees."""

    pair_id: str
    concept: str
    match_by: str
    multi_present: bool
    multi_spine: float | None
    multi_zone: str | None
    multi_tags: tuple[str, ...]
    multi_passed: bool
    multi_parse_errors: int
    flat_present: bool
    flat_spine: float | None
    flat_zone: str | None
    flat_tags: tuple[str, ...]
    flat_status: AssertionStatus
    flat_passed: bool
    flat_parse_errors: int
    spine_delta: float | None
    max_spine_delta: float
    rationale: str

    def key(self) -> tuple[str, str, str]:
        return (self.pair_id, self.concept, self.match_by)

    def to_dict(self) -> dict[str, object]:
        return {
            f.name: _json_value(getattr(self, f.name))
            for f in sorted(fields(self), key=lambda x: x.name)
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> TopologyPairOutcome:
        ctx = "TopologyPairOutcome"
        _check_exact_keys(raw, frozenset(f.name for f in fields(cls)), ctx)
        return cls(
            pair_id=_as_str(raw["pair_id"], f"{ctx}.pair_id"),
            concept=_as_str(raw["concept"], f"{ctx}.concept"),
            match_by=_as_str(raw["match_by"], f"{ctx}.match_by"),
            multi_present=_as_bool(raw["multi_present"], f"{ctx}.multi_present"),
            multi_spine=_opt_float(raw["multi_spine"], f"{ctx}.multi_spine"),
            multi_zone=_opt_str(raw["multi_zone"], f"{ctx}.multi_zone"),
            multi_tags=_as_str_tuple(raw["multi_tags"], f"{ctx}.multi_tags"),
            multi_passed=_as_bool(raw["multi_passed"], f"{ctx}.multi_passed"),
            multi_parse_errors=_as_int(raw["multi_parse_errors"], f"{ctx}.multi_parse_errors"),
            flat_present=_as_bool(raw["flat_present"], f"{ctx}.flat_present"),
            flat_spine=_opt_float(raw["flat_spine"], f"{ctx}.flat_spine"),
            flat_zone=_opt_str(raw["flat_zone"], f"{ctx}.flat_zone"),
            flat_tags=_as_str_tuple(raw["flat_tags"], f"{ctx}.flat_tags"),
            flat_status=cast(
                AssertionStatus, _enum_str(raw["flat_status"], _STATUS, f"{ctx}.flat_status")
            ),
            flat_passed=_as_bool(raw["flat_passed"], f"{ctx}.flat_passed"),
            flat_parse_errors=_as_int(raw["flat_parse_errors"], f"{ctx}.flat_parse_errors"),
            spine_delta=_opt_float(raw["spine_delta"], f"{ctx}.spine_delta"),
            max_spine_delta=_as_float(raw["max_spine_delta"], f"{ctx}.max_spine_delta"),
            rationale=_as_str(raw["rationale"], f"{ctx}.rationale"),
        )


@dataclass(frozen=True, slots=True)
class RuleMetrics:
    """Precision, recall, and F1 counters for one PatternTag."""

    tag: str
    tp: int
    fp: int
    fn_active: int
    fn_known_gap: int
    precision: float | None
    recall_active: float | None
    recall_total: float | None
    f1_active: float | None

    def to_dict(self) -> dict[str, object]:
        return {
            f.name: _json_value(getattr(self, f.name))
            for f in sorted(fields(self), key=lambda x: x.name)
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> RuleMetrics:
        ctx = "RuleMetrics"
        _check_exact_keys(raw, frozenset(f.name for f in fields(cls)), ctx)
        return cls(
            tag=_as_str(raw["tag"], f"{ctx}.tag"),
            tp=_as_int(raw["tp"], f"{ctx}.tp"),
            fp=_as_int(raw["fp"], f"{ctx}.fp"),
            fn_active=_as_int(raw["fn_active"], f"{ctx}.fn_active"),
            fn_known_gap=_as_int(raw["fn_known_gap"], f"{ctx}.fn_known_gap"),
            precision=_opt_float(raw["precision"], f"{ctx}.precision"),
            recall_active=_opt_float(raw["recall_active"], f"{ctx}.recall_active"),
            recall_total=_opt_float(raw["recall_total"], f"{ctx}.recall_total"),
            f1_active=_opt_float(raw["f1_active"], f"{ctx}.f1_active"),
        )


@dataclass(frozen=True, slots=True)
class ZoneMetrics:
    """Active and known_gap hit counts for one expected ConceptZone."""

    zone: str
    active_passed: int
    active_total: int
    gap_passed: int
    gap_total: int

    def to_dict(self) -> dict[str, object]:
        return {
            f.name: _json_value(getattr(self, f.name))
            for f in sorted(fields(self), key=lambda x: x.name)
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> ZoneMetrics:
        ctx = "ZoneMetrics"
        _check_exact_keys(raw, frozenset(f.name for f in fields(cls)), ctx)
        return cls(
            zone=_as_str(raw["zone"], f"{ctx}.zone"),
            active_passed=_as_int(raw["active_passed"], f"{ctx}.active_passed"),
            active_total=_as_int(raw["active_total"], f"{ctx}.active_total"),
            gap_passed=_as_int(raw["gap_passed"], f"{ctx}.gap_passed"),
            gap_total=_as_int(raw["gap_total"], f"{ctx}.gap_total"),
        )


@dataclass(frozen=True, slots=True)
class EvalReport:
    """Deterministic, path-free snapshot of a full or filtered corpus evaluation."""

    schema_version: str
    cases: tuple[CaseEvaluation, ...]
    topology_pairs: tuple[TopologyPairOutcome, ...]
    rule_metrics: tuple[RuleMetrics, ...]
    zone_metrics: tuple[ZoneMetrics, ...]
    totals: dict[str, int]

    def active_failures(self) -> tuple[str, ...]:
        failures: list[str] = []
        for case in self.cases:
            if case.has_unexpected_parse_errors():
                failures.append(f"{case.case_id}: unexpected parse errors={case.parse_error_count}")
            for out in case.all_outcomes():
                if out.status == "active" and not out.passed:
                    failures.append(
                        f"{out.case_id} [{out.assertion_kind}] {out.concept} "
                        f"{out.target} ({out.expect}): actual={out.actual}"
                    )
        seen_pair_errors: set[str] = set()
        for pair in self.topology_pairs:
            if pair.pair_id not in seen_pair_errors and (
                pair.multi_parse_errors or pair.flat_parse_errors
            ):
                seen_pair_errors.add(pair.pair_id)
                failures.append(
                    f"{pair.pair_id}: unexpected topology parse errors "
                    f"multi={pair.multi_parse_errors} flat={pair.flat_parse_errors}"
                )
            if not pair.multi_passed:
                failures.append(
                    f"{pair.pair_id} [topology:multi] {pair.concept}: "
                    f"zone={pair.multi_zone}, tags={list(pair.multi_tags)}"
                )
            if pair.flat_status == "active" and not pair.flat_passed:
                failures.append(
                    f"{pair.pair_id} [topology:flat] {pair.concept}: "
                    f"zone={pair.flat_zone}, tags={list(pair.flat_tags)}, "
                    f"spine_delta={pair.spine_delta}"
                )
        return tuple(sorted(failures))

    def stale_known_gaps(self) -> tuple[str, ...]:
        stale = [
            f"{out.case_id} [{out.assertion_kind}] {out.concept} "
            f"{out.target} ({out.expect}): promote status from known_gap to active"
            for case in self.cases
            for out in case.all_outcomes()
            if out.status == "known_gap" and out.passed
        ]
        stale.extend(
            f"{pair.pair_id} [topology:flat] {pair.concept}: "
            "promote flat_status from known_gap to active"
            for pair in self.topology_pairs
            if pair.flat_status == "known_gap" and pair.flat_passed
        )
        return tuple(sorted(stale))

    def to_dict(self) -> dict[str, object]:
        return {
            "cases": [c.to_dict() for c in sorted(self.cases, key=lambda x: x.case_id)],
            "rule_metrics": [r.to_dict() for r in sorted(self.rule_metrics, key=lambda x: x.tag)],
            "schema_version": self.schema_version,
            "topology_pairs": [
                p.to_dict() for p in sorted(self.topology_pairs, key=lambda x: x.key())
            ],
            "totals": {k: self.totals[k] for k in sorted(self.totals)},
            "zone_metrics": [z.to_dict() for z in sorted(self.zone_metrics, key=lambda x: x.zone)],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=True, indent=indent, sort_keys=True) + "\n"

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> EvalReport:
        ctx = "EvalReport"
        _check_exact_keys(raw, frozenset(f.name for f in fields(cls)), ctx)
        version = _as_str(raw["schema_version"], f"{ctx}.schema_version")
        if version != EVAL_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported EvalReport schema_version: {version!r} "
                f"(expected {EVAL_SCHEMA_VERSION!r})"
            )
        totals_raw = _as_map(raw["totals"], f"{ctx}.totals")
        return cls(
            schema_version=version,
            cases=tuple(
                CaseEvaluation.from_dict(_as_map(item, f"cases[{i}]"))
                for i, item in enumerate(_as_seq(raw["cases"], f"{ctx}.cases"))
            ),
            topology_pairs=tuple(
                TopologyPairOutcome.from_dict(_as_map(item, f"topology_pairs[{i}]"))
                for i, item in enumerate(_as_seq(raw["topology_pairs"], f"{ctx}.topology_pairs"))
            ),
            rule_metrics=tuple(
                RuleMetrics.from_dict(_as_map(item, f"rule_metrics[{i}]"))
                for i, item in enumerate(_as_seq(raw["rule_metrics"], f"{ctx}.rule_metrics"))
            ),
            zone_metrics=tuple(
                ZoneMetrics.from_dict(_as_map(item, f"zone_metrics[{i}]"))
                for i, item in enumerate(_as_seq(raw["zone_metrics"], f"{ctx}.zone_metrics"))
            ),
            totals={
                _as_str(k, "totals key"): _as_int(totals_raw[k], f"totals[{k!r}]")
                for k in sorted(totals_raw)
            },
        )

    @classmethod
    def from_json(cls, raw: str) -> EvalReport:
        parsed: object = json.loads(raw)
        return cls.from_dict(_as_map(parsed, "EvalReport"))


@dataclass(frozen=True, slots=True)
class CorpusDiff:
    """Comparison summary between a current EvalReport and a saved baseline."""

    regressions: tuple[str, ...]
    improvements: tuple[str, ...]
    stale_known_gaps: tuple[str, ...]


def _parse_outcomes(raw: object, ctx: str) -> tuple[AssertionOutcome, ...]:
    return tuple(
        AssertionOutcome.from_dict(_as_map(x, f"{ctx}[{i}]"))
        for i, x in enumerate(_as_seq(raw, ctx))
    )


def _read_toml(path: Path) -> Mapping[str, object]:
    try:
        return _as_map(tomllib.loads(path.read_text(encoding="utf-8")), str(path))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Failed parsing TOML manifest {path}: {exc}") from exc


def _parse_match_by(entry: Mapping[str, object], ctx: str) -> MatchBy:
    return cast(
        MatchBy,
        _enum_str(entry.get("match_by", "shell_name"), _MATCH_BY, f"{ctx}.match_by", "match_by"),
    )


def _parse_status(entry: Mapping[str, object], key: str, default: str, ctx: str) -> AssertionStatus:
    return cast(AssertionStatus, _enum_str(entry.get(key, default), _STATUS, f"{ctx}.{key}", key))


def _parse_tag_list(raw: object, ctx: str) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                _enum_str(item, _PATTERN_TAGS, f"{ctx}[{i}]", "PatternTag")
                for i, item in enumerate(_as_seq(raw, ctx))
            }
        )
    )


def _load_case(case_dir: Path) -> CorpusCase:
    manifest = case_dir / "case.toml"
    if not manifest.is_file():
        raise ValueError(f"Missing case manifest: {manifest}")
    data = _read_toml(manifest)
    ctx = str(manifest)
    _check_keys(data, _CASE_KEYS, ctx)
    case_id = _as_str(_req(data, "id", ctx), f"{ctx}.id", nonempty=True)
    if case_id != case_dir.name:
        raise ValueError(f"{ctx}: id {case_id!r} does not match directory name {case_dir.name!r}")
    source_dir = case_dir / "src"
    if not source_dir.is_dir():
        raise ValueError(f"{ctx}: missing source directory {source_dir}")

    tag_assertions: list[TagAssertion] = []
    for i, raw in enumerate(_as_seq(data.get("tag_assertions", []), f"{ctx}.tag_assertions")):
        ic = f"{ctx}.tag_assertions[{i}]"
        entry = _as_map(raw, ic)
        _check_keys(entry, _TAG_KEYS, ic)
        tag_assertions.append(
            TagAssertion(
                concept=_as_str(_req(entry, "concept", ic), f"{ic}.concept", nonempty=True),
                match_by=_parse_match_by(entry, ic),
                tag=_enum_str(_req(entry, "tag", ic), _PATTERN_TAGS, f"{ic}.tag", "PatternTag"),
                expect=cast(
                    TagExpect,
                    _enum_str(_req(entry, "expect", ic), _EXPECT, f"{ic}.expect", "expect"),
                ),
                status=_parse_status(entry, "status", "active", ic),
                rationale=_as_str(_req(entry, "rationale", ic), f"{ic}.rationale", nonempty=True),
            )
        )

    zone_assertions: list[ZoneAssertion] = []
    for i, raw in enumerate(_as_seq(data.get("zone_assertions", []), f"{ctx}.zone_assertions")):
        ic = f"{ctx}.zone_assertions[{i}]"
        entry = _as_map(raw, ic)
        _check_keys(entry, _ZONE_KEYS, ic)
        zone_assertions.append(
            ZoneAssertion(
                concept=_as_str(_req(entry, "concept", ic), f"{ic}.concept", nonempty=True),
                match_by=_parse_match_by(entry, ic),
                expected_zone=_enum_str(
                    _req(entry, "expected_zone", ic),
                    _CONCEPT_ZONES,
                    f"{ic}.expected_zone",
                    "ConceptZone",
                ),
                status=_parse_status(entry, "status", "active", ic),
                rationale=_as_str(_req(entry, "rationale", ic), f"{ic}.rationale", nonempty=True),
            )
        )

    bounds: SummaryBounds | None = None
    if "summary_bounds" in data:
        bc = f"{ctx}.summary_bounds"
        bd = _as_map(data["summary_bounds"], bc)
        _check_keys(bd, _BOUND_KEYS, bc)
        bounds = SummaryBounds(
            max_hotspots=_as_int(bd["max_hotspots"], f"{bc}.max_hotspots")
            if "max_hotspots" in bd
            else None,
            max_zombies=_as_int(bd["max_zombies"], f"{bc}.max_zombies")
            if "max_zombies" in bd
            else None,
            min_healthy_spines=(
                _as_int(bd["min_healthy_spines"], f"{bc}.min_healthy_spines")
                if "min_healthy_spines" in bd
                else None
            ),
        )

    return CorpusCase(
        case_id=case_id,
        title=_as_str(_req(data, "title", ctx), f"{ctx}.title", nonempty=True),
        category=cast(
            CaseCategory,
            _enum_str(_req(data, "category", ctx), _CATEGORIES, f"{ctx}.category", "category"),
        ),
        description=_as_str(_req(data, "description", ctx), f"{ctx}.description", nonempty=True),
        source_dir=source_dir,
        inspired_by=_as_str(data.get("inspired_by", ""), f"{ctx}.inspired_by"),
        min_modules=_as_int(data.get("min_modules", 1), f"{ctx}.min_modules", minimum=1),
        exclude=_as_str_tuple(data.get("exclude", []), f"{ctx}.exclude", nonempty=True),
        include_tests=_as_bool(data.get("include_tests", False), f"{ctx}.include_tests"),
        allow_parse_errors=_as_bool(
            data.get("allow_parse_errors", False), f"{ctx}.allow_parse_errors"
        ),
        tag_assertions=tuple(tag_assertions),
        zone_assertions=tuple(zone_assertions),
        summary_bounds=bounds,
    )


def _load_topology_pair(pair_dir: Path) -> TopologyPair:
    manifest = pair_dir / "pair.toml"
    if not manifest.is_file():
        raise ValueError(f"Missing topology pair manifest: {manifest}")
    data = _read_toml(manifest)
    ctx = str(manifest)
    _check_keys(data, _PAIR_KEYS, ctx)
    pair_id = _as_str(_req(data, "id", ctx), f"{ctx}.id", nonempty=True)
    if pair_id != pair_dir.name:
        raise ValueError(f"{ctx}: id {pair_id!r} does not match directory name {pair_dir.name!r}")
    multi_dir, flat_dir = pair_dir / "multi", pair_dir / "flat"
    if not multi_dir.is_dir():
        raise ValueError(f"{ctx}: missing multi directory {multi_dir}")
    if not flat_dir.is_dir():
        raise ValueError(f"{ctx}: missing flat directory {flat_dir}")

    checks: list[PairCheck] = []
    for i, raw in enumerate(_as_seq(data.get("pair_checks", []), f"{ctx}.pair_checks")):
        ic = f"{ctx}.pair_checks[{i}]"
        entry = _as_map(raw, ic)
        _check_keys(entry, _CHECK_KEYS, ic)
        max_delta = _as_float(_req(entry, "max_spine_delta", ic), f"{ic}.max_spine_delta")
        if max_delta < 0.0:
            raise ValueError(f"{ic}.max_spine_delta must be >= 0.0")
        checks.append(
            PairCheck(
                concept=_as_str(_req(entry, "concept", ic), f"{ic}.concept", nonempty=True),
                match_by=_parse_match_by(entry, ic),
                expected_multi_tags=_parse_tag_list(
                    entry.get("expected_multi_tags", []), f"{ic}.expected_multi_tags"
                ),
                expected_multi_zone=_enum_str(
                    _req(entry, "expected_multi_zone", ic),
                    _CONCEPT_ZONES,
                    f"{ic}.expected_multi_zone",
                    "ConceptZone",
                ),
                expected_flat_tags=_parse_tag_list(
                    entry.get("expected_flat_tags", []), f"{ic}.expected_flat_tags"
                ),
                expected_flat_zone=_enum_str(
                    _req(entry, "expected_flat_zone", ic),
                    _CONCEPT_ZONES,
                    f"{ic}.expected_flat_zone",
                    "ConceptZone",
                ),
                max_spine_delta=max_delta,
                flat_status=_parse_status(entry, "flat_status", "known_gap", ic),
                rationale=_as_str(_req(entry, "rationale", ic), f"{ic}.rationale", nonempty=True),
            )
        )

    return TopologyPair(
        pair_id=pair_id,
        title=_as_str(_req(data, "title", ctx), f"{ctx}.title", nonempty=True),
        description=_as_str(_req(data, "description", ctx), f"{ctx}.description", nonempty=True),
        multi_dir=multi_dir,
        flat_dir=flat_dir,
        min_modules=_as_int(data.get("min_modules", 1), f"{ctx}.min_modules", minimum=1),
        checks=tuple(checks),
    )


def load_corpus(corpus_root: Path) -> tuple[tuple[CorpusCase, ...], tuple[TopologyPair, ...]]:
    """Load and validate all corpus cases and topology pairs under `corpus_root`."""

    cases: list[CorpusCase] = []
    seen_cases: set[str] = set()
    if (cases_root := corpus_root / "cases").is_dir():
        for child in sorted(p for p in cases_root.iterdir() if p.is_dir()):
            case = _load_case(child)
            if case.case_id in seen_cases:
                raise ValueError(f"Duplicate corpus case id: {case.case_id!r}")
            seen_cases.add(case.case_id)
            cases.append(case)

    pairs: list[TopologyPair] = []
    seen_pairs: set[str] = set()
    if (pairs_root := corpus_root / "topology_pairs").is_dir():
        for child in sorted(p for p in pairs_root.iterdir() if p.is_dir()):
            pair = _load_topology_pair(child)
            if pair.pair_id in seen_pairs:
                raise ValueError(f"Duplicate topology pair id: {pair.pair_id!r}")
            seen_pairs.add(pair.pair_id)
            pairs.append(pair)

    return tuple(cases), tuple(pairs)


def _match_concepts(
    report: AnalysisReport, concept: str, match_by: MatchBy
) -> tuple[DataConcept, ...]:
    if match_by == "canonical_name":
        return tuple(c for c in report.concepts if c.canonical_name == concept)
    if match_by == "shell_name":
        return tuple(c for c in report.concepts if any(sh.name == concept for sh in c.shells))
    return tuple(c for c in report.concepts if c.concept_id == concept)


def _stage_and_analyze(
    source_dir: Path,
    staging_root: Path,
    label: str,
    *,
    min_modules: int = 1,
    exclude: tuple[str, ...] = (),
    include_tests: bool = False,
) -> AnalysisReport:
    # Stage under a neutral temp root so `is_test_module` never sees an ancestor `tests/` segment.
    dest = staging_root / label
    shutil.copytree(source_dir, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    _, report = analyze_paths(
        [dest],
        AnalyzeOptions(
            min_modules=min_modules, exclude=exclude, include_tests=include_tests, no_config=True
        ),
    )
    return report


def _eval_tag(case_id: str, report: AnalysisReport, a: TagAssertion) -> AssertionOutcome:
    matches = _match_concepts(report, a.concept, a.match_by)
    if not matches:
        passed, actual = (a.expect == "absent"), "concept_missing"
    else:
        has_tag = any(a.tag in c.pattern_tags for c in matches)
        passed = has_tag if a.expect == "present" else not has_tag
        actual = "present" if has_tag else "absent"
    return AssertionOutcome(
        case_id,
        "tag",
        a.concept,
        a.match_by,
        a.tag,
        a.expect,
        a.status,
        passed,
        actual,
        a.rationale,
    )


def _eval_zone(case_id: str, report: AnalysisReport, a: ZoneAssertion) -> AssertionOutcome:
    matches = _match_concepts(report, a.concept, a.match_by)
    if not matches:
        passed, actual = False, "concept_missing"
    elif len(matches) > 1:
        passed, actual = False, f"ambiguous({','.join(sorted(c.zone for c in matches))})"
    else:
        actual = matches[0].zone
        passed = actual == a.expected_zone
    return AssertionOutcome(
        case_id,
        "zone",
        a.concept,
        a.match_by,
        a.expected_zone,
        "zone",
        a.status,
        passed,
        actual,
        a.rationale,
    )


def _eval_bounds(
    case_id: str, report: AnalysisReport, bounds: SummaryBounds | None
) -> tuple[AssertionOutcome, ...]:
    if bounds is None:
        return ()
    specs = (
        (
            "max_hotspots",
            bounds.max_hotspots,
            report.summary.zone_counts.get("refactor_hotspot", 0),
            True,
        ),
        ("max_zombies", bounds.max_zombies, report.summary.zone_counts.get("zombie", 0), True),
        (
            "min_healthy_spines",
            bounds.min_healthy_spines,
            report.summary.zone_counts.get("healthy_spine", 0),
            False,
        ),
    )
    outcomes: list[AssertionOutcome] = []
    for name, limit, actual, is_max in specs:
        if limit is None:
            continue
        passed = (actual <= limit) if is_max else (actual >= limit)
        op = "<=" if is_max else ">="
        outcomes.append(
            AssertionOutcome(
                case_id,
                "summary_bound",
                "*",
                "summary",
                name,
                f"{op}{limit}",
                "active",
                passed,
                str(actual),
                f"Expected {name} {op} {limit}",
            )
        )
    return tuple(outcomes)


def _eval_pair_check(
    pair_id: str, check: PairCheck, multi: AnalysisReport, flat: AnalysisReport
) -> TopologyPairOutcome:
    mm = _match_concepts(multi, check.concept, check.match_by)
    fm = _match_concepts(flat, check.concept, check.match_by)
    mc = mm[0] if len(mm) == 1 else None
    fc = fm[0] if len(fm) == 1 else None
    m_tags = tuple(sorted(mc.pattern_tags)) if mc is not None else ()
    f_tags = tuple(sorted(fc.pattern_tags)) if fc is not None else ()
    m_zone = mc.zone if mc is not None else None
    f_zone = fc.zone if fc is not None else None
    m_spine = mc.spine_score if mc is not None else None
    f_spine = fc.spine_score if fc is not None else None
    delta = (
        round(abs(m_spine - f_spine), 2) if m_spine is not None and f_spine is not None else None
    )
    m_ok = (
        mc is not None
        and m_zone == check.expected_multi_zone
        and m_tags == check.expected_multi_tags
    )
    f_ok = (
        fc is not None
        and f_zone == check.expected_flat_zone
        and f_tags == check.expected_flat_tags
        and delta is not None
        and delta <= check.max_spine_delta
    )
    return TopologyPairOutcome(
        pair_id=pair_id,
        concept=check.concept,
        match_by=check.match_by,
        multi_present=mc is not None,
        multi_spine=m_spine,
        multi_zone=m_zone,
        multi_tags=m_tags,
        multi_passed=m_ok,
        multi_parse_errors=len(multi.parse_errors),
        flat_present=fc is not None,
        flat_spine=f_spine,
        flat_zone=f_zone,
        flat_tags=f_tags,
        flat_status=check.flat_status,
        flat_passed=f_ok,
        flat_parse_errors=len(flat.parse_errors),
        spine_delta=delta,
        max_spine_delta=check.max_spine_delta,
        rationale=check.rationale,
    )


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def _compute_rule_metrics(cases: Sequence[CaseEvaluation]) -> tuple[RuleMetrics, ...]:
    all_tags = [out for case in cases for out in case.tag_outcomes]
    results: list[RuleMetrics] = []
    for tag in _ORDERED_TAGS:
        items = [o for o in all_tags if o.target == tag]
        # Active/gap separation: active metrics exclude known_gap assertions.
        tp = sum(1 for o in items if o.expect == "present" and o.status == "active" and o.passed)
        fp = sum(1 for o in items if o.expect == "absent" and o.status == "active" and not o.passed)
        fn_active = sum(
            1 for o in items if o.expect == "present" and o.status == "active" and not o.passed
        )
        fn_gap = sum(
            1 for o in items if o.expect == "present" and o.status == "known_gap" and not o.passed
        )
        prec = _ratio(tp, tp + fp)
        rec_a = _ratio(tp, tp + fn_active)
        rec_t = _ratio(tp, tp + fn_active + fn_gap)
        f1 = (
            round(2.0 * prec * rec_a / (prec + rec_a), 4)
            if prec is not None and rec_a is not None and (prec + rec_a) > 0
            else (0.0 if prec is not None and rec_a is not None else None)
        )
        results.append(RuleMetrics(tag, tp, fp, fn_active, fn_gap, prec, rec_a, rec_t, f1))
    return tuple(results)


def _compute_zone_metrics(cases: Sequence[CaseEvaluation]) -> tuple[ZoneMetrics, ...]:
    all_zones = [out for case in cases for out in case.zone_outcomes]
    return tuple(
        ZoneMetrics(
            zone=zone,
            active_passed=sum(
                1 for o in all_zones if o.target == zone and o.status == "active" and o.passed
            ),
            active_total=sum(1 for o in all_zones if o.target == zone and o.status == "active"),
            gap_passed=sum(
                1 for o in all_zones if o.target == zone and o.status == "known_gap" and o.passed
            ),
            gap_total=sum(1 for o in all_zones if o.target == zone and o.status == "known_gap"),
        )
        for zone in _ORDERED_ZONES
    )


def evaluate_corpus(corpus_root: Path, *, case_ids: Sequence[str] | None = None) -> EvalReport:
    """Run codespine over all (or selected) corpus cases and topology pairs."""

    cases, pairs = load_corpus(corpus_root)
    if case_ids is not None:
        wanted = set(case_ids)
        missing = sorted(wanted - ({c.case_id for c in cases} | {p.pair_id for p in pairs}))
        if missing:
            raise ValueError(f"Unknown corpus case/pair id(s): {', '.join(missing)}")
        cases = tuple(c for c in cases if c.case_id in wanted)
        pairs = tuple(p for p in pairs if p.pair_id in wanted)

    case_evals: list[CaseEvaluation] = []
    pair_outcomes: list[TopologyPairOutcome] = []
    pair_parse_errors = 0
    bad_pair_count = 0

    with tempfile.TemporaryDirectory(prefix="codespine_corpus_") as tmp_str:
        staging_root = Path(tmp_str)
        for case in cases:
            report = _stage_and_analyze(
                case.source_dir,
                staging_root,
                f"case_{case.case_id}",
                min_modules=case.min_modules,
                exclude=case.exclude,
                include_tests=case.include_tests,
            )
            case_evals.append(
                CaseEvaluation(
                    case_id=case.case_id,
                    category=case.category,
                    parse_error_count=len(report.parse_errors),
                    allow_parse_errors=case.allow_parse_errors,
                    concept_count=len(report.concepts),
                    zone_counts={
                        k: report.summary.zone_counts[k] for k in sorted(report.summary.zone_counts)
                    },
                    tag_outcomes=tuple(
                        _eval_tag(case.case_id, report, a) for a in case.tag_assertions
                    ),
                    zone_outcomes=tuple(
                        _eval_zone(case.case_id, report, a) for a in case.zone_assertions
                    ),
                    bound_outcomes=_eval_bounds(case.case_id, report, case.summary_bounds),
                )
            )
        for pair in pairs:
            multi = _stage_and_analyze(
                pair.multi_dir,
                staging_root,
                f"pair_{pair.pair_id}_multi",
                min_modules=pair.min_modules,
            )
            flat = _stage_and_analyze(
                pair.flat_dir,
                staging_root,
                f"pair_{pair.pair_id}_flat",
                min_modules=pair.min_modules,
            )
            errs = len(multi.parse_errors) + len(flat.parse_errors)
            pair_parse_errors += errs
            if errs > 0:
                bad_pair_count += 1
            for check in pair.checks:
                pair_outcomes.append(_eval_pair_check(pair.pair_id, check, multi, flat))

    case_evals.sort(key=lambda c: c.case_id)
    pair_outcomes.sort(key=lambda p: p.key())
    rule_metrics = _compute_rule_metrics(case_evals)
    zone_metrics = _compute_zone_metrics(case_evals)
    prelim = EvalReport(
        EVAL_SCHEMA_VERSION, tuple(case_evals), tuple(pair_outcomes), rule_metrics, zone_metrics, {}
    )
    totals = {
        "active_failures": len(prelim.active_failures()),
        "case_count": len(case_evals),
        "fn_active": sum(r.fn_active for r in rule_metrics),
        "fn_known_gap": sum(r.fn_known_gap for r in rule_metrics),
        "fp": sum(r.fp for r in rule_metrics),
        "parse_error_count": sum(c.parse_error_count for c in case_evals) + pair_parse_errors,
        "stale_known_gaps": len(prelim.stale_known_gaps()),
        "topology_pair_count": len(pairs),
        "tp": sum(r.tp for r in rule_metrics),
        "unexpected_parse_error_cases": sum(
            1 for c in case_evals if c.has_unexpected_parse_errors()
        )
        + bad_pair_count,
    }
    return EvalReport(
        EVAL_SCHEMA_VERSION,
        tuple(case_evals),
        tuple(pair_outcomes),
        rule_metrics,
        zone_metrics,
        totals,
    )


def compare_reports(current: EvalReport, baseline: EvalReport) -> CorpusDiff:
    """Diff `current` against `baseline` for regressions, improvements, and promotable gaps."""

    regressions: list[str] = []
    improvements: list[str] = []
    base_cases = {c.case_id: c for c in baseline.cases}
    base_outcomes = {out.key(): out for c in baseline.cases for out in c.all_outcomes()}

    for case in current.cases:
        prev_case = base_cases.get(case.case_id)
        if case.has_unexpected_parse_errors() and (
            prev_case is None or not prev_case.has_unexpected_parse_errors()
        ):
            regressions.append(f"parse_error: {case.case_id} ({case.parse_error_count} error(s))")
        elif (
            prev_case is not None
            and prev_case.has_unexpected_parse_errors()
            and not case.has_unexpected_parse_errors()
        ):
            improvements.append(f"parse_error_fixed: {case.case_id}")
        for out in case.all_outcomes():
            prev = base_outcomes.get(out.key())
            label = (
                f"{out.case_id} [{out.assertion_kind}] {out.concept} {out.target} ({out.expect})"
            )
            if prev is None:
                if out.status == "active" and not out.passed:
                    regressions.append(f"new_active_failure: {label} actual={out.actual}")
            elif prev.passed and not out.passed:
                if out.status == "active" or prev.status == "active":
                    regressions.append(f"assertion_regressed: {label} actual={out.actual}")
            elif not prev.passed and out.passed:
                improvements.append(f"assertion_now_passing: {label}")

    base_rules = {r.tag: r for r in baseline.rule_metrics}
    for cur_r in current.rule_metrics:
        prev_r = base_rules.get(cur_r.tag)
        if prev_r is None:
            continue
        if (
            prev_r.precision is not None
            and cur_r.precision is not None
            and cur_r.precision < prev_r.precision
        ):
            regressions.append(
                f"precision_dropped: {cur_r.tag} {prev_r.precision:.4f} -> {cur_r.precision:.4f}"
            )
        if (
            prev_r.recall_active is not None
            and cur_r.recall_active is not None
            and cur_r.recall_active < prev_r.recall_active
        ):
            regressions.append(
                f"recall_active_dropped: {cur_r.tag} "
                f"{prev_r.recall_active:.4f} -> {cur_r.recall_active:.4f}"
            )
        if prev_r.recall_total is not None and cur_r.recall_total is not None:
            if cur_r.recall_total > prev_r.recall_total:
                improvements.append(
                    f"recall_total_improved: {cur_r.tag} "
                    f"{prev_r.recall_total:.4f} -> {cur_r.recall_total:.4f}"
                )
            elif cur_r.recall_total < prev_r.recall_total and (
                cur_r.fn_known_gap <= prev_r.fn_known_gap or cur_r.tp < prev_r.tp
            ):
                regressions.append(
                    f"recall_total_dropped: {cur_r.tag} "
                    f"{prev_r.recall_total:.4f} -> {cur_r.recall_total:.4f}"
                )

    base_pairs = {p.key(): p for p in baseline.topology_pairs}
    for cur_p in current.topology_pairs:
        prev_p = base_pairs.get(cur_p.key())
        label = f"{cur_p.pair_id} {cur_p.concept}"
        cur_errs = cur_p.multi_parse_errors + cur_p.flat_parse_errors
        prev_errs = (
            (prev_p.multi_parse_errors + prev_p.flat_parse_errors) if prev_p is not None else 0
        )
        if cur_errs > prev_errs:
            regressions.append(f"topology_parse_error: {label} ({cur_errs} error(s))")
        if prev_p is None:
            if not cur_p.multi_passed:
                regressions.append(f"topology_multi_failed: {label}")
            if cur_p.flat_status == "active" and not cur_p.flat_passed:
                regressions.append(f"topology_flat_failed: {label}")
            continue
        if prev_p.multi_passed and not cur_p.multi_passed:
            regressions.append(f"topology_multi_regressed: {label}")
        elif not prev_p.multi_passed and cur_p.multi_passed:
            improvements.append(f"topology_multi_fixed: {label}")
        if (
            prev_p.flat_passed
            and not cur_p.flat_passed
            and (cur_p.flat_status == "active" or prev_p.flat_status == "active")
        ):
            regressions.append(f"topology_flat_regressed: {label}")
        elif not prev_p.flat_passed and cur_p.flat_passed:
            improvements.append(f"topology_flat_fixed: {label}")
        if prev_p.spine_delta is not None and cur_p.spine_delta is not None:
            if cur_p.spine_delta < prev_p.spine_delta - 0.01:
                improvements.append(
                    f"topology_delta_reduced: {label} "
                    f"{prev_p.spine_delta:.2f} -> {cur_p.spine_delta:.2f}"
                )
            elif cur_p.flat_status == "active" and cur_p.spine_delta > prev_p.spine_delta + 0.01:
                regressions.append(
                    f"topology_delta_increased: {label} "
                    f"{prev_p.spine_delta:.2f} -> {cur_p.spine_delta:.2f}"
                )

    return CorpusDiff(
        regressions=tuple(sorted(set(regressions))),
        improvements=tuple(sorted(set(improvements))),
        stale_known_gaps=current.stale_known_gaps(),
    )
