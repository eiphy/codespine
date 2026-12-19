from __future__ import annotations

from taskflow.contracts import ClaimedLease


def claim_next_lease(
    *,
    lease_token: str,
    queue_lane: str,
    worker_host: str,
    payload_digest: str,
    runner_pid: int,
    now_epoch_ms: int,
    ttl_ms: int = 60_000,
    attempt_number: int = 1,
    max_attempts: int = 3,
) -> ClaimedLease:
    return ClaimedLease(
        lease_token=lease_token,
        queue_lane=queue_lane,
        worker_host=worker_host,
        payload_digest=payload_digest,
        runner_pid=runner_pid,
        attempt_number=attempt_number,
        max_attempts=max_attempts,
        claimed_epoch_ms=now_epoch_ms,
        deadline_epoch_ms=now_epoch_ms + ttl_ms,
    )
