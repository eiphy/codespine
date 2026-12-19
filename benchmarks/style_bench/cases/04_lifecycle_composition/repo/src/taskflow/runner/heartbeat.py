from __future__ import annotations

from taskflow.contracts import ClaimedLease


def describe_active_turn(lease: ClaimedLease) -> str:
    return (
        f"turn={lease.lease_token} pid={lease.runner_pid} "
        f"lane={lease.queue_lane} digest={lease.payload_digest}"
    )
