"""Focused tests for per-shell blast radius, cross-shell flows, and BundleRenderer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codespine import AnalyzeOptions, BundleManifest, BundleRenderer, analyze_paths
from codespine.ir.boundary import ConfigIngressSummary, EntrypointSummary
from codespine.ir.report import (
    REPORT_SCHEMA_VERSION,
    AnalysisReport,
    ConceptRelation,
    ConceptShell,
    ConceptZone,
    DataConcept,
    FieldDiff,
    FieldUsageSummary,
    FrictionBreakdown,
    FrictionSite,
    PatternTag,
    ReportSummary,
    ScanStats,
    ShellFlow,
    ShellFlowPattern,
    SpineMetrics,
)
from codespine.renderers.bundle import (
    BUNDLE_CONCEPT_SCHEMA_VERSION,
    BUNDLE_HEALTHY_INDEX_SCHEMA_VERSION,
    BUNDLE_INDEX_MAX_BYTES,
    BUNDLE_INDEX_SCHEMA_VERSION,
    BUNDLE_OVERFLOW_INDEX_SCHEMA_VERSION,
)


def _write_pkg(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def _mk_concept(
    cid: str,
    name: str,
    *,
    zone: ConceptZone = "healthy_spine",
    spine: float = 65.0,
    friction: float = 0.0,
    tags: tuple[PatternTag, ...] = (),
    shells: tuple[ConceptShell, ...] = (),
    relations: tuple[ConceptRelation, ...] = (),
    sites: tuple[FrictionSite, ...] = (),
    field_usage: FieldUsageSummary | None = None,
    shell_flow_pattern: ShellFlowPattern = "single_shell",
    shell_flows: tuple[ShellFlow, ...] = (),
) -> DataConcept:
    return DataConcept(
        concept_id=cid,
        canonical_name=name,
        primary_kind="typed",
        spine_score=spine,
        spine_metrics=SpineMetrics(1, 2, 2, 5, 8, 6, 2, 4, entrypoint_reach=1),
        friction_score=friction,
        friction_breakdown=FrictionBreakdown(
            split_identity=friction,
            contract_leak=0.0,
            schema_churn=0.0,
            cohesion_bloat=0.0,
            alias_entropy=1.75,
        ),
        zone=zone,
        pattern_tags=tags,
        aliases={"x": 3, "y": 2},
        shells=shells,
        relations=relations,
        field_diff=FieldDiff(shared_fields=("id",), shell_only_fields={}, rename_pairs=()),
        producers=("pkg.prod.make",),
        consumers=("pkg.cons.use",),
        friction_sites=sites,
        reachable_entrypoints=("cli_script:app",),
        field_usage=field_usage or FieldUsageSummary(),
        shell_flow_pattern=shell_flow_pattern,
        shell_flows=shell_flows,
    )


def test_per_shell_blast_radius_and_all_flow_patterns(tmp_path: Path) -> None:
    files: dict[str, str] = {
        # 1. Unidirectional + asymmetric reach: MainOrder (6 modules) vs ShadowOrder (<=2 modules)
        "core_pkg/order.py": """
from dataclasses import dataclass

@dataclass
class MainOrder:
    order_id: str
    symbol: str
    side: str
    qty: float
    account: str

def touch_local(o: MainOrder) -> str:
    return o.order_id
""",
        "legacy_pkg/shadow.py": """
from dataclasses import dataclass
from core_pkg.order import MainOrder

@dataclass
class ShadowOrder:
    order_id: str
    symbol: str
    side: str
    qty: float
    account_code: str

def project_shadow(src: ShadowOrder) -> MainOrder:
    return MainOrder(
        order_id=src.order_id,
        symbol=src.symbol,
        side=src.side,
        qty=src.qty,
        account=src.account_code,
    )
""",
        # 2. Multi-hop chain: StageA -> StageB -> StageC
        "pipe_a/stage_a.py": """
from dataclasses import dataclass

@dataclass
class StageA:
    job_id: str
    ticker: str
    horizon: int
    budget: float
""",
        "pipe_b/stage_b.py": """
from dataclasses import dataclass
from pipe_a.stage_a import StageA

@dataclass
class StageB:
    job_id: str
    ticker: str
    horizon: int
    budget: float

def a_to_b(item: StageA) -> StageB:
    return StageB(item.job_id, item.ticker, item.horizon, item.budget)
""",
        "pipe_c/stage_c.py": """
from dataclasses import dataclass
from pipe_b.stage_b import StageB

@dataclass
class StageC:
    job_id: str
    ticker: str
    horizon: int
    budget: float

def b_to_c(item: StageB) -> StageC:
    return StageC(item.job_id, item.ticker, item.horizon, item.budget)
""",
        # 3. Directed 3-cycle -> bidirectional
        "cyc_1/m1.py": """
from dataclasses import dataclass

@dataclass
class CycleOne:
    cyc_id: str
    route: str
    epoch: int
    score: float
""",
        "cyc_2/m2.py": """
from dataclasses import dataclass
from cyc_1.m1 import CycleOne

@dataclass
class CycleTwo:
    cyc_id: str
    route: str
    epoch: int
    score: float

def c1_to_c2(x: CycleOne) -> CycleTwo:
    return CycleTwo(x.cyc_id, x.route, x.epoch, x.score)
""",
        "cyc_3/m3.py": """
from dataclasses import dataclass
from cyc_1.m1 import CycleOne
from cyc_2.m2 import CycleTwo

@dataclass
class CycleThree:
    cyc_id: str
    route: str
    epoch: int
    score: float

def c2_to_c3(x: CycleTwo) -> CycleThree:
    return CycleThree(x.cyc_id, x.route, x.epoch, x.score)

def c3_to_c1(x: CycleThree) -> CycleOne:
    return CycleOne(x.cyc_id, x.route, x.epoch, x.score)
""",
        # 4. Typed -> derived mapping presenter (known split-function limitation: no carrier shell)
        "tc_pkg/ledger.py": """
from dataclasses import dataclass

@dataclass
class LedgerEntry:
    entry_id: str
    asset: str
    delta: float
    venue: str
""",
        "tc_bridge/adapter.py": """
from tc_pkg.ledger import LedgerEntry

def entry_to_carrier(entry: LedgerEntry) -> dict[str, object]:
    raw = {
        "entry_id": entry.entry_id,
        "asset": entry.asset,
        "delta": entry.delta,
        "venue": entry.venue,
    }
    return raw

def carrier_to_entry(raw: dict[str, object]) -> LedgerEntry:
    return LedgerEntry(
        entry_id=str(raw["entry_id"]),
        asset=str(raw["asset"]),
        delta=float(raw["delta"]),
        venue=str(raw["venue"]),
    )
""",
        # 5. Disconnected duplicate models (no converter between them)
        "dup_a/a.py": """
from dataclasses import dataclass

@dataclass
class DupThing:
    dup_key: str
    alpha_val: int
    beta_val: str
    gamma_flag: bool
""",
        "dup_b/b.py": """
from dataclasses import dataclass

@dataclass
class DupThingShadow:
    dup_key: str
    alpha_val: int
    beta_val: str
    gamma_flag: bool
""",
        # 6. Single-shell healthy model
        "solo_pkg/solo.py": """
from dataclasses import dataclass

@dataclass
class SoloModel:
    solo_key: str
    payload_size: int
""",
        "solo_use/u.py": """
from solo_pkg.solo import SoloModel

def use_solo(s: SoloModel) -> str:
    return s.solo_key
""",
        # 7. Disconnected vs connected DupThing consumers
        "dup_use/u.py": """
from dup_a.a import DupThing
from dup_b.b import DupThingShadow

def inspect_both(a: DupThing, b: DupThingShadow) -> str:
    return a.dup_key + b.dup_key
""",
    }
    for i in range(1, 5):
        files[f"consumers/u{i}.py"] = f"""
from core_pkg.order import MainOrder

def read_order_{i}(order: MainOrder) -> str:
    return order.symbol
"""
    files["tests/test_ignored_ref.py"] = """
from legacy_pkg.shadow import ShadowOrder

def test_shadow(s: ShadowOrder) -> str:
    return s.order_id
"""

    src = _write_pkg(tmp_path, files)
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1, include_tests=True))

    order_c = next(
        c for c in report.concepts if {s.name for s in c.shells} >= {"MainOrder", "ShadowOrder"}
    )
    by_sh = {s.name: s for s in order_c.shells}
    assert by_sh["MainOrder"].module_reach == 6  # core_pkg + legacy_pkg + 4 consumers
    assert by_sh["MainOrder"].ref_count >= 5
    assert "core_pkg.order" in by_sh["MainOrder"].modules
    assert "consumers.u4" in by_sh["MainOrder"].modules
    # ShadowOrder only appears in legacy_pkg.shadow (1 intra-file ref; test file excluded)
    assert by_sh["ShadowOrder"].module_reach == 2
    assert by_sh["ShadowOrder"].ref_count == 1
    assert order_c.shell_flow_pattern == "unidirectional"
    assert len(order_c.shell_flows) == 1
    assert order_c.shell_flows[0].source_shell == by_sh["ShadowOrder"].identifier
    assert order_c.shell_flows[0].target_shell == by_sh["MainOrder"].identifier
    assert order_c.shell_flows[0].direction == "unidirectional"
    assert "legacy_pkg.shadow.project_shadow" in order_c.shell_flows[0].via_symbols

    multi_c = next(
        c for c in report.concepts if {s.name for s in c.shells} == {"StageA", "StageB", "StageC"}
    )
    assert multi_c.shell_flow_pattern == "multi_hop"
    assert len(multi_c.shell_flows) == 2
    assert all(f.direction == "unidirectional" for f in multi_c.shell_flows)

    cyc_c = next(
        c
        for c in report.concepts
        if {s.name for s in c.shells} == {"CycleOne", "CycleTwo", "CycleThree"}
    )
    assert cyc_c.shell_flow_pattern == "bidirectional"

    tc_c = next(c for c in report.concepts if any(s.name == "LedgerEntry" for s in c.shells))
    assert {s.shell_kind for s in tc_c.shells} == {"typed"}
    assert "PARALLEL_SHADOWS" not in tc_c.pattern_tags
    assert {
        "tc_bridge.adapter.entry_to_carrier",
        "tc_bridge.adapter.carrier_to_entry",
    } <= set(tc_c.consumers)

    dup_c = next(
        c for c in report.concepts if {s.name for s in c.shells} == {"DupThing", "DupThingShadow"}
    )
    assert dup_c.shell_flow_pattern == "disconnected"
    assert dup_c.shell_flows == ()

    solo_c = next(c for c in report.concepts if c.canonical_name == "SoloModel")
    assert solo_c.shell_flow_pattern == "single_shell"
    assert solo_c.shell_flows == ()


def test_bundle_renderer_paths_slug_dedup_pruning_and_determinism(tmp_path: Path) -> None:
    root_a = tmp_path / "alpha" / "src"
    root_b = tmp_path / "beta" / "src"
    (root_a / "pkg").mkdir(parents=True)
    (root_b / "pkg").mkdir(parents=True)

    c_hot = _mk_concept(
        "typed:pkg.Order:Special<Name>",
        "Order:Special<Name>/with:very_long_suffix_exceeding_forty_characters",
        zone="refactor_hotspot",
        spine=88.0,
        friction=44.0,
        tags=("PARALLEL_SHADOWS", "SCHEMA_CHURN"),
        shells=(
            ConceptShell(
                shell_kind="carrier",
                identifier="carrier:edge",
                name="edge",
                detail_kind="mapping",
                module_id="pkg.edge",
                file_path=str(root_b / "pkg" / "edge.py"),
                line=15,
                fields=("id", "x"),
                module_reach=2,
                ref_count=2,
                modules=("pkg.edge", "pkg.other"),
            ),
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.Order",
                name="Order",
                detail_kind="record",
                module_id="pkg.order",
                file_path=str(root_a / "pkg" / "order.py"),
                line=10,
                fields=("id", "qty"),
                module_reach=15,
                ref_count=24,
                modules=("pkg.a", "pkg.order"),
            ),
        ),
        relations=(
            ConceptRelation(
                target_concept_id="typed:pkg.Balance",
                target_name="Balance",
                kind="layered_projection",
                direction="outbound",
                via_symbol="pkg.conv.fn_one",
            ),
            ConceptRelation(
                target_concept_id="typed:pkg.Balance",
                target_name="Balance",
                kind="layered_projection",
                direction="outbound",
                via_symbol="pkg.conv.fn_two",
            ),
        ),
        sites=(
            FrictionSite(
                file_path=str(root_a / "pkg" / "order.py"),
                line=10,
                symbol="Order",
                kind="parallel_shadow",
                detail="Parallel shell `pkg.Order` (typed/record)",
            ),
            FrictionSite(
                file_path=str(root_b / "pkg" / "edge.py"),
                line=22,
                symbol="edge",
                kind="schema_churn",
                detail="Renamed qty -> quantity",
            ),
            FrictionSite(
                file_path="/external/unmatched/abs.py",
                line=5,
                symbol="abs_fn",
                kind="private_bypass",
                detail="Private import",
            ),
        ),
        field_usage=FieldUsageSummary(
            unused_fields=("dead_f",),
            serialized_only_fields=("ser_f",),
            low_use_fields=("rare_f",),
            write_only_keys=("wo_k",),
            unbacked_read_keys=("ub_k",),
        ),
        shell_flow_pattern="unidirectional",
        shell_flows=(ShellFlow("carrier:edge", "pkg.Order", "unidirectional", ("pkg.conv",)),),
    )
    c_healthy = _mk_concept(
        "typed:pkg.Balance",
        "Balance",
        zone="healthy_spine",
        spine=80.0,
        friction=0.0,
        tags=("HEALTHY_SPINE",),
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.Balance",
                name="Balance",
                detail_kind="record",
                module_id="pkg.bal",
                file_path=str(root_b / "pkg" / "bal.py"),
                line=4,
                fields=("ccy",),
                module_reach=5,
                ref_count=7,
                modules=("pkg.bal",),
            ),
        ),
    )
    c_zombie = _mk_concept(
        "typed:pkg.Ghost",
        "..",
        zone="zombie",
        spine=0.0,
        friction=0.0,
        tags=("ZOMBIE_MODEL",),
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.Ghost",
                name="Ghost",
                detail_kind="record",
                module_id="pkg.ghost",
                file_path=str(root_a / "pkg" / "ghost.py"),
                line=9,
                fields=("g",),
                module_reach=1,
                ref_count=0,
                modules=("pkg.ghost",),
            ),
        ),
    )
    report = AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=(str(root_a), str(root_b)),
        stats=ScanStats(3, 3, 3, 4, 3, 0, 0, 1, 2),
        concepts=(c_hot, c_healthy, c_zombie),
        summary=ReportSummary(
            zone_counts={"refactor_hotspot": 1, "healthy_spine": 1, "zombie": 1},
            top_hotspot_ids=(c_hot.concept_id,),
            healthy_spine_ids=(c_healthy.concept_id,),
            zombie_ids=(c_zombie.concept_id,),
        ),
        entrypoints=(
            EntrypointSummary(
                entrypoint_id="cli_script:app",
                name="app",
                kind="cli_script",
                module_id="pkg.cli",
                symbol="main",
                file_path=str(root_a / "pkg" / "cli.py"),
                line=3,
                reachable_module_count=3,
                config_concept_ids=(),
                core_concept_ids=(c_healthy.concept_id,),
            ),
        ),
        config_ingress=(
            ConfigIngressSummary(
                ingress_id="env_var:BAD_ENV",
                source_kind="env_var",
                key="BAD_ENV",
                status="default_conflict",
                modules=("pkg.a", "pkg.b"),
                default_values=("1", "2"),
                crystallized_concept_ids=(),
                sites=(f"{root_a / 'pkg' / 'a.py'}:11", f"{root_b / 'pkg' / 'b.py'}:19"),
            ),
            ConfigIngressSummary(
                ingress_id="env_var:OK_ENV",
                source_kind="env_var",
                key="OK_ENV",
                status="crystallized",
                modules=("pkg.cfg",),
                default_values=("ok",),
                crystallized_concept_ids=(c_healthy.concept_id,),
                sites=(f"{root_a / 'pkg' / 'cfg.py'}:7",),
            ),
        ),
    )

    bundle_dir = tmp_path / "bundle_out"
    (bundle_dir / "concepts").mkdir(parents=True)
    stale_concept = bundle_dir / "concepts" / "stale-000000.json"
    stale_healthy = bundle_dir / "healthy_index.json"
    stale_overflow = bundle_dir / "overflow_index.json"
    stale_concept.write_text("{}", encoding="utf-8")
    stale_healthy.write_text("{}", encoding="utf-8")
    stale_overflow.write_text("{}", encoding="utf-8")

    renderer = BundleRenderer()
    manifest = renderer.write_bundle(report, bundle_dir)
    assert isinstance(manifest, BundleManifest)
    assert not stale_concept.exists()
    assert not stale_healthy.exists()
    assert not stale_overflow.exists()
    assert manifest.index_bytes == manifest.index_path.stat().st_size < BUNDLE_INDEX_MAX_BYTES
    assert manifest.concept_count == 3

    # Byte-level determinism
    files_1 = renderer.render_files(report)
    files_2 = renderer.render_files(report)
    assert files_1 == files_2

    index_data = json.loads((bundle_dir / "index.json").read_text(encoding="utf-8"))
    assert index_data["schema_version"] == BUNDLE_INDEX_SCHEMA_VERSION
    assert len(index_data["actionable_concepts"]) == 1
    assert len(index_data["zombies"]) == 1
    assert len(index_data["healthy_concepts"]) == 1
    assert len(index_data["config_issues"]) == 1
    assert index_data["config_issues"][0]["key"] == "BAD_ENV"
    assert index_data["config_issues"][0]["sites"] == [
        "alpha/src/pkg/a.py:11",
        "beta/src/pkg/b.py:19",
    ]
    assert index_data["config_healthy_counts"] == {
        "total": 2,
        "healthy": 1,
        "crystallized": 1,
        "centralized_raw": 0,
        "issue_count": 1,
    }
    assert index_data["entrypoints"][0]["location"] == "alpha/src/pkg/cli.py:3"

    act = index_data["actionable_concepts"][0]
    assert "alias_entropy" not in act["friction_breakdown"]
    assert act["shell_flow_pattern"] == "unidirectional"
    assert [s["identifier"] for s in act["shells_brief"]] == ["pkg.Order", "carrier:edge"]
    assert act["redundancy_counts"] == {
        "unused_fields": 1,
        "serialized_only_fields": 1,
        "low_use_fields": 1,
        "write_only_keys": 1,
        "unbacked_read_keys": 1,
    }

    # Sub-file naming rules: no ':', slug <= 40, '..' -> 'concept'
    for p in manifest.concept_paths:
        assert ":" not in p.name
    zombie_path = index_data["zombies"][0]["detail_path"]
    assert zombie_path.startswith("concepts/concept-")
    assert index_data["zombies"][0]["location"] == "alpha/src/pkg/ghost.py:9"

    # Every detail_path & target_detail_path resolves to a valid JSON file
    for entry in [
        *index_data["actionable_concepts"],
        *index_data["zombies"],
        *index_data["healthy_concepts"],
    ]:
        assert (bundle_dir / entry["detail_path"]).is_file()

    hot_detail = json.loads((bundle_dir / act["detail_path"]).read_text(encoding="utf-8"))
    assert hot_detail["schema_version"] == BUNDLE_CONCEPT_SCHEMA_VERSION
    assert "aliases" not in hot_detail
    assert "alias_entropy" not in hot_detail["friction_breakdown"]
    assert [s["identifier"] for s in hot_detail["shells"]] == ["pkg.Order", "carrier:edge"]
    assert hot_detail["shells"][0]["file_path"] == "alpha/src/pkg/order.py"
    assert hot_detail["shells"][1]["file_path"] == "beta/src/pkg/edge.py"
    assert all(st["kind"] != "parallel_shadow" for st in hot_detail["friction_sites"])
    assert [st["file_path"] for st in hot_detail["friction_sites"]] == [
        "beta/src/pkg/edge.py",
        "/external/unmatched/abs.py",
    ]
    assert hot_detail["field_usage"]["unused_fields"] == ["dead_f"]
    assert len(hot_detail["relations"]) == 1
    rel = hot_detail["relations"][0]
    assert rel["via_symbols"] == ["pkg.conv.fn_one", "pkg.conv.fn_two"]
    assert (bundle_dir / rel["target_detail_path"]).is_file()


def test_bundle_renderer_350_concepts_cap_and_overflow_lossless(tmp_path: Path) -> None:
    healthy = tuple(
        _mk_concept(
            f"typed:pkg.m{i:03d}.HealthyModel{i:03d}",
            f"HealthyModel{i:03d}",
            zone="healthy_spine" if i % 2 == 0 else "normal",
            spine=80.0 - (i * 0.1),
            friction=0.0,
        )
        for i in range(360)
    )
    hot = _mk_concept(
        "typed:pkg.hot.Hotspot",
        "Hotspot",
        zone="refactor_hotspot",
        spine=90.0,
        friction=45.0,
        tags=("PARALLEL_SHADOWS",),
    )
    report = AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=("src",),
        stats=ScanStats(361, 361, 361, 720, 361, 0),
        concepts=(hot, *healthy),
        summary=ReportSummary(
            zone_counts={"refactor_hotspot": 1, "healthy_spine": 180, "normal": 180},
            top_hotspot_ids=(hot.concept_id,),
            healthy_spine_ids=(),
        ),
    )
    out_dir = tmp_path / "large_bundle"
    manifest = BundleRenderer().write_bundle(report, out_dir)
    assert manifest.index_bytes == manifest.index_path.stat().st_size < BUNDLE_INDEX_MAX_BYTES
    assert manifest.healthy_index_path is not None and manifest.healthy_index_path.is_file()
    assert manifest.overflow_index_path is None

    # Exact byte-boundary test: force max_index_bytes equal to rendered byte length,
    # ensuring disk size after write_bundle stays strictly < max_index_bytes.
    base_bytes = len(BundleRenderer().render_files(report)["index.json"].encode("utf-8"))
    tight_dir = tmp_path / "tight_boundary_bundle"
    tight_manifest = BundleRenderer(max_index_bytes=base_bytes).write_bundle(report, tight_dir)
    assert tight_manifest.index_bytes == tight_manifest.index_path.stat().st_size < base_bytes

    idx = json.loads(manifest.index_path.read_text(encoding="utf-8"))
    h_idx = json.loads(manifest.healthy_index_path.read_text(encoding="utf-8"))
    assert idx["healthy_index_path"] == "healthy_index.json"
    assert idx["healthy_count"] == 360
    assert idx["healthy_concepts"] == []
    assert h_idx["schema_version"] == BUNDLE_HEALTHY_INDEX_SCHEMA_VERSION
    assert h_idx["healthy_count"] == 360
    assert len(h_idx["healthy_concepts"]) == 360

    # Extreme overflow: 220 actionable + 120 zombies + 60 entrypoints + 40 config + 50 healthy
    extreme_concepts = (
        *[
            _mk_concept(
                f"typed:pkg.act{i:03d}.ActionableConceptName{i:03d}",
                f"ActionableConceptName{i:03d}",
                zone="refactor_hotspot",
                spine=75.0 - (i * 0.1),
                friction=60.0 - (i * 0.1),
                tags=("PARALLEL_SHADOWS",),
            )
            for i in range(220)
        ],
        *[
            _mk_concept(
                f"typed:pkg.zom{i:03d}.ZombieConceptName{i:03d}",
                f"ZombieConceptName{i:03d}",
                zone="zombie",
                spine=0.0,
                friction=0.0,
                tags=("ZOMBIE_MODEL",),
            )
            for i in range(120)
        ],
        *healthy[:50],
    )
    extreme_eps = tuple(
        EntrypointSummary(
            entrypoint_id=f"cli_script:ep{i:03d}",
            name=f"ep{i:03d}",
            kind="cli_script",
            module_id=f"pkg.ep{i:03d}",
            symbol="main",
            file_path=f"src/ep{i:03d}.py",
            line=1,
            reachable_module_count=5,
            config_concept_ids=(),
            core_concept_ids=(),
        )
        for i in range(60)
    )
    extreme_cfgs = tuple(
        ConfigIngressSummary(
            ingress_id=f"env_var:KEY_{i:03d}",
            source_kind="env_var",
            key=f"KEY_{i:03d}",
            status="scattered",
            modules=(f"pkg.m{i}",),
            default_values=("a",),
            crystallized_concept_ids=(),
            sites=(f"src/m{i}.py:1",),
        )
        for i in range(40)
    )
    extreme_report = AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=("src",),
        stats=ScanStats(390, 390, 390, 800, len(extreme_concepts), 0),
        concepts=extreme_concepts,
        summary=ReportSummary(
            zone_counts={"refactor_hotspot": 220, "zombie": 120},
            top_hotspot_ids=(),
            healthy_spine_ids=(),
        ),
        entrypoints=extreme_eps,
        config_ingress=extreme_cfgs,
    )
    extreme_dir = tmp_path / "extreme_bundle"
    ex_manifest = BundleRenderer().write_bundle(extreme_report, extreme_dir)
    assert ex_manifest.index_bytes == ex_manifest.index_path.stat().st_size < BUNDLE_INDEX_MAX_BYTES
    assert ex_manifest.healthy_index_path is not None and ex_manifest.healthy_index_path.is_file()
    assert ex_manifest.overflow_index_path is not None and ex_manifest.overflow_index_path.is_file()

    ex_idx = json.loads(ex_manifest.index_path.read_text(encoding="utf-8"))
    ex_over = json.loads(ex_manifest.overflow_index_path.read_text(encoding="utf-8"))
    assert ex_idx["overflow_index_path"] == "overflow_index.json"
    assert ex_over["schema_version"] == BUNDLE_OVERFLOW_INDEX_SCHEMA_VERSION
    assert len(ex_idx["actionable_concepts"]) + len(ex_over.get("actionable_concepts", [])) == 220
    assert len(ex_idx["zombies"]) + len(ex_over.get("zombies", [])) == 120
    assert len(ex_idx["entrypoints"]) + len(ex_over.get("entrypoints", [])) == 60
    assert len(ex_idx["config_issues"]) + len(ex_over.get("config_issues", [])) == 40
    # Top priority actionable concepts remain inline in index.json
    assert (
        ex_idx["actionable_concepts"][0]["concept_id"]
        == "typed:pkg.act000.ActionableConceptName000"
    )


def test_ir_v4_backward_compat_deserialization_and_validation() -> None:
    report = AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=("repo",),
        stats=ScanStats(1, 1, 1, 1, 1, 0),
        concepts=(
            _mk_concept(
                "typed:a.Model",
                "Model",
                shells=(
                    ConceptShell(
                        shell_kind="typed",
                        identifier="a.Model",
                        name="Model",
                        detail_kind="record",
                        module_id="a",
                        file_path="a.py",
                        line=1,
                        fields=("x",),
                    ),
                ),
            ),
        ),
        summary=ReportSummary(
            zone_counts={"healthy_spine": 1},
            top_hotspot_ids=(),
            healthy_spine_ids=(),
        ),
    )
    raw = json.loads(report.to_json())
    raw["concepts"][0].pop("shell_flow_pattern", None)
    raw["concepts"][0].pop("shell_flows", None)
    raw["concepts"][0].pop("field_usage", None)
    for sh in raw["concepts"][0]["shells"]:
        sh.pop("module_reach", None)
        sh.pop("ref_count", None)
        sh.pop("modules", None)
    loaded = AnalysisReport.from_dict(raw)
    assert loaded == report

    with pytest.raises(ValueError, match="ShellFlow.direction invalid"):
        ShellFlow.from_dict({"source_shell": "a", "target_shell": "b", "direction": "sideways"})

    bad_concept = dict(raw["concepts"][0])
    bad_concept["shell_flow_pattern"] = "cyclic_mess"
    with pytest.raises(ValueError, match="DataConcept.shell_flow_pattern invalid"):
        DataConcept.from_dict(bad_concept)


def test_non_typed_shells_blast_radius_and_carrier_to_carrier_flow(tmp_path: Path) -> None:
    files = {
        # 1. Merged carrier shell + bound anchor shell on typed concept
        "cfg_pkg/model.py": """
from dataclasses import dataclass

@dataclass
class RunSpec:
    endpoint: str
    timeout: int
    retries: int
    mode: str
""",
        "cfg_bind_a/loader.py": """
import yaml
from pathlib import Path
from cfg_pkg.model import RunSpec

def load_run_a() -> RunSpec:
    raw = str(yaml.safe_load(Path("configs/run_spec.yaml").read_text()))
    return RunSpec(endpoint=raw, timeout=1, retries=1, mode="a")
""",
        "cfg_bind_b/loader.py": """
import yaml
from pathlib import Path
from cfg_pkg.model import RunSpec

def load_run_b() -> RunSpec:
    raw = str(yaml.safe_load(Path("configs/run_spec.yaml").read_text()))
    return RunSpec(endpoint=raw, timeout=2, retries=2, mode="b")
""",
        "carrier_ext/bridge.py": """
def build_run_dict(ep: str) -> dict[str, object]:
    payload = {"endpoint": ep, "timeout": 3, "retries": 1, "mode": "c"}
    return payload

def read_run_dict(payload: dict[str, object]) -> str:
    return str(payload["endpoint"]) + str(payload["mode"])
""",
        "carrier_ext/extra.py": """
from carrier_ext.bridge import read_run_dict

def relay_run_dict() -> str:
    bag = {"endpoint": "e", "timeout": 4, "retries": 2, "mode": "d"}
    return read_run_dict(bag)
""",
        # 2. Standalone table carrier -> carrier unidirectional flow across modules
        "flow_a/prod.py": """
from flow_b.cons import finish_bag

def start_bag(df) -> None:
    bag = df.select("alpha_k", "beta_k", "gamma_k")
    finish_bag(bag)
""",
        "flow_b/cons.py": """
def finish_bag(item):
    return item.filter("alpha_k", "beta_k", "gamma_k")
""",
        # 3. Standalone anchor (unmatched by any typed model)
        "anc_a/read_a.py": """
import yaml
from pathlib import Path

def read_anc_a() -> dict:
    return yaml.safe_load(Path("configs/shared_only.yaml").read_text())
""",
        "anc_b/read_b.py": """
import yaml
from pathlib import Path

def read_anc_b() -> dict:
    return yaml.safe_load(Path("configs/shared_only.yaml").read_text())
""",
        # 4. entrypoints.py extra_clusters sprawl anchor + test file excluded from ref_count
        "svc_one/use_env.py": """
import os

def get_one() -> str:
    return os.getenv("CODESPINE_SPRAWL_KEY", "a")
""",
        "svc_two/use_env.py": """
import os

def get_two() -> str:
    return os.getenv("CODESPINE_SPRAWL_KEY", "b")
""",
        "tests/test_excluded_anchor.py": """
import os
import yaml
from pathlib import Path

def test_env_and_anchor() -> str:
    _ = yaml.safe_load(Path("configs/shared_only.yaml").read_text())
    return os.getenv("CODESPINE_SPRAWL_KEY", "test")
""",
    }
    src = _write_pkg(tmp_path, files)
    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2, include_tests=True))
    by_name = {c.canonical_name: c for c in report.concepts}

    run_c = by_name["RunSpec"]
    carrier_sh = next(sh for sh in run_c.shells if sh.shell_kind == "carrier")
    bound_anc_sh = next(sh for sh in run_c.shells if sh.shell_kind == "anchor")
    assert carrier_sh.module_reach == 2
    assert set(carrier_sh.modules) == {"carrier_ext.bridge", "carrier_ext.extra"}
    assert carrier_sh.ref_count >= 2
    assert bound_anc_sh.module_reach == 2
    assert set(bound_anc_sh.modules) == {"cfg_bind_a.loader", "cfg_bind_b.loader"}
    assert bound_anc_sh.ref_count == 2

    bag_c = next(
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("alpha_k" in sh.fields for sh in c.shells)
    )
    assert len(bag_c.shells) == 2
    for sh in bag_c.shells:
        assert sh.module_reach == 1
        assert sh.ref_count == 1
        assert sh.modules == (sh.module_id,)
    assert bag_c.shell_flow_pattern == "unidirectional"
    assert len(bag_c.shell_flows) == 1
    assert bag_c.shell_flows[0].direction == "unidirectional"
    assert "flow_b.cons.finish_bag" in bag_c.shell_flows[0].via_symbols

    standalone_anc = by_name["configs/shared_only.yaml"]
    assert standalone_anc.primary_kind == "anchor"
    assert len(standalone_anc.shells) == 1
    anc_sh = standalone_anc.shells[0]
    assert anc_sh.module_reach >= 2
    assert {"anc_a.read_a", "anc_b.read_b"} <= set(anc_sh.modules)
    # Test file reference must NOT be counted in ref_count
    assert anc_sh.ref_count == 2

    sprawl_c = by_name["env:CODESPINE_SPRAWL_KEY"]
    assert sprawl_c.primary_kind == "anchor"
    sprawl_sh = sprawl_c.shells[0]
    assert sprawl_sh.module_reach == 2
    assert set(sprawl_sh.modules) == {"svc_one.use_env", "svc_two.use_env"}
    assert sprawl_sh.ref_count == 2
