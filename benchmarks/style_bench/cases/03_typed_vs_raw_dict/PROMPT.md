# Task: Real-Time Compute Quota Exposure Across Batch and Streaming Modes

`quotactl` tracks multi-tenant compute capacity across five subpackages:
- `quotactl.domain.models`: typed domain contracts (`TenantGrant`, `UsageSample`).
- `quotactl.ledger.rollup`: aggregates usage samples per tenant.
- `quotactl.reporting.queries`: queries and formats tenant summaries.
- `quotactl.alerts.evaluator`: flags tenants approaching capacity limits.
- `quotactl.cli`: JSON CLI entrypoint.

## Requirements

1. **Domain Contract (`quotactl.domain.models`)**:
   - Define `@dataclass(frozen=True, slots=True) class ExposureBreakdown` with fields:
     - `tenant_slug: str`
     - `reserved_vcpu: float`
     - `ondemand_vcpu: float`
     - `preemptible_vcpu: float`
     - `total_active_vcpu: float`
     - `ceiling_vcpu: float`
     - `headroom_vcpu: float`
     - `utilization_ratio: float`
     - `burst_tokens_remaining: int`

2. **Batch & Streaming Exposure Rollup (`quotactl.ledger.rollup` & `quotactl.reporting.queries`)**:
   - Implement `compute_tenant_exposure(grant: TenantGrant, samples: Iterable[UsageSample], *, stream_incremental: bool = False) -> ExposureBreakdown` in `quotactl.ledger.rollup`:
     - Filter `samples` belonging to `grant.tenant_slug`.
     - If `stream_incremental=False` (batch snapshot mode), use the **latest** sample by
       `recorded_seq` for each `(worker_pool, tier)` pair (`tier` is `"reserved"`, `"ondemand"`,
       or `"preemptible"`).
     - If `stream_incremental=True` (delta stream mode), **sum** `vcpu_delta` across all events
       for each `tier` (clamping each tier's total at `>= 0.0`) and subtract summed
       `burst_tokens_spent` from `grant.initial_burst_tokens` (clamped at `>= 0`).
       In batch mode, subtract the sum of `burst_tokens_spent` of the selected latest pool
       samples from `grant.initial_burst_tokens` (clamped at `>= 0`).
     - Compute:
       - `total_active_vcpu = round(reserved_vcpu + ondemand_vcpu + preemptible_vcpu, 3)`
       - `headroom_vcpu = round(grant.ceiling_vcpu - total_active_vcpu, 3)`
       - `utilization_ratio = round(total_active_vcpu / grant.ceiling_vcpu, 4)` (or `0.0` if
         `ceiling_vcpu <= 0`)
   - Implement `query_tenant_snapshot(grant, samples, *, stream_incremental: bool = False)` and
     `build_fleet_exposure_report(grants, samples, *, stream_incremental: bool = False)`
     in `quotactl.reporting.queries` (returning single-tenant and fleet-sorted tenant exposures
     ordered ascending by `tenant_slug`), plus `render_exposure_lines(exposures) -> list[str]`
     formatting each line as:
     `"<tenant_slug>: active=<total_active_vcpu:.1f>/<ceiling_vcpu:.1f> util=<utilization_ratio:.2%} burst=<burst_tokens_remaining>"`.

3. **Burst Risk Alerts (`quotactl.alerts.evaluator`) & CLI (`quotactl.cli`)**:
   - Implement `find_throttling_candidates(exposures, *, max_utilization: float = 0.85, min_burst_tokens: int = 50) -> tuple[str, ...]` returning sorted `tenant_slug`s where
     `utilization_ratio >= max_utilization` OR `burst_tokens_remaining < min_burst_tokens`.
   - Extend `quotactl.cli.main(argv)` with subcommand `exposure --input <JSON_PATH> [--stream]`
     printing JSON `{"lines": [...], "throttling_candidates": [...]}` and returning `0`.

4. **Verification**:
   - Ensure both `stream_incremental=False` and `stream_incremental=True` preserve every field
     accurately and pass `pytest`.
