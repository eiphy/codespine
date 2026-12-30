"""Pure IR 2 comparison layer for before/after AnalysisReport diffing and gate checks."""

from __future__ import annotations

from codespine.compare.diff import compare_reports
from codespine.compare.gate import (
    CANONICAL_GATE_RULES,
    RECOMMENDED_GATE_RULES,
    VALID_GATE_TOKENS,
    GateRuleError,
    evaluate_gate,
    parse_fail_on_rules,
)
from codespine.compare.matching import (
    ConceptMatchResult,
    MatchedConceptPair,
    SiteMatchResult,
    match_concepts,
    match_friction_sites,
    normalize_report,
)

__all__ = [
    "CANONICAL_GATE_RULES",
    "ConceptMatchResult",
    "GateRuleError",
    "MatchedConceptPair",
    "RECOMMENDED_GATE_RULES",
    "SiteMatchResult",
    "VALID_GATE_TOKENS",
    "compare_reports",
    "evaluate_gate",
    "match_concepts",
    "match_friction_sites",
    "normalize_report",
    "parse_fail_on_rules",
]
