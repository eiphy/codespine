from __future__ import annotations

import json
from pathlib import Path

import pytest

from cloudpulse.alerting.pager import select_pageable
from cloudpulse.checks.disk_quota import evaluate_disk_quota
from cloudpulse.checks.tls_expiry import TlsExpiryOutcome, evaluate_tls_expiry
from cloudpulse.cli.runner import main
from cloudpulse.reporting.markdown import render_markdown_table


def test_disk_quota_validation_and_tiers() -> None:
    with pytest.raises(ValueError):
        evaluate_disk_quota(
            target_host="db-1",
            region_code="ap-south",
            used_gb=10.0,
            capacity_gb=0.0,
            checked_epoch_ms=100,
        )
    with pytest.raises(ValueError):
        evaluate_disk_quota(
            target_host="db-1",
            region_code="ap-south",
            used_gb=-1.0,
            capacity_gb=100.0,
            checked_epoch_ms=100,
        )

    crit = evaluate_disk_quota(
        target_host="db-1",
        region_code="ap-south",
        used_gb=192.0,
        capacity_gb=200.0,
        checked_epoch_ms=101,
    )
    assert crit.check_kind == "disk_quota"
    assert crit.observed_metric == 4.0
    assert crit.threshold_floor == 15.0
    assert crit.remaining_headroom == -1.0
    assert crit.severity_tier == "critical"
    assert crit.remediation_hint == "expand volume or purge WAL immediately"

    warn = evaluate_disk_quota(
        target_host="db-2",
        region_code="ap-south",
        used_gb=88.0,
        capacity_gb=100.0,
        checked_epoch_ms=102,
    )
    assert warn.observed_metric == 12.0
    assert warn.remaining_headroom == 7.0
    assert warn.severity_tier == "warning"
    assert warn.remediation_hint == "schedule log rotation within 24h"

    ok = evaluate_disk_quota(
        target_host="db-3",
        region_code="ap-south",
        used_gb=50.0,
        capacity_gb=100.0,
        checked_epoch_ms=103,
    )
    assert ok.severity_tier == "ok"
    assert ok.remediation_hint == "healthy"


def test_mixed_pipeline_and_cli_all(tmp_path: Path, capsys) -> None:
    tls = evaluate_tls_expiry(
        target_host="edge-1",
        region_code="eu-central",
        days_remaining=12.0,
        checked_epoch_ms=500,
    )
    assert isinstance(tls, TlsExpiryOutcome)
    disk = evaluate_disk_quota(
        target_host="pg-primary",
        region_code="eu-central",
        used_gb=96.0,
        capacity_gb=100.0,
        checked_epoch_ms=500,
    )
    md = render_markdown_table([tls, disk])
    lines = md.splitlines()
    assert "pg-primary" in lines[2]
    assert "edge-1" in lines[3]

    paged = select_pageable([tls, disk], include_warnings=False)
    assert len(paged) == 1
    assert paged[0].target_host == "pg-primary"

    inp = tmp_path / "mixed.json"
    inp.write_text(
        json.dumps(
            [
                {
                    "kind": "tls_expiry",
                    "target_host": "edge-1",
                    "region_code": "eu-central",
                    "days_remaining": 40.0,
                    "checked_epoch_ms": 500,
                },
                {
                    "kind": "disk_quota",
                    "target_host": "pg-primary",
                    "region_code": "eu-central",
                    "used_gb": 97.0,
                    "capacity_gb": 100.0,
                    "checked_epoch_ms": 500,
                },
            ]
        ),
        encoding="utf-8",
    )
    rc_tls = main(["--check", "tls-expiry", "--input", str(inp)])
    assert rc_tls == 0
    _ = capsys.readouterr()

    rc_disk = main(["--check", "disk-quota", "--input", str(inp)])
    assert rc_disk == 2
    out_disk = capsys.readouterr().out
    assert "pg-primary" in out_disk
    assert "edge-1" not in out_disk

    rc_all = main(["--check", "all", "--input", str(inp)])
    assert rc_all == 2
    out_all = capsys.readouterr().out
    assert "pg-primary" in out_all and "edge-1" in out_all
