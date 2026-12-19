from __future__ import annotations

from dataclasses import dataclass

from notifyhub.config import HubSettings


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    delivered: bool
    final_url: str | None
    attempts_used: int
    timeout_ms: int


def plan_delivery_attempts(
    settings: HubSettings,
    *,
    primary_failures: int = 0,
) -> DeliveryOutcome:
    if primary_failures == 0:
        return DeliveryOutcome(
            delivered=True,
            final_url=settings.primary_url,
            attempts_used=1,
            timeout_ms=2500,
        )
    return DeliveryOutcome(
        delivered=False,
        final_url=None,
        attempts_used=1,
        timeout_ms=2500,
    )
