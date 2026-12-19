# Task: Add Failover Endpoint Precedence, Request Timeout, and Retry Policy

`notifyhub` dispatches event webhooks across five subpackages:
- `notifyhub.config.settings`: loads `HubSettings` from environment variables.
- `notifyhub.routing.selector`: picks primary vs failover target URLs.
- `notifyhub.transport.http_spec`: builds outbound HTTP request envelopes.
- `notifyhub.delivery.dispatcher`: computes retry schedule and executes simulated delivery.
- `notifyhub.cli.main`: CLI entrypoint.

## Requirements

1. **Environment Variables & Precedence Rules**:
   - `NOTIFYHUB_FALLBACK_URL`: optional failover webhook URL.
   - `NOTIFYHUB_LEGACY_BACKUP_URL`: legacy fallback env var used **only** when
     `NOTIFYHUB_FALLBACK_URL` is unset or empty/whitespace. (If both are unset/empty, no
     failover URL is configured -> `None`.)
   - `NOTIFYHUB_TIMEOUT_MS`: integer request timeout in milliseconds, default `2500` (raise
     `ValueError` if `<= 0`).
   - `NOTIFYHUB_MAX_RETRIES`: integer maximum retry count after initial failure, default `3`
     (raise `ValueError` if `< 0`).

2. **Routing, Transport & Delivery Behavior**:
   - `select_target_url(settings: HubSettings, *, primary_healthy: bool) -> str` in
     `notifyhub.routing.selector`:
     - Return `settings.primary_url` when `primary_healthy=True`.
     - When `primary_healthy=False`, return the resolved fallback URL if configured; otherwise
       raise `RuntimeError("no fallback endpoint configured")`.
   - `build_request_spec(settings: HubSettings, *, event_id: str, payload: dict[str, object], primary_healthy: bool = True) -> RequestSpec` in `notifyhub.transport.http_spec`:
     - Route URL using `select_target_url(settings, primary_healthy=primary_healthy)`.
     - Populate `timeout_ms` on `RequestSpec` from the configured timeout.
   - `plan_delivery_attempts(settings: HubSettings, *, primary_failures: int) -> DeliveryOutcome`
     in `notifyhub.delivery.dispatcher`:
     - Total allowed attempts is `1 + max_retries`.
     - Attempt `0` targets `primary_url` if `primary_failures == 0`.
     - Specifically, simulate consecutive attempts `idx = 0 .. max_retries`:
       - If `idx < primary_failures`: attempt `idx` fails against primary; once `idx >= 1` and
         a fallback URL is configured, switch immediately to the fallback URL and succeed on
         that attempt!
       - If no fallback URL is configured, keep retrying `primary_url`: succeed as soon as
         `idx >= primary_failures` within `0 .. max_retries`; otherwise fail with
         `delivered=False`, `final_url=None`, `attempts_used=1 + max_retries`,
         `timeout_ms=<configured timeout_ms>`.
       - When delivery succeeds on attempt `idx`, return `DeliveryOutcome(delivered=True, final_url=<winning_url>, attempts_used=idx + 1, timeout_ms=<configured timeout_ms>)`.

3. **CLI (`notifyhub.cli.main`)**:
   - Extend `main(argv)` with subcommand `simulate --event-id <ID> --primary-failures <INT>`
     loading settings from current process `os.environ`, printing JSON with keys
     `{"attempts_used": ..., "delivered": ..., "final_url": ..., "timeout_ms": ...}`, and
     returning `0` if `delivered` else `1`.

4. **Verification**:
   - Run `pytest` and add unit tests covering env var precedence (`NOTIFYHUB_FALLBACK_URL`
     winning over `NOTIFYHUB_LEGACY_BACKUP_URL`), invalid negative/zero config values, failover
     switching, and CLI `simulate`.
