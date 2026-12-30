"""Focused v3 architecture tests: polymorphic shells, serialization suppression & precision."""

from __future__ import annotations

from pathlib import Path

from codespine.ir.facts import CodeFacts
from codespine.ir.report import (
    AnalysisReport,
    DataConcept,
    FieldDiff,
    FrictionBreakdown,
    ReportSummary,
    SpineMetrics,
)
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _materialize_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def test_v3_polymorphic_shells_from_dict_exemption_anchor_precision_and_cohesion_bloat(
    tmp_path: Path,
) -> None:
    src = _materialize_tree(
        tmp_path,
        {
            # 1. Clean @dataclass with explicit 3-key dict access inside from_dict/to_dict
            #    must emit ZERO carrier shells and ZERO constructor bypass friction.
            "ir_pkg/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class CleanFact:
    name: str
    line: int
    kind: str

    @classmethod
    def from_dict(cls, raw: dict) -> "CleanFact":
        return cls(name=str(raw["name"]), line=int(raw["line"]), kind=str(raw["kind"]))

    def to_dict(self) -> dict:
        return {"name": self.name, "line": self.line, "kind": self.kind}
""",
            "parser_pkg/builder.py": """
from ir_pkg.models import CleanFact

def build_clean(name: str, line: int) -> CleanFact:
    return CleanFact(name=name, line=line, kind="rule")
""",
            "consumer_pkg/reader.py": """
from ir_pkg.models import CleanFact

def read_clean(fact: CleanFact) -> str:
    return fact.name
""",
            "ir_unpack_pkg/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class StrictFact:
    name: str
    line: int

    @classmethod
    def from_dict(cls, raw: dict) -> "StrictFact":
        return cls(**raw)
""",
            "bypass_pkg/caller.py": """
from ir_unpack_pkg.models import StrictFact

def make_unsafe(raw: dict) -> StrictFact:
    return StrictFact(**raw)
""",
            # 2. Polymorphic shell: typed TradeOrder + cross-function carrier dict merge
            "trade_pkg/order.py": """
from dataclasses import dataclass

@dataclass
class TradeOrder:
    trade_id: str
    symbol: str
    side: str
    notional: float
""",
            "bridge_pkg/dict_flow.py": """
def build_trade_payload(trade_id: str, symbol: str, side: str) -> dict:
    payload = {"trade_id": trade_id, "symbol": symbol, "side": side, "notional": 100.0}
    return payload

def read_trade_payload(payload: dict) -> str:
    return f"{payload['trade_id']}:{payload['symbol']}:{payload['side']}:{payload['notional']}"
""",
            # 3. Anchor isolation: shared named config with BigSpine stays separate anchor
            "spine_pkg/cfg.py": """
from dataclasses import dataclass

@dataclass
class BigSpine:
    title: str
    mode: str
""",
            "obs_a/mod.py": """
import yaml
from pathlib import Path
from spine_pkg.cfg import BigSpine

def read_obs_a(cfg: BigSpine) -> str:
    p = Path("configs/pipeline_run.yaml")
    return str(yaml.safe_load(p.read_text())) + cfg.title
""",
            "obs_b/mod.py": """
import yaml
from pathlib import Path
from spine_pkg.cfg import BigSpine

def read_obs_b(cfg: BigSpine) -> str:
    p = Path("configs/pipeline_run.yaml")
    return str(yaml.safe_load(p.read_text())) + cfg.mode
""",
            # 4. Cohesion bloat: 15-field god object with disjoint slices across 3 components
            "god_pkg/context.py": """
from dataclasses import dataclass

@dataclass
class GodContext:
    f01: str
    f02: str
    f03: str
    f04: str
    f05: str
    f06: str
    f07: str
    f08: str
    f09: str
    f10: str
    f11: str
    f12: str
    f13: str
    f14: str
    f15: str
""",
            "comp_alpha/a.py": """
from god_pkg.context import GodContext

def use_alpha_1(ctx: GodContext) -> str:
    return ctx.f01 + ctx.f02

def use_alpha_2(ctx: GodContext) -> str:
    return ctx.f01
""",
            "comp_beta/b.py": """
from god_pkg.context import GodContext

def use_beta(ctx: GodContext) -> str:
    return ctx.f06 + ctx.f07
""",
            "comp_gamma/c.py": """
from god_pkg.context import GodContext

def use_gamma(ctx: GodContext) -> str:
    return ctx.f11 + ctx.f12
""",
            "comp_delta/d.py": """
from god_pkg.context import GodContext

def use_delta(ctx: GodContext) -> str:
    return ctx.f14 + ctx.f15
""",
            # 5. Cohesive 15-field config: shared core fields read across 3 components -> bloat == 0
            "cfg_pkg/settings.py": """
from dataclasses import dataclass

@dataclass
class SharedSettings:
    s01: str
    s02: str
    s03: str
    s04: str
    s05: str
    s06: str
    s07: str
    s08: str
    s09: str
    s10: str
    s11: str
    s12: str
    s13: str
    s14: str
    s15: str
""",
            "cfg_use_a/a.py": """
from cfg_pkg.settings import SharedSettings

def r_cfg_a1(s: SharedSettings) -> str:
    return s.s01 + s.s02 + s.s03

def r_cfg_a2(s: SharedSettings) -> str:
    return s.s01 + s.s04 + s.s05
""",
            "cfg_use_b/b.py": """
from cfg_pkg.settings import SharedSettings

def r_cfg_b(s: SharedSettings) -> str:
    return s.s01 + s.s02 + s.s06

def r_cfg_b2(s: SharedSettings) -> str:
    return s.s01 + s.s07 + s.s08
""",
            "cfg_use_c/c.py": """
from cfg_pkg.settings import SharedSettings

def r_cfg_c(s: SharedSettings) -> str:
    return s.s01 + s.s02 + s.s09

def r_cfg_c2(s: SharedSettings) -> str:
    return s.s01 + s.s10 + s.s11

def r_cfg_c3(s: SharedSettings) -> str:
    return s.s01 + s.s12
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    assert CodeFacts.from_json(facts.to_json()) == facts
    assert AnalysisReport.from_json(report.to_json()) == report
    by_name = {c.canonical_name: c for c in report.concepts}

    # CleanFact with 3-key from_dict / to_dict emits 0 carrier shells and 0 friction
    clean = by_name["CleanFact"]
    assert clean.friction_score == 0.0
    assert {sh.shell_kind for sh in clean.shells} == {"typed"}
    assert len(clean.shells) == 1
    assert clean.shell_flow_pattern == "single_shell"
    assert clean.shells[0].module_reach >= 3
    assert "PARALLEL_SHADOWS" not in clean.pattern_tags
    assert "CONSTRUCTOR_BYPASS" not in clean.pattern_tags

    # StrictFact with cross-component **raw triggers CONSTRUCTOR_BYPASS
    strict = by_name["StrictFact"]
    assert "CONSTRUCTOR_BYPASS" in strict.pattern_tags
    assert strict.friction_breakdown.contract_leak >= 20.0

    # TradeOrder merges typed + carrier shell into one polymorphic DataConcept
    trade = by_name["TradeOrder"]
    assert {sh.shell_kind for sh in trade.shells} == {"typed", "carrier"}
    assert "PARALLEL_SHADOWS" in trade.pattern_tags
    assert trade.friction_breakdown.split_identity >= 24.0
    assert trade.shell_flow_pattern == "disconnected"
    assert trade.shell_flows == ()

    # BigSpine must NOT be blamed for configs/pipeline_run.yaml; it stands alone as anchor
    big_spine = by_name["BigSpine"]
    assert "CROSS_BOUNDARY_REPARSE" not in big_spine.pattern_tags
    assert not any(sh.shell_kind == "anchor" for sh in big_spine.shells)
    run_anchor = by_name["configs/pipeline_run.yaml"]
    assert run_anchor.primary_kind == "anchor"
    assert "CROSS_BOUNDARY_REPARSE" in run_anchor.pattern_tags

    # GodContext triggers COHESION_BLOAT while SharedSettings stays 0.0
    god = by_name["GodContext"]
    assert "COHESION_BLOAT" in god.pattern_tags
    assert 10.0 <= god.friction_breakdown.cohesion_bloat <= 15.0
    shared_cfg = by_name["SharedSettings"]
    assert "COHESION_BLOAT" not in shared_cfg.pattern_tags
    assert shared_cfg.friction_breakdown.cohesion_bloat == 0.0


def test_precision_attribution_zero_alias_penalty_and_dual_zero_zombies(tmp_path: Path) -> None:
    src = _materialize_tree(
        tmp_path,
        {
            "vault_pkg/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class CleanModel:
    title: str
    body: str

@dataclass(frozen=True)
class OutDto:
    created: bool
""",
            "vault_pkg/_internal_pub.py": """
from vault_pkg.models import CleanModel, OutDto

def _publish_helper(markdown: str) -> OutDto:
    _local = CleanModel(title="t", body=markdown)
    return OutDto(created=bool(_local.title))
""",
            "other_pkg/caller.py": """
from vault_pkg._internal_pub import _publish_helper
from vault_pkg.models import CleanModel

def run_other(m1: CleanModel, m2: CleanModel) -> bool:
    res = _publish_helper(m1.body + m2.body)
    return res.created
""",
            "other_pkg_2/reader.py": """
from vault_pkg.models import CleanModel

def show_a(alpha_note: CleanModel, beta_note: CleanModel, gamma_note: CleanModel) -> str:
    delta_note = alpha_note
    epsilon_note = beta_note
    zeta_note = gamma_note
    return delta_note.title + epsilon_note.title + zeta_note.title
""",
            "sched/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class TicketRow:
    ticket_key: str
    stage: str

    @classmethod
    def from_raw(cls, k: str, s: str) -> "TicketRow":
        return cls(k, s)
""",
            "sched/_schema.py": """
from sched.models import TicketRow

def row_to_ticket(k: str, s: str) -> TicketRow:
    return TicketRow(k, s)
""",
            "io_pkg/writer.py": """
from pathlib import Path
from sched.models import TicketRow

def save_cfg(row: TicketRow) -> None:
    Path("configs/one_rw.yaml").write_text(row.ticket_key, encoding="utf-8")
""",
            "io_pkg/reader.py": """
import yaml
from pathlib import Path
from sched.models import TicketRow

def load_cfg(row: TicketRow) -> str:
    return str(yaml.safe_load(Path("configs/one_rw.yaml").read_text(encoding="utf-8"))) + row.stage
""",
            "solo_pkg/watch.py": """
from dataclasses import dataclass

@dataclass
class SelfUsedSeries:
    asset: str
    price: float

def build_series() -> SelfUsedSeries:
    return SelfUsedSeries(asset="BTC", price=1.0)
""",
            "solo_pkg/_stale.py": """
from dataclasses import dataclass

@dataclass
class TrulyDeadModel:
    stale_field: str
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    by_name = {c.canonical_name: c for c in report.concepts}

    clean = by_name["CleanModel"]
    assert "PRIVATE_BYPASS" not in clean.pattern_tags
    assert clean.friction_breakdown.alias_entropy > 1.5
    assert clean.friction_score == 0.0
    # The narrowed protection list (spine >= 60, friction < 10) leaves this mid-spine model normal.
    assert 45.0 <= clean.spine_score < 60.0, clean.spine_score
    assert clean.zone == "normal"

    assert "PRIVATE_BYPASS" in by_name["OutDto"].pattern_tags

    ticket = by_name["TicketRow"]
    assert "CONSTRUCTOR_BYPASS" not in ticket.pattern_tags
    assert "CROSS_BOUNDARY_REPARSE" not in ticket.pattern_tags

    assert by_name["SelfUsedSeries"].zone != "zombie"
    assert "ZOMBIE_MODEL" not in by_name["SelfUsedSeries"].pattern_tags
    assert by_name["TrulyDeadModel"].zone == "zombie"
    assert "ZOMBIE_MODEL" in by_name["TrulyDeadModel"].pattern_tags
    assert report.summary.zombie_ids == (by_name["TrulyDeadModel"].concept_id,)


def test_package_reexport_resolution_cohesion_multi_shell_guard_and_carrier_paths(
    tmp_path: Path,
) -> None:
    src = _materialize_tree(
        tmp_path,
        {
            # P1 #1: Facade __init__.py & nested facade re-exports for types + callees
            "facade_pkg/__init__.py": """
from facade_pkg.models import ExportedGod
from facade_pkg.summary import OutSummary
from facade_pkg.helpers import make_summary

__all__ = ["ExportedGod", "OutSummary", "make_summary"]
""",
            "facade_pkg/models.py": """
from dataclasses import dataclass

@dataclass
class ExportedGod:
    a1: str
    a2: str
    a3: str
    b1: str
    b2: str
    b3: str
    c1: str
    c2: str
    c3: str
    d1: str
    d2: str
    d3: str
""",
            "facade_pkg/summary.py": """
from dataclasses import dataclass

@dataclass
class OutSummary:
    ok: bool
""",
            "facade_pkg/helpers.py": """
from facade_pkg.models import ExportedGod
from facade_pkg.summary import OutSummary

def make_summary(item: ExportedGod) -> OutSummary:
    return OutSummary(ok=bool(item.a1))
""",
            "facade_mirror/api.py": """
from facade_pkg import ExportedGod, OutSummary, make_summary

__all__ = ["ExportedGod", "OutSummary", "make_summary"]
""",
            "client_a/mod.py": """
from facade_pkg import ExportedGod

def use_a1(item: ExportedGod) -> str:
    return item.a1

def use_a2(item: ExportedGod) -> str:
    return item.a2
""",
            "client_b/mod.py": """
from facade_pkg import ExportedGod

def use_b1(item: ExportedGod) -> str:
    return item.b1
""",
            "client_c/mod.py": """
from facade_mirror.api import ExportedGod, make_summary

def use_c1(item: ExportedGod) -> str:
    res = make_summary(item)
    return item.c1 if res.ok else ""
""",
            # P1 #2: Merged cross-pkg models; local to_dict & same-pkg helper stay exempt
            "ledger_a/flow.py": """
from dataclasses import dataclass

@dataclass
class CapRecord:
    cap_id: str
    asset: str
    amount: float
    account: str

    @classmethod
    def from_raw(cls, row: dict) -> "CapRecord":
        return cls(
            cap_id=str(row["cap_id"]),
            asset=str(row["asset"]),
            amount=float(row["amount"]),
            account=str(row["account"]),
        )

    def to_dict(self) -> dict:
        return {
            "cap_id": self.cap_id,
            "asset": self.asset,
            "amount": self.amount,
            "account": self.account,
        }

def serialize_cap(cap_id: str, asset: str, amount: float, account: str) -> dict:
    return {"cap_id": cap_id, "asset": asset, "amount": amount, "account": account}
""",
            "ledger_b/shadow.py": """
from dataclasses import dataclass

@dataclass
class ShadowCapRecord:
    cap_id: str
    asset: str
    amount: float
    account: str
""",
            # P2 #1, #3, #4: Pure carrier drift real file_path, reverse-order multi-hop aliases,
            # and chained get_client().fetch() NOT colliding with local def fetch()
            "pipe_x/mod.py": """
def produce_payload(df):
    d = df.select("k1", "k2", "k3", "k4")
    step = d
    final_box = step
    return final_box
""",
            "pipe_y/mod.py": """
def fetch() -> str:
    return "top"

def get_client():
    return object()

def consume_payload(row):
    alias2 = row
    alias1 = alias2
    _ = get_client().fetch()
    filtered = alias1.select("k1", "k2", "k3", "k4")
    return filtered.rename({"k4": "k5"})
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    pipe_y_mod = next(m for m in facts.modules if m.module_id == "pipe_y.mod")
    consume_fn = next(f for f in pipe_y_mod.functions if f.name == "consume_payload")
    assert all(call.callee != "fetch" for call in consume_fn.calls)

    by_name = {c.canonical_name: c for c in report.concepts}

    god = by_name["ExportedGod"]
    assert "COHESION_BLOAT" in god.pattern_tags
    assert 10.0 <= god.friction_breakdown.cohesion_bloat <= 15.0
    assert any(
        rel.target_name == "OutSummary"
        and rel.direction == "outbound"
        and rel.via_symbol == "facade_pkg.helpers.make_summary"
        for rel in god.relations
    )

    cap = next(
        c for c in report.concepts if {s.name for s in c.shells} >= {"CapRecord", "ShadowCapRecord"}
    )
    assert "CONSTRUCTOR_BYPASS" not in cap.pattern_tags
    assert cap.friction_breakdown.contract_leak == 0.0

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    assert len(carriers) == 1
    assert all(sh.detail_kind == "table" for sh in carriers[0].shells)
    assert "SCHEMA_CHURN" not in carriers[0].pattern_tags
    assert carriers[0].friction_breakdown.schema_churn == 0.0
    assert all(s.file_path.endswith(".py") for c in report.concepts for s in c.friction_sites)

    # P2 #5: Strict lossless IR 2 roundtrip even with high-precision floats
    hi_prec = AnalysisReport(
        summary=ReportSummary(
            zone_counts={"normal": 1},
            top_hotspot_ids=(),
            healthy_spine_ids=(),
        ),
        concepts=(
            DataConcept(
                concept_id="typed:demo.M",
                canonical_name="M",
                primary_kind="typed",
                spine_score=12.3456,
                spine_metrics=SpineMetrics(1, 1, 1, 1, 1, 1, 1, 1),
                friction_score=4.3219,
                friction_breakdown=FrictionBreakdown(1.234, 0.567, 0.0, 2.5209, 0.9876),
                zone="normal",
                pattern_tags=(),
                aliases={},
                shells=(),
                relations=(),
                field_diff=FieldDiff((), {}, ()),
                producers=(),
                consumers=(),
                friction_sites=(),
            ),
        ),
    )
    assert AnalysisReport.from_dict(hi_prec.to_dict()) == hi_prec
