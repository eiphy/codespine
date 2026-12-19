from __future__ import annotations

from notifyhub.config import HubSettings


def select_target_url(settings: HubSettings, *, primary_healthy: bool = True) -> str:
    if not primary_healthy:
        raise RuntimeError("no fallback endpoint configured")
    return settings.primary_url
