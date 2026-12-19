from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class NodeHealthRow:
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool


@dataclass(frozen=True, slots=True)
class AlertSummaryRow:
    code: str
    severity: str
    acknowledged: bool


@dataclass(frozen=True, slots=True)
class ClusterSnapshot:
    snapshot_id: int
    captured_epoch: int
    nodes: tuple[NodeHealthRow, ...]
    alerts: tuple[AlertSummaryRow, ...]


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cluster_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_epoch INTEGER NOT NULL,
    nodes_json TEXT NOT NULL,
    alerts_json TEXT NOT NULL
);
"""


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SQL)


def _insert_snapshot(
    db_path: Path,
    *,
    captured_epoch: int,
    nodes: tuple[NodeHealthRow, ...],
    alerts: tuple[AlertSummaryRow, ...],
) -> int:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    nodes_payload = [
        {
            "node_id": n.node_id,
            "cpu_pct": n.cpu_pct,
            "mem_pct": n.mem_pct,
            "reachable": n.reachable,
        }
        for n in nodes
    ]
    alerts_payload = [
        {
            "code": a.code,
            "severity": a.severity,
            "acknowledged": a.acknowledged,
        }
        for a in alerts
    ]
    with sqlite3.connect(db_path) as conn:
        _ensure_schema(conn)
        cur = conn.execute(
            "INSERT INTO cluster_snapshots (captured_epoch, nodes_json, alerts_json) "
            "VALUES (?, ?, ?)",
            (captured_epoch, json.dumps(nodes_payload), json.dumps(alerts_payload)),
        )
        conn.commit()
        return int(cur.lastrowid or 0)


def _load_latest_snapshot(db_path: Path) -> ClusterSnapshot | None:
    if not db_path.is_file():
        return None
    with sqlite3.connect(db_path) as conn:
        _ensure_schema(conn)
        row = conn.execute(
            "SELECT snapshot_id, captured_epoch, nodes_json, alerts_json "
            "FROM cluster_snapshots ORDER BY captured_epoch DESC, snapshot_id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    raw_nodes = json.loads(str(row[2]))
    raw_alerts = json.loads(str(row[3]))
    nodes = tuple(
        NodeHealthRow(
            node_id=str(item["node_id"]),
            cpu_pct=float(item["cpu_pct"]),
            mem_pct=float(item["mem_pct"]),
            reachable=bool(item["reachable"]),
        )
        for item in raw_nodes
    )
    alerts = tuple(
        AlertSummaryRow(
            code=str(item["code"]),
            severity=str(item["severity"]),
            acknowledged=bool(item["acknowledged"]),
        )
        for item in raw_alerts
    )
    return ClusterSnapshot(
        snapshot_id=int(row[0]),
        captured_epoch=int(row[1]),
        nodes=nodes,
        alerts=alerts,
    )
