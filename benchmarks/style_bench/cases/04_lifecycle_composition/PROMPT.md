# Task: Add Detached Slot Watcher and Stalled Lease Recovery

`taskflow` coordinates background worker leases across six subpackages:
- `taskflow.contracts`: defines `ClaimedLease` (the core immutable lease contract shared by
  queue, runner, audit, and CLI).
- `taskflow.queue`: claims leases from in-memory or JSON queue snapshots.
- `taskflow.runner`: launches worker turns and formats runner heartbeats.
- `taskflow.watcher`: (currently stubbed) inspects running/stalled leases against active PIDs.
- `taskflow.audit`: formats structured audit lines for lease lifecycle transitions.
- `taskflow.cli`: CLI entrypoint.

## Requirements

1. **Lease Watcher Inspection (`taskflow.watcher.reconciler`)**:
   - Implement `inspect_claimed_lease(lease: ClaimedLease, *, live_pids: set[int], now_epoch_ms: int)`:
     - Determine `pid_alive = lease.runner_pid in live_pids`.
     - Determine `deadline_expired = now_epoch_ms > lease.deadline_epoch_ms`.
     - Classify `recommended_action`:
       - `"keep_running"` if `pid_alive` and not `deadline_expired`;
       - `"terminate_and_requeue"` if `pid_alive` and `deadline_expired`
         AND `lease.attempt_number < lease.max_attempts`;
       - `"terminate_and_deadletter"` if `pid_alive` and `deadline_expired`
         AND `lease.attempt_number >= lease.max_attempts`;
       - `"requeue_orphan"` if not `pid_alive` and `lease.attempt_number < lease.max_attempts`;
       - `"deadletter_orphan"` if not `pid_alive` and `lease.attempt_number >= lease.max_attempts`.
     - Return a typed inspection object accepted by `plan_recovery_batch` and
       `format_reconciliation_audit`.

2. **Batch Recovery & Audit Integration (`taskflow.runner.recovery` & `taskflow.audit.ledger`)**:
   - Implement `plan_recovery_batch(inspections) -> dict[str, list[str]]` in
     `taskflow.runner.recovery` grouping `lease_token`s (sorted ascending within each bucket)
     under keys `"keep_running"`, `"requeue"`, `"deadletter"`, and `"signals_to_kill"`
     (`"signals_to_kill"` lists sorted `f"{runner_pid}:{lease_token}"` for every inspection whose
     action starts with `"terminate_"`).
   - Implement `format_reconciliation_audit(inspections) -> list[str]` in
     `taskflow.audit.ledger` returning lines sorted by `lease_token` in exact format:
     `"<lease_token> lane=<queue_lane> host=<worker_host> attempt=<attempt_number>/<max_attempts> alive=<pid_alive> action=<recommended_action>"`
     (where `<pid_alive>` is lowercase `"true"` or `"false"`).

3. **CLI Subcommand (`taskflow.cli`)**:
   - Extend `main(argv)` with subcommand `reconcile --input <JSON_PATH> --now-ms <INT>`:
     - Input JSON has `"live_pids": [int, ...]` and `"leases": [{ClaimedLease fields...}, ...]`.
     - Print JSON `{"audit": [...], "plan": {...}}` sorted by keys and return `0`.

4. **Verification**:
   - Run `pytest` and add unit tests covering all five `recommended_action` branches and CLI
     `reconcile` output.
