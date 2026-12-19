import json
from pathlib import Path

from taskflow.cli import main
from taskflow.queue import claim_next_lease


def test_claim_and_describe_cli(tmp_path: Path, capsys) -> None:
    lease = claim_next_lease(
        lease_token="lease-01",
        queue_lane="high",
        worker_host="worker-a",
        payload_digest="sha256:abc",
        runner_pid=4100,
        now_epoch_ms=10_000,
    )
    inp = tmp_path / "leases.json"
    inp.write_text(
        json.dumps(
            {
                "leases": [
                    {
                        "lease_token": lease.lease_token,
                        "queue_lane": lease.queue_lane,
                        "worker_host": lease.worker_host,
                        "payload_digest": lease.payload_digest,
                        "runner_pid": lease.runner_pid,
                        "attempt_number": lease.attempt_number,
                        "max_attempts": lease.max_attempts,
                        "claimed_epoch_ms": lease.claimed_epoch_ms,
                        "deadline_epoch_ms": lease.deadline_epoch_ms,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert main(["describe", "--input", str(inp)]) == 0
    assert "lease-01" in capsys.readouterr().out
