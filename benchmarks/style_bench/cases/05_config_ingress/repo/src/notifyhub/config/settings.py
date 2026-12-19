from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HubSettings:
    primary_url: str
    signing_token: str


def load_hub_settings(environ: Mapping[str, str] | None = None) -> HubSettings:
    env = os.environ if environ is None else environ
    primary = env.get("NOTIFYHUB_PRIMARY_URL", "https://hooks.example.invalid/primary").strip()
    token = env.get("NOTIFYHUB_SIGNING_TOKEN", "dev-token").strip()
    if not primary:
        raise ValueError("NOTIFYHUB_PRIMARY_URL cannot be empty")
    return HubSettings(primary_url=primary, signing_token=token)
