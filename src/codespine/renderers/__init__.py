"""Report renderers consuming AnalysisReport and DiffReport (IR 2)."""

from __future__ import annotations

from codespine.renderers.base import Renderer
from codespine.renderers.bundle import BundleManifest, BundleRenderer
from codespine.renderers.diff_markdown import DiffMarkdownRenderer
from codespine.renderers.html import HtmlRenderer
from codespine.renderers.json_renderer import JsonRenderer
from codespine.renderers.markdown import MarkdownRenderer
from codespine.renderers.show_markdown import ShowMarkdownRenderer

__all__ = [
    "BundleManifest",
    "BundleRenderer",
    "DiffMarkdownRenderer",
    "HtmlRenderer",
    "JsonRenderer",
    "MarkdownRenderer",
    "Renderer",
    "ShowMarkdownRenderer",
]
