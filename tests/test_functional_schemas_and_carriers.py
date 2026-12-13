from __future__ import annotations

from pathlib import Path

from codespine.ir.facts import (
    FACTS_SCHEMA_VERSION,
    CodeFacts,
    KeyAccessFact,
)
from codespine.ir.report import (
    REPORT_SCHEMA_VERSION,
    AnalysisReport,
    ConceptShell,
    DataConcept,
    FieldDiff,
    FieldUsageSummary,
    FrictionBreakdown,
    ReportSummary,
    ScanStats,
    SpineMetrics,
)
from codespine.parsers import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths
from codespine.renderers import HtmlRenderer, MarkdownRenderer


def _write_pkg(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def test_functional_schema_extraction_and_positional_tuple_exclusion(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "schemas.py": """
import typing
from collections import namedtuple
from typing import NamedTuple, TypedDict

Point = namedtuple("Point", ["x", "y", "_secret"])
CsvRow = namedtuple("CsvRow", "col_a, col_b _ignored")
TypedRow = typing.NamedTuple("TypedRow", [("uid", str), ("score", float), ("_raw", bytes)])
InlineNamed = NamedTuple("InlineNamed", [("host", str), ("port", int)])
Payload = TypedDict("Payload", {"order_id": str, "qty": int, "_meta": str})
EmptyNamed = namedtuple("EmptyNamed", ())
EmptyDict = TypedDict("EmptyDict", {})
PlainPair = tuple[str, int, float]

def make_pair() -> tuple[str, int]:
    return ("a", 1)
""",
        },
    )
    extractor = PythonAstExtractor()
    mod, err = extractor.extract_file(src / "schemas.py", module_id="schemas", package_id="schemas")
    assert err is None
    assert mod is not None

    by_name = {t.name: t for t in mod.types}
    assert set(by_name) == {
        "Point",
        "CsvRow",
        "TypedRow",
        "InlineNamed",
        "Payload",
        "EmptyNamed",
        "EmptyDict",
    }
    assert "PlainPair" not in by_name

    assert by_name["Point"].kind == "record"
    assert by_name["Point"].role == "data"
    assert by_name["Point"].fields == ("x", "y")

    assert by_name["CsvRow"].kind == "record"
    assert by_name["CsvRow"].role == "data"
    assert by_name["CsvRow"].fields == ("col_a", "col_b")

    assert by_name["TypedRow"].kind == "record"
    assert by_name["TypedRow"].role == "data"
    assert by_name["TypedRow"].fields == ("uid", "score")

    assert by_name["InlineNamed"].kind == "record"
    assert by_name["InlineNamed"].role == "data"
    assert by_name["InlineNamed"].fields == ("host", "port")

    assert by_name["Payload"].kind == "mapping_schema"
    assert by_name["Payload"].role == "data"
    assert by_name["Payload"].fields == ("order_id", "qty")

    assert by_name["EmptyNamed"].role == "behavior"
    assert by_name["EmptyNamed"].fields == ()
    assert by_name["EmptyDict"].role == "behavior"
    assert by_name["EmptyDict"].fields == ()


def test_key_access_read_write_and_dynamic_key_detection(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "ops.py": """
def exercise(user_id: str, items: list[int]) -> int:
    d = {"a": 1, "b": 2}
    d["c"] = 3
    d.setdefault("d", 4)
    d.update({"e": 5})
    del d["b"]
    x = d["a"]
    y = d.get("c")
    z = d.pop("d")
    d["cnt"] += 1
    first = items[0]
    last = items[-1]
    sliced = items[1:2]
    cache = {}
    cache[user_id] = x + y + z + first + last
    _ = cache.get(user_id)
    dyn = {user_id: sliced}
    return len(dyn)
""",
        },
    )
    extractor = PythonAstExtractor()
    mod, err = extractor.extract_file(src / "ops.py", module_id="ops", package_id="ops")
    assert err is None
    assert mod is not None
    fn = mod.functions[0]

    writes = {
        k
        for ka in fn.key_accesses
        if ka.var_name == "d" and ka.access_kind == "write"
        for k in ka.keys
    }
    reads = {
        k
        for ka in fn.key_accesses
        if ka.var_name == "d" and ka.access_kind == "read"
        for k in ka.keys
    }
    assert {"a", "b", "c", "d", "e", "cnt"} <= writes
    assert {"a", "c", "d", "cnt"} <= reads
    assert "e" not in reads
    assert not any(ka.has_dynamic_key for ka in fn.key_accesses if ka.var_name in {"d", "items"})
    assert any(ka.var_name == "cache" and ka.has_dynamic_key for ka in fn.key_accesses)
    assert any(ka.var_name == "dyn" and ka.has_dynamic_key for ka in fn.key_accesses)


def test_carrier_flow_tracks_single_key_downstream_and_avoids_unrelated_merges(
    tmp_path: Path,
) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "mod_a/__init__.py": "",
            "mod_a/producer.py": """
from mod_b.consumer import inspect_status
from mod_c.factory import build_wrap

def create_and_send() -> str:
    payload = {"order_id": "1", "symbol": "BTC", "status": "open", "unused_meta": "x"}
    return inspect_status(payload)

def alpha_wrap(val: int) -> dict[str, int]:
    box = {"id": val}
    return build_wrap(box)
""",
            "mod_b/__init__.py": "",
            "mod_b/consumer.py": """
def inspect_status(ctx: dict[str, str]) -> str:
    return ctx["status"]
""",
            "mod_c/__init__.py": "",
            "mod_c/factory.py": """
def unrelated_single(x: str) -> dict[str, str]:
    local_id = {"id": x}
    return local_id

def build_wrap(item: dict[str, int]) -> dict[str, int]:
    return item
""",
            "mod_d/__init__.py": "",
            "mod_d/other.py": """
def other_single(y: str) -> dict[str, str]:
    single = {"id": y}
    return single
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    order_carriers = [
        c
        for c in carriers
        if {"order_id", "symbol", "status", "unused_meta"} <= set(c.shells[0].fields)
    ]
    assert len(order_carriers) == 1
    oc = order_carriers[0]
    assert oc.spine_metrics.module_reach >= 2
    assert "mod_b.consumer.inspect_status" in oc.consumers
    assert "status" not in oc.field_usage.write_only_keys
    assert set(oc.field_usage.write_only_keys) == {"order_id", "symbol", "unused_meta"}

    # Unrelated 1-key {"id": ...} dicts across modules without call edges must not merge
    unrelated_fns = {"mod_c.factory.unrelated_single", "mod_d.other.other_single"}
    for c in report.concepts:
        concept_fns = set(c.producers) | set(c.consumers)
        assert not (unrelated_fns & concept_fns)
        assert not any(
            sh.module_id in {"mod_c.factory", "mod_d.other"}
            and sh.name in {"unrelated_single", "other_single"}
            for sh in c.shells
        )


def test_typed_field_usage_serialized_exemption_and_typeddict_reads(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "models.py": """
from dataclasses import dataclass
from typing import TypedDict

@dataclass
class BloatedRecord:
    a: str
    b: str
    c: str
    dead_one: str
    dead_two: str
    dead_three: str

@dataclass
class ApiDto:
    kind: str
    title: str
    ext_payload: str
    ext_version: int

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "title": self.title,
            "ext_payload": self.ext_payload,
            "ext_version": self.ext_version,
        }

@dataclass
class TwoFieldHelper:
    left: int
    right: int

PayloadTD = TypedDict("PayloadTD", {"uid": str, "amount": float, "dead_td": str})
""",
            "use_one.py": """
from models import ApiDto, BloatedRecord, PayloadTD, TwoFieldHelper

def consume_one(rec: BloatedRecord, td: PayloadTD, helper: TwoFieldHelper) -> str:
    return rec.a + rec.b + td["uid"] + str(helper.left) + str(helper.right)

def read_dto(dto: ApiDto) -> str:
    return dto.kind
""",
            "use_two.py": """
from models import ApiDto, BloatedRecord, PayloadTD

def consume_two(rec: BloatedRecord, td: PayloadTD) -> str:
    return rec.a + str(td.get("amount"))

def read_dto_two(dto: ApiDto) -> dict[str, object]:
    return dto.to_dict()
""",
            "use_three.py": """
from models import BloatedRecord

def consume_three(rec: BloatedRecord) -> str:
    return rec.a + rec.c
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    by_name = {c.canonical_name: c for c in report.concepts}

    bloated = by_name["BloatedRecord"]
    assert bloated.field_usage.unused_fields == ("dead_one", "dead_three", "dead_two")
    assert set(bloated.field_usage.low_use_fields) == {"b", "c"}
    assert "COHESION_BLOAT" not in bloated.pattern_tags
    assert bloated.friction_breakdown.cohesion_bloat == 0.0
    assert not any(s.kind == "cohesion_bloat" for s in bloated.friction_sites)

    dto = by_name["ApiDto"]
    assert dto.field_usage.unused_fields == ()
    assert set(dto.field_usage.serialized_only_fields) == {
        "ext_payload",
        "ext_version",
        "title",
    }
    assert dto.friction_breakdown.cohesion_bloat == 0.0
    assert "COHESION_BLOAT" not in dto.pattern_tags

    td = by_name["PayloadTD"]
    assert "uid" not in td.field_usage.unused_fields
    assert "amount" not in td.field_usage.unused_fields
    assert td.field_usage.unused_fields == ("dead_td",)

    # < 3 consumer functions must suppress low_use_fields
    helper = by_name["TwoFieldHelper"]
    assert helper.field_usage.low_use_fields == ()


def test_dead_carrier_write_only_external_json_and_trivial_vs_dynamic_cache(
    tmp_path: Path,
) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "mod_a.py": """
import json
from mod_b import consume_active, consume_external, pass_cache, pass_trivial

def _build_dead_carrier() -> dict[str, int]:
    zombie_bag = {"k1": 1, "k2": 2, "k3": 3}
    return zombie_bag

def build_external_ok_only() -> str:
    local_only = {"j1": 1, "j2": 2, "j3": 3}
    return json.dumps(local_only)

def send_active() -> str:
    _unused_dead = _build_dead_carrier()
    cfg = {"read_a": "x", "write_dead_1": "y", "write_dead_2": "z", "write_dead_3": "w"}
    return consume_active(cfg)

def start_trivial(tok: str) -> str:
    wrap = {"token": tok}
    return pass_trivial(wrap)

def start_dynamic(user_id: str, val: str) -> str | None:
    cache = {}
    cache[user_id] = val
    return pass_cache(cache, user_id)

def read_external(raw_text: str) -> str:
    loaded = json.loads(raw_text)
    return consume_external(loaded)
""",
            "mod_b.py": """
def consume_active(cfg: dict[str, str]) -> str:
    return str(cfg["read_a"]) + str(cfg.get("ghost_key"))

def pass_trivial(box: dict[str, str]) -> str:
    return read_trivial_leaf(box)

def read_trivial_leaf(box: dict[str, str]) -> str:
    return box["token"]

def pass_cache(cache: dict[str, str], uid: str) -> str | None:
    return cache.get(uid)

def consume_external(ext: dict[str, str]) -> str:
    return ext["host"] + ext["port"] + ext["scheme"]
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]

    dead = [c for c in carriers if "DEAD_CARRIER" in c.pattern_tags]
    assert len(dead) == 1
    assert dead[0].zone == "zombie"
    assert dead[0].spine_score == 0.0
    assert set(dead[0].field_usage.write_only_keys) == {"k1", "k2", "k3"}

    # json.dumps(local_only) is NOT a resolved intra-repo boundary export
    assert not any(
        {"j1", "j2", "j3"} <= {f for sh in c.shells for f in sh.fields} for c in carriers
    )

    active = [c for c in carriers if "read_a" in c.shells[0].fields]
    assert len(active) == 1
    assert set(active[0].field_usage.write_only_keys) == {
        "write_dead_1",
        "write_dead_2",
        "write_dead_3",
    }
    assert active[0].field_usage.unbacked_read_keys == ("ghost_key",)
    assert "COHESION_BLOAT" in active[0].pattern_tags
    assert 6.0 <= active[0].friction_breakdown.cohesion_bloat <= 12.0

    # Pure external json.loads dict must NOT emit unbacked_read_keys
    ext = [
        c
        for c in carriers
        if {"host", "port", "scheme"} <= {f for sh in c.shells for f in sh.fields}
    ]
    assert len(ext) == 1
    assert ext[0].spine_metrics.module_reach == 2
    assert ext[0].field_usage.unbacked_read_keys == ()

    # TRIVIAL_CARRIER gets TRIVIAL_CARRIER without COHESION_BLOAT
    trivial = [c for c in carriers if "TRIVIAL_CARRIER" in c.pattern_tags]
    assert len(trivial) == 1
    assert "COHESION_BLOAT" not in trivial[0].pattern_tags
    assert 8.0 <= trivial[0].friction_breakdown.cohesion_bloat <= 12.0
    assert any(s.kind == "trivial_carrier" for s in trivial[0].friction_sites)

    # Dynamic key cache lookup table must not trigger TRIVIAL_CARRIER or DEAD_CARRIER
    assert all("cache" not in c.canonical_name for c in dead + trivial)


def test_large_carrier_orthogonal_slice_cohesion_bloat(tmp_path: Path) -> None:
    fields = ", ".join(f'"k{i:02d}": {i}' for i in range(1, 13))
    src = _write_pkg(
        tmp_path,
        {
            "producer.py": f"""
from slice_a.a import use_a1
from slice_b.b import use_b1
from slice_c.c import use_c1, use_c2

def dispatch() -> int:
    cfg = {{{fields}}}
    return use_a1(cfg) + use_b1(cfg) + use_c1(cfg) + use_c2(cfg)
""",
            "slice_a/a.py": """
def use_a1(cfg: dict[str, int]) -> int:
    return cfg["k01"]
""",
            "slice_b/b.py": """
def use_b1(cfg: dict[str, int]) -> int:
    return cfg["k02"]
""",
            "slice_c/c.py": """
def use_c1(cfg: dict[str, int]) -> int:
    return cfg["k03"]

def use_c2(cfg: dict[str, int]) -> int:
    return cfg["k04"]
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    large = [
        c for c in report.concepts if c.primary_kind == "carrier" and len(c.shells[0].fields) >= 10
    ]
    assert len(large) == 1
    assert "COHESION_BLOAT" in large[0].pattern_tags
    assert large[0].friction_breakdown.cohesion_bloat >= 10.0


def test_single_module_trivial_carrier_three_functions_and_ir_compat(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "flow.py": """
def step1(uid: str) -> str:
    envelope = {"uid": uid}
    return step2(envelope)

def step2(env: dict[str, str]) -> str:
    return step3(env)

def step3(env: dict[str, str]) -> str:
    return env["uid"]
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    trivial = [c for c in report.concepts if "TRIVIAL_CARRIER" in c.pattern_tags]
    assert len(trivial) == 1
    assert "COHESION_BLOAT" not in trivial[0].pattern_tags
    assert 8.0 <= trivial[0].friction_breakdown.cohesion_bloat <= 12.0

    # Legacy IR v4 backwards compatibility without new keys
    legacy_ka = KeyAccessFact.from_dict(
        {"var_name": "d", "keys": ["x"], "carrier_kind": "mapping", "line": 3}
    )
    assert legacy_ka.access_kind == "unknown"
    assert legacy_ka.has_dynamic_key is False

    facts_roundtrip = CodeFacts.from_dict(
        {"schema_version": FACTS_SCHEMA_VERSION, "languages": ["python"], "modules": []}
    )
    assert facts_roundtrip.schema_version == FACTS_SCHEMA_VERSION

    legacy_report = AnalysisReport.from_dict(
        {
            "schema_version": REPORT_SCHEMA_VERSION,
            "targets": ["repo"],
            "stats": {
                "module_count": 0,
                "file_count": 0,
                "function_count": 0,
                "type_count": 0,
                "concept_count": 1,
                "parse_error_count": 0,
            },
            "concepts": [
                {
                    "concept_id": "c1",
                    "canonical_name": "LegacyModel",
                    "primary_kind": "typed",
                    "spine_score": 10.0,
                    "spine_metrics": {
                        "root_scope_reach": 1,
                        "component_reach": 1,
                        "package_reach": 1,
                        "module_reach": 1,
                        "function_touch_count": 1,
                        "boundary_edge_count": 0,
                        "producer_count": 1,
                        "consumer_count": 1,
                    },
                    "friction_score": 0.0,
                    "friction_breakdown": {
                        "split_identity": 0.0,
                        "contract_leak": 0.0,
                        "schema_churn": 0.0,
                    },
                    "field_diff": {
                        "shared_fields": [],
                        "shell_only_fields": {},
                        "rename_pairs": [],
                    },
                    "zone": "normal",
                }
            ],
            "summary": {
                "zone_counts": {"normal": 1},
                "top_hotspot_ids": [],
                "healthy_spine_ids": [],
            },
        }
    )
    assert legacy_report.concepts[0].field_usage == FieldUsageSummary()


def test_renderers_expose_field_usage_and_dead_trivial_carriers() -> None:
    hotspot = DataConcept(
        concept_id="c_hot",
        canonical_name="Payload",
        primary_kind="carrier",
        spine_score=55.0,
        spine_metrics=SpineMetrics(
            root_scope_reach=1,
            component_reach=1,
            package_reach=1,
            module_reach=3,
            function_touch_count=5,
            boundary_edge_count=2,
            producer_count=1,
            consumer_count=2,
        ),
        friction_score=32.0,
        friction_breakdown=FrictionBreakdown(
            split_identity=0.0, contract_leak=0.0, schema_churn=0.0, cohesion_bloat=10.0
        ),
        zone="refactor_hotspot",
        pattern_tags=("TRIVIAL_CARRIER", "COHESION_BLOAT"),
        aliases={},
        shells=(ConceptShell("carrier", "c_hot", "Payload", "dict", "m", "m.py", 12, ("k",)),),
        relations=(),
        field_diff=FieldDiff(shared_fields=(), shell_only_fields={}, rename_pairs=()),
        producers=(),
        consumers=(),
        friction_sites=(),
        field_usage=FieldUsageSummary(
            unused_fields=("<img_xss>",),
            write_only_keys=("stale_k",),
            unbacked_read_keys=("ghost_k",),
        ),
    )
    dead = DataConcept(
        concept_id="c_dead",
        canonical_name="ZombieDict",
        primary_kind="carrier",
        spine_score=0.0,
        spine_metrics=SpineMetrics(
            root_scope_reach=1,
            component_reach=1,
            package_reach=1,
            module_reach=1,
            function_touch_count=1,
            boundary_edge_count=1,
            producer_count=1,
            consumer_count=0,
        ),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(
            split_identity=0.0, contract_leak=0.0, schema_churn=0.0
        ),
        zone="zombie",
        pattern_tags=("DEAD_CARRIER",),
        aliases={},
        shells=(ConceptShell("carrier", "c_dead", "ZombieDict", "dict", "z", "z.py", 5, ("x",)),),
        relations=(),
        field_diff=FieldDiff(shared_fields=(), shell_only_fields={}, rename_pairs=()),
        producers=(),
        consumers=(),
        friction_sites=(),
        field_usage=FieldUsageSummary(write_only_keys=("x", "y", "z")),
    )
    report = AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=("repo",),
        stats=ScanStats(2, 2, 4, 0, 2, 0),
        concepts=(hotspot, dead),
        summary=ReportSummary(
            zone_counts={"refactor_hotspot": 1, "zombie": 1},
            top_hotspot_ids=("c_hot",),
            healthy_spine_ids=(),
            zombie_ids=("c_dead",),
        ),
    )

    md = MarkdownRenderer().render(report)
    assert "TRIVIAL_CARRIER" in md
    assert "DEAD_CARRIER" in md
    assert "| Field & Key Usage | Details |" in md
    assert "`stale_k`" in md
    assert "`ghost_k`" in md
    assert "Exported dict carrier with 0 reads across codebase (DEAD_CARRIER)" in md

    html = HtmlRenderer().render(report)
    assert "Dead Carrier" in html
    assert "Field &amp; Key Usage" in html
    assert "esc((p[1] || []).join(', '))" in html
    assert "<img_xss>" not in html  # JSON script escaping prevents raw tag injection


def test_self_scan_src_zero_regression() -> None:
    repo_src = Path(__file__).resolve().parents[1] / "src"
    facts, report = analyze_paths([repo_src], AnalyzeOptions(min_modules=2))
    assert facts.parse_errors == ()
    assert report.stats.parse_error_count == 0
    assert report.summary.zone_counts.get("refactor_hotspot", 0) == 0
    by_name = {c.canonical_name: c for c in report.concepts}
    assert by_name["AnalyzeOptions"].friction_breakdown.cohesion_bloat == 0.0
    assert by_name["BoundaryAnalysis"].friction_breakdown.cohesion_bloat == 0.0


def test_carrier_dead_key_ratio_boundary_and_write_line_precision(tmp_path: Path) -> None:
    keys_12 = ", ".join(f'"k{i:02d}": {i}' for i in range(1, 13))
    reads_10 = " + ".join(f'd["k{i:02d}"]' for i in range(1, 11))
    src = _write_pkg(
        tmp_path,
        {
            "small_m1.py": f"""
from small_m2 import read_small, read_large, read_line_check

def send_small() -> int:
    d = {{"r1": 1, "r2": 2, "w1": 3}}
    return read_small(d)

def send_large() -> int:
    d = {{{keys_12}}}
    return read_large(d)

def send_line_check() -> int:
    d = {{}}
    d["used"] = 1
    d["stale_a"] = 2
    d["stale_b"] = 3
    return read_line_check(d)
""",
            "small_m2.py": f"""
def read_small(d: dict[str, int]) -> int:
    return d["r1"] + d["r2"]

def read_large(d: dict[str, int]) -> int:
    return {reads_10}

def read_line_check(d: dict[str, int]) -> int:
    return d["used"]
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]

    small = [c for c in carriers if "r1" in {f for s in c.shells for f in s.fields}]
    assert len(small) == 1
    assert small[0].field_usage.write_only_keys == ("w1",)
    assert small[0].friction_breakdown.cohesion_bloat == 0.0
    assert "COHESION_BLOAT" not in small[0].pattern_tags

    large = [c for c in carriers if "k12" in {f for s in c.shells for f in s.fields}]
    assert len(large) == 1
    assert large[0].field_usage.write_only_keys == ("k11", "k12")
    assert "COHESION_BLOAT" in large[0].pattern_tags
    assert 6.0 <= large[0].friction_breakdown.cohesion_bloat <= 12.0
    large_sites = [s for s in large[0].friction_sites if s.kind == "cohesion_bloat"]
    assert large_sites and large_sites[0].symbol == "send_large" and large_sites[0].line == 8

    line_c = [c for c in carriers if "stale_a" in {f for s in c.shells for f in s.fields}]
    assert len(line_c) == 1
    assert line_c[0].friction_breakdown.cohesion_bloat >= 6.0
    bloat_sites = [s for s in line_c[0].friction_sites if s.kind == "cohesion_bloat"]
    assert bloat_sites and bloat_sites[0].line == 14


def test_dynamic_methods_typing_subscripts_noarg_factory_relay_and_table_exemption(
    tmp_path: Path,
) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "_isolated.py": """
from collections import namedtuple
from typing import TypedDict

ZombieTuple = namedtuple("ZombieTuple", ["a", "b"])
ZombieTD = TypedDict("ZombieTD", {"m": int, "n": str})
""",
            "typing_and_dyn.py": """
import typing

def check_ops(dyn_k: str, raw: object) -> int:
    casted = typing.cast(typing.Dict[str, int], raw)
    alias_cast = typing.cast(dict[str, int], casted)
    bag = {"init": 1}
    bag.update({dyn_k: 2})
    v1 = bag.pop(dyn_k, 0)
    v2 = bag.setdefault(dyn_k, 3)
    return len(alias_cast) + v1 + v2
""",
            "factory_a.py": """
from relay_b import forward_bag

def make_bag() -> dict[str, int]:
    return {"x": 1, "y": 2, "z": 3}

def orchestrate() -> int:
    bag = make_bag()
    return forward_bag(bag)
""",
            "relay_b.py": """
from leaf_c import read_leaf

def forward_bag(bag: dict[str, int]) -> int:
    return read_leaf(bag)
""",
            "leaf_c.py": """
def read_leaf(bag: dict[str, int]) -> int:
    return bag["x"]
""",
            "tbl_a.py": """
from tbl_b import use_table

def build_table(df: object) -> object:
    sub = df.select("only_col")
    return use_table(sub)
""",
            "tbl_b.py": """
def use_table(df: object) -> object:
    return df.filter("only_col")
""",
            "pair_mod.py": """
def two_step_a(v: str) -> str:
    box = {"pair_k": v}
    return two_step_b(box)

def two_step_b(box: dict[str, str]) -> str:
    return box["pair_k"]
""",
        },
    )
    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    mod_by_id = {m.module_id: m for m in facts.modules}

    iso_refs = mod_by_id["_isolated"].intra_file_type_refs
    assert iso_refs.get("ZombieTuple", 0) == 0
    assert iso_refs.get("ZombieTD", 0) == 0
    by_name = {c.canonical_name: c for c in report.concepts}
    assert by_name["ZombieTuple"].zone == "zombie"
    assert "ZOMBIE_MODEL" in by_name["ZombieTuple"].pattern_tags
    assert by_name["ZombieTD"].zone == "zombie"
    assert "ZOMBIE_MODEL" in by_name["ZombieTD"].pattern_tags

    td_fn = mod_by_id["typing_and_dyn"].functions[0]
    assert not any(
        ka.var_name in {"typing.Dict", "dict", "alias_cast"} for ka in td_fn.key_accesses
    )
    assert any(ka.var_name == "bag" and ka.has_dynamic_key for ka in td_fn.key_accesses)

    # No-arg factory + 0-key relay bridges across all 3 modules
    xyz = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier"
        and {"x", "y", "z"} <= {f for s in c.shells for f in s.fields}
    ]
    assert len(xyz) == 1
    assert xyz[0].spine_metrics.module_reach == 3
    assert xyz[0].field_usage.write_only_keys == ("y", "z")

    # Single-column table and single-module 2-fn single-key dict must NOT trigger TRIVIAL_CARRIER
    trivial_names = {
        c.canonical_name for c in report.concepts if "TRIVIAL_CARRIER" in c.pattern_tags
    }
    assert all("only_col" not in n and "pair_k" not in n for n in trivial_names)


def test_hub_barrier_blocks_carrier_cross_merge(tmp_path: Path) -> None:
    model_defs = "\n".join(
        f"""
@dataclass
class M{i}:
    f_{i}: int
"""
        for i in range(8)
    )
    typed_callers = "\n".join(
        f"""
def feed_{i}(m: M{i}) -> int:
    return central_hub(m)
"""
        for i in range(8)
    )
    src = _write_pkg(
        tmp_path,
        {
            "models.py": "from dataclasses import dataclass\n" + model_defs,
            "hub.py": """
def central_hub(payload: object) -> int:
    return len(str(payload))
""",
            "feeders.py": f"""
from hub import central_hub
from models import {", ".join(f"M{i}" for i in range(8))}
{typed_callers}
""",
            "side_a.py": """
from hub import central_hub

def call_from_a() -> int:
    left = {"k1": 1, "k2": 2, "k3": 3}
    return central_hub(left)
""",
            "side_b.py": """
from hub import central_hub

def call_from_b() -> int:
    right = {"r1": 1, "r2": 2, "r3": 3}
    return central_hub(right)
""",
        },
    )
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    # central_hub is a hub barrier (>= 8 types); left & right must NOT merge through it
    for c in carriers:
        all_keys = {f for sh in c.shells for f in sh.fields}
        assert not ({"k1", "r1"} <= all_keys)
