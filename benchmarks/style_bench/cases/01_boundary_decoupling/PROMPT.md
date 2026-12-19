# Task: Decouple `DashboardService` for Read-Only SQLite Snapshot Rendering

`opsmon` is a small operations-monitoring package with four subpackages:
- `opsmon.config`: loads `opsmon.toml` into typed `MonitorSettings`.
- `opsmon.collector`: polls live node probes (used by active collection mode).
- `opsmon.storage`: persists and reads SQLite health snapshots (`state.sqlite3`).
- `opsmon.dashboard`: builds `DashboardView` summaries and exposes the CLI.

Currently `DashboardService` only supports live polling via `LiveProbeCollector`. We need a
decoupled **read-only snapshot mode** so dashboard consumers can render views purely from the
SQLite state database configured in `opsmon.toml`, without importing or calling `LiveProbeCollector`.

## Requirements

1. **Configuration (`opsmon.toml`)**:
   - `opsmon.toml` may specify `stale_after_seconds` (integer, default `300`) under `[monitor]`
     in addition to existing `cluster_name`, `state_db_path`, and `warn_cpu_pct`.
   - Ensure configuration loading remains cleanly handled and backward compatible when
     `stale_after_seconds` is omitted.

2. **Read-Only Snapshot Dashboard (`opsmon.dashboard.service`)**:
   - Implement `render_readonly_dashboard(config_path: Path, *, now_epoch: int) -> DashboardView`:
     - Load settings from `config_path`.
     - Read the latest persisted snapshot from `state_db_path` (SQLite database already
       populated by `opsmon.storage`).
     - If the database file does not exist or contains no snapshots, return a `DashboardView`
       with `status="empty"`, `is_stale=True`, `node_count=0`, `unhealthy_nodes=()`,
       `active_alert_codes=()`, and `headline="<cluster_name>: no snapshot available"`.
     - Otherwise compute `age_seconds = max(0, now_epoch - captured_epoch)` and
       `is_stale = age_seconds > stale_after_seconds`.
     - Identify unhealthy nodes: any node whose `reachable` is `False` OR whose
       `cpu_pct >= warn_cpu_pct`, sorted ascending by `node_id`.
     - Collect `active_alert_codes`: tuple of `code` strings from snapshot alerts whose
       `acknowledged` is `False`, sorted ascending.
     - Set `status`:
       - `"degraded"` if `unhealthy_nodes` is non-empty or `active_alert_codes` is non-empty;
       - `"stale"` if healthy/no unacked alerts but `is_stale` is `True`;
       - `"healthy"` otherwise.
     - Format `headline` as
       `"<cluster_name>: <status> (<node_count> nodes, age=<age_seconds>s)"`.

3. **CLI Integration (`opsmon.dashboard.cli`)**:
   - Extend `main(argv: Sequence[str] | None = None) -> int` to support
     `--readonly --config <PATH> --now <EPOCH_SECONDS>` (printing JSON serialized from
     `DashboardView.to_dict()` to stdout and returning `0`).
   - Keep existing `--live --config <PATH>` behavior working unchanged.

4. **Verification**:
   - Run `pytest` on `tests/` and add unit tests covering `healthy`, `stale`, `degraded`,
     and `empty` snapshot states as well as CLI `--readonly` JSON output.
