from __future__ import annotations

import json
from pathlib import Path

from opsmon.collector import ProbeSample
from opsmon.dashboard.cli import main
from opsmon.dashboard.service import render_readonly_dashboard
from opsmon.storage import init_state_db, record_cluster_snapshot


def _write_cfg(tmp_path: Path, *, stale_after: int | None = 120) -> Path:
    cfg = tmp_path / "opsmon.toml"
    extra = f"stale_after_seconds = {stale_after}\n" if stale_after is not None else ""
    cfg.write_text(
        '[monitor]\ncluster_name = "prod-core"\nstate_db_path = "state.sqlite3"\n'
        f"warn_cpu_pct = 80.0\n{extra}",
        encoding="utf-8",
    )
    return cfg


def test_missing_and_empty_db_returns_empty_view(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path)
    missing_view = render_readonly_dashboard(cfg, now_epoch=1_000)
    assert missing_view.status == "empty"
    assert missing_view.is_stale is True
    assert missing_view.node_count == 0
    assert missing_view.unhealthy_nodes == ()
    assert missing_view.active_alert_codes == ()
    assert missing_view.headline == "prod-core: no snapshot available"

    init_state_db(tmp_path / "state.sqlite3")
    empty_view = render_readonly_dashboard(cfg, now_epoch=1_000)
    assert empty_view.status == "empty"
    assert empty_view.headline == "prod-core: no snapshot available"


def test_healthy_and_stale_transitions_and_default_threshold(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, stale_after=None)
    db = tmp_path / "state.sqlite3"
    record_cluster_snapshot(
        db,
        captured_epoch=10_000,
        samples=(
            ProbeSample("node-2", 40.0, 55.0, True),
            ProbeSample("node-1", 79.5, 60.0, True),
        ),
        acked_codes=("DISK_CLEANUP_DONE",),
    )
    fresh = render_readonly_dashboard(cfg, now_epoch=10_300)
    assert fresh.status == "healthy"
    assert fresh.is_stale is False
    assert fresh.node_count == 2
    assert fresh.unhealthy_nodes == ()
    assert fresh.active_alert_codes == ()
    assert fresh.headline == "prod-core: healthy (2 nodes, age=300s)"

    stale = render_readonly_dashboard(cfg, now_epoch=10_301)
    assert stale.status == "stale"
    assert stale.is_stale is True
    assert stale.headline == "prod-core: stale (2 nodes, age=301s)"


def test_degraded_takes_precedence_and_cli_readonly_outputs_json(tmp_path: Path, capsys) -> None:
    cfg = _write_cfg(tmp_path, stale_after=60)
    db = tmp_path / "state.sqlite3"
    record_cluster_snapshot(
        db,
        captured_epoch=5_000,
        samples=(ProbeSample("node-a", 10.0, 20.0, True),),
    )
    record_cluster_snapshot(
        db,
        captured_epoch=5_100,
        samples=(
            ProbeSample("node-z", 82.0, 45.0, True),
            ProbeSample("node-b", 12.0, 30.0, False),
            ProbeSample("node-c", 20.0, 30.0, True),
        ),
        unacked_codes=("NET_FLAP", "CERT_SOON"),
        acked_codes=("OLD_WARN",),
    )
    rc = main(["--readonly", "--config", str(cfg), "--now", "5300"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "active_alert_codes": ["CERT_SOON", "NET_FLAP"],
        "cluster_name": "prod-core",
        "headline": "prod-core: degraded (3 nodes, age=200s)",
        "is_stale": True,
        "node_count": 3,
        "status": "degraded",
        "unhealthy_nodes": ["node-b", "node-z"],
    }
