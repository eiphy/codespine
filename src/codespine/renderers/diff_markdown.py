"""Concise priority-ordered DiffReport Markdown renderer for CLI and Coding Agents."""

from __future__ import annotations

from dataclasses import dataclass

from codespine.ir.diff import DiffReport


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _format_signed(value: float, *, decimals: int = 2) -> str:
    if abs(value) < 0.5 * (10 ** (-decimals)):
        value = 0.0
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.{decimals}f}"


def format_diff_headline(report: DiffReport, *, prefix: str = "codespine diff") -> str:
    """Format the compact single-line status headline for DiffReport."""

    status = "PASS" if report.gate_passed else "FAIL"
    hb = report.health_before
    ha = report.health_after
    dpm_delta = round(ha.debt_per_module - hb.debt_per_module, 2)
    resolved_suffix = (
        f" ({len(report.resolved_friction_sites)} resolved)"
        if report.resolved_friction_sites
        else ""
    )
    return (
        f"{prefix}: {status} | "
        f"debt {hb.representation_debt:.2f} -> {ha.representation_debt:.2f} "
        f"({_format_signed(report.debt_delta)}) | "
        f"debt/mod {hb.debt_per_module:.2f} -> {ha.debt_per_module:.2f} "
        f"({_format_signed(dpm_delta)}) | "
        f"hotspots {hb.hotspot_count} -> {ha.hotspot_count} | "
        f"{len(report.new_friction_sites)} new issues{resolved_suffix}"
    )


def _has_alerts_or_regressions(report: DiffReport) -> bool:
    if not report.gate_passed or report.failed_rules:
        return True
    if report.debt_delta > 0.0 or report.weighted_friction_delta > 0.0:
        return True
    if report.health_after.hotspot_count > report.health_before.hotspot_count:
        return True
    if any(
        zt.to_zone == "refactor_hotspot" and zt.from_zone != "refactor_hotspot"
        for zt in report.zone_transitions
    ):
        return True
    if any(c.zone == "refactor_hotspot" or c.friction_score > 0.0 for c in report.added_concepts):
        return True
    if any(fd.delta > 0.0 for fd in report.friction_deltas):
        return True
    if report.new_friction_sites:
        return True
    if report.protected_contract_changes or report.new_zombies or report.new_suppressions:
        return True
    return False


def _section_gate_failures(report: DiffReport) -> list[str]:
    if report.gate_passed and not report.failed_rules:
        return []
    lines = ["## Gate Failures", ""]
    lines.append(f"- **Failed rules**: {', '.join(f'`{r}`' for r in report.failed_rules)}")
    if report.fail_on_rules:
        lines.append(
            f"- **Configured `--fail-on`**: {', '.join(f'`{r}`' for r in report.fail_on_rules)}"
        )
    return lines


def _section_new_and_worsened(report: DiffReport) -> list[str]:
    items: list[str] = []
    for zt in report.zone_transitions:
        if zt.to_zone == "refactor_hotspot" and zt.from_zone != "refactor_hotspot":
            items.append(
                f"- **New hotspot**: `{zt.canonical_name}` `{zt.from_zone}` -> "
                f"`{zt.to_zone}` (friction {zt.base_friction:.1f} -> {zt.head_friction:.1f})"
            )
    for c in report.added_concepts:
        if c.friction_score > 0.0 or c.zone == "refactor_hotspot":
            loc = f" (`{c.location}`)" if c.location else ""
            items.append(
                f"- **New concept ({c.zone})**: `{c.canonical_name}`{loc} "
                f"friction={c.friction_score:.1f} spine={c.spine_score:.1f}"
            )
    for fd in report.friction_deltas:
        if fd.delta <= 0.0:
            continue
        axes = (
            f"split={_format_signed(fd.split_identity_delta, decimals=1)}, "
            f"leak={_format_signed(fd.contract_leak_delta, decimals=1)}, "
            f"churn={_format_signed(fd.schema_churn_delta, decimals=1)}, "
            f"bloat={_format_signed(fd.cohesion_bloat_delta, decimals=1)}"
        )
        items.append(
            f"- **Friction +{fd.delta:.1f}**: `{fd.canonical_name}` "
            f"({fd.base_friction:.1f} -> {fd.head_friction:.1f}; {axes})"
        )
    for site in report.new_friction_sites:
        items.append(
            f"- `{site.file_path}:{site.line}` [{site.kind}] `{site.canonical_name}` "
            f"(`{site.symbol}`): {site.detail}"
        )
    if not items:
        return []
    return ["## New & Worsened Friction", "", *items]


def _section_protected_contracts(report: DiffReport) -> list[str]:
    if not report.protected_contract_changes:
        return []
    lines = [
        "## Protected Contract Changes (`HEALTHY_SPINE`)",
        "",
    ]
    for chg in report.protected_contract_changes:
        if chg.removed_concept:
            fields_str = ", ".join(f"`{f}`" for f in chg.removed_fields[:8])
            lines.append(
                f"- **Removed protected contract**: `{chg.canonical_name}` "
                + (f"(fields: {fields_str})" if fields_str else "")
            )
            continue
        parts: list[str] = []
        if chg.removed_fields:
            parts.append("removed: " + ", ".join(f"`{f}`" for f in chg.removed_fields[:8]))
        if chg.rename_pairs:
            parts.append(
                "possible renames: "
                + ", ".join(f"`{old}` -> `{new}`" for old, new in chg.rename_pairs[:6])
            )
        if chg.added_fields:
            parts.append("added: " + ", ".join(f"`{f}`" for f in chg.added_fields[:6]))
        lines.append(f"- `{chg.canonical_name}`: {'; '.join(parts)}")
    return lines


def _section_new_suppressions(report: DiffReport) -> list[str]:
    if not report.new_suppressions:
        return []
    lines = ["## New Suppressions (REVIEW REQUIRED)", ""]
    for sup in report.new_suppressions:
        lines.append(
            f"- **REVIEW REQUIRED**: `{sup.canonical_name}` [{sup.tag}] "
            f"— {sup.reason} (`{sup.source}`)"
        )
    return lines


def _section_new_zombies(report: DiffReport) -> list[str]:
    if not report.new_zombies:
        return []
    lines = ["## New Zombie Candidates", ""]
    for z in report.new_zombies:
        loc = f" (`{z.location}`)" if z.location else ""
        tags = f" [{', '.join(z.pattern_tags)}]" if z.pattern_tags else ""
        lines.append(f"- `{z.canonical_name}`{loc}{tags}")
    return lines


def _section_other_changes(report: DiffReport) -> list[str]:
    items: list[str] = []
    if report.moved_concepts:
        for mv in report.moved_concepts:
            items.append(
                f"- **Matched/Moved ({mv.match_kind}, {mv.similarity:.2f})**: "
                f"`{mv.base_name}` -> `{mv.head_name}`"
            )
    if report.resolved_friction_sites:
        items.append(f"- **Resolved friction sites**: {len(report.resolved_friction_sites)}")
    improved = [fd for fd in report.friction_deltas if fd.delta < 0.0]
    if improved:
        items.append(
            "- **Improved concepts**: "
            + ", ".join(f"`{fd.canonical_name}` ({fd.delta:+.1f})" for fd in improved[:8])
        )
    if not items:
        return []
    return ["## Other Changes", "", *items]


def _trim_section_to_budget(lines: list[str], remaining_chars: int, budget_tokens: int) -> str:
    if len(lines) <= 2:
        return ""
    header = lines[:2]
    body = lines[2:]
    kept: list[str] = []
    used = sum(len(line) + 1 for line in header)
    for idx, entry in enumerate(body):
        note_reserve = 72
        if used + len(entry) + 1 + note_reserve > remaining_chars:
            omitted = len(body) - idx
            if not kept:
                return ""
            kept.append(
                f"- _Omitted {omitted} lower-priority items to fit budget={budget_tokens} tokens._"
            )
            break
        kept.append(entry)
        used += len(entry) + 1
    return "\n".join([*header, *kept])


@dataclass(frozen=True, slots=True)
class DiffMarkdownRenderer:
    """Render DiffReport cleanly: single-line PASS when unchanged, priority brief otherwise."""

    token_budget: int = 1500
    headline_prefix: str = "codespine diff"

    @property
    def name(self) -> str:
        return "diff-markdown"

    def render(self, report: DiffReport) -> str:
        headline = format_diff_headline(report, prefix=self.headline_prefix)
        if not _has_alerts_or_regressions(report):
            return headline + "\n"

        char_budget = max(200, self.token_budget * 4)
        priority_sections = [
            _section_gate_failures(report),
            _section_new_and_worsened(report),
            _section_protected_contracts(report),
            _section_new_suppressions(report),
            _section_new_zombies(report),
            _section_other_changes(report),
        ]

        blocks: list[str] = [headline]
        used = len(headline)
        omitted_sections = 0
        for sec_lines in priority_sections:
            if not sec_lines:
                continue
            block = "\n".join(sec_lines)
            if used + 2 + len(block) <= char_budget:
                blocks.append(block)
                used += 2 + len(block)
            else:
                remaining = char_budget - used - 2
                clipped = _trim_section_to_budget(sec_lines, remaining, self.token_budget)
                if clipped:
                    blocks.append(clipped)
                    used += 2 + len(clipped)
                else:
                    omitted_sections += 1

        if omitted_sections > 0:
            note = (
                f"_Omitted {omitted_sections} lower-priority diff section(s) "
                f"to fit md_token_budget={self.token_budget}._"
            )
            if used + 2 + len(note) <= char_budget:
                blocks.append(note)

        rendered = "\n\n".join(blocks)
        if len(rendered) > char_budget:
            rendered = rendered[: max(0, char_budget - 4)].rstrip() + "..."
        return rendered + "\n"


__all__ = ["DiffMarkdownRenderer", "format_diff_headline", "_estimate_tokens"]
