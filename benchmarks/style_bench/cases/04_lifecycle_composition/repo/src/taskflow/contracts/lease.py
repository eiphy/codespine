from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ClaimedLease:
    lease_token: str
    queue_lane: str
    worker_host: str
    payload_digest: str
    runner_pid: int
    attempt_number: int
    max_attempts: int
    claimed_epoch_ms: int
    deadline_epoch_ms: int
