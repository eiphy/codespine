from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from cloudpulse.alerting.pager import select_pageable
from cloudpulse.checks.tls_expiry import TlsExpiryOutcome, evaluate_tls_expiry
from cloudpulse.reporting.markdown import render_markdown_table


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cloudpulse")
    parser.add_argument("--check", choices=("tls-expiry",), required=True)
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args(argv)

    records = json.loads(args.input.read_text(encoding="utf-8"))
    outcomes: list[TlsExpiryOutcome] = []
    for row in records:
        if row.get("kind") == "tls_expiry":
            outcomes.append(
                evaluate_tls_expiry(
                    target_host=str(row["target_host"]),
                    region_code=str(row["region_code"]),
                    days_remaining=float(row["days_remaining"]),
                    checked_epoch_ms=int(row["checked_epoch_ms"]),
                )
            )
    print(render_markdown_table(outcomes))
    critical = select_pageable(outcomes, include_warnings=False)
    return 2 if critical else 0
