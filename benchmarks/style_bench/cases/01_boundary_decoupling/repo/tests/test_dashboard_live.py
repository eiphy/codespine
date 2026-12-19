from pathlib import Path

from opsmon.collector import ProbeSample
from opsmon.dashboard.cli import main
from opsmon.storage import record_cluster_snapshot


def test_live_cli_and_snapshot_writer(tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "opsmon.toml"
    db = tmp_path / "state.sqlite3"
    cfg.write_text(
        '[monitor]\ncluster_name = "eu-west-1"\nstate_db_path = "state.sqlite3"\nwarn_cpu_pct = 80.0\n',
        encoding="utf-8",
    )
    snap_id = record_cluster_snapshot(
        db,
        captured_epoch=1_700_000_000,
        samples=(ProbeSample("node-1", 35.0, 50.0, True),),
    )
    assert snap_id >= 1
    rc = main(["--live", "--config", str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"cluster_name": "eu-west-1"' in out
