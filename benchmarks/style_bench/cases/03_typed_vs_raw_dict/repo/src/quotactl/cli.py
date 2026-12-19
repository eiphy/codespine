from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from quotactl.domain.models import TenantGrant
from quotactl.reporting.queries import summarize_grants


def _parse_grants(raw: list[dict[str, object]]) -> list[TenantGrant]:
    return [
        TenantGrant(
            tenant_slug=str(item["tenant_slug"]),
            ceiling_vcpu=float(item["ceiling_vcpu"]),
            initial_burst_tokens=int(item.get("initial_burst_tokens", 500)),
        )
        for item in raw
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quotactl")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_grants = sub.add_parser("grants")
    p_grants.add_argument("--input", type=Path, required=True)

    args = parser.parse_args(argv)
    doc = json.loads(args.input.read_text(encoding="utf-8"))
    if args.cmd == "grants":
        grants = _parse_grants(list(doc.get("grants", [])))
        print(json.dumps({"grants": summarize_grants(grants)}, sort_keys=True))
        return 0
    return 2
