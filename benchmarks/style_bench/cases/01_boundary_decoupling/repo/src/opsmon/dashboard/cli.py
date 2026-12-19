from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from opsmon.collector import LiveProbeCollector
from opsmon.config import load_settings
from opsmon.dashboard.service import DashboardService


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opsmon-dashboard")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args(argv)

    settings = load_settings(args.config)
    svc = DashboardService(settings, LiveProbeCollector(settings))
    view = svc.render_live()
    print(json.dumps(view.to_dict(), sort_keys=True))
    return 0
