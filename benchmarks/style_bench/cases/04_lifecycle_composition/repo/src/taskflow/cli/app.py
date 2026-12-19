from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from taskflow.audit import format_claim_audit
from taskflow.contracts import ClaimedLease
from taskflow.runner import describe_active_turn


def parse_lease_dict(raw: dict[str, object]) -> ClaimedLease:
    return ClaimedLease(
        lease_token=str(raw["lease_token"]),
        queue_lane=str(raw["queue_lane"]),
        worker_host=str(raw["worker_host"]),
        payload_digest=str(raw["payload_digest"]),
        runner_pid=int(raw["runner_pid"]),
        attempt_number=int(raw["attempt_number"]),
        max_attempts=int(raw["max_attempts"]),
        claimed_epoch_ms=int(raw["claimed_epoch_ms"]),
        deadline_epoch_ms=int(raw["deadline_epoch_ms"]),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="taskflow")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_desc = sub.add_parser("describe")
    p_desc.add_argument("--input", type=Path, required=True)

    args = parser.parse_args(argv)
    doc = json.loads(args.input.read_text(encoding="utf-8"))
    if args.cmd == "describe":
        leases = [parse_lease_dict(item) for item in doc.get("leases", [])]
        out = [f"{describe_active_turn(l)} | {format_claim_audit(l)}" for l in leases]
        print(json.dumps({"descriptions": out}, sort_keys=True))
        return 0
    return 2
