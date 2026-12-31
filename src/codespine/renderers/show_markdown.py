"""Compact cold-start overview and single-concept query renderer for `codespine show`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol

from codespine.ir.report import AnalysisReport, ConceptShell, DataConcept


class _ConfigIngressView(Protocol):
    """Structural view of ConfigIngressSummary fields consumed by ShowMarkdownRenderer."""

    @property
    def ingress_id(self) -> str: ...

    @property
    def source_kind(self) -> str: ...

    @property
    def key(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def default_values(self) -> tuple[str, ...]: ...

    @property
    def sites(self) -> tuple[str, ...]: ...

    def to_dict(self) -> dict[str, object]: ...


class _CloneSiteView(Protocol):
    @property
    def file_path(self) -> str: ...

    @property
    def module_id(self) -> str: ...

    @property
    def symbol(self) -> str: ...

    @property
    def line(self) -> int: ...

    @property
    def end_line(self) -> int: ...

    @property
    def exec_lines(self) -> int: ...

    def to_dict(self) -> dict[str, object]: ...


class _CloneGroupView(Protocol):
    @property
    def group_id(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def severity(self) -> str: ...

    @property
    def exec_lines(self) -> int: ...

    @property
    def ast_nodes(self) -> int: ...

    @property
    def similarity(self) -> float: ...

    @property
    def sites(self) -> tuple[_CloneSiteView, ...]: ...

    @property
    def block_kind(self) -> str: ...

    def to_dict(self) -> dict[str, object]: ...


class _OversizedFuncView(Protocol):
    @property
    def function_id(self) -> str: ...

    @property
    def file_path(self) -> str: ...

    @property
    def module_id(self) -> str: ...

    @property
    def qualname(self) -> str: ...

    @property
    def line(self) -> int: ...

    @property
    def end_line(self) -> int: ...

    @property
    def raw_lines(self) -> int: ...

    @property
    def exec_lines(self) -> int: ...

    @property
    def non_data_lines(self) -> int: ...

    @property
    def branches(self) -> int: ...

    @property
    def max_depth(self) -> int: ...

    @property
    def severity(self) -> str: ...

    def to_dict(self) -> dict[str, object]: ...


def _to_posix(raw_path: str) -> str:
    return raw_path.replace("\\", "/")


def _target_roots(targets: Sequence[str]) -> list[PurePosixPath]:
    roots: list[PurePosixPath] = []
    seen: set[str] = set()
    for raw in targets:
        norm = _to_posix(raw).rstrip("/") or "/"
        if norm not in seen:
            seen.add(norm)
            roots.append(PurePosixPath(norm))
    return roots


def _rel_path(raw_path: str, roots: Sequence[PurePosixPath]) -> str:
    p = PurePosixPath(_to_posix(raw_path))
    for root in roots:
        if p == root:
            return p.name or root.name or p.as_posix()
        if p.is_relative_to(root):
            return p.relative_to(root).as_posix()
    return p.as_posix()


def _rel_site(site: str, roots: Sequence[PurePosixPath]) -> str:
    path_part, sep, line_part = site.rpartition(":")
    if sep and line_part.isdigit():
        return f"{_rel_path(path_part, roots)}:{line_part}"
    return _rel_path(site, roots)


def _primary_shell(concept: DataConcept) -> ConceptShell | None:
    if not concept.shells:
        return None
    return max(concept.shells, key=lambda sh: (sh.module_reach, sh.ref_count, sh.identifier))


def _format_fields_preview(fields: Sequence[str], *, limit: int = 8) -> str:
    if not fields:
        return "(none)"
    shown = ", ".join(f"`{f}`" for f in fields[:limit])
    if len(fields) > limit:
        shown += f" (+{len(fields) - limit} more)"
    return shown


def _match_tier(candidates: Sequence[str], query_low: str) -> int | None:
    if any(c == query_low for c in candidates):
        return 0
    if any(c.startswith(query_low) for c in candidates):
        return 1
    if any(query_low in c for c in candidates):
        return 2
    return None


def _match_concepts(
    concepts: Sequence[DataConcept],
    query_low: str,
    *,
    limit: int,
) -> list[DataConcept]:
    scored: list[tuple[int, float, float, str, str, DataConcept]] = []
    for concept in concepts:
        candidates = [concept.canonical_name.lower(), concept.concept_id.lower()]
        for sh in concept.shells:
            candidates.append(sh.name.lower())
            candidates.append(sh.identifier.lower())
        tier = _match_tier(candidates, query_low)
        if tier is None:
            continue
        scored.append(
            (
                tier,
                -concept.spine_score,
                -concept.friction_score,
                concept.canonical_name,
                concept.concept_id,
                concept,
            )
        )
    scored.sort(key=lambda item: item[:5])
    return [item[5] for item in scored[:limit]]


def _match_config_ingress(
    report: AnalysisReport,
    query_low: str,
    *,
    limit: int,
) -> list[_ConfigIngressView]:
    scored: list[tuple[int, str, str, _ConfigIngressView]] = []
    for ci in report.config_ingress:
        tier = _match_tier([ci.key.lower(), ci.ingress_id.lower()], query_low)
        if tier is None:
            continue
        scored.append((tier, ci.key, ci.ingress_id, ci))
    scored.sort(key=lambda item: item[:3])
    return [item[3] for item in scored[:limit]]


def _match_hygiene_clones(
    report: AnalysisReport,
    query_low: str,
    roots: Sequence[PurePosixPath],
    *,
    limit: int,
) -> list[_CloneGroupView]:
    scored: list[tuple[int, int, int, str, str, _CloneGroupView]] = []
    for grp in report.hygiene.clones:
        cands = [grp.group_id.lower(), grp.kind.lower()]
        if grp.block_kind:
            cands.append(grp.block_kind.lower())
        for st in grp.sites:
            cands.extend(
                [
                    st.symbol.lower(),
                    st.file_path.lower(),
                    _rel_path(st.file_path, roots).lower(),
                    st.module_id.lower(),
                ]
            )
        tier = _match_tier(cands, query_low)
        if tier is None:
            continue
        scored.append(
            (
                tier,
                0 if grp.severity == "hard" else 1,
                -grp.exec_lines,
                grp.kind,
                grp.group_id,
                grp,
            )
        )
    scored.sort(key=lambda item: item[:5])
    return [item[5] for item in scored[:limit]]


def _match_hygiene_oversized(
    report: AnalysisReport,
    query_low: str,
    roots: Sequence[PurePosixPath],
    *,
    limit: int,
) -> list[_OversizedFuncView]:
    scored: list[tuple[int, int, int, int, str, str, _OversizedFuncView]] = []
    for fn in report.hygiene.oversized_functions:
        cands = [
            fn.qualname.lower(),
            fn.function_id.lower(),
            fn.file_path.lower(),
            _rel_path(fn.file_path, roots).lower(),
            fn.module_id.lower(),
        ]
        tier = _match_tier(cands, query_low)
        if tier is None:
            continue
        scored.append(
            (
                tier,
                0 if fn.severity == "hard" else 1,
                -fn.non_data_lines,
                -fn.branches,
                fn.qualname,
                fn.function_id,
                fn,
            )
        )
    scored.sort(key=lambda item: item[:6])
    return [item[6] for item in scored[:limit]]


def _format_concept_card(concept: DataConcept, roots: Sequence[PurePosixPath]) -> str:
    sm = concept.spine_metrics
    bd = concept.friction_breakdown
    protected_badge = " [PROTECTED HEALTHY_SPINE]" if concept.zone == "healthy_spine" else ""
    lines = [
        f"### `{concept.canonical_name}` (`{concept.concept_id}`){protected_badge}",
        "",
        (
            f"- **Zone**: `{concept.zone}` | **Kind**: `{concept.primary_kind}` | "
            f"**Spine**: `{concept.spine_score:.1f}` "
            f"(reach={sm.module_reach} mods, funcs={sm.function_touch_count}, "
            f"entrypoints={sm.entrypoint_reach}) | **Friction**: `{concept.friction_score:.1f}`"
        ),
    ]
    if concept.pattern_tags:
        lines.append("- **Tags**: " + ", ".join(f"`{t}`" for t in concept.pattern_tags))

    axes = [
        f"{name}={val:.1f}"
        for name, val in (
            ("split_identity", bd.split_identity),
            ("contract_leak", bd.contract_leak),
            ("schema_churn", bd.schema_churn),
            ("cohesion_bloat", bd.cohesion_bloat),
        )
        if val > 0.0
    ]
    if axes:
        lines.append("- **Friction Axes**: " + ", ".join(axes))

    if concept.shells:
        lines.append(f"- **Shells ({len(concept.shells)})**:")
        for sh in concept.shells:
            loc = f"{_rel_path(sh.file_path, roots)}:{sh.line}"
            lines.append(
                f"  - `{sh.identifier}` [`{sh.shell_kind}/{sh.detail_kind}`] at `{loc}` "
                f"(reach={sh.module_reach} mods, refs={sh.ref_count}) | "
                f"fields: {_format_fields_preview(sh.fields, limit=12)}"
            )

    fd = concept.field_diff
    if len(concept.shells) > 1 or fd.shell_only_fields or fd.rename_pairs:
        lines.append("- **Field Diff**:")
        if fd.shared_fields:
            lines.append(f"  - Shared: {_format_fields_preview(fd.shared_fields, limit=12)}")
        for shell_name, only in sorted(fd.shell_only_fields.items()):
            lines.append(f"  - Only in `{shell_name}`: {_format_fields_preview(only, limit=8)}")
        if fd.rename_pairs:
            renames = ", ".join(f"`{old}` -> `{new}`" for old, new in fd.rename_pairs[:8])
            lines.append(f"  - Renames: {renames}")

    if concept.producers:
        prod_preview = _format_fields_preview(concept.producers, limit=8)
        lines.append(f"- **Producers ({len(concept.producers)})**: {prod_preview}")
    if concept.consumers:
        cons_preview = _format_fields_preview(concept.consumers, limit=8)
        lines.append(f"- **Consumers ({len(concept.consumers)})**: {cons_preview}")
    if concept.relations:
        rel_strs = [
            f"{'->' if rel.direction == 'outbound' else '<-'} `{rel.target_name}` "
            f"({rel.kind} via `{rel.via_symbol}`)"
            for rel in concept.relations[:8]
        ]
        if len(concept.relations) > 8:
            rel_strs.append(f"(+{len(concept.relations) - 8} more)")
        lines.append("- **Relations**: " + "; ".join(rel_strs))
    if concept.friction_sites:
        lines.append(f"- **Friction Sites ({len(concept.friction_sites)})**:")
        for site in concept.friction_sites[:8]:
            loc = f"{_rel_path(site.file_path, roots)}:{site.line}"
            lines.append(f"  - `{loc}` [{site.kind}] `{site.symbol}`: {site.detail}")
        if len(concept.friction_sites) > 8:
            lines.append(f"  - ... (+{len(concept.friction_sites) - 8} more)")
    if concept.suppressions:
        lines.append(f"- **Suppressions ({len(concept.suppressions)})**:")
        for sup in concept.suppressions:
            src = sup.source if sup.source.startswith("config:") else _rel_site(sup.source, roots)
            lines.append(f"  - [`{sup.tag}`] {sup.reason} (`{src}`)")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class ShowMarkdownRenderer:
    """Renders cold-start overview or keyword-matched concept cards for `codespine show`."""

    query: str | None = None
    top: int | None = None

    @property
    def name(self) -> str:
        return "show-markdown"

    def _effective_top(self) -> int:
        if self.top is not None:
            return self.top
        return 5 if (self.query and self.query.strip()) else 10

    def render(self, report: AnalysisReport) -> str:
        roots = _target_roots(report.targets)
        cleaned_query = self.query.strip() if self.query else ""
        limit = self._effective_top()
        if cleaned_query:
            return self._render_query_markdown(report, cleaned_query, roots, limit=limit)
        return self._render_overview_markdown(report, roots, limit=limit)

    def render_json(self, report: AnalysisReport) -> str:
        roots = _target_roots(report.targets)
        cleaned_query = self.query.strip() if self.query else ""
        limit = self._effective_top()
        if cleaned_query:
            q_low = cleaned_query.lower()
            matched_concepts = _match_concepts(report.concepts, q_low, limit=limit)
            matched_configs = _match_config_ingress(report, q_low, limit=limit)
            matched_clones = _match_hygiene_clones(report, q_low, roots, limit=limit)
            matched_oversized = _match_hygiene_oversized(report, q_low, roots, limit=limit)
            payload: dict[str, object] = {
                "query": cleaned_query,
                "match_count": (
                    len(matched_concepts)
                    + len(matched_configs)
                    + len(matched_clones)
                    + len(matched_oversized)
                ),
                "concepts": [c.to_dict() for c in matched_concepts],
                "config_ingress": [ci.to_dict() for ci in matched_configs],
                "hygiene_clones": [
                    {
                        **grp.to_dict(),
                        "sites": [
                            {**st.to_dict(), "file_path": _rel_path(st.file_path, roots)}
                            for st in grp.sites
                        ],
                    }
                    for grp in matched_clones
                ],
                "hygiene_oversized": [
                    {**fn.to_dict(), "file_path": _rel_path(fn.file_path, roots)}
                    for fn in matched_oversized
                ],
            }
            return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

        healthy = sorted(
            (c for c in report.concepts if c.zone == "healthy_spine"),
            key=lambda c: (-c.spine_score, c.canonical_name, c.concept_id),
        )[:limit]
        hotspots = sorted(
            (c for c in report.concepts if c.zone == "refactor_hotspot"),
            key=lambda c: (-c.friction_score, -c.spine_score, c.canonical_name, c.concept_id),
        )[:limit]
        cfg_issues = [
            ci for ci in report.config_ingress if ci.status in {"default_conflict", "scattered"}
        ]
        overview_payload: dict[str, object] = {
            "targets": list(report.targets),
            "stats": report.stats.to_dict(),
            "health": report.health.to_dict() if report.health is not None else {},
            "zone_counts": {
                k: report.summary.zone_counts[k] for k in sorted(report.summary.zone_counts)
            },
            "entrypoints": [
                {
                    "entrypoint_id": ep.entrypoint_id,
                    "name": ep.name,
                    "kind": ep.kind,
                    "location": f"{_rel_path(ep.file_path, roots)}:{ep.line}",
                    "reachable_module_count": ep.reachable_module_count,
                }
                for ep in report.entrypoints[:limit]
            ],
            "config_ingress": {
                "total": len(report.config_ingress),
                "issue_count": len(cfg_issues),
                "issues": [ci.to_dict() for ci in cfg_issues[:limit]],
            },
            "protected_core_contracts": [
                {
                    "concept_id": c.concept_id,
                    "canonical_name": c.canonical_name,
                    "primary_kind": (
                        sh.detail_kind if (sh := _primary_shell(c)) is not None else c.primary_kind
                    ),
                    "spine_score": c.spine_score,
                    "friction_score": c.friction_score,
                    "module_reach": c.spine_metrics.module_reach,
                    "location": (
                        f"{_rel_path(sh.file_path, roots)}:{sh.line}"
                        if (sh := _primary_shell(c)) is not None
                        else ""
                    ),
                    "fields": list(sh.fields) if (sh := _primary_shell(c)) is not None else [],
                }
                for c in healthy
            ],
            "refactor_hotspots": [
                {
                    "concept_id": c.concept_id,
                    "canonical_name": c.canonical_name,
                    "spine_score": c.spine_score,
                    "friction_score": c.friction_score,
                    "pattern_tags": list(c.pattern_tags),
                    "location": (
                        f"{_rel_path(sh.file_path, roots)}:{sh.line}"
                        if (sh := _primary_shell(c)) is not None
                        else ""
                    ),
                }
                for c in hotspots
            ],
            "hygiene": {
                "summary": report.hygiene.summary.to_dict(),
                "clones": [
                    {
                        **g.to_dict(),
                        "sites": [
                            {**st.to_dict(), "file_path": _rel_path(st.file_path, roots)}
                            for st in g.sites
                        ],
                    }
                    for g in report.hygiene.clones[:limit]
                ],
                "oversized_functions": [
                    {**fn.to_dict(), "file_path": _rel_path(fn.file_path, roots)}
                    for fn in report.hygiene.oversized_functions[:limit]
                ],
            },
        }
        return json.dumps(overview_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    def _render_overview_markdown(
        self,
        report: AnalysisReport,
        roots: Sequence[PurePosixPath],
        *,
        limit: int,
    ) -> str:
        s = report.stats
        zc = report.summary.zone_counts
        h = report.health
        debt = h.representation_debt if h is not None else 0.0
        hygiene_debt = h.hygiene_debt if h is not None else report.hygiene.summary.hygiene_debt
        total_debt = (
            h.total_debt if (h is not None and (h.total_debt or h.hygiene_debt))
            else round(debt + hygiene_debt, 2)
        )
        debt_per_module = h.debt_per_module if h is not None else 0.0
        total_dpm = (
            h.total_debt_per_module
            if (h is not None and (h.total_debt_per_module or h.hygiene_debt))
            else debt_per_module
        )
        suppressed = h.suppressed_count if h is not None else 0
        hs = report.hygiene.summary
        sections: list[str] = [
            "\n".join(
                [
                    "# codespine show: Repository Map & Protected Contracts",
                    "",
                    (
                        f"Health: {s.module_count} modules, {s.concept_count} concepts, "
                        f"total_debt={total_debt:.2f} "
                        f"(representation_debt={debt:.2f}, hygiene_debt={hygiene_debt:.2f}), "
                        f"debt_per_module={debt_per_module:.2f}, "
                        f"total_debt_per_module={total_dpm:.2f}, "
                        f"hotspots={zc.get('refactor_hotspot', 0)}, "
                        f"healthy_spine={zc.get('healthy_spine', 0)}, "
                        f"local_friction={zc.get('local_friction', 0)}, "
                        f"normal={zc.get('normal', 0)}, "
                        f"zombie={zc.get('zombie', 0)}, "
                        f"suppressed={suppressed}, "
                        f"exact_clones={hs.exact_clone_count}, "
                        f"structural_clones={hs.structural_clone_count}, "
                        f"oversized_funcs={hs.oversized_function_count} "
                        f"({hs.severe_oversized_count} severe)"
                    ),
                ]
            )
        ]

        ep_lines = [f"## Entrypoints ({len(report.entrypoints)})", ""]
        if not report.entrypoints:
            ep_lines.append("_No static entrypoints detected._")
        else:
            for ep in report.entrypoints[: min(limit, 8)]:
                loc = f"{_rel_path(ep.file_path, roots)}:{ep.line}"
                ep_lines.append(
                    f"- `{ep.name}` [`{ep.kind}`] `{loc}` (reach={ep.reachable_module_count} mods)"
                )
            if len(report.entrypoints) > min(limit, 8):
                ep_lines.append(f"- _... and {len(report.entrypoints) - min(limit, 8)} more._")
        sections.append("\n".join(ep_lines))

        cfg_issues = [
            ci for ci in report.config_ingress if ci.status in {"default_conflict", "scattered"}
        ]
        cfg_lines = [f"## Config Ingress ({len(report.config_ingress)})", ""]
        if not report.config_ingress:
            cfg_lines.append("_No configuration inputs detected._")
        elif not cfg_issues:
            cfg_lines.append(
                f"All {len(report.config_ingress)} configuration input(s) are healthy "
                "(no `scattered` or `default_conflict` sprawl)."
            )
        else:
            for ci in cfg_issues[:limit]:
                sites = ", ".join(f"`{_rel_site(st, roots)}`" for st in ci.sites[:3]) or "-"
                cfg_lines.append(
                    f"- `{ci.key}` [`{ci.source_kind}`] status=`{ci.status}` ({sites})"
                )
            if len(cfg_issues) > limit:
                cfg_lines.append(f"- _... and {len(cfg_issues) - limit} more config issues._")
        sections.append("\n".join(cfg_lines))

        healthy = sorted(
            (c for c in report.concepts if c.zone == "healthy_spine"),
            key=lambda c: (-c.spine_score, c.canonical_name, c.concept_id),
        )
        hc_lines = [
            f"## Protected Core Contracts (HEALTHY_SPINE, {len(healthy)})",
            "",
            "> Reuse these contracts and keep their public fields stable.",
            "",
        ]
        if not healthy:
            hc_lines.append("_No `HEALTHY_SPINE` contracts met the threshold._")
        else:
            for c in healthy[:limit]:
                sh = _primary_shell(c)
                kind = sh.detail_kind if sh is not None else c.primary_kind
                loc = f"{_rel_path(sh.file_path, roots)}:{sh.line}" if sh is not None else "-"
                fields = _format_fields_preview(sh.fields, limit=8) if sh is not None else "(none)"
                hc_lines.append(
                    f"- **`{c.canonical_name}`** (`{kind}` at `{loc}`) — "
                    f"spine={c.spine_score:.1f}, reach={c.spine_metrics.module_reach} mods | "
                    f"fields: {fields}"
                )
            if len(healthy) > limit:
                hc_lines.append(f"- _... and {len(healthy) - limit} more healthy spines._")
        sections.append("\n".join(hc_lines))

        hotspots = sorted(
            (c for c in report.concepts if c.zone == "refactor_hotspot"),
            key=lambda c: (-c.friction_score, -c.spine_score, c.canonical_name, c.concept_id),
        )
        if hotspots:
            hs_lines = [f"## Refactor Hotspots ({len(hotspots)})", ""]
            for c in hotspots[:limit]:
                tags = ", ".join(f"`{t}`" for t in c.pattern_tags) or "-"
                hs_lines.append(
                    f"- **`{c.canonical_name}`**: spine={c.spine_score:.1f}, "
                    f"friction={c.friction_score:.1f} ({tags})"
                )
            if len(hotspots) > limit:
                hs_lines.append(f"- _... and {len(hotspots) - limit} more hotspots._")
            sections.append("\n".join(hs_lines))

        hyg = report.hygiene
        if hyg.clones or hyg.oversized_functions:
            hyg_lines = [
                f"## Hygiene Summary (debt={hyg.summary.hygiene_debt:.2f}, "
                f"clones={len(hyg.clones)}, oversized={len(hyg.oversized_functions)})",
                "",
            ]
            for grp in hyg.clones[:limit]:
                sites_txt = ", ".join(
                    f"`{_rel_path(st.file_path, roots)}:{st.line}-{st.end_line}` (`{st.symbol}`)"
                    for st in grp.sites[:3]
                )
                if len(grp.sites) > 3:
                    sites_txt += f" (+{len(grp.sites) - 3} more)"
                kind_lbl = f"{grp.kind}:{grp.block_kind}" if grp.block_kind else grp.kind
                hyg_lines.append(
                    f"- **[{grp.severity}] `{kind_lbl}`** ({grp.exec_lines}L, "
                    f"sim={grp.similarity:.2f}): {sites_txt}"
                )
            if len(hyg.clones) > limit:
                hyg_lines.append(f"- _... and {len(hyg.clones) - limit} more clone groups._")
            for fn in hyg.oversized_functions[:limit]:
                loc = f"{_rel_path(fn.file_path, roots)}:{fn.line}"
                hyg_lines.append(
                    f"- **[{fn.severity}] `{fn.qualname}`** at `{loc}` — "
                    f"{fn.non_data_lines} non-data lines, {fn.branches} branches, "
                    f"depth={fn.max_depth}"
                )
            if len(hyg.oversized_functions) > limit:
                hyg_lines.append(
                    f"- _... and {len(hyg.oversized_functions) - limit} more oversized functions._"
                )
            sections.append("\n".join(hyg_lines))

        return "\n\n".join(sections) + "\n"

    def _render_query_markdown(
        self,
        report: AnalysisReport,
        query: str,
        roots: Sequence[PurePosixPath],
        *,
        limit: int,
    ) -> str:
        q_low = query.lower()
        matched_concepts = _match_concepts(report.concepts, q_low, limit=limit)
        matched_configs = _match_config_ingress(report, q_low, limit=limit)
        matched_clones = _match_hygiene_clones(report, q_low, roots, limit=limit)
        matched_oversized = _match_hygiene_oversized(report, q_low, roots, limit=limit)
        if (
            not matched_concepts
            and not matched_configs
            and not matched_clones
            and not matched_oversized
        ):
            return (
                f"No data concepts, config inputs, or hygiene findings matching '{query}'.\n"
            )

        blocks: list[str] = [
            f"# codespine show: Query `{query}` "
            f"({len(matched_concepts)} concept(s), {len(matched_configs)} config input(s), "
            f"{len(matched_clones)} clone group(s), {len(matched_oversized)} oversized func(s))"
        ]
        for concept in matched_concepts:
            blocks.append(_format_concept_card(concept, roots))
        if matched_configs:
            cfg_lines = [f"## Matching Config Ingress ({len(matched_configs)})", ""]
            for ci in matched_configs:
                defs = ", ".join(f"`{d}`" for d in ci.default_values[:4]) or "-"
                sites = ", ".join(f"`{_rel_site(st, roots)}`" for st in ci.sites[:4]) or "-"
                cfg_lines.append(
                    f"- `{ci.key}` [`{ci.source_kind}`] status=`{ci.status}` "
                    f"defaults=[{defs}] sites=[{sites}]"
                )
            blocks.append("\n".join(cfg_lines))
        if matched_clones:
            clone_lines = [f"## Matching Hygiene Clones ({len(matched_clones)})", ""]
            for grp in matched_clones:
                kind_lbl = f"{grp.kind}:{grp.block_kind}" if grp.block_kind else grp.kind
                clone_lines.append(
                    f"### `{grp.group_id}` (`{kind_lbl}`, `{grp.severity}`, "
                    f"{grp.exec_lines} exec lines, {grp.ast_nodes} ast nodes, "
                    f"sim={grp.similarity:.2f})"
                )
                for st in grp.sites:
                    clone_lines.append(
                        f"- `{_rel_path(st.file_path, roots)}:{st.line}-{st.end_line}` "
                        f"(`{st.symbol}`, `{st.module_id}`, {st.exec_lines}L)"
                    )
            blocks.append("\n".join(clone_lines))
        if matched_oversized:
            ov_lines = [f"## Matching Oversized Functions ({len(matched_oversized)})", ""]
            for fn in matched_oversized:
                loc = f"{_rel_path(fn.file_path, roots)}:{fn.line}-{fn.end_line}"
                ov_lines.append(
                    f"- **[{fn.severity}] `{fn.qualname}`** (`{fn.function_id}`) at `{loc}` — "
                    f"non_data={fn.non_data_lines}L, exec={fn.exec_lines}L, raw={fn.raw_lines}L, "
                    f"branches={fn.branches}, depth={fn.max_depth}"
                )
            blocks.append("\n".join(ov_lines))
        return "\n\n".join(blocks) + "\n"


__all__ = ["ShowMarkdownRenderer"]
