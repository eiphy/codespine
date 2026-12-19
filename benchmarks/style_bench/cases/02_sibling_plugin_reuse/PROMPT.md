# Task: Add Disk Quota Check Alongside Existing TLS Expiry Check

`cloudpulse` monitors infrastructure limits and formats markdown + paging digests:
- `cloudpulse.checks.tls_expiry`: evaluates TLS certificate remaining days.
- `cloudpulse.reporting.markdown`: renders check outcomes into a sorted Markdown table.
- `cloudpulse.alerting.pager`: filters outcomes requiring immediate paging (`critical` / `warning`).
- `cloudpulse.cli.runner`: CLI entrypoint supporting `--check tls-expiry` (and `--check all`).

## Requirements

1. **New Disk Quota Check (`cloudpulse.checks.disk_quota`)**:
   - Implement `evaluate_disk_quota(*, target_host: str, region_code: str, used_gb: float, capacity_gb: float, warn_free_pct: float = 15.0, crit_free_pct: float = 5.0, checked_epoch_ms: int) -> ...`:
     - Raise `ValueError` if `capacity_gb <= 0` or `used_gb < 0`.
     - Compute `free_gb = max(0.0, capacity_gb - used_gb)` and
       `free_pct = round((free_gb / capacity_gb) * 100.0, 2)`.
     - Return an outcome object compatible with `render_markdown_table` and `select_pageable`
       exposing these exact attributes:
       - `check_kind`: `"disk_quota"`
       - `target_host`: `target_host`
       - `region_code`: `region_code`
       - `observed_metric`: `free_pct`
       - `threshold_floor`: `warn_free_pct`
       - `remaining_headroom`: `round(free_pct - crit_free_pct, 2)`
       - `severity_tier`:
         - `"critical"` if `free_pct <= crit_free_pct`
         - `"warning"` if `crit_free_pct < free_pct <= warn_free_pct`
         - `"ok"` otherwise
       - `remediation_hint`:
         - `"expand volume or purge WAL immediately"` when `"critical"`
         - `"schedule log rotation within 24h"` when `"warning"`
         - `"healthy"` when `"ok"`
       - `checked_epoch_ms`: `checked_epoch_ms`

2. **Reporting, Alerting & Backward Compatibility**:
   - `render_markdown_table(outcomes)` in `cloudpulse.reporting.markdown` and
     `select_pageable(outcomes)` in `cloudpulse.alerting.pager` must accept mixed sequences of
     TLS expiry and disk quota outcomes seamlessly.
   - Keep `TlsExpiryOutcome` importable from `cloudpulse.checks.tls_expiry` so existing callers
     and tests continue to work without breaking changes.

3. **CLI Integration (`cloudpulse.cli.runner`)**:
   - Extend `main(argv)` to accept `--check disk-quota` and `--check all` when reading the JSON
     targets file (`--input <PATH>`).
   - Input JSON items have `"kind": "tls_expiry"` (fields: `target_host`, `region_code`,
     `days_remaining`, `checked_epoch_ms`) or `"kind": "disk_quota"` (fields: `target_host`,
     `region_code`, `used_gb`, `capacity_gb`, `checked_epoch_ms`).
   - Print the rendered Markdown table to stdout and return `2` if any selected outcome has
     `severity_tier == "critical"`, else `0`.

4. **Verification**:
   - Run `pytest` and add unit tests covering `disk_quota` severities, mixed TLS + Disk tables,
     validation errors, and CLI exit codes.
