"""Renderer protocol consumed by all output formatters."""

from __future__ import annotations

from typing import Protocol

from codespine.ir.report import AnalysisReport


class Renderer(Protocol):
    """Protocol implemented by report renderers consuming AnalysisReport (IR 2)."""

    @property
    def name(self) -> str:
        """Short format identifier for this renderer."""
        ...

    def render(self, report: AnalysisReport) -> str:
        """Render AnalysisReport into a string artifact."""
        ...
