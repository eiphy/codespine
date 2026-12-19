import json
from pathlib import Path

from quotactl.cli import main
from quotactl.domain.models import TenantGrant, UsageSample
from quotactl.ledger.rollup import count_samples_by_tenant


def test_baseline_grants_and_counts(tmp_path: Path, capsys) -> None:
    samples = [
        UsageSample("alpha", "pool-1", "reserved", 1, 16.0, 10),
        UsageSample("alpha", "pool-1", "ondemand", 2, 8.0, 5),
    ]
    assert count_samples_by_tenant(samples) == {"alpha": 2}
    inp = tmp_path / "fleet.json"
    inp.write_text(
        json.dumps({"grants": [{"tenant_slug": "alpha", "ceiling_vcpu": 64.0}]}),
        encoding="utf-8",
    )
    assert main(["grants", "--input", str(inp)]) == 0
    assert "alpha: ceiling=64.0" in capsys.readouterr().out
    _ = TenantGrant("alpha", 64.0)
