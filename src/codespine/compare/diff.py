"""Comparison engine computing DiffReport (`codespine-diff/v2`) from two AnalysisReports."""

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
from codespine.ir.hygiene import (
    CloneGroup,
    CloneGroupDiff,
    CloneSite,
    HygieneDiff,
    HygieneReport,
    OversizedFunctionDelta,
)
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


def _collect_new_suppressions(
    match_result: ConceptMatchResult,
    base_hygiene: HygieneReport | None = None,
    head_hygiene: HygieneReport | None = None,
) -> tuple[DiffSuppression, ...]:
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
    if head_hygiene is not None:
        base_hyg_counter: Counter[tuple[str, str, str]] = Counter(
            (sup.tag, sup.reason, suppression_compare_key(sup.source))
            for sup in (base_hygiene.suppressions if base_hygiene is not None else ())
        )
        for sup in head_hygiene.suppressions:
            key = (sup.tag, sup.reason, suppression_compare_key(sup.source))
            if base_hyg_counter[key] > 0:
                base_hyg_counter[key] -= 1
            else:
                added_sups.append(
                    DiffSuppression(
                        concept_id=f"hygiene:{sup.target_id}",
                        canonical_name=sup.symbol,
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


def _clone_site_key(site: CloneSite) -> tuple[str, str]:
    return (site.file_path, site.symbol)


_CLONE_KIND_TIER: dict[str, int] = {
    "exact_function": 2,
    "exact_block": 2,
    "structural_function": 1,
    "near_function": 0,
}


def _greedy_pair_clone_groups(
    base_clones: tuple[CloneGroup, ...],
    head_clones: tuple[CloneGroup, ...],
    used_base: set[int],
    used_head: set[int],
    *,
    cross_kind: bool,
) -> list[tuple[CloneGroup, CloneGroup]]:
    cands: list[tuple[int, float, int, str, str, int, int]] = []
    for b_idx, b_grp in enumerate(base_clones):
        if b_idx in used_base:
            continue
        b_keys = {_clone_site_key(s) for s in b_grp.sites}
        if not b_keys:
            continue
        b_tier = _CLONE_KIND_TIER.get(b_grp.kind, -1)
        for h_idx, h_grp in enumerate(head_clones):
            if h_idx in used_head:
                continue
            if cross_kind:
                h_tier = _CLONE_KIND_TIER.get(h_grp.kind, -1)
                if b_tier < h_tier:
                    continue
            elif b_grp.kind != h_grp.kind:
                continue
            h_keys = {_clone_site_key(s) for s in h_grp.sites}
            if not h_keys:
                continue
            inter = len(b_keys & h_keys)
            if inter == 0:
                continue
            jacc = inter / len(b_keys | h_keys)
            if inter >= 2 or jacc >= 0.50 or (cross_kind and h_keys <= b_keys):
                tier_gap = b_tier - _CLONE_KIND_TIER.get(h_grp.kind, -1)
                cands.append(
                    (-inter, -jacc, tier_gap, b_grp.group_id, h_grp.group_id, b_idx, h_idx)
                )

    cands.sort()
    pairs: list[tuple[CloneGroup, CloneGroup]] = []
    for _ni, _nj, _tg, _bg, _hg, b_idx, h_idx in cands:
        if b_idx in used_base or h_idx in used_head:
            continue
        used_base.add(b_idx)
        used_head.add(h_idx)
        pairs.append((base_clones[b_idx], head_clones[h_idx]))
    return pairs


def _match_clone_groups(
    base_clones: tuple[CloneGroup, ...],
    head_clones: tuple[CloneGroup, ...],
) -> tuple[list[tuple[CloneGroup, CloneGroup]], list[CloneGroup], list[CloneGroup]]:
    matched: list[tuple[CloneGroup, CloneGroup]] = []
    used_base: set[int] = set()
    used_head: set[int] = set()
    stage1_intact_base: set[int] = set()

    base_by_id: dict[tuple[str, str], list[int]] = {}
    for idx, grp in enumerate(base_clones):
        base_by_id.setdefault((grp.kind, grp.group_id), []).append(idx)

    for h_idx, h_grp in enumerate(head_clones):
        candidates = base_by_id.get((h_grp.kind, h_grp.group_id), [])
        for b_idx in candidates:
            if b_idx not in used_base:
                used_base.add(b_idx)
                used_head.add(h_idx)
                b_grp = base_clones[b_idx]
                matched.append((b_grp, h_grp))
                if {_clone_site_key(s) for s in b_grp.sites} <= {
                    _clone_site_key(s) for s in h_grp.sites
                }:
                    stage1_intact_base.add(b_idx)
                break

    matched.extend(
        _greedy_pair_clone_groups(base_clones, head_clones, used_base, used_head, cross_kind=False)
    )
    matched.extend(
        _greedy_pair_clone_groups(base_clones, head_clones, used_base, used_head, cross_kind=True)
    )

    unmatched_base = [g for idx, g in enumerate(base_clones) if idx not in used_base]
    degraded_base_sites = [
        (
            b_grp.kind,
            _CLONE_KIND_TIER.get(b_grp.kind, -1),
            b_grp.severity,
            {_clone_site_key(s) for s in b_grp.sites},
        )
        for b_idx, b_grp in enumerate(base_clones)
        if b_idx not in stage1_intact_base
    ]
    unmatched_head: list[CloneGroup] = []
    for idx, h_grp in enumerate(head_clones):
        if idx in used_head:
            continue
        h_keys = {_clone_site_key(s) for s in h_grp.sites}
        h_tier = _CLONE_KIND_TIER.get(h_grp.kind, -1)
        if h_keys and any(
            (b_tier > h_tier or (b_kind == "exact_function" and h_grp.kind != "exact_function"))
            and h_keys <= b_keys
            and not (b_sev != "hard" and h_grp.severity == "hard")
            for b_kind, b_tier, b_sev, b_keys in degraded_base_sites
        ):
            continue
        unmatched_head.append(h_grp)
    return matched, unmatched_base, unmatched_head


def _split_matched_clone_sites(
    base_group: CloneGroup,
    head_group: CloneGroup,
) -> tuple[tuple[CloneSite, ...], tuple[CloneSite, ...]]:
    base_sites = base_group.sites
    head_sites = head_group.sites
    by_key_base: dict[tuple[str, str], list[int]] = {}
    for b_idx, b_site in enumerate(base_sites):
        by_key_base.setdefault(_clone_site_key(b_site), []).append(b_idx)

    pairs: list[tuple[int, int, int, int, int]] = []
    for h_idx, h_site in enumerate(head_sites):
        for b_idx in by_key_base.get(_clone_site_key(h_site), []):
            b_site = base_sites[b_idx]
            is_exact = b_site.line == h_site.line and b_site.end_line == h_site.end_line
            exact_flag = 0 if is_exact else 1
            pairs.append(
                (
                    exact_flag,
                    abs(b_site.line - h_site.line),
                    abs(b_site.end_line - h_site.end_line),
                    h_idx,
                    b_idx,
                )
            )
    pairs.sort()

    used_base: set[int] = set()
    used_head: set[int] = set()
    for _exact, _ldiff, _ediff, h_idx, b_idx in pairs:
        if h_idx in used_head or b_idx in used_base:
            continue
        used_head.add(h_idx)
        used_base.add(b_idx)

    existing = [s for idx, s in enumerate(head_sites) if idx in used_head]
    new_sites = [s for idx, s in enumerate(head_sites) if idx not in used_head]
    return tuple(new_sites), tuple(existing)


def _compute_hygiene_diff(
    base_hygiene: HygieneReport,
    head_hygiene: HygieneReport,
    *,
    growth_delta_lines: int,
) -> HygieneDiff:
    matched_clones, unmatched_base_clones, unmatched_head_clones = _match_clone_groups(
        base_hygiene.clones, head_hygiene.clones
    )
    new_clones: list[CloneGroupDiff] = [
        CloneGroupDiff(
            group_id=grp.group_id,
            kind=grp.kind,
            severity=grp.severity,
            exec_lines=grp.exec_lines,
            similarity=grp.similarity,
            new_sites=grp.sites,
            existing_sites=(),
            block_kind=grp.block_kind,
        )
        for grp in unmatched_head_clones
    ]
    worsened_clones: list[CloneGroupDiff] = []
    for base_grp, head_grp in matched_clones:
        new_sites, existing_sites = _split_matched_clone_sites(base_grp, head_grp)
        severity_upgraded = base_grp.severity != "hard" and head_grp.severity == "hard"
        if new_sites or severity_upgraded:
            worsened_clones.append(
                CloneGroupDiff(
                    group_id=head_grp.group_id,
                    kind=head_grp.kind,
                    severity=head_grp.severity,
                    exec_lines=head_grp.exec_lines,
                    similarity=head_grp.similarity,
                    new_sites=new_sites,
                    existing_sites=existing_sites,
                    block_kind=head_grp.block_kind,
                )
            )

    base_funcs = base_hygiene.oversized_functions
    head_funcs = head_hygiene.oversized_functions
    base_by_id = {fn.function_id: idx for idx, fn in enumerate(base_funcs)}
    base_by_loc = {(fn.file_path, fn.qualname): idx for idx, fn in enumerate(base_funcs)}
    matched_base_fn: set[int] = set()
    new_oversized: list[OversizedFunctionDelta] = []
    worsened_oversized: list[OversizedFunctionDelta] = []
    improved_oversized: list[OversizedFunctionDelta] = []

    for h_fn in head_funcs:
        b_idx = base_by_id.get(h_fn.function_id)
        if b_idx is None or b_idx in matched_base_fn:
            b_idx = base_by_loc.get((h_fn.file_path, h_fn.qualname))
        if b_idx is None or b_idx in matched_base_fn:
            new_oversized.append(
                OversizedFunctionDelta(
                    function_id=h_fn.function_id,
                    file_path=h_fn.file_path,
                    qualname=h_fn.qualname,
                    line=h_fn.line,
                    base_non_data_lines=0,
                    head_non_data_lines=h_fn.non_data_lines,
                    line_delta=h_fn.non_data_lines,
                    base_branches=0,
                    head_branches=h_fn.branches,
                    max_depth=h_fn.max_depth,
                    base_severity=None,
                    head_severity=h_fn.severity,
                )
            )
            continue

        matched_base_fn.add(b_idx)
        b_fn = base_funcs[b_idx]
        line_delta = h_fn.non_data_lines - b_fn.non_data_lines
        delta_entry = OversizedFunctionDelta(
            function_id=h_fn.function_id,
            file_path=h_fn.file_path,
            qualname=h_fn.qualname,
            line=h_fn.line,
            base_non_data_lines=b_fn.non_data_lines,
            head_non_data_lines=h_fn.non_data_lines,
            line_delta=line_delta,
            base_branches=b_fn.branches,
            head_branches=h_fn.branches,
            max_depth=h_fn.max_depth,
            base_severity=b_fn.severity,
            head_severity=h_fn.severity,
        )
        if line_delta >= growth_delta_lines or (
            b_fn.severity == "advisory" and h_fn.severity == "hard"
        ):
            worsened_oversized.append(delta_entry)
        elif line_delta <= -growth_delta_lines:
            improved_oversized.append(delta_entry)

    resolved_oversized = tuple(
        sorted(
            (fn for idx, fn in enumerate(base_funcs) if idx not in matched_base_fn),
            key=lambda fn: (-fn.non_data_lines, fn.function_id),
        )
    )

    def _clone_sort_key(c: CloneGroupDiff) -> tuple[int, int, str, str]:
        return (0 if c.severity == "hard" else 1, -c.exec_lines, c.kind, c.group_id)

    def _fn_sort_key(f: OversizedFunctionDelta) -> tuple[int, int, int, str]:
        return (
            0 if f.head_severity == "hard" else 1,
            -f.head_non_data_lines,
            -f.line_delta,
            f.function_id,
        )

    new_clones.sort(key=_clone_sort_key)
    worsened_clones.sort(key=_clone_sort_key)
    new_oversized.sort(key=_fn_sort_key)
    worsened_oversized.sort(key=_fn_sort_key)
    improved_oversized.sort(key=lambda f: (f.line_delta, f.function_id))

    return HygieneDiff(
        new_clones=tuple(new_clones),
        worsened_clones=tuple(worsened_clones),
        resolved_clone_count=len(unmatched_base_clones),
        new_oversized=tuple(new_oversized),
        worsened_oversized=tuple(worsened_oversized),
        resolved_oversized=resolved_oversized,
        improved_oversized=tuple(improved_oversized),
    )


def compare_reports(
    base_report: AnalysisReport,
    head_report: AnalysisReport,
    *,
    fail_on: str | Sequence[str] | None = None,
    growth_delta_lines: int = 30,
) -> DiffReport:
    """Compare *base_report* and *head_report* into a DiffReport (`codespine-diff/v2`)."""

    fail_on_rules = parse_fail_on_rules(fail_on)
    base_norm = normalize_report(base_report)
    head_norm = normalize_report(head_report)

    health_before = (
        base_norm.health
        if base_norm.health is not None
        else compute_health_summary(
            base_norm.concepts,
            module_count=base_norm.stats.module_count,
            hygiene=base_norm.hygiene.summary,
        )
    )
    health_after = (
        head_norm.health
        if head_norm.health is not None
        else compute_health_summary(
            head_norm.concepts,
            module_count=head_norm.stats.module_count,
            hygiene=head_norm.hygiene.summary,
        )
    )

    debt_delta = round(health_after.representation_debt - health_before.representation_debt, 2)
    hygiene_debt_delta = round(health_after.hygiene_debt - health_before.hygiene_debt, 2)
    total_debt_delta = round(health_after.total_debt - health_before.total_debt, 2)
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

    hygiene_diff = _compute_hygiene_diff(
        base_norm.hygiene,
        head_norm.hygiene,
        growth_delta_lines=growth_delta_lines,
    )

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
        new_suppressions=_collect_new_suppressions(
            match_result, base_norm.hygiene, head_norm.hygiene
        ),
        hygiene_debt_delta=hygiene_debt_delta,
        total_debt_delta=total_debt_delta,
        hygiene_diff=hygiene_diff,
    )
    gate_passed, failed_rules = evaluate_gate(preliminary, fail_on_rules)
    return replace(preliminary, gate_passed=gate_passed, failed_rules=failed_rules)
