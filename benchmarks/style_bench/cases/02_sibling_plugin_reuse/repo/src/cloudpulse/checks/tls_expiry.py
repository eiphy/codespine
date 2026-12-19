from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TlsExpiryOutcome:
    check_kind: str
    target_host: str
    region_code: str
    observed_metric: float
    threshold_floor: float
    remaining_headroom: float
    severity_tier: str
    remediation_hint: str
    checked_epoch_ms: int


def evaluate_tls_expiry(
    *,
    target_host: str,
    region_code: str,
    days_remaining: float,
    warn_days: float = 21.0,
    crit_days: float = 7.0,
    checked_epoch_ms: int,
) -> TlsExpiryOutcome:
    if days_remaining <= crit_days:
        tier = "critical"
        hint = "rotate certificate immediately"
    elif days_remaining <= warn_days:
        tier = "warning"
        hint = "queue ACME renewal within 48h"
    else:
        tier = "ok"
        hint = "healthy"
    return TlsExpiryOutcome(
        check_kind="tls_expiry",
        target_host=target_host,
        region_code=region_code,
        observed_metric=round(days_remaining, 2),
        threshold_floor=warn_days,
        remaining_headroom=round(days_remaining - crit_days, 2),
        severity_tier=tier,
        remediation_hint=hint,
        checked_epoch_ms=checked_epoch_ms,
    )
