from __future__ import annotations

from dataclasses import dataclass

from opsmon.config import MonitorSettings


@dataclass(frozen=True, slots=True)
class ProbeSample:
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool


class LiveProbeCollector:
    def __init__(self, settings: MonitorSettings) -> None:
        self._settings = settings

    def collect(self) -> tuple[ProbeSample, ...]:
        return (
            ProbeSample(
                node_id="node-a",
                cpu_pct=22.5,
                mem_pct=41.0,
                reachable=True,
            ),
        )
