from __future__ import annotations

import json
from pathlib import Path

from taskflow.audit.ledger import format_reconciliation_audit
from taskflow.cli import main
from taskflow.contracts import ClaimedLease
from taskflow.runner.recovery import plan_recovery_batch
from taskflow.watcher.reconciler import inspect_claimed_lease


def _mk(token: str, pid: int, attempt: int, max_att: int, deadline: int) -> ClaimedLease:
    return ClaimedLease(
        lease_token=token,
        queue_lane="batch",
        worker_host="node-1",
        payload_digest=f"sha:{token}",
        runner_pid=pid,
        attempt_number=attempt,
        max_attempts=max_att,
        claimed_epoch_ms=1000,
        deadline_epoch_ms=deadline,
    )


def test_all_five_reconciliation_actions_and_batch_plan() -> None:
    leases = [
        _mk("L1", 101, 1, 3, 5000),  # alive, not expired -> keep_running
        _mk("L2", 102, 1, 3, 2000),  # alive, expired, retryable -> terminate_and_requeue
        _mk("L3", 103, 3, 3, 2000),  # alive, expired, exhausted -> terminate_and_deadletter
        _mk("L4", 104, 2, 3, 5000),  # dead, retryable -> requeue_orphan
        _mk("L5", 105, 3, 3, 5000),  # dead, exhausted -> deadletter_orphan
    ]
    live = {101, 102, 103}
    inspections = [inspect_claimed_lease(l, live_pids=live, now_epoch_ms=3000) for l in leases]

    plan = plan_recovery_batch(inspections)
    assert plan == {
        "deadletter": ["L3", "L5"],
        "keep_running": ["L1"],
        "requeue": ["L2", "L4"],
        "signals_to_kill": ["102:L2", "103:L3"],
    }

    audit = format_reconciliation_audit(inspections)
    assert audit == [
        "L1 lane=batch host=node-1 attempt=1/3 alive=true action=keep_running",
        "L2 lane=batch host=node-1 attempt=1/3 alive=true action=terminate_and_requeue",
        "L3 lane=batch host=node-1 attempt=3/3 alive=true action=terminate_and_deadletter",
        "L4 lane=batch host=node-1 attempt=2/3 alive=false action=requeue_orphan",
        "L5 lane=batch host=node-1 attempt=3/3 alive=false action=deadletter_orphan",
    ]


def test_cli_reconcile_subcommand(tmp_path: Path, capsys) -> None:
    inp = tmp_path / "reconcile.json"
    inp.write_text(
        json.dumps(
            {
                "live_pids": [200],
                "leases": [
                    {
                        "lease_token": "job-b",
                        "queue_lane": "gpu",
                        "worker_host": "w2",
                        "payload_digest": "d2",
                        "runner_pid": 201,
                        "attempt_number": 1,
                        "max_attempts": 2,
                        "claimed_epoch_ms": 100,
                        "deadline_epoch_ms": 900,
                    },
                    {
                        "lease_token": "job-a",
                        "queue_lane": "gpu",
                        "worker_host": "w1",
                        "payload_digest": "d1",
                        "runner_pid": 200,
                        "attempt_number": 2,
                        "max_attempts": 2,
                        "claimed_epoch_ms": 100,
                        "deadline_epoch_ms": 500,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = main(["reconcile", "--input", str(inp), "--now-ms", "600"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["plan"]["deadletter"] == ["job-a"]
    assert payload["plan"]["requeue"] == ["job-b"]
    assert payload["plan"]["signals_to_kill"] == ["200:job-a"]
