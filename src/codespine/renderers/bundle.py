"""Progressive Agent JSON Bundle renderer (triage index.json + per-concept diagnostic cards)."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from codespine.ir.report import AnalysisReport, ConceptShell, DataConcept, FrictionBreakdown
from codespine.renderers._focus import DEAD_CODE_GUARDRAIL, dead_code_basis, verification_focus

BUNDLE_INDEX_SCHEMA_VERSION = "codespine-bundle-index/v1"
BUNDLE_CONCEPT_SCHEMA_VERSION = "codespine-bundle-concept/v1"
BUNDLE_HEALTHY_INDEX_SCHEMA_VERSION = "codespine-bundle-healthy/v1"
BUNDLE_OVERFLOW_INDEX_SCHEMA_VERSION = "codespine-bundle-overflow/v1"
BUNDLE_INDEX_MAX_BYTES = 30_720


@dataclass(frozen=True, slots=True)
class BundleManifest:
    """File manifest produced when writing an Agent JSON bundle to disk."""

    bundle_dir: Path
    index_path: Path
    concept_paths: tuple[Path, ...]
    healthy_index_path: Path | None = None
    overflow_index_path: Path | None = None
    index_bytes: int = 0
    concept_count: int = 0

    def to_dict(self) -> dict[str, object]:
        """Serialize bundle manifest metadata using POSIX relative or string paths."""
        return {
            "bundle_dir": self.bundle_dir.as_posix(),
            "index_path": self.index_path.as_posix(),
            "concept_count": self.concept_count,
            "index_bytes": self.index_bytes,
            "concept_paths": [p.as_posix() for p in self.concept_paths],
            "healthy_index_path": (
                self.healthy_index_path.as_posix() if self.healthy_index_path else None
            ),
            "overflow_index_path": (
                self.overflow_index_path.as_posix() if self.overflow_index_path else None
            ),
        }


def _to_posix(raw_path: str) -> str:
    return raw_path.replace("\\", "/")


def _build_target_roots(targets: Sequence[str]) -> list[tuple[PurePosixPath, str | None]]:
    unique: list[PurePosixPath] = []
    seen: set[str] = set()
    for raw in targets:
        norm = _to_posix(raw).rstrip("/") or "/"
        if norm not in seen:
            seen.add(norm)
            unique.append(PurePosixPath(norm))
    if not unique:
        return []
    if len(unique) == 1:
        return [(unique[0], None)]

    depths = [1] * len(unique)
    while True:
        labels = [
            "/".join(p.parts[-min(len(p.parts), d) :]).strip("/") or "root"
            for p, d in zip(unique, depths, strict=True)
        ]
        by_label: dict[str, list[int]] = defaultdict(list)
        for idx, lbl in enumerate(labels):
            by_label[lbl].append(idx)
        clashes = [idxs for idxs in by_label.values() if len(idxs) > 1]
        if not clashes:
            break
        progressed = False
        for idxs in clashes:
            for idx in idxs:
                if depths[idx] < len(unique[idx].parts):
                    depths[idx] += 1
                    progressed = True
        if not progressed:
            break

    final_labels: list[str] = []
    seen_lbls: dict[str, int] = defaultdict(int)
    for p, d in zip(unique, depths, strict=True):
        lbl = "/".join(p.parts[-min(len(p.parts), d) :]).strip("/") or "root"
        cnt = seen_lbls[lbl]
        seen_lbls[lbl] += 1
        final_labels.append(lbl if cnt == 0 else f"{lbl}_{cnt + 1}")

    pairs = list(zip(unique, final_labels, strict=True))
    pairs.sort(key=lambda item: (-len(item[0].parts), item[0].as_posix()))
    return pairs


def _relativize_path(
    raw_path: str,
    target_roots: Sequence[tuple[PurePosixPath, str | None]],
) -> str:
    posix_str = _to_posix(raw_path)
    p = PurePosixPath(posix_str)
    for root, prefix in target_roots:
        if p == root:
            rel = p.name or root.name or "file.py"
            return f"{prefix}/{rel}" if prefix else rel
        if p.is_relative_to(root):
            rel = p.relative_to(root).as_posix()
            return f"{prefix}/{rel}" if prefix else rel
    return p.as_posix()


def _relativize_site(
    site: str,
    target_roots: Sequence[tuple[PurePosixPath, str | None]],
) -> str:
    path_part, sep, line_part = site.rpartition(":")
    if sep and line_part.isdigit():
        return f"{_relativize_path(path_part, target_roots)}:{line_part}"
    return _relativize_path(site, target_roots)


def _relativize_suppression_source(
    source: str,
    target_roots: Sequence[tuple[PurePosixPath, str | None]],
) -> str:
    if source.startswith("config:"):
        return source
    return _relativize_site(source, target_roots)


def _safe_slug(canonical_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", canonical_name).strip("._-")
    slug = cleaned[:40].rstrip("._-")
    return slug or "concept"


def _concept_detail_paths(concepts: Sequence[DataConcept]) -> dict[str, str]:
    used: set[str] = set()
    mapping: dict[str, str] = {}
    for c in sorted(concepts, key=lambda item: item.concept_id):
        slug = _safe_slug(c.canonical_name)
        digest = hashlib.sha256(c.concept_id.encode("utf-8")).hexdigest()
        candidate = f"concepts/{slug}-{digest[:6]}.json"
        if candidate in used:
            for length in (8, 12, 16, len(digest)):
                alt = f"concepts/{slug}-{digest[:length]}.json"
                if alt not in used:
                    candidate = alt
                    break
        used.add(candidate)
        mapping[c.concept_id] = candidate
    return mapping


def _sorted_shells(shells: Sequence[ConceptShell]) -> list[ConceptShell]:
    return sorted(shells, key=lambda sh: (-sh.module_reach, -sh.ref_count, sh.identifier))


def _strip_alias_entropy(bd: FrictionBreakdown) -> dict[str, object]:
    return {k: v for k, v in bd.to_dict().items() if k != "alias_entropy"}


def _redundancy_counts(concept: DataConcept) -> dict[str, int]:
    fu = concept.field_usage
    pairs = (
        ("unused_fields", fu.unused_fields),
        ("serialized_only_fields", fu.serialized_only_fields),
        ("low_use_fields", fu.low_use_fields),
        ("write_only_keys", fu.write_only_keys),
        ("unbacked_read_keys", fu.unbacked_read_keys),
    )
    return {name: len(vals) for name, vals in pairs if vals}


def _render_concept_detail_json(
    concept: DataConcept,
    *,
    detail_paths: dict[str, str],
    target_roots: Sequence[tuple[PurePosixPath, str | None]],
) -> str:
    ordered_shells = _sorted_shells(concept.shells)
    rel_groups: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for rel in concept.relations:
        key = (rel.direction, rel.kind, rel.target_concept_id, rel.target_name)
        rel_groups[key].add(rel.via_symbol)

    merged_relations: list[dict[str, object]] = []
    for (direction, kind, target_id, target_name), via_set in sorted(
        rel_groups.items(), key=lambda item: (item[0][0], item[0][1], item[0][3], item[0][2])
    ):
        entry: dict[str, object] = {
            "direction": direction,
            "kind": kind,
            "target_concept_id": target_id,
            "target_name": target_name,
            "via_symbols": sorted(via_set),
            "target_detail_path": detail_paths.get(target_id),
        }
        merged_relations.append(entry)

    payload: dict[str, object] = {
        "schema_version": BUNDLE_CONCEPT_SCHEMA_VERSION,
        **concept.to_dict(),
    }
    payload.pop("aliases", None)
    payload["friction_breakdown"] = _strip_alias_entropy(concept.friction_breakdown)
    payload["shells"] = [
        {
            **sh.to_dict(),
            "file_path": _relativize_path(sh.file_path, target_roots),
        }
        for sh in ordered_shells
    ]
    payload["friction_sites"] = [
        {
            **site.to_dict(),
            "file_path": _relativize_path(site.file_path, target_roots),
        }
        for site in concept.friction_sites
        if site.kind != "parallel_shadow"
    ]
    payload["relations"] = merged_relations
    payload["suppressions"] = [
        {
            **sup.to_dict(),
            "source": _relativize_suppression_source(sup.source, target_roots),
        }
        for sup in concept.suppressions
    ]
    payload["verification_focus"] = list(verification_focus(concept))
    return _dump_json(payload)


def _dump_json(payload: object, *, compact: bool = False) -> str:
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _trim_tail_overflow(
    index_payload: dict[str, object],
    *,
    max_bytes: int,
) -> tuple[dict[str, object], dict[str, list[dict[str, object]]], str]:
    """Binary-search trim low-priority tail entries so index.json stays strictly < max_bytes."""

    overflow: dict[str, list[dict[str, object]]] = {}
    overflow_counts: dict[str, int] = {}
    trim_order = (
        "hygiene_oversized",
        "hygiene_clones",
        "suppressed_findings",
        "zombies",
        "entrypoints",
        "config_issues",
        "actionable_concepts",
    )

    def _fits(compact: bool) -> bool:
        return len(_dump_json(index_payload, compact=compact).encode("utf-8")) < max_bytes

    if _fits(False):
        return index_payload, overflow, _dump_json(index_payload, compact=False)
    if _fits(True):
        return index_payload, overflow, _dump_json(index_payload, compact=True)

    index_payload["overflow_index_path"] = "overflow_index.json"
    index_payload["overflow_counts"] = overflow_counts
    for key in trim_order:
        raw_items = index_payload.get(key)
        items = list(raw_items) if isinstance(raw_items, list) else []
        if not items or _fits(True):
            continue
        index_payload[key] = []
        overflow_counts[key] = len(items)
        index_payload["overflow_counts"] = dict(overflow_counts)
        if _fits(True):
            lo, hi, best_keep = 0, len(items), 0
            while lo <= hi:
                mid = (lo + hi) // 2
                index_payload[key] = items[:mid]
                rem = len(items) - mid
                if rem:
                    overflow_counts[key] = rem
                else:
                    overflow_counts.pop(key, None)
                index_payload["overflow_counts"] = dict(overflow_counts)
                if _fits(True):
                    best_keep = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            index_payload[key] = items[:best_keep]
            tail = items[best_keep:]
            if tail:
                overflow[key] = tail
                overflow_counts[key] = len(tail)
            else:
                overflow_counts.pop(key, None)
        else:
            overflow[key] = items
            overflow_counts[key] = len(items)
        index_payload["overflow_counts"] = dict(overflow_counts)

    encoded = _dump_json(index_payload, compact=True)
    return index_payload, overflow, encoded


@dataclass(frozen=True, slots=True)
class BundleRenderer:
    """Renders AnalysisReport into a progressive Agent JSON bundle directory."""

    max_index_bytes: int = BUNDLE_INDEX_MAX_BYTES

    @property
    def name(self) -> str:
        return "bundle"

    def render(self, report: AnalysisReport) -> str:
        """Render the top-level index.json string for Protocol compatibility."""
        return self.render_files(report)["index.json"]

    def render_files(self, report: AnalysisReport) -> dict[str, str]:
        """Render all bundle files in memory as deterministic relative-path -> JSON text."""

        target_roots = _build_target_roots(report.targets)
        detail_paths = _concept_detail_paths(report.concepts)

        actionable_src = sorted(
            (c for c in report.concepts if c.zone != "zombie" and c.friction_score > 0.0),
            key=lambda c: (-c.friction_score, -c.spine_score, c.concept_id),
        )
        actionable = [
            {
                "concept_id": c.concept_id,
                "canonical_name": c.canonical_name,
                "primary_kind": c.primary_kind,
                "zone": c.zone,
                "spine_score": c.spine_score,
                "module_reach": c.spine_metrics.module_reach,
                "friction_score": c.friction_score,
                "friction_breakdown": _strip_alias_entropy(c.friction_breakdown),
                "pattern_tags": list(c.pattern_tags),
                "shell_count": len(c.shells),
                "shell_flow_pattern": c.shell_flow_pattern,
                "shells_brief": [
                    {
                        "identifier": sh.identifier,
                        "shell_kind": sh.shell_kind,
                        "module_reach": sh.module_reach,
                    }
                    for sh in _sorted_shells(c.shells)
                ],
                "redundancy_counts": _redundancy_counts(c),
                "detail_path": detail_paths[c.concept_id],
            }
            for c in actionable_src
        ]

        zombies_src = sorted(
            (c for c in report.concepts if c.zone == "zombie"),
            key=lambda c: (c.canonical_name, c.concept_id),
        )
        zombies: list[dict[str, object]] = []
        for c in zombies_src:
            if c.shells:
                loc = f"{_relativize_path(c.shells[0].file_path, target_roots)}:{c.shells[0].line}"
            elif c.friction_sites:
                st = c.friction_sites[0]
                loc = f"{_relativize_path(st.file_path, target_roots)}:{st.line}"
            else:
                loc = ""
            zombies.append(
                {
                    "concept_id": c.concept_id,
                    "canonical_name": c.canonical_name,
                    "primary_kind": c.primary_kind,
                    "pattern_tags": list(c.pattern_tags),
                    "location": loc,
                    "basis": dead_code_basis(c),
                    "detail_path": detail_paths[c.concept_id],
                }
            )

        healthy_src = sorted(
            (c for c in report.concepts if c.zone != "zombie" and c.friction_score == 0.0),
            key=lambda c: (-c.spine_score, c.canonical_name, c.concept_id),
        )
        healthy_concepts = [
            {
                "concept_id": c.concept_id,
                "canonical_name": c.canonical_name,
                "zone": c.zone,
                "spine_score": c.spine_score,
                "module_reach": c.spine_metrics.module_reach,
                "detail_path": detail_paths[c.concept_id],
            }
            for c in healthy_src
        ]

        unconsumed_cids = {
            c.concept_id
            for c in report.concepts
            if c.zone == "zombie"
            or bool(c.field_usage.unused_fields or c.field_usage.write_only_keys)
        }
        config_issues: list[dict[str, object]] = []
        healthy_cfg_counts: dict[str, int] = defaultdict(int)
        for ci in report.config_ingress:
            has_unconsumed = any(cid in unconsumed_cids for cid in ci.crystallized_concept_ids)
            if ci.status in {"default_conflict", "scattered"} or has_unconsumed:
                config_issues.append(
                    {
                        "ingress_id": ci.ingress_id,
                        "source_kind": ci.source_kind,
                        "key": ci.key,
                        "status": ci.status,
                        "modules": list(ci.modules),
                        "default_values": list(ci.default_values),
                        "crystallized_concept_ids": list(ci.crystallized_concept_ids),
                        "sites": [_relativize_site(st, target_roots) for st in ci.sites],
                    }
                )
            else:
                healthy_cfg_counts[ci.status] += 1

        entrypoints = [
            {
                "entrypoint_id": ep.entrypoint_id,
                "name": ep.name,
                "kind": ep.kind,
                "location": f"{_relativize_path(ep.file_path, target_roots)}:{ep.line}",
                "reachable_module_count": ep.reachable_module_count,
                "config_concept_ids": list(ep.config_concept_ids),
                "core_concept_ids": list(ep.core_concept_ids),
            }
            for ep in report.entrypoints
        ]

        suppressed_findings = [
            {
                "concept_id": c.concept_id,
                "canonical_name": c.canonical_name,
                "tag": sup.tag,
                "reason": sup.reason,
                "source": _relativize_suppression_source(sup.source, target_roots),
            }
            for c in sorted(
                report.concepts, key=lambda item: (item.canonical_name, item.concept_id)
            )
            for sup in c.suppressions
        ]
        suppressed_findings.extend(
            {
                "concept_id": f"hygiene:{sup.target_id}",
                "canonical_name": sup.symbol,
                "tag": sup.tag,
                "reason": sup.reason,
                "source": _relativize_suppression_source(sup.source, target_roots),
            }
            for sup in sorted(
                report.hygiene.suppressions,
                key=lambda item: (item.symbol, item.target_id, item.tag, item.source, item.reason),
            )
        )

        hygiene_clones = [
            {
                **grp.to_dict(),
                "sites": [
                    {**st.to_dict(), "file_path": _relativize_path(st.file_path, target_roots)}
                    for st in grp.sites
                ],
            }
            for grp in report.hygiene.clones
        ]
        hygiene_oversized = [
            {**fn.to_dict(), "file_path": _relativize_path(fn.file_path, target_roots)}
            for fn in report.hygiene.oversized_functions
        ]

        index_payload: dict[str, object] = {
            "schema_version": BUNDLE_INDEX_SCHEMA_VERSION,
            "targets": [_to_posix(t) for t in report.targets],
            "component_mode": report.component_mode,
            "scope_warnings": list(report.scope_warnings),
            "stats": report.stats.to_dict(),
            "zone_counts": {
                k: report.summary.zone_counts[k] for k in sorted(report.summary.zone_counts)
            },
            "actionable_concepts": actionable,
            "zombies_guardrail": DEAD_CODE_GUARDRAIL,
            "zombies": zombies,
            "config_issues": config_issues,
            "config_healthy_counts": {
                "total": len(report.config_ingress),
                "healthy": len(report.config_ingress) - len(config_issues),
                "crystallized": healthy_cfg_counts.get("crystallized", 0),
                "centralized_raw": healthy_cfg_counts.get("centralized_raw", 0),
                "issue_count": len(config_issues),
            },
            "entrypoints": entrypoints,
            "healthy_count": len(healthy_concepts),
            "healthy_concepts": healthy_concepts,
            "suppressed_findings": suppressed_findings,
            "hygiene_summary": report.hygiene.summary.to_dict(),
            "hygiene_clones": hygiene_clones,
            "hygiene_oversized": hygiene_oversized,
        }
        if report.health is not None:
            index_payload["health"] = report.health.to_dict()

        files: dict[str, str] = {}
        index_text = _dump_json(index_payload, compact=False)
        if len(index_text.encode("utf-8")) >= self.max_index_bytes and healthy_concepts:
            files["healthy_index.json"] = _dump_json(
                {
                    "schema_version": BUNDLE_HEALTHY_INDEX_SCHEMA_VERSION,
                    "healthy_count": len(healthy_concepts),
                    "healthy_concepts": healthy_concepts,
                }
            )
            index_payload["healthy_concepts"] = []
            index_payload["healthy_index_path"] = "healthy_index.json"
            index_text = _dump_json(index_payload, compact=False)

        if len(index_text.encode("utf-8")) >= self.max_index_bytes:
            index_payload, overflow, index_text = _trim_tail_overflow(
                index_payload, max_bytes=self.max_index_bytes
            )
            if overflow:
                files["overflow_index.json"] = _dump_json(
                    {
                        "schema_version": BUNDLE_OVERFLOW_INDEX_SCHEMA_VERSION,
                        **overflow,
                    },
                    compact=True,
                )

        if len(index_text.encode("utf-8")) >= self.max_index_bytes:
            raise ValueError(
                f"index.json exceeds max_index_bytes ({len(index_text.encode('utf-8'))} >= "
                f"{self.max_index_bytes})"
            )

        files["index.json"] = index_text
        for c in report.concepts:
            rel_path = detail_paths[c.concept_id]
            files[rel_path] = _render_concept_detail_json(
                c, detail_paths=detail_paths, target_roots=target_roots
            )
        return {k: files[k] for k in sorted(files)}

    def write_bundle(self, report: AnalysisReport, bundle_dir: Path) -> BundleManifest:
        """Write bundle files atomically into bundle_dir and prune stale concept/index files."""

        files = self.render_files(report)
        bundle_dir.mkdir(parents=True, exist_ok=True)
        concepts_dir = bundle_dir / "concepts"
        concepts_dir.mkdir(parents=True, exist_ok=True)

        expected_concepts = {
            PurePosixPath(rel).name for rel in files if rel.startswith("concepts/")
        }
        for old_file in concepts_dir.glob("*.json"):
            if old_file.name not in expected_concepts:
                old_file.unlink()
        for optional_idx in ("healthy_index.json", "overflow_index.json"):
            stale_path = bundle_dir / optional_idx
            if optional_idx not in files and stale_path.is_file():
                stale_path.unlink()

        concept_paths: list[Path] = []
        for rel_path, content in files.items():
            out_path = bundle_dir / rel_path
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(content, encoding="utf-8")
            if rel_path.startswith("concepts/"):
                concept_paths.append(out_path)

        healthy_path = bundle_dir / "healthy_index.json" if "healthy_index.json" in files else None
        overflow_path = (
            bundle_dir / "overflow_index.json" if "overflow_index.json" in files else None
        )
        return BundleManifest(
            bundle_dir=bundle_dir,
            index_path=bundle_dir / "index.json",
            concept_paths=tuple(sorted(concept_paths)),
            healthy_index_path=healthy_path,
            overflow_index_path=overflow_path,
            index_bytes=len(files["index.json"].encode("utf-8")),
            concept_count=len(concept_paths),
        )
