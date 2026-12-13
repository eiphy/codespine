"""Case-specific Agent verification focus items and dead-code guardrail wording for renderers."""

from __future__ import annotations

import re

from codespine.ir.report import DataConcept, PatternTag

DEAD_CODE_GUARDRAIL = (
    "Candidate only; before deleting, verify dynamic loading, entrypoints outside the scan "
    "scope, and public API usage."
)
DEAD_CODE_TAGS: frozenset[str] = frozenset({"ZOMBIE_MODEL", "UNREACHABLE_ISLAND", "DEAD_CARRIER"})
_DEAD_CODE_SITE_KINDS: frozenset[str] = frozenset(
    {"zombie_model", "unreachable_island", "dead_carrier"}
)
_FIXED_ACTIONS: dict[PatternTag, str] = {
    "CONSTRUCTOR_BYPASS": (
        "Replace external `**raw` unpacks or ad-hoc dicts with canonical constructors/factories."
    ),
    "COHESION_BLOAT": (
        "Split bloated god-model or carrier into cohesive contracts aligned to read slices."
    ),
    "CONFIG_SPRAWL": (
        "Centralize env/config ingestion into a typed config/settings contract at startup."
    ),
    "TRIVIAL_CARRIER": "Inline single-key wrapper dict and pass the underlying value directly.",
    "HEALTHY_SPINE": "Preserve this stable spine interface; avoid speculative refactoring.",
}
_CONVERSION_VIA_RE = re.compile(r"(?:^|\.)(?:from|to)_[A-Za-z0-9_]+$")
_LOADER_RE = re.compile(r"Shared loader `([^`]+)`")


def _names(items: list[str], limit: int = 3) -> str:
    shown = ", ".join(f"`{item}`" for item in items[:limit])
    return shown + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


def dead_code_basis(concept: DataConcept) -> str:
    """Return the evidence detail behind a zombie-zone judgement, if any."""

    site = next((s for s in concept.friction_sites if s.kind in _DEAD_CODE_SITE_KINDS), None)
    return site.detail if site is not None else ""


def _parallel_focus(concept: DataConcept) -> list[str]:
    shells = [sh.name for sh in concept.shells if sh.shell_kind in {"typed", "carrier"}]
    converters = sorted(
        {
            via.rsplit(".", 1)[-1]
            for flow in concept.shell_flows
            for via in flow.via_symbols
            if _CONVERSION_VIA_RE.search(via)
        }
    )
    one_way = concept.shell_flow_pattern in {"unidirectional", "multi_hop"}
    if converters or one_way:
        evidence = (
            f"explicit conversion {_names(converters)}" if converters else "one-way data flow"
        )
        return [
            f"Confirm whether {_names(shells)} is an intentional boundary (facade, storage row, "
            f"DTO): {evidence} links the shells; keep it if intentional.",
            "If the split is accidental, unify the shells onto one canonical record contract.",
        ]
    shared = list(concept.field_diff.shared_fields)
    return [
        f"Compare {_names(shells)} (shared fields: {_names(shared, 6) or '-'}) and unify onto "
        "one canonical record contract if they model the same concept."
    ]


def _private_bypass_focus(concept: DataConcept) -> list[str]:
    sites = [s for s in concept.friction_sites if s.kind == "private_bypass"]
    symbols = list(dict.fromkeys(s.symbol for s in sites))
    where = f" (first at `{sites[0].file_path}:{sites[0].line}`)" if sites else ""
    return [
        f"Export {_names(symbols) or 'the needed symbols'} from a public API of the owning "
        f"package and import it from there instead of the private module{where}."
    ]


def _reparse_focus(concept: DataConcept) -> list[str]:
    sites = [s for s in concept.friction_sites if s.kind == "cross_boundary_reparse"]
    anchor = sites[0].symbol if sites else concept.canonical_name
    loaders = sorted({m.group(1) for s in sites if (m := _LOADER_RE.search(s.detail))})
    typed = [sh.name for sh in concept.shells if sh.shell_kind == "typed"]
    if loaders:
        return [f"Route every read of `{anchor}` through the existing loader {_names(loaders)}."]
    if typed:
        return [
            f"Load `{anchor}` once through the canonical typed model {_names(typed)} and pass "
            "it to the other parse sites."
        ]
    files = list(dict.fromkeys(f"{s.file_path}:{s.line}" for s in sites))
    return [
        f"Pick one canonical loader for `{anchor}` and reuse it at the {len(files)} parse "
        f"site(s) ({_names(files, 2)}) instead of re-parsing."
    ]


def _schema_churn_focus(concept: DataConcept) -> list[str]:
    pairs = [f"{a} -> {b}" for a, b in concept.field_diff.rename_pairs]
    if pairs:
        return [f"Align field names across boundaries ({_names(pairs)}) and drop the renames."]
    return ["Standardize field/column names across boundaries and eliminate renames."]


def verification_focus(concept: DataConcept) -> tuple[str, ...]:
    """Build case-specific Agent verification checklist items for one concept."""

    items: list[str] = []
    for tag in concept.pattern_tags:
        if tag == "PARALLEL_SHADOWS":
            items.extend(_parallel_focus(concept))
        elif tag == "PRIVATE_BYPASS":
            items.extend(_private_bypass_focus(concept))
        elif tag == "CROSS_BOUNDARY_REPARSE":
            items.extend(_reparse_focus(concept))
        elif tag == "SCHEMA_CHURN":
            items.extend(_schema_churn_focus(concept))
        elif tag in DEAD_CODE_TAGS:
            basis = dead_code_basis(concept)
            items.append(DEAD_CODE_GUARDRAIL + (f" Basis: {basis}" if basis else ""))
        elif tag in _FIXED_ACTIONS:
            items.append(_FIXED_ACTIONS[tag])
    return tuple(dict.fromkeys(items))
