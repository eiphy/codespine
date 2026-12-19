from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

from notifyhub.config import load_hub_settings
from notifyhub.transport import build_request_spec


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="notifyhub")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_preview = sub.add_parser("preview")
    p_preview.add_argument("--event-id", required=True)

    args = parser.parse_args(argv)
    settings = load_hub_settings()
    if args.cmd == "preview":
        spec = build_request_spec(settings, event_id=args.event_id, payload={"ping": True})
        print(json.dumps({"url": spec.url, "timeout_ms": spec.timeout_ms}, sort_keys=True))
        return 0
    return 2
