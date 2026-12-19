from __future__ import annotations

import json

import pytest

from notifyhub.cli import main
from notifyhub.config import load_hub_settings
from notifyhub.delivery import plan_delivery_attempts
from notifyhub.routing import select_target_url
from notifyhub.transport import build_request_spec


def test_precedence_and_validation() -> None:
    both = load_hub_settings(
        {
            "NOTIFYHUB_PRIMARY_URL": "https://primary.test/hook",
            "NOTIFYHUB_FALLBACK_URL": "https://modern-fallback.test/hook",
            "NOTIFYHUB_LEGACY_BACKUP_URL": "https://legacy-fallback.test/hook",
            "NOTIFYHUB_TIMEOUT_MS": "4200",
            "NOTIFYHUB_MAX_RETRIES": "4",
        }
    )
    assert select_target_url(both, primary_healthy=False) == "https://modern-fallback.test/hook"
    spec = build_request_spec(both, event_id="e1", payload={}, primary_healthy=False)
    assert spec.url == "https://modern-fallback.test/hook"
    assert spec.timeout_ms == 4200

    legacy_only = load_hub_settings(
        {
            "NOTIFYHUB_PRIMARY_URL": "https://primary.test/hook",
            "NOTIFYHUB_FALLBACK_URL": "   ",
            "NOTIFYHUB_LEGACY_BACKUP_URL": "https://legacy-fallback.test/hook",
        }
    )
    assert (
        select_target_url(legacy_only, primary_healthy=False)
        == "https://legacy-fallback.test/hook"
    )

    with pytest.raises(ValueError):
        load_hub_settings({"NOTIFYHUB_TIMEOUT_MS": "0"})
    with pytest.raises(ValueError):
        load_hub_settings({"NOTIFYHUB_MAX_RETRIES": "-1"})


def test_delivery_failover_retry_and_cli(monkeypatch, capsys) -> None:
    no_fb = load_hub_settings(
        {
            "NOTIFYHUB_PRIMARY_URL": "https://primary.test/hook",
            "NOTIFYHUB_MAX_RETRIES": "2",
            "NOTIFYHUB_TIMEOUT_MS": "1800",
        }
    )
    with pytest.raises(RuntimeError):
        select_target_url(no_fb, primary_healthy=False)

    recovered = plan_delivery_attempts(no_fb, primary_failures=2)
    assert recovered.delivered is True
    assert recovered.final_url == "https://primary.test/hook"
    assert recovered.attempts_used == 3
    assert recovered.timeout_ms == 1800

    exhausted = plan_delivery_attempts(no_fb, primary_failures=3)
    assert exhausted.delivered is False
    assert exhausted.final_url is None
    assert exhausted.attempts_used == 3

    monkeypatch.setenv("NOTIFYHUB_PRIMARY_URL", "https://primary.test/hook")
    monkeypatch.setenv("NOTIFYHUB_FALLBACK_URL", "https://fb.test/hook")
    monkeypatch.setenv("NOTIFYHUB_LEGACY_BACKUP_URL", "https://wrong.test/hook")
    monkeypatch.setenv("NOTIFYHUB_TIMEOUT_MS", "3100")
    monkeypatch.setenv("NOTIFYHUB_MAX_RETRIES", "2")

    rc = main(["simulate", "--event-id", "ev-9", "--primary-failures", "2"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "attempts_used": 2,
        "delivered": True,
        "final_url": "https://fb.test/hook",
        "timeout_ms": 3100,
    }
