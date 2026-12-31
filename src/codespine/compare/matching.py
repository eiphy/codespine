"""Path normalization and greedy 3-stage concept/site matching for report diffs."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from codespine.ir.diff import MatchKind
from codespine.ir.report import (
    AnalysisReport,
    DataConcept,
    FrictionSite,
)


@dataclass(frozen=True, slots=True)
class MatchedConceptPair:
    """1-to-1 matched base and head DataConcept pair."""

    base: DataConcept
    head: DataConcept
    match_kind: str  # "exact" | "shell_overlap" | "field_similarity"
    similarity: float = 1.0


@dataclass(frozen=True, slots=True)
class ConceptMatchResult:
    """Result of 3-stage greedy concept matching."""

    matched: tuple[MatchedConceptPair, ...]
    moved: tuple[MatchedConceptPair, ...]
    added: tuple[DataConcept, ...]
    removed: tuple[DataConcept, ...]


@dataclass(frozen=True, slots=True)
class SiteMatchResult:
    """Result of multiset FrictionSite matching ignoring line-number drift."""

    new_sites: tuple[tuple[DataConcept, FrictionSite], ...]
    resolved_sites: tuple[tuple[DataConcept, FrictionSite], ...]


def _to_posix(raw: str) -> str:
    return raw.replace("\\", "/")


def _derive_anchors(targets: tuple[str, ...]) -> tuple[PurePosixPath, ...]:
    if not targets:
        return ()
    anchors: list[PurePosixPath] = []
    for raw in targets:
        norm = _to_posix(raw).rstrip("/")
        if not norm:
            continue
        p = PurePosixPath(norm)
        anchors.append(p.parent if norm.endswith(".py") and len(p.parts) > 1 else p)
    if not anchors:
        return ()
    if len(anchors) == 1:
        return (anchors[0],)
    try:
        common = os.path.commonpath([str(a) for a in anchors])
    except ValueError:
        common = ""
    if common:
        cp = PurePosixPath(_to_posix(common))
        if len(cp.parts) > 1 or (not cp.is_absolute() and cp.parts not in {(), (".",)}):
            return (cp,)
    unique = sorted(set(anchors), key=lambda p: (-len(p.parts), str(p)))
    return tuple(unique)


def normalize_rel_path(raw_path: str, anchors: tuple[PurePosixPath, ...]) -> str:
    """Normalize a source file path relative to resolved target anchors."""

    norm = _to_posix(raw_path).rstrip("/")
    if not norm:
        return ""
    p = PurePosixPath(norm)
    for anchor in anchors:
        if p == anchor:
            return p.name or "."
        try:
            rel = p.relative_to(anchor)
            return rel.as_posix() or "."
        except ValueError:
            continue
    return p.as_posix()


def normalize_suppression_source(source: str, anchors: tuple[PurePosixPath, ...]) -> str:
    """Normalize `<abs_path>:<line>` suppression source while keeping `config:...` intact."""

    if source.startswith("config:"):
        return source
    path_part, sep, line_part = source.rpartition(":")
    if sep == ":" and line_part.isdigit():
        return f"{normalize_rel_path(path_part, anchors)}:{line_part}"
    return normalize_rel_path(source, anchors)


def suppression_compare_key(source: str) -> str:
    """Return comparison key for suppression source ignoring line-number drift."""

    if source.startswith("config:"):
        return source
    path_part, sep, line_part = source.rpartition(":")
    if sep == ":" and line_part.isdigit():
        return path_part
    return source


def normalize_report(report: AnalysisReport) -> AnalysisReport:
    """Return an AnalysisReport whose file paths are normalized relative to its targets."""

    anchors = _derive_anchors(report.targets)
    norm_concepts: list[DataConcept] = []
    for concept in report.concepts:
        norm_shells = tuple(
            replace(sh, file_path=normalize_rel_path(sh.file_path, anchors))
            for sh in concept.shells
        )
        norm_sites = tuple(
            replace(site, file_path=normalize_rel_path(site.file_path, anchors))
            for site in concept.friction_sites
        )
        norm_suppressions = tuple(
            replace(sup, source=normalize_suppression_source(sup.source, anchors))
            for sup in concept.suppressions
        )
        norm_concepts.append(
            replace(
                concept,
                shells=norm_shells,
                friction_sites=norm_sites,
                suppressions=norm_suppressions,
            )
        )

    norm_entrypoints = tuple(
        replace(ep, file_path=normalize_rel_path(ep.file_path, anchors))
        for ep in report.entrypoints
    )
    norm_config_ingress = tuple(
        replace(
            ci,
            sites=tuple(normalize_suppression_source(site, anchors) for site in ci.sites),
        )
        for ci in report.config_ingress
    )
    norm_clones = tuple(
        replace(
            group,
            sites=tuple(
                replace(site, file_path=normalize_rel_path(site.file_path, anchors))
                for site in group.sites
            ),
        )
        for group in report.hygiene.clones
    )
    norm_oversized = tuple(
        replace(fn, file_path=normalize_rel_path(fn.file_path, anchors))
        for fn in report.hygiene.oversized_functions
    )
    norm_suppressions = tuple(
        replace(sup, source=normalize_suppression_source(sup.source, anchors))
        for sup in report.hygiene.suppressions
    )
    norm_hygiene = replace(
        report.hygiene,
        clones=norm_clones,
        oversized_functions=norm_oversized,
        suppressions=norm_suppressions,
    )

    return replace(
        report,
        concepts=tuple(norm_concepts),
        entrypoints=norm_entrypoints,
        config_ingress=norm_config_ingress,
        hygiene=norm_hygiene,
    )


def concept_field_set(concept: DataConcept) -> set[str]:
    """Collect normalized set of field/key names across a concept's shells and FieldDiff."""

    fields: set[str] = set(concept.field_diff.shared_fields)
    for shell_fields in concept.field_diff.shell_only_fields.values():
        fields.update(shell_fields)
    for shell in concept.shells:
        fields.update(shell.fields)
    return {f for f in fields if f}


def concept_primary_location(concept: DataConcept) -> str:
    """Return deterministic `file:line` location string from primary shells."""

    if concept.shells:
        best = min(
            concept.shells,
            key=lambda s: (0 if s.shell_kind == concept.primary_kind else 1, s.file_path, s.line),
        )
        if best.file_path:
            return f"{best.file_path}:{best.line}"
    if concept.friction_sites:
        s0 = concept.friction_sites[0]
        return f"{s0.file_path}:{s0.line}"
    return ""


def _shell_identifiers(concept: DataConcept) -> set[str]:
    return {sh.identifier for sh in concept.shells if sh.identifier}


def match_concepts(
    base_concepts: tuple[DataConcept, ...],
    head_concepts: tuple[DataConcept, ...],
    *,
    field_jaccard_threshold: float = 0.60,
) -> ConceptMatchResult:
    """Run deterministic 3-stage 1-to-1 matching: exact id -> shell overlap -> field Jaccard."""

    base_by_id = {c.concept_id: c for c in base_concepts}
    head_by_id = {c.concept_id: c for c in head_concepts}

    matched: list[MatchedConceptPair] = []
    moved: list[MatchedConceptPair] = []
    used_base: set[str] = set()
    used_head: set[str] = set()

    # Stage 1: exact concept_id match.
    for cid in sorted(base_by_id.keys() & head_by_id.keys()):
        matched.append(
            MatchedConceptPair(base=base_by_id[cid], head=head_by_id[cid], match_kind="exact")
        )
        used_base.add(cid)
        used_head.add(cid)

    # Stage 2: shell identifier overlap between remaining unmatched concepts.
    shell_candidates: list[tuple[float, int, str, str, str, str]] = []
    rem_base = [c for c in base_concepts if c.concept_id not in used_base]
    rem_head = [c for c in head_concepts if c.concept_id not in used_head]
    for bc in rem_base:
        b_ids = _shell_identifiers(bc)
        if not b_ids:
            continue
        for hc in rem_head:
            h_ids = _shell_identifiers(hc)
            inter = len(b_ids & h_ids)
            if inter == 0:
                continue
            jaccard = inter / len(b_ids | h_ids)
            shell_candidates.append(
                (
                    -jaccard,
                    -inter,
                    bc.canonical_name,
                    bc.concept_id,
                    hc.canonical_name,
                    hc.concept_id,
                )
            )
    shell_candidates.sort()
    for neg_jacc, _neg_i, _bn, bcid, _hn, hcid in shell_candidates:
        if bcid in used_base or hcid in used_head:
            continue
        pair = MatchedConceptPair(
            base=base_by_id[bcid],
            head=head_by_id[hcid],
            match_kind="shell_overlap",
            similarity=round(-neg_jacc, 4),
        )
        matched.append(pair)
        moved.append(pair)
        used_base.add(bcid)
        used_head.add(hcid)

    # Stage 3: same primary_kind and field/key Jaccard >= 0.60.
    field_candidates: list[tuple[float, str, str, str, str]] = []
    rem_base = [c for c in base_concepts if c.concept_id not in used_base]
    rem_head = [c for c in head_concepts if c.concept_id not in used_head]
    for bc in rem_base:
        b_fields = concept_field_set(bc)
        if not b_fields:
            continue
        for hc in rem_head:
            if bc.primary_kind != hc.primary_kind:
                continue
            h_fields = concept_field_set(hc)
            if not h_fields:
                continue
            jaccard = len(b_fields & h_fields) / len(b_fields | h_fields)
            if jaccard < field_jaccard_threshold:
                continue
            field_candidates.append(
                (
                    -jaccard,
                    bc.canonical_name,
                    bc.concept_id,
                    hc.canonical_name,
                    hc.concept_id,
                )
            )
    field_candidates.sort()
    for neg_jacc, _bn, bcid, _hn, hcid in field_candidates:
        if bcid in used_base or hcid in used_head:
            continue
        pair = MatchedConceptPair(
            base=base_by_id[bcid],
            head=head_by_id[hcid],
            match_kind="field_similarity",
            similarity=round(-neg_jacc, 4),
        )
        matched.append(pair)
        moved.append(pair)
        used_base.add(bcid)
        used_head.add(hcid)

    added = tuple(
        sorted(
            (c for c in head_concepts if c.concept_id not in used_head),
            key=lambda c: (c.canonical_name, c.concept_id),
        )
    )
    removed = tuple(
        sorted(
            (c for c in base_concepts if c.concept_id not in used_base),
            key=lambda c: (c.canonical_name, c.concept_id),
        )
    )
    return ConceptMatchResult(
        matched=tuple(matched),
        moved=tuple(moved),
        added=added,
        removed=removed,
    )


def site_match_key(site: FrictionSite) -> tuple[str, str, str]:
    """Stable FrictionSite matching key `(kind, symbol, normalized_file_path)`."""

    return (site.kind, site.symbol, site.file_path)


def match_friction_sites(
    base_concepts: tuple[DataConcept, ...],
    head_concepts: tuple[DataConcept, ...],
) -> SiteMatchResult:
    """Match FrictionSites across reports ignoring line-number drift."""

    base_entries = [
        (concept, site, site_match_key(site))
        for concept in sorted(base_concepts, key=lambda c: c.concept_id)
        for site in sorted(
            concept.friction_sites, key=lambda s: (s.file_path, s.line, s.kind, s.symbol)
        )
    ]
    head_entries = [
        (concept, site, site_match_key(site))
        for concept in sorted(head_concepts, key=lambda c: c.concept_id)
        for site in sorted(
            concept.friction_sites, key=lambda s: (s.file_path, s.line, s.kind, s.symbol)
        )
    ]

    head_remaining: Counter[tuple[str, str, str]] = Counter(key for _, _, key in head_entries)
    base_remaining: Counter[tuple[str, str, str]] = Counter(key for _, _, key in base_entries)

    resolved: list[tuple[DataConcept, FrictionSite]] = []
    for concept, site, key in base_entries:
        if head_remaining[key] > 0:
            head_remaining[key] -= 1
        else:
            resolved.append((concept, site))

    new_sites: list[tuple[DataConcept, FrictionSite]] = []
    for concept, site, key in head_entries:
        if base_remaining[key] > 0:
            base_remaining[key] -= 1
        else:
            new_sites.append((concept, site))

    return SiteMatchResult(
        new_sites=tuple(
            sorted(
                new_sites,
                key=lambda item: (
                    item[1].file_path,
                    item[1].line,
                    item[1].kind,
                    item[1].symbol,
                    item[0].concept_id,
                ),
            )
        ),
        resolved_sites=tuple(
            sorted(
                resolved,
                key=lambda item: (
                    item[1].file_path,
                    item[1].line,
                    item[1].kind,
                    item[1].symbol,
                    item[0].concept_id,
                ),
            )
        ),
    )


def cast_match_kind(raw: str) -> MatchKind:
    """Narrow non-exact matched kind to MatchKind literal for MovedConcept."""

    if raw == "shell_overlap":
        return "shell_overlap"
    if raw == "field_similarity":
        return "field_similarity"
    raise ValueError(f"Expected moved MatchKind, got {raw!r}")
