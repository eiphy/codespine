"""Focused precision tests for renames, data/behavior roles, zombies, imports, parallels."""

from __future__ import annotations

from pathlib import Path

from codespine.ir.report import AnalysisReport, DataConcept
from codespine.parsers import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    root = base / "repo"
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _report(tmp_path: Path, files: dict[str, str]) -> AnalysisReport:
    _, report = analyze_paths([_write_tree(tmp_path, files)], AnalyzeOptions(min_modules=1))
    return report


def _by_shell(report: AnalysisReport, name: str) -> DataConcept | None:
    return next(
        (c for c in report.concepts if any(sh.name == name for sh in c.shells)),
        None,
    )


def test_a2_table_column_aliases_and_renames_emit_no_rename_facts(tmp_path: Path) -> None:
    sample = tmp_path / "frames.py"
    sample.write_text(
        """
from polars import col

def transform(df):
    added = df.with_columns(col("close").alias("close_ma"))
    copied = df.select(col("ts"), col("ts").alias("ts_copy"))
    temp = df.select(col("__tmp").alias("value"), col("raw").alias("__scratch"))
    selected = df.select(col("px").alias("price"), "qty")
    renamed = selected.rename({"px": "price"})
    return added, copied, temp, renamed
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="frames", package_id="frames")
    assert err is None and mod is not None
    renames = [(r.old_key, r.new_key) for fn in mod.functions for r in fn.renames]
    assert renames == []
    table_keys = {
        k
        for fn in mod.functions
        for ka in fn.key_accesses
        if ka.carrier_kind == "table"
        for k in ka.keys
    }
    assert {"close", "ts", "px", "qty"} <= table_keys


def test_a3a_data_requires_marker_or_pure_fields(tmp_path: Path) -> None:
    sample = tmp_path / "roles.py"
    sample.write_text(
        """
import attr
import msgspec
from attrs import define, frozen

class Account:
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.balance = 0

    def deposit(self, amount: int) -> None:
        self.balance += amount

class IndexingMixin:
    def iloc(self) -> int:
        return 0

class PlainSnapshot:
    def __init__(self, owner: str, balance: int) -> None:
        self.owner = owner
        self.balance = balance

    @property
    def label(self) -> str:
        return self.owner

    def _check(self) -> bool:
        return self.balance >= 0

    def to_dict(self) -> dict:
        return {"owner": self.owner}

@define
class AttrsPoint:
    x: int
    y: int

@frozen
class AttrsFrozen:
    x: int

@attr.s
class OldAttrs:
    x = attr.ib()

class WireEvent(msgspec.Struct):
    kind: str
    payload: str
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="roles", package_id="roles")
    assert err is None and mod is not None
    by_name = {t.name: t for t in mod.types}
    # False positives gone: unmarked classes with public behavior methods are behavior.
    assert by_name["Account"].role == "behavior"
    assert by_name["IndexingMixin"].role == "behavior"
    # True positives kept: pure-field classes and attrs/msgspec markers are data records.
    assert by_name["PlainSnapshot"].role == "data"
    assert by_name["PlainSnapshot"].kind == "class"
    for name in ("AttrsPoint", "AttrsFrozen", "OldAttrs", "WireEvent"):
        assert by_name[name].kind == "record", name
        assert by_name[name].role == "data", name


def test_a3a_unmarked_subclass_of_behavior_base_is_behavior(tmp_path: Path) -> None:
    files = {
        "cal/base.py": """
class AbstractCalendar:
    rules: list = []

    def holidays(self) -> list:
        return list(self.rules)
""",
        "cal/federal.py": """
from cal.base import AbstractCalendar

class FederalCalendar(AbstractCalendar):
    rules = ["new_year"]
""",
        "cal/records.py": """
from dataclasses import dataclass
from cal.base import AbstractCalendar

@dataclass
class HolidayRow:
    name: str
    day: int

def build(c: AbstractCalendar) -> HolidayRow:
    return HolidayRow(name="x", day=1)
""",
    }
    report = _report(tmp_path, files)
    # False positive gone: the unmarked subclass inherits public behavior.
    assert _by_shell(report, "FederalCalendar") is None
    # True positive kept: the marked record next to it remains a concept.
    assert _by_shell(report, "HolidayRow") is not None


def test_a3b_zombie_model_requires_explicit_data_marker(tmp_path: Path) -> None:
    files = {
        "pkg/_legacy.py": """
from dataclasses import dataclass

class LegacyHolder:
    def __init__(self, ref: str, size: int) -> None:
        self.ref = ref
        self.size = size

@dataclass
class LegacyRecord:
    ref: str
    size: int
""",
        "pkg/live.py": """
def run() -> int:
    return 1
""",
    }
    report = _report(tmp_path, files)
    holder = _by_shell(report, "LegacyHolder")
    record = _by_shell(report, "LegacyRecord")
    # False positive gone: an unmarked plain class is never a ZOMBIE_MODEL.
    assert holder is None or "ZOMBIE_MODEL" not in holder.pattern_tags
    # True positive kept: the unreferenced dataclass is still reported.
    assert record is not None and "ZOMBIE_MODEL" in record.pattern_tags


def test_a4_private_function_import_attributed_once_to_return_type(tmp_path: Path) -> None:
    files = {
        "core/_models.py": """
from dataclasses import dataclass

@dataclass
class InputA:
    a_ref: str
    a_size: int

@dataclass
class InputB:
    b_ref: str
    b_size: int

@dataclass
class OutputC:
    c_ref: str
    c_size: int

@dataclass
class CoreRecord:
    rec_ref: str
    rec_size: int

def _combine(a: InputA, b: InputB) -> OutputC:
    return OutputC(c_ref=a.a_ref + b.b_ref, c_size=a.a_size)
""",
        "app/use.py": """
from core._models import CoreRecord, _combine

def run(a, b) -> str:
    rec = CoreRecord(rec_ref="r", rec_size=1)
    return _combine(a, b).c_ref + rec.rec_ref
""",
    }
    report = _report(tmp_path, files)

    def priv_sites(name: str) -> int:
        concept = _by_shell(report, name)
        assert concept is not None, name
        return sum(1 for s in concept.friction_sites if s.kind == "private_bypass")

    # False positives gone: parameter types of the private function get no attribution.
    assert priv_sites("InputA") == 0
    assert priv_sites("InputB") == 0
    # True positives kept: return type root and a directly imported data type, once each.
    assert priv_sites("OutputC") == 1
    assert priv_sites("CoreRecord") == 1


def test_a6_parallel_requires_three_non_generic_shared_fields(tmp_path: Path) -> None:
    def record(name: str, fields: list[str]) -> str:
        body = "\n".join(f"    {f}: str" for f in fields)
        return f"from dataclasses import dataclass\n\n@dataclass\nclass {name}:\n{body}\n"

    generic = ["id", "status", "error", "created_at"]
    files = {
        "jobs/a.py": record("JobRow", [*generic, "job_ref", "owner"]),
        "ledger/b.py": record("LedgerRow", [*generic, "job_ref", "owner", "memo"]),
        "audit/c.py": record("AuditRow", ["id", "status", "error", "summary", "detail"]),
        "trail/d.py": record("TrailRow", ["id", "status", "error", "summary", "reason"]),
        "queue/e.py": record("QueueTask", [*generic, "task_ref", "lane", "queue_name"]),
        "worker/f.py": record("WorkerTask", [*generic, "task_ref", "lane", "queue_name", "pid"]),
    }
    report = _report(tmp_path, files)
    # False positives gone: two non-generic or all-generic shared fields are not parallel.
    for name in ("JobRow", "LedgerRow", "AuditRow", "TrailRow"):
        concept = _by_shell(report, name)
        assert concept is not None and "PARALLEL_SHADOWS" not in concept.pattern_tags, name
    # True positive kept: three shared non-generic fields still form a parallel structure.
    queue = _by_shell(report, "QueueTask")
    assert queue is not None and "PARALLEL_SHADOWS" in queue.pattern_tags
    assert {sh.name for sh in queue.shells} == {"QueueTask", "WorkerTask"}


def test_chained_table_calls_do_not_rescan_inner_with_columns(tmp_path: Path) -> None:
    sample = tmp_path / "chained.py"
    sample.write_text(
        """
from polars import col

def transform(df, other):
    sorted_df = df.with_columns(col("a").alias("b")).sort("ts")
    filtered_df = df.with_columns(col("c").alias("d")).filter(col("d") > 0)
    nested_arg = df.filter(col("id").is_in(other.with_columns(col("m").alias("n"))))
    replaced = df.select(col("px").alias("price"), "qty").sort("price")
    return sorted_df, filtered_df, nested_arg, replaced
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="chained", package_id="chained")
    assert err is None and mod is not None
    renames = [(r.old_key, r.new_key) for fn in mod.functions for r in fn.renames]
    assert renames == []
    df_keys = {
        k
        for fn in mod.functions
        for ka in fn.key_accesses
        if ka.carrier_kind == "table" and ka.var_name == "df"
        for k in ka.keys
    }
    assert {"ts", "id", "px", "qty"} <= df_keys


def test_marked_base_subclass_with_own_field_and_helper_promotes_to_data(tmp_path: Path) -> None:
    files = {
        "cfg/base.py": """
from pydantic import BaseModel

class BaseCfg(BaseModel):
    host: str

class PlainBase:
    def __init__(self, code: str) -> None:
        self.code = code

    def _validate(self) -> bool:
        return bool(self.code)
""",
        "cfg/live.py": """
from cfg.base import BaseCfg, PlainBase

class LiveCfg(BaseCfg):
    port: int

    def endpoint(self) -> str:
        return f"{self.host}:{self.port}"

class PlainChild(PlainBase):
    pass
""",
        "app/use.py": """
from cfg.live import LiveCfg, PlainChild

def connect(cfg: LiveCfg, child: PlainChild) -> str:
    return f"{cfg.host}:{cfg.port}:{child.code}"
""",
    }
    facts, report = analyze_paths([_write_tree(tmp_path, files)], AnalyzeOptions(min_modules=1))
    live_concept = _by_shell(report, "LiveCfg")
    child_concept = _by_shell(report, "PlainChild")
    assert live_concept is not None
    live_shell = next(sh for sh in live_concept.shells if sh.name == "LiveCfg")
    assert live_shell.detail_kind == "record"
    assert set(live_shell.fields) == {"host", "port"}
    assert child_concept is not None
    child_shell = next(sh for sh in child_concept.shells if sh.name == "PlainChild")
    assert "code" in child_shell.fields
    assert facts.parse_errors == ()


def test_collection_lookup_does_not_emit_false_bidirectional_conversion(tmp_path: Path) -> None:
    files = {
        "db/events.py": """
from dataclasses import dataclass

@dataclass
class EventRow:
    event_key: str
    window_start: str
    window_end: str
    observed_at: str
    raw_payload: str
    account_ref: str
    seq_no: int
    source_ns: str
""",
        "views/transfers.py": """
from collections.abc import Mapping
from dataclasses import dataclass
from db.events import EventRow

@dataclass
class TransferView:
    transfer_id: str
    window_start: str
    window_end: str
    observed_at: str
    from_acct: str
    to_acct: str
    amount_text: str
    fee_text: str
    source_rows: tuple[int, ...]

def project_transfer(row: EventRow) -> TransferView:
    return TransferView(
        transfer_id=row.event_key,
        window_start=row.window_start,
        window_end=row.window_end,
        observed_at=row.observed_at,
        from_acct=row.account_ref,
        to_acct="ext",
        amount_text="1",
        fee_text="0",
        source_rows=(row.seq_no,),
    )

def primary_row_for_view(view: TransferView, rows_by_seq: Mapping[int, EventRow]) -> EventRow:
    return rows_by_seq[view.source_rows[0]]
""",
    }
    report = _report(tmp_path, files)
    event_c = _by_shell(report, "EventRow")
    view_c = _by_shell(report, "TransferView")
    assert event_c is not None and view_c is not None
    assert event_c.concept_id != view_c.concept_id
    assert "PARALLEL_SHADOWS" not in event_c.pattern_tags
    assert "PARALLEL_SHADOWS" not in view_c.pattern_tags


def test_table_carrier_skips_module_drift_and_ubiquitous_pk_snowball(tmp_path: Path) -> None:
    files: dict[str, str] = {}
    for idx in range(22):
        files[f"factors/f_{idx:02d}.py"] = f"""
def compute_{idx:02d}(df):
    return df.select("bar_ts", "ticker", "is_cash", "feat_{idx:02d}")
"""
    files["analytics/nav.py"] = """
from polars import col

def project_nav(candles):
    return candles.filter("bar_ts", "ticker", "is_cash").select(
        col("bar_ts"),
        col("px").alias("nav"),
    )
"""
    files["analytics/pair_a.py"] = """
from analytics.pair_b import consume_rank

def build_rank(df):
    sub = df.select("bar_ts", "ticker", "shared_metric", "rank_diff")
    return consume_rank(sub)
"""
    files["analytics/pair_b.py"] = """
def consume_rank(df):
    return df.filter("bar_ts", "ticker", "shared_metric", "rank_pct")
"""
    _, report = analyze_paths([_write_tree(tmp_path, files)], AnalyzeOptions(min_modules=2))
    # `project_nav` stays local to `analytics.nav` instead of snowballing with 22 `factors` tables.
    assert not any(
        c.primary_kind == "carrier"
        and "SCHEMA_CHURN" in c.pattern_tags
        and c.spine_metrics.module_reach >= 2
        for c in report.concepts
    )
    # Multi-module pure table carrier `pair_a -> pair_b` has no module-only key-set drift penalty.
    pair_carriers = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("shared_metric" in sh.fields for sh in c.shells)
    ]
    assert len(pair_carriers) == 1
    assert "SCHEMA_CHURN" not in pair_carriers[0].pattern_tags
    assert pair_carriers[0].friction_breakdown.schema_churn == 0.0
