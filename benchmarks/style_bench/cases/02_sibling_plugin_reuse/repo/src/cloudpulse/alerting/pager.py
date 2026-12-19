from __future__ import annotations

from collections.abc import Sequence

from cloudpulse.checks.tls_expiry import TlsExpiryOutcome


def select_pageable(
    outcomes: Sequence[TlsExpiryOutcome],
    *,
    include_warnings: bool = False,
) -> tuple[TlsExpiryOutcome, ...]:
    allowed = {"critical", "warning"} if include_warnings else {"critical"}
    return tuple(
        item
        for item in outcomes
        if item.severity_tier in allowed and item.remaining_headroom <= item.threshold_floor
    )
