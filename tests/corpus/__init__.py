"""Self-contained precision regression corpus and evaluation harness for codespine."""

from tests.corpus.schema import (
    AssertionOutcome,
    CaseEvaluation,
    CorpusCase,
    CorpusDiff,
    EvalReport,
    PairCheck,
    RuleMetrics,
    SummaryBounds,
    TagAssertion,
    TopologyPair,
    TopologyPairOutcome,
    ZoneAssertion,
    ZoneMetrics,
    compare_reports,
    evaluate_corpus,
    load_corpus,
)

__all__ = [
    "AssertionOutcome",
    "CaseEvaluation",
    "CorpusCase",
    "CorpusDiff",
    "EvalReport",
    "PairCheck",
    "RuleMetrics",
    "SummaryBounds",
    "TagAssertion",
    "TopologyPair",
    "TopologyPairOutcome",
    "ZoneAssertion",
    "ZoneMetrics",
    "compare_reports",
    "evaluate_corpus",
    "load_corpus",
]
