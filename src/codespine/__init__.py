"""codespine: static analyzer for core data representations and representation friction."""

from __future__ import annotations

from codespine.compare import RECOMMENDED_GATE_RULES, GateRuleError, compare_reports
from codespine.config import (
    CodeSpineConfig,
    ConfigError,
    HygieneConfig,
    SuppressRule,
    load_config,
    write_init_config,
)
from codespine.ir import (
    AnalysisReport,
    CloneGroup,
    CloneGroupDiff,
    CloneKind,
    CloneSite,
    CodeFacts,
    DataConcept,
    DiffReport,
    HealthSummary,
    HygieneDiff,
    HygieneReport,
    HygieneSeverity,
    HygieneSummary,
    HygieneSuppression,
    OversizedFunction,
    OversizedFunctionDelta,
)
from codespine.parsers import FactExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths
from codespine.renderers import (
    BundleManifest,
    BundleRenderer,
    DiffMarkdownRenderer,
    HtmlRenderer,
    JsonRenderer,
    MarkdownRenderer,
    Renderer,
    ShowMarkdownRenderer,
)

__version__ = "0.2.1"

__all__ = [
    "AnalysisReport",
    "AnalyzeOptions",
    "BundleManifest",
    "BundleRenderer",
    "CloneGroup",
    "CloneGroupDiff",
    "CloneKind",
    "CloneSite",
    "CodeFacts",
    "CodeSpineConfig",
    "ConfigError",
    "DataConcept",
    "DiffMarkdownRenderer",
    "DiffReport",
    "FactExtractor",
    "GateRuleError",
    "HealthSummary",
    "HtmlRenderer",
    "HygieneConfig",
    "HygieneDiff",
    "HygieneReport",
    "HygieneSeverity",
    "HygieneSummary",
    "HygieneSuppression",
    "JsonRenderer",
    "MarkdownRenderer",
    "OversizedFunction",
    "OversizedFunctionDelta",
    "RECOMMENDED_GATE_RULES",
    "Renderer",
    "ShowMarkdownRenderer",
    "SuppressRule",
    "__version__",
    "analyze_paths",
    "compare_reports",
    "load_config",
    "write_init_config",
]
