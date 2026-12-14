"""codespine: static analyzer for core data representations and representation friction."""

from __future__ import annotations

from codespine.compare import GateRuleError, compare_reports
from codespine.config import (
    CodeSpineConfig,
    ConfigError,
    SuppressRule,
    load_config,
    write_init_config,
)
from codespine.ir import AnalysisReport, CodeFacts, DataConcept, DiffReport, HealthSummary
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

__version__ = "0.1.1"

__all__ = [
    "AnalysisReport",
    "AnalyzeOptions",
    "BundleManifest",
    "BundleRenderer",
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
    "JsonRenderer",
    "MarkdownRenderer",
    "Renderer",
    "ShowMarkdownRenderer",
    "SuppressRule",
    "__version__",
    "analyze_paths",
    "compare_reports",
    "load_config",
    "write_init_config",
]
