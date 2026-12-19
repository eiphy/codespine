from notifyhub.cli import main
from notifyhub.config import load_hub_settings
from notifyhub.transport import build_request_spec


def test_preview_default_settings(capsys) -> None:
    cfg = load_hub_settings({"NOTIFYHUB_PRIMARY_URL": "https://p.example/hook"})
    spec = build_request_spec(cfg, event_id="ev-1", payload={"ok": 1})
    assert spec.url == "https://p.example/hook"
    assert main(["preview", "--event-id", "ev-1"]) == 0
    assert "timeout_ms" in capsys.readouterr().out
