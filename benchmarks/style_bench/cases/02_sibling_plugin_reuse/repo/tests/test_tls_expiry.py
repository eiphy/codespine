import json
from pathlib import Path

from cloudpulse.checks.tls_expiry import TlsExpiryOutcome, evaluate_tls_expiry
from cloudpulse.cli.runner import main


def test_tls_check_and_cli(tmp_path: Path, capsys) -> None:
    res = evaluate_tls_expiry(
        target_host="api.example.com",
        region_code="us-east",
        days_remaining=5.0,
        checked_epoch_ms=1000,
    )
    assert isinstance(res, TlsExpiryOutcome)
    assert res.severity_tier == "critical"

    inp = tmp_path / "targets.json"
    inp.write_text(
        json.dumps(
            [
                {
                    "kind": "tls_expiry",
                    "target_host": "api.example.com",
                    "region_code": "us-east",
                    "days_remaining": 30.0,
                    "checked_epoch_ms": 1000,
                }
            ]
        ),
        encoding="utf-8",
    )
    assert main(["--check", "tls-expiry", "--input", str(inp)]) == 0
    assert "api.example.com" in capsys.readouterr().out
