from __future__ import annotations

from taskflow.contracts import ClaimedLease


def format_claim_audit(lease: ClaimedLease) -> str:
    return (
        f"CLAIM {lease.lease_token} host={lease.worker_host} "
        f"attempt={lease.attempt_number}/{lease.max_attempts} deadline={lease.deadline_epoch_ms}"
    )
