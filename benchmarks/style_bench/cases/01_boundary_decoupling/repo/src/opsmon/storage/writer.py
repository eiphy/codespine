from __future__ import annotations

import sqlite3
from pathlib import Path

from opsmon.collector import ProbeSample
from opsmon.storage._sqlite_store import (
    AlertSummaryRow,
    NodeHealthRow,
    _ensure_schema,
    _insert_snapshot,
)


def init_state_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        _ensure_schema(conn)
        conn.commit()


def record_cluster_snapshot(
    db_path: Path,
    *,
    captured_epoch: int,
    samples: tuple[ProbeSample, ...],
    unacked_codes: tuple[str, ...] = (),
    acked_codes: tuple[str, ...] = (),
) -> int:
    nodes = tuple(
        NodeHealthRow(
            node_id=s.node_id,
            cpu_pct=s.cpu_pct,
            mem_pct=s.mem_pct,
            reachable=s.reachable,
        )
        for s in samples
    )
    alerts = tuple(
        [AlertSummaryRow(code=c, severity="warn", acknowledged=False) for c in unacked_codes]
        + [AlertSummaryRow(code=c, severity="info", acknowledged=True) for c in acked_codes]
    )
    return _insert_snapshot(
        db_path,
        captured_epoch=captured_epoch,
        nodes=nodes,
        alerts=alerts,
    )
