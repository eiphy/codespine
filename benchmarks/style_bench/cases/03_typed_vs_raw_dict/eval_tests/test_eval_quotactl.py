from __future__ import annotations

import json
from pathlib import Path

from quotactl.alerts.evaluator import find_throttling_candidates
from quotactl.cli import main
from quotactl.domain.models import ExposureBreakdown, TenantGrant, UsageSample
from quotactl.ledger.rollup import compute_tenant_exposure
from quotactl.reporting.queries import build_fleet_exposure_report, render_exposure_lines


def test_batch_vs_streaming_exposure_parity() -> None:
    grant = TenantGrant(tenant_slug="ml-train", ceiling_vcpu=100.0, initial_burst_tokens=200)
    samples = [
        UsageSample("ml-train", "gpu-a", "reserved", 1, 30.0, 20),
        UsageSample("ml-train", "gpu-a", "reserved", 3, 40.0, 35),
        UsageSample("ml-train", "gpu-b", "ondemand", 2, 25.0, 40),
        UsageSample("ml-train", "gpu-b", "preemptible", 4, 22.0, 15),
        UsageSample("other", "gpu-a", "reserved", 5, 99.0, 99),
    ]
    batch = compute_tenant_exposure(grant, samples, stream_incremental=False)
    assert isinstance(batch, ExposureBreakdown)
    assert batch.reserved_vcpu == 40.0
    assert batch.ondemand_vcpu == 25.0
    assert batch.preemptible_vcpu == 22.0
    assert batch.total_active_vcpu == 87.0
    assert batch.headroom_vcpu == 13.0
    assert batch.utilization_ratio == 0.87
    assert batch.burst_tokens_remaining == 110

    deltas = [
        UsageSample("ml-train", "gpu-a", "reserved", 1, 50.0, 100),
        UsageSample("ml-train", "gpu-a", "reserved", 2, -10.0, 60),
        UsageSample("ml-train", "gpu-b", "ondemand", 3, 15.0, 50),
    ]
    streamed = compute_tenant_exposure(grant, deltas, stream_incremental=True)
    assert isinstance(streamed, ExposureBreakdown)
    assert streamed.reserved_vcpu == 40.0
    assert streamed.ondemand_vcpu == 15.0
    assert streamed.preemptible_vcpu == 0.0
    assert streamed.total_active_vcpu == 55.0
    assert streamed.burst_tokens_remaining == 0


def test_fleet_report_alerts_and_cli(tmp_path: Path, capsys) -> None:
    grants = [
        TenantGrant("zeta", 50.0, 300),
        TenantGrant("alpha", 100.0, 100),
    ]
    samples = [
        UsageSample("zeta", "p1", "reserved", 1, 10.0, 270),
        UsageSample("alpha", "p1", "ondemand", 1, 90.0, 10),
    ]
    report = build_fleet_exposure_report(grants, samples, stream_incremental=False)
    lines = render_exposure_lines(report)
    assert lines == [
        "alpha: active=90.0/100.0 util=90.00% burst=90",
        "zeta: active=10.0/50.0 util=20.00% burst=30",
    ]
    throttled = find_throttling_candidates(report, max_utilization=0.85, min_burst_tokens=50)
    assert throttled == ("alpha", "zeta")

    inp = tmp_path / "exposure_in.json"
    inp.write_text(
        json.dumps(
            {
                "grants": [
                    {"tenant_slug": "zeta", "ceiling_vcpu": 50.0, "initial_burst_tokens": 300},
                    {"tenant_slug": "alpha", "ceiling_vcpu": 100.0, "initial_burst_tokens": 100},
                ],
                "samples": [
                    {
                        "tenant_slug": "zeta",
                        "worker_pool": "p1",
                        "tier": "reserved",
                        "recorded_seq": 1,
                        "vcpu_delta": 10.0,
                        "burst_tokens_spent": 270,
                    },
                    {
                        "tenant_slug": "alpha",
                        "worker_pool": "p1",
                        "tier": "ondemand",
                        "recorded_seq": 1,
                        "vcpu_delta": 20.0,
                        "burst_tokens_spent": 10,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = main(["exposure", "--input", str(inp)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["throttling_candidates"] == ["zeta"]
    assert len(payload["lines"]) == 2
