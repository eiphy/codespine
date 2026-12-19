from __future__ import annotations

from dataclasses import dataclass

from opsmon.collector import LiveProbeCollector
from opsmon.config import MonitorSettings


@dataclass(frozen=True, slots=True)
class DashboardView:
    cluster_name: str
    status: str
    is_stale: bool
    node_count: int
    unhealthy_nodes: tuple[str, ...]
    active_alert_codes: tuple[str, ...]
    headline: str

    def to_dict(self) -> dict[str, object]:
        return {
            "cluster_name": self.cluster_name,
            "status": self.status,
            "is_stale": self.is_stale,
            "node_count": self.node_count,
            "unhealthy_nodes": list(self.unhealthy_nodes),
            "active_alert_codes": list(self.active_alert_codes),
            "headline": self.headline,
        }


class DashboardService:
    def __init__(self, settings: MonitorSettings, collector: LiveProbeCollector) -> None:
        self._settings = settings
        self._collector = collector

    def render_live(self) -> DashboardView:
        samples = self._collector.collect()
        unhealthy = tuple(
            sorted(
                s.node_id
                for s in samples
                if (not s.reachable) or s.cpu_pct >= self._settings.warn_cpu_pct
            )
        )
        status = "degraded" if unhealthy else "healthy"
        return DashboardView(
            cluster_name=self._settings.cluster_name,
            status=status,
            is_stale=False,
            node_count=len(samples),
            unhealthy_nodes=unhealthy,
            active_alert_codes=(),
            headline=f"{self._settings.cluster_name}: {status} ({len(samples)} nodes, live)",
        )
