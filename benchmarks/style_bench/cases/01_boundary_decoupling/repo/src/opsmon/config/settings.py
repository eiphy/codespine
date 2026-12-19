from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class MonitorSettings:
    cluster_name: str
    state_db_path: Path
    warn_cpu_pct: float = 85.0
    poll_timeout_ms: int = 1500


def load_settings(config_path: Path) -> MonitorSettings:
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    section = raw.get("monitor", {})
    db_raw = Path(str(section["state_db_path"]))
    if not db_raw.is_absolute():
        db_raw = (config_path.parent / db_raw).resolve()
    return MonitorSettings(
        cluster_name=str(section["cluster_name"]),
        state_db_path=db_raw,
        warn_cpu_pct=float(section.get("warn_cpu_pct", 85.0)),
        poll_timeout_ms=int(section.get("poll_timeout_ms", 1500)),
    )
