"""Agent-friendly structured Markdown brief renderer with token budget trimming."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from codespine.ir.report import AnalysisReport, DataConcept
from codespine.renderers._focus import DEAD_CODE_GUARDRAIL, dead_code_basis, verification_focus


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _format_overview(report: AnalysisReport) -> str:
    s = report.stats
    zc = report.summary.zone_counts
    health = report.health
    targets_str = ", ".join(f"`{t}`" for t in report.targets) or "-"
    lines = [
        "# codespine Architecture & Representation Friction Brief",
        "",
        "## Overview",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Targets | {targets_str} |",
        f"| Files / Modules | {s.file_count} files / {s.module_count} modules |",
        f"| Types / Functions | {s.type_count} types / {s.function_count} functions |",
        f"| Excluded Non-Data Types | {s.excluded_non_data_types} |",
        f"| Concepts Analyzed | {s.concept_count} |",
        f"| Entrypoints | {s.entrypoint_count} |",
        f"| Config Inputs | {s.config_input_count} |",
        f"| Parse Errors | {s.parse_error_count} |",
        f"| Refactor Hotspots | {zc.get('refactor_hotspot', 0)} |",
        f"| Healthy Spines | {zc.get('healthy_spine', 0)} |",
        f"| Local Friction | {zc.get('local_friction', 0)} |",
        f"| Normal | {zc.get('normal', 0)} |",
        f"| Zombie Candidates | {zc.get('zombie', 0)} |",
    ]
    if health is not None:
        hygiene_debt = health.hygiene_debt
        total_debt = (
            health.total_debt
            if (health.total_debt or health.hygiene_debt)
            else round(health.representation_debt + hygiene_debt, 2)
        )
        total_dpm = (
            health.total_debt_per_module
            if (health.total_debt_per_module or health.hygiene_debt)
            else health.debt_per_module
        )
        lines.extend(
            [
                f"| Representation Debt | {health.representation_debt:.2f} |",
                f"| Hygiene Debt | {hygiene_debt:.2f} |",
                f"| Total Debt | {total_debt:.2f} |",
                f"| Debt per Module | {health.debt_per_module:.2f} |",
                f"| Total Debt / Module | {total_dpm:.2f} |",
                f"| Weighted Mean Friction | {health.weighted_mean_friction:.2f} |",
                f"| Suppressed Findings | {health.suppressed_count} |",
                f"| Exact Clones | {health.exact_clone_count} |",
                f"| Structural / Near Clones | {health.structural_clone_count} |",
                (
                    f"| Oversized Functions | {health.oversized_function_count} "
                    f"({health.severe_oversized_count} severe) |"
                ),
            ]
        )
    if report.scope_warnings:
        lines.extend(["", "## Scope Warnings", ""])
        lines.extend(f"- {warning}" for warning in report.scope_warnings)
    return "\n".join(lines)


def _format_boundary_section(
    report: AnalysisReport,
    *,
    by_id: dict[str, DataConcept],
    max_ep: int,
    max_cfg: int,
) -> str:
    lines = ["## Entrypoints & Config Ingress", ""]
    if not report.entrypoints and not report.config_ingress:
        lines.append("_No static entrypoints or configuration inputs detected._")
        return "\n".join(lines)

    if report.entrypoints:
        lines.extend(
            [
                "| Entrypoint | Kind | Location | Reach | Config & Core Spines |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for ep in report.entrypoints[:max_ep]:
            cfg_names = [
                f"`{by_id[cid].canonical_name}`"
                for cid in ep.config_concept_ids[:3]
                if cid in by_id
            ]
            core_names = [
                f"`{by_id[cid].canonical_name}`" for cid in ep.core_concept_ids[:4] if cid in by_id
            ]
            wired_parts: list[str] = []
            if cfg_names:
                wired_parts.append("cfg: " + ", ".join(cfg_names))
            if core_names:
                wired_parts.append("core: " + ", ".join(core_names))
            wired = "; ".join(wired_parts) or "-"
            lines.append(
                f"| `{ep.name}` | `{ep.kind}` | `{ep.file_path}:{ep.line}` | "
                f"{ep.reachable_module_count} mods | {wired} |"
            )
        if len(report.entrypoints) > max_ep:
            lines.append(
                f"\n_Omitted {len(report.entrypoints) - max_ep} entrypoints due to budget._"
            )
        lines.append("")

    if report.config_ingress:
        lines.extend(
            [
                "| Config Input | Source | Status | Defaults | Sites |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for ci in report.config_ingress[:max_cfg]:
            defs = ", ".join(f"`{d}`" for d in ci.default_values[:4]) or "-"
            sites = ", ".join(f"`{st}`" for st in ci.sites[:3]) or "-"
            if len(ci.sites) > 3:
                sites += f" (+{len(ci.sites) - 3})"
            lines.append(f"| `{ci.key}` | `{ci.source_kind}` | `{ci.status}` | {defs} | {sites} |")
        if len(report.config_ingress) > max_cfg:
            lines.append(
                f"\n_Omitted {len(report.config_ingress) - max_cfg} config inputs due to budget._"
            )

    return "\n".join(lines).rstrip()


def _format_hotspot_card(
    concept: DataConcept,
    *,
    max_sites: int = 8,
    max_aliases: int = 10,
) -> str:
    bd = concept.friction_breakdown
    sm = concept.spine_metrics
    tags_str = ", ".join(f"`{t}`" for t in concept.pattern_tags) or "`NONE`"
    aliases_str = (
        ", ".join(f"`{k}` ({v})" for k, v in list(concept.aliases.items())[:max_aliases])
        or "_none_"
    )
    lines = [
        f"### {concept.canonical_name} (`{concept.concept_id}`)",
        "",
        (
            f"- **Primary Kind**: `{concept.primary_kind}` | **Zone**: `{concept.zone}` | "
            f"**Spine**: `{concept.spine_score:.1f}` | **Friction**: `{concept.friction_score:.1f}`"
        ),
        f"- **Pattern Tags**: {tags_str}",
        (
            f"- **Impact Reach**: {sm.root_scope_reach} scopes, {sm.component_reach} components, "
            f"{sm.package_reach} packages, {sm.module_reach} modules, "
            f"{sm.function_touch_count} functions, {sm.boundary_edge_count} edges "
            f"(producers={sm.producer_count}, consumers={sm.consumer_count}, "
            f"entrypoints={sm.entrypoint_reach})"
        ),
        (
            "- **Entrypoint Reach**: "
            + (
                f"{sm.entrypoint_reach} ("
                + ", ".join(f"`{ep}`" for ep in concept.reachable_entrypoints[:5])
                + (
                    f", +{len(concept.reachable_entrypoints) - 5} more"
                    if len(concept.reachable_entrypoints) > 5
                    else ""
                )
                + ")"
                if concept.reachable_entrypoints
                else f"{sm.entrypoint_reach}"
            )
        ),
        (
            f"- **Friction Breakdown**: split_identity={bd.split_identity:.1f}/35, "
            f"contract_leak={bd.contract_leak:.1f}/30, "
            f"schema_churn={bd.schema_churn:.1f}/20, "
            f"cohesion_bloat={bd.cohesion_bloat:.1f}/15 "
            f"(info: alias_entropy={bd.alias_entropy:.2f})"
        ),
        f"- **Aliases**: {aliases_str}",
    ]

    if concept.shells:
        shell_items = ", ".join(
            f"`{sh.identifier}` [{sh.shell_kind}/{sh.detail_kind}]" for sh in concept.shells[:6]
        )
        lines.append(f"- **Shells ({len(concept.shells)})**: {shell_items}")

    if concept.relations:
        rel_items = "; ".join(
            f"{'->' if r.direction == 'outbound' else '<-'} `{r.target_name}` "
            f"({r.kind} via `{r.via_symbol}`)"
            for r in concept.relations[:6]
        )
        lines.append(f"- **Related Concept Lineage**: {rel_items}")

    fd = concept.field_diff
    if fd.shared_fields or fd.shell_only_fields or fd.rename_pairs:
        lines.extend(["", "| Field Diff Category | Details |", "| --- | --- |"])
        if fd.shared_fields:
            shared = ", ".join(f"`{f}`" for f in fd.shared_fields[:12])
            lines.append(f"| Shared Fields | {shared} |")
        for shell_name, only in sorted(fd.shell_only_fields.items())[:5]:
            only_str = ", ".join(f"`{f}`" for f in only[:8])
            lines.append(f"| Only in `{shell_name}` | {only_str} |")
        if fd.rename_pairs:
            renames = ", ".join(f"`{a}` -> `{b}`" for a, b in fd.rename_pairs[:8])
            lines.append(f"| Rename Pairs | {renames} |")

    fu = concept.field_usage
    fu_rows = [
        ("Unused fields (0 business reads)", fu.unused_fields),
        ("Serialized-only fields", fu.serialized_only_fields),
        ("Low-use fields (1 reader)", fu.low_use_fields),
        ("Write-only keys (0 reads)", fu.write_only_keys),
        ("Unbacked read keys", fu.unbacked_read_keys),
    ]
    non_empty_fu = [(label, vals) for label, vals in fu_rows if vals]
    if non_empty_fu:
        lines.extend(["", "| Field & Key Usage | Details |", "| --- | --- |"])
        for label, vals in non_empty_fu:
            lines.append(f"| {label} | {', '.join(f'`{v}`' for v in vals)} |")
    if concept.friction_sites and max_sites > 0:
        lines.append("")
        lines.append("**Evidence Anchors (`file:line`)**:")
        for site in concept.friction_sites[:max_sites]:
            lines.append(
                f"- `{site.file_path}:{site.line}` [{site.kind}] `{site.symbol}`: {site.detail}"
            )
        if len(concept.friction_sites) > max_sites:
            rem = len(concept.friction_sites) - max_sites
            lines.append(f"- _... {rem} more friction sites omitted._")

    checks = verification_focus(concept)
    if checks:
        lines.append("")
        lines.append("**Agent Verification Focus**:")
        for chk in checks:
            lines.append(f"- [ ] {chk}")

    return "\n".join(lines)


def _format_healthy_zone(concepts: list[DataConcept], *, limit: int) -> str:
    lines = [
        "## HEALTHY_SPINE Protection Zone",
        "",
        "> **Agent Guardrail**: Concepts below have high centrality (`spine >= 60`) with low "
        "friction (`friction < 10`) (`HEALTHY_SPINE`). Preserve their contracts and avoid "
        "speculative refactoring.",
        "",
    ]
    if not concepts:
        lines.append("_No `HEALTHY_SPINE` concepts met the spine threshold in this scan._")
        return "\n".join(lines)

    lines.extend(
        [
            "| Concept | Spine | Friction | Modules | Primary Definition |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for c in concepts[:limit]:
        sh = c.shells[0] if c.shells else None
        loc = f"`{sh.file_path}:{sh.line}`" if sh else "-"
        lines.append(
            f"| `{c.canonical_name}` | {c.spine_score:.1f} | {c.friction_score:.1f} | "
            f"{c.spine_metrics.module_reach} | {loc} |"
        )
    if len(concepts) > limit:
        lines.append(f"\n_Omitted {len(concepts) - limit} healthy spine entries due to budget._")
    return "\n".join(lines)


def _format_zombies(concepts: list[DataConcept], *, limit: int) -> str:
    lines = ["## ZOMBIE_MODEL Candidates", "", f"> **Agent Guardrail**: {DEAD_CODE_GUARDRAIL}", ""]
    if not concepts:
        lines.append("_No `ZOMBIE_MODEL` candidates detected._")
        return "\n".join(lines)
    lines.extend(["| Model | Kind | Location | Note | Basis |", "| --- | --- | --- | --- | --- |"])
    for c in concepts[:limit]:
        sh = c.shells[0] if c.shells else None
        loc = f"`{sh.file_path}:{sh.line}`" if sh else "-"
        kind = sh.detail_kind if sh else c.primary_kind
        if "UNREACHABLE_ISLAND" in c.pattern_tags:
            note = "Unreachable from all discovered entrypoints (UNREACHABLE_ISLAND)"
        elif "DEAD_CARRIER" in c.pattern_tags:
            note = "Exported dict carrier with 0 reads across codebase (DEAD_CARRIER)"
        else:
            note = "0 cross-file and 0 intra-file references"
        lines.append(
            f"| `{c.canonical_name}` | `{kind}` | {loc} | {note} | "
            f"{dead_code_basis(c).replace('|', '/') or '-'} |"
        )
    if len(concepts) > limit:
        lines.append(f"\n_Omitted {len(concepts) - limit} zombie candidates due to budget._")
    return "\n".join(lines)


class _HygieneSuppressionView(Protocol):
    @property
    def symbol(self) -> str: ...

    @property
    def tag(self) -> str: ...

    @property
    def reason(self) -> str: ...

    @property
    def source(self) -> str: ...


def _format_suppressed_findings(
    concepts: list[DataConcept],
    *,
    limit: int,
    hygiene_suppressions: Sequence[_HygieneSuppressionView] = (),
) -> str:
    rows = [
        (c.canonical_name, sup.tag, sup.reason, sup.source)
        for c in concepts
        for sup in c.suppressions
    ]
    rows.extend((sup.symbol, sup.tag, sup.reason, sup.source) for sup in hygiene_suppressions)
    lines = ["## Suppressed Findings", ""]
    if not rows:
        lines.append("_No suppressed findings._")
        return "\n".join(lines)
    concept_cnt = sum(1 for c in concepts if c.suppressions)
    if hygiene_suppressions:
        lines.append(
            f"_{len(rows)} suppressed finding(s) across {concept_cnt} concept(s) "
            f"and {len(hygiene_suppressions)} hygiene suppression(s)._"
        )
    else:
        lines.append(f"_{len(rows)} suppressed finding(s) across {concept_cnt} concept(s)._")
    lines.extend(["", "| Concept | Tag | Reason | Source |", "| --- | --- | --- | --- |"])
    for canonical_name, tag, reason, source in rows[:limit]:
        safe_reason = reason.replace("|", "/")
        safe_source = source.replace("|", "/")
        lines.append(f"| `{canonical_name}` | `{tag}` | {safe_reason} | `{safe_source}` |")
    if len(rows) > limit:
        lines.append(f"\n_Omitted {len(rows) - limit} suppressed findings due to budget._")
    return "\n".join(lines)


def _format_hygiene_section(report: AnalysisReport, *, limit: int) -> str:
    hyg = report.hygiene
    if not hyg.clones and not hyg.oversized_functions:
        return ""
    lines = [
        "## Implementation Hygiene",
        "",
        (
            f"_Hygiene debt: `{hyg.summary.hygiene_debt:.2f}` | "
            f"exact clones: `{hyg.summary.exact_clone_count}` | "
            f"structural/near clones: `{hyg.summary.structural_clone_count}` | "
            f"oversized functions: `{hyg.summary.oversized_function_count}` "
            f"(`{hyg.summary.severe_oversized_count}` severe)_"
        ),
    ]
    if hyg.clones:
        lines.extend(
            [
                "",
                "| Kind | Severity | Lines | Sim | Sites |",
                "| --- | --- | ---: | ---: | --- |",
            ]
        )
        for grp in hyg.clones[:limit]:
            kind_lbl = f"{grp.kind}:{grp.block_kind}" if grp.block_kind else grp.kind
            sites_str = ", ".join(
                f"`{st.file_path}:{st.line}` (`{st.symbol}`)" for st in grp.sites[:3]
            )
            if len(grp.sites) > 3:
                sites_str += f" (+{len(grp.sites) - 3})"
            lines.append(
                f"| `{kind_lbl}` | `{grp.severity}` | {grp.exec_lines} | "
                f"{grp.similarity:.2f} | {sites_str} |"
            )
        if len(hyg.clones) > limit:
            lines.append(f"\n_Omitted {len(hyg.clones) - limit} clone groups due to budget._")
    if hyg.oversized_functions:
        lines.extend(
            [
                "",
                "| Function | Severity | Non-Data Lines | Branches | Max Depth | Location |",
                "| --- | --- | ---: | ---: | ---: | --- |",
            ]
        )
        for fn in hyg.oversized_functions[:limit]:
            lines.append(
                f"| `{fn.qualname}` | `{fn.severity}` | {fn.non_data_lines} | "
                f"{fn.branches} | {fn.max_depth} | `{fn.file_path}:{fn.line}` |"
            )
        if len(hyg.oversized_functions) > limit:
            lines.append(
                f"\n_Omitted {len(hyg.oversized_functions) - limit} oversized functions "
                "due to budget._"
            )
    return "\n".join(lines)


def _format_parse_errors(report: AnalysisReport, *, limit: int = 5) -> str:
    if not report.parse_errors:
        return ""
    lines = ["## Parse Errors", ""]
    for err in report.parse_errors[:limit]:
        lines.append(f"- `{err.file_path}:{err.line}`: {err.message}")
    if len(report.parse_errors) > limit:
        lines.append(f"- _... {len(report.parse_errors) - limit} more parse errors omitted._")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class MarkdownRenderer:
    """Renders AnalysisReport into an Agent-friendly Markdown brief within token budget."""

    token_budget: int = 4000

    @property
    def name(self) -> str:
        return "markdown"

    def render(self, report: AnalysisReport) -> str:
        char_budget = max(800, self.token_budget * 4)
        by_id = {c.concept_id: c for c in report.concepts}

        hotspots = [by_id[cid] for cid in report.summary.top_hotspot_ids if cid in by_id]
        if not hotspots:
            hotspots = [c for c in report.concepts if c.zone == "refactor_hotspot"]
        healthy = [c for c in report.concepts if c.zone == "healthy_spine"]
        zombies = [c for c in report.concepts if c.zone == "zombie"]

        overview = _format_overview(report)
        boundary_section = _format_boundary_section(report, by_id=by_id, max_ep=10, max_cfg=12)
        healthy_section = _format_healthy_zone(healthy, limit=min(10, len(healthy)) or 1)
        zombie_section = _format_zombies(zombies, limit=min(10, len(zombies)) or 1)
        suppressed_concepts = [c for c in report.concepts if c.suppressions]
        hygiene_suppressions = report.hygiene.suppressions
        has_suppressed = bool(suppressed_concepts or hygiene_suppressions)
        suppressed_section = _format_suppressed_findings(
            suppressed_concepts, hygiene_suppressions=hygiene_suppressions, limit=20
        )
        hygiene_section = _format_hygiene_section(report, limit=10)
        err_section = _format_parse_errors(report)

        if (
            len(overview) + len(boundary_section) + len(healthy_section) + len(zombie_section)
            > char_budget
        ):
            boundary_section = _format_boundary_section(report, by_id=by_id, max_ep=4, max_cfg=5)
            healthy_section = _format_healthy_zone(healthy, limit=min(3, len(healthy)) or 1)
            zombie_section = _format_zombies(zombies, limit=min(3, len(zombies)) or 1)
            suppressed_section = _format_suppressed_findings(
                suppressed_concepts, hygiene_suppressions=hygiene_suppressions, limit=5
            )
            hygiene_section = _format_hygiene_section(report, limit=4)

        tail_parts = [healthy_section, zombie_section, suppressed_section]
        if hygiene_section:
            tail_parts.append(hygiene_section)
        if err_section:
            tail_parts.append(err_section)
        fixed_tail = "\n\n".join(tail_parts)

        hotspot_blocks: list[str] = ["## Top Refactor Hotspots", ""]
        if not hotspots:
            hotspot_blocks.append("_No high-friction refactor hotspots detected._")
        else:
            reserved = len(overview) + len(boundary_section) + len(fixed_tail) + 120
            avail = max(0, char_budget - reserved)
            used = len(hotspot_blocks[0]) + 2
            kept = 0
            for idx, concept in enumerate(hotspots):
                card = _format_hotspot_card(
                    concept,
                    max_sites=6 if idx < 5 else 3,
                    max_aliases=10 if idx < 5 else 5,
                )
                if kept > 0 and used + len(card) + 2 > avail:
                    omitted = len(hotspots) - kept
                    hotspot_blocks.append(
                        f"_Omitted {omitted} lower-priority hotspot cards "
                        f"to stay within md_token_budget (~{self.token_budget} tokens)._"
                    )
                    break
                if kept == 0 and len(card) > avail and avail > 240:
                    card = _format_hotspot_card(concept, max_sites=2, max_aliases=4)
                hotspot_blocks.append(card)
                used += len(card) + 2
                kept += 1
            else:
                if len(hotspots) > kept:
                    omitted = len(hotspots) - kept
                    hotspot_blocks.append(f"_Omitted {omitted} hotspot cards due to budget._")

        assembled = "\n\n".join(
            [overview, boundary_section, "\n\n".join(hotspot_blocks), fixed_tail]
        )
        if len(assembled) <= char_budget:
            return assembled
        compact_note = (
            f"\n\n_Trimmed detailed cards to fit md_token_budget={self.token_budget} "
            f"(~{_estimate_tokens(overview) + _estimate_tokens(healthy_section)} core tokens)._"
        )
        compact_tail = [overview, boundary_section, healthy_section, zombie_section]
        if has_suppressed:
            compact_tail.append(suppressed_section)
        compact_with_boundary = "\n\n".join(compact_tail)
        if len(compact_with_boundary) + len(compact_note) <= char_budget:
            return compact_with_boundary + compact_note
        minimal = [overview, healthy_section, zombie_section]
        if (
            has_suppressed
            and len("\n\n".join([*minimal, suppressed_section])) + len(compact_note) <= char_budget
        ):
            minimal.append(suppressed_section)
        return "\n\n".join(minimal) + compact_note
