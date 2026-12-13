"""Deterministic JSON renderer for AnalysisReport and DiffReport (IR 2)."""

from __future__ import annotations

from dataclasses import dataclass

from codespine.ir.diff import DiffReport
from codespine.ir.report import AnalysisReport


@dataclass(frozen=True, slots=True)
class JsonRenderer:
    """Renders AnalysisReport or DiffReport as deterministic JSON."""

    indent: int | None = 2

    @property
    def name(self) -> str:
        return "json"

    def render(self, report: AnalysisReport) -> str:
        return report.to_json(indent=self.indent)

    def render_diff(self, report: DiffReport) -> str:
        return report.to_json(indent=self.indent)
