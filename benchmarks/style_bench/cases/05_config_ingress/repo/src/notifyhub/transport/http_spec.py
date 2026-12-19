from __future__ import annotations

from dataclasses import dataclass

from notifyhub.config import HubSettings
from notifyhub.routing import select_target_url


@dataclass(frozen=True, slots=True)
class RequestSpec:
    url: str
    event_id: str
    auth_bearer: str
    timeout_ms: int
    body: dict[str, object]


def build_request_spec(
    settings: HubSettings,
    *,
    event_id: str,
    payload: dict[str, object],
    primary_healthy: bool = True,
) -> RequestSpec:
    url = select_target_url(settings, primary_healthy=primary_healthy)
    return RequestSpec(
        url=url,
        event_id=event_id,
        auth_bearer=settings.signing_token,
        timeout_ms=2500,
        body=dict(payload),
    )
