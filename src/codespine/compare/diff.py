"""Comparison engine computing DiffReport (`codespine-diff/v1`) from two AnalysisReports."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from difflib import SequenceMatcher

from codespine.compare.gate import evaluate_gate, parse_fail_on_rules
from codespine.compare.matching import (
    ConceptMatchResult,
    MatchedConceptPair,
    cast_match_kind,
    concept_field_set,
    concept_primary_location,
    match_concepts,
    match_friction_sites,
    normalize_report,
    suppression_compare_key,
)
from codespine.ir.diff import (
    DIFF_SCHEMA_VERSION,
    ConceptDiffRef,
    ConceptFrictionDelta,
    DiffFrictionSite,
    DiffReport,
    DiffSuppression,
    MovedConcept,
    ProtectedContractChange,
    ZoneTransition,
)
from codespine.ir.health import compute_health_summary
from codespine.ir.report import AnalysisReport, DataConcept, FrictionSite


def _to_diff_ref(concept: DataConcept) -> ConceptDiffRef:
    return ConceptDiffRef(
        concept_id=concept.concept_id,
        canonical_name=concept.canonical_name,
        primary_kind=concept.primary_kind,
        zone=concept.zone,
        spine_score=concept.spine_score,
        friction_score=concept.friction_score,
        pattern_tags=concept.pattern_tags,
        location=concept_primary_location(concept),
    )


def _to_diff_site(concept: DataConcept, site: FrictionSite) -> DiffFrictionSite:
    return DiffFrictionSite(
        concept_id=concept.concept_id,
        canonical_name=concept.canonical_name,
        file_path=site.file_path,
        line=site.line,
        symbol=site.symbol,
        kind=site.kind,
        detail=site.detail,
    )


def _infer_field_renames(
    removed: list[str],
    added: list[str],
) -> tuple[tuple[str, str], ...]:
    if not removed or not added:
        return ()
    candidates: list[tuple[float, str, str]] = []
    for old in removed:
        old_low = old.lower()
        for new in added:
            new_low = new.lower()
            ratio = SequenceMatcher(None, old_low, new_low).ratio()
            if old_low in new_low or new_low in old_low:
                ratio = max(ratio, 0.72)
            if ratio >= 0.70:
                candidates.append((-ratio, old, new))
    candidates.sort()
    used_old: set[str] = set()
    used_new: set[str] = set()
    pairs: list[tuple[str, str]] = []
    for _neg_ratio, old, new in candidates:
        if old in used_old or new in used_new:
            continue
        used_old.add(old)
        used_new.add(new)
        pairs.append((old, new))
    pairs.sort()
    return tuple(pairs)


def _collect_protected_changes(
    match_result: ConceptMatchResult,
) -> tuple[ProtectedContractChange, ...]:
    changes: list[ProtectedContractChange] = []
    for base_c in match_result.removed:
        if base_c.zone != "healthy_spine":
            continue
        changes.append(
            ProtectedContractChange(
                concept_id=base_c.concept_id,
                canonical_name=base_c.canonical_name,
                removed_fields=tuple(sorted(concept_field_set(base_c))),
                added_fields=(),
                rename_pairs=(),
                removed_concept=True,
            )
        )
    for pair in match_result.matched:
        if pair.base.zone != "healthy_spine":
            continue
        base_fields = concept_field_set(pair.base)
        head_fields = concept_field_set(pair.head)
        removed = sorted(base_fields - head_fields)
        if not removed:
            continue
        added = sorted(head_fields - base_fields)
        changes.append(
            ProtectedContractChange(
                concept_id=pair.head.concept_id,
                canonical_name=pair.head.canonical_name,
                removed_fields=tuple(removed),
                added_fields=tuple(added),
                rename_pairs=_infer_field_renames(removed, added),
                removed_concept=False,
            )
        )
    changes.sort(key=lambda c: (c.canonical_name, c.concept_id))
    return tuple(changes)


def _collect_new_zombies(match_result: ConceptMatchResult) -> tuple[ConceptDiffRef, ...]:
    zombies: list[ConceptDiffRef] = []
    for pair in match_result.matched:
        if pair.base.zone != "zombie" and pair.head.zone == "zombie":
            zombies.append(_to_diff_ref(pair.head))
    for added_c in match_result.added:
        if added_c.zone == "zombie":
            zombies.append(_to_diff_ref(added_c))
    zombies.sort(key=lambda c: (c.canonical_name, c.concept_id))
    return tuple(zombies)


def _collect_new_suppressions(match_result: ConceptMatchResult) -> tuple[DiffSuppression, ...]:
    added_sups: list[DiffSuppression] = []
    for pair in match_result.matched:
        base_counter: Counter[tuple[str, str, str]] = Counter(
            (sup.tag, sup.reason, suppression_compare_key(sup.source))
            for sup in pair.base.suppressions
        )
        for sup in pair.head.suppressions:
            key = (sup.tag, sup.reason, suppression_compare_key(sup.source))
            if base_counter[key] > 0:
                base_counter[key] -= 1
            else:
                added_sups.append(
                    DiffSuppression(
                        concept_id=pair.head.concept_id,
                        canonical_name=pair.head.canonical_name,
                        tag=sup.tag,
                        reason=sup.reason,
                        source=sup.source,
                    )
                )
    for added_c in match_result.added:
        for sup in added_c.suppressions:
            added_sups.append(
                DiffSuppression(
                    concept_id=added_c.concept_id,
                    canonical_name=added_c.canonical_name,
                    tag=sup.tag,
                    reason=sup.reason,
                    source=sup.source,
                )
            )
    added_sups.sort(key=lambda s: (s.canonical_name, s.concept_id, s.tag, s.source, s.reason))
    return tuple(added_sups)


def _build_friction_delta(pair: MatchedConceptPair) -> ConceptFrictionDelta | None:
    delta = round(pair.head.friction_score - pair.base.friction_score, 2)
    if delta == 0.0:
        return None
    bb = pair.base.friction_breakdown
    hb = pair.head.friction_breakdown
    return ConceptFrictionDelta(
        concept_id=pair.head.concept_id,
        canonical_name=pair.head.canonical_name,
        base_zone=pair.base.zone,
        head_zone=pair.head.zone,
        base_friction=pair.base.friction_score,
        head_friction=pair.head.friction_score,
        delta=delta,
        split_identity_delta=round(hb.split_identity - bb.split_identity, 2),
        contract_leak_delta=round(hb.contract_leak - bb.contract_leak, 2),
        schema_churn_delta=round(hb.schema_churn - bb.schema_churn, 2),
        cohesion_bloat_delta=round(hb.cohesion_bloat - bb.cohesion_bloat, 2),
    )


def compare_reports(
    base_report: AnalysisReport,
    head_report: AnalysisReport,
    *,
    fail_on: str | Sequence[str] | None = None,
) -> DiffReport:
    """Compare *base_report* and *head_report* into a DiffReport (`codespine-diff/v1`)."""

    fail_on_rules = parse_fail_on_rules(fail_on)
    base_norm = normalize_report(base_report)
    head_norm = normalize_report(head_report)

    health_before = (
        base_norm.health
        if base_norm.health is not None
        else compute_health_summary(base_norm.concepts, module_count=base_norm.stats.module_count)
    )
    health_after = (
        head_norm.health
        if head_norm.health is not None
        else compute_health_summary(head_norm.concepts, module_count=head_norm.stats.module_count)
    )

    debt_delta = round(health_after.representation_debt - health_before.representation_debt, 2)
    weighted_friction_delta = round(
        health_after.weighted_mean_friction - health_before.weighted_mean_friction,
        2,
    )

    match_result = match_concepts(base_norm.concepts, head_norm.concepts)
    site_result = match_friction_sites(base_norm.concepts, head_norm.concepts)

    added_concepts = tuple(_to_diff_ref(c) for c in match_result.added)
    removed_concepts = tuple(_to_diff_ref(c) for c in match_result.removed)
    moved_concepts = tuple(
        sorted(
            (
                MovedConcept(
                    base_concept_id=pair.base.concept_id,
                    head_concept_id=pair.head.concept_id,
                    base_name=pair.base.canonical_name,
                    head_name=pair.head.canonical_name,
                    match_kind=cast_match_kind(pair.match_kind),
                    similarity=pair.similarity,
                )
                for pair in match_result.moved
            ),
            key=lambda m: (m.base_name, m.base_concept_id, m.head_name),
        )
    )

    zone_transitions = tuple(
        sorted(
            (
                ZoneTransition(
                    concept_id=pair.head.concept_id,
                    canonical_name=pair.head.canonical_name,
                    from_zone=pair.base.zone,
                    to_zone=pair.head.zone,
                    base_friction=pair.base.friction_score,
                    head_friction=pair.head.friction_score,
                )
                for pair in match_result.matched
                if pair.base.zone != pair.head.zone
            ),
            key=lambda z: (z.canonical_name, z.concept_id),
        )
    )

    raw_deltas = [_build_friction_delta(pair) for pair in match_result.matched]
    friction_deltas = tuple(
        sorted(
            (item for item in raw_deltas if item is not None),
            key=lambda fd: (-fd.delta, fd.canonical_name, fd.concept_id),
        )
    )

    new_friction_sites = tuple(_to_diff_site(c, s) for c, s in site_result.new_sites)
    resolved_friction_sites = tuple(_to_diff_site(c, s) for c, s in site_result.resolved_sites)

    preliminary = DiffReport(
        schema_version=DIFF_SCHEMA_VERSION,
        base_targets=base_report.targets,
        head_targets=head_report.targets,
        gate_passed=True,
        fail_on_rules=fail_on_rules,
        failed_rules=(),
        health_before=health_before,
        health_after=health_after,
        debt_delta=debt_delta,
        weighted_friction_delta=weighted_friction_delta,
        added_concepts=added_concepts,
        removed_concepts=removed_concepts,
        moved_concepts=moved_concepts,
        zone_transitions=zone_transitions,
        friction_deltas=friction_deltas,
        new_friction_sites=new_friction_sites,
        resolved_friction_sites=resolved_friction_sites,
        protected_contract_changes=_collect_protected_changes(match_result),
        new_zombies=_collect_new_zombies(match_result),
        new_suppressions=_collect_new_suppressions(match_result),
    )
    gate_passed, failed_rules = evaluate_gate(preliminary, fail_on_rules)
    return replace(preliminary, gate_passed=gate_passed, failed_rules=failed_rules)
