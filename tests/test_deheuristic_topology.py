"""Focused tests for de-heuristic Spine Score, friction rules, and explicit data markers."""

from __future__ import annotations

from pathlib import Path

from codespine.ir.facts import FACTS_SCHEMA_VERSION, CodeFacts, ModuleFacts
from codespine.ir.report import (
    REPORT_SCHEMA_VERSION,
    AnalysisReport,
    DataConcept,
    FieldDiff,
    FrictionBreakdown,
    SpineMetrics,
)
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _concept_by_shell(report: AnalysisReport, name: str) -> DataConcept:
    for concept in report.concepts:
        if any(sh.name == name for sh in concept.shells):
            return concept
    names = [c.canonical_name for c in report.concepts]
    raise AssertionError(f"Concept with shell {name!r} not found in {names}")


def _wide_model_src(class_name: str, count: int = 16) -> str:
    fields = "\n".join(f"    f{i:02d}: str" for i in range(1, count + 1))
    return f"from dataclasses import dataclass\n\n@dataclass\nclass {class_name}:\n{fields}\n"


def test_spine_score_topology_invariance_and_multi_root_boost(tmp_path: Path) -> None:
    multi_files = {
        "app/core/event.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class LedgerEvent:
    event_id: str
    account_ref: str
    amount_minor: int
""",
        "app/api/routes.py": """
from app.core.event import LedgerEvent

def make_event(eid: str) -> LedgerEvent:
    return LedgerEvent(event_id=eid, account_ref="a1", amount_minor=10)

def handle_event(ev: LedgerEvent) -> str:
    return ev.event_id
""",
        "app/storage/repo.py": """
from app.core.event import LedgerEvent

def save_event(ev: LedgerEvent) -> str:
    return f"{ev.account_ref}:{ev.amount_minor}"

def load_event(eid: str) -> LedgerEvent:
    return LedgerEvent(event_id=eid, account_ref="a1", amount_minor=10)
""",
        "app/worker/jobs.py": """
from app.core.event import LedgerEvent

def dispatch_event(ev: LedgerEvent) -> str:
    return ev.account_ref
""",
        "app/notify/mailer.py": """
from app.core.event import LedgerEvent

def notify_event(ev: LedgerEvent) -> int:
    return ev.amount_minor
""",
        "app/cli/main.py": """
from app.api.routes import handle_event, make_event
from app.notify.mailer import notify_event
from app.storage.repo import load_event, save_event
from app.worker.jobs import dispatch_event

def main() -> str:
    ev = make_event("e1")
    parts = [handle_event(ev), save_event(load_event("e2")), dispatch_event(ev), notify_event(ev)]
    return ":".join(parts)

if __name__ == "__main__":
    _ = main()
""",
        "app/local/note.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class LocalNote:
    note_id: str
    body: str
""",
        "app/local/use.py": """
from app.local.note import LocalNote

def render_note(note: LocalNote) -> str:
    return note.body
""",
    }
    flat_files = {
        "flatpkg/__init__.py": "",
        "flatpkg/event.py": multi_files["app/core/event.py"],
        "flatpkg/routes.py": multi_files["app/api/routes.py"].replace(
            "app.core.event", "flatpkg.event"
        ),
        "flatpkg/repo.py": multi_files["app/storage/repo.py"].replace(
            "app.core.event", "flatpkg.event"
        ),
        "flatpkg/jobs.py": multi_files["app/worker/jobs.py"].replace(
            "app.core.event", "flatpkg.event"
        ),
        "flatpkg/mailer.py": multi_files["app/notify/mailer.py"].replace(
            "app.core.event", "flatpkg.event"
        ),
        "flatpkg/main.py": (
            multi_files["app/cli/main.py"]
            .replace("app.api.routes", "flatpkg.routes")
            .replace("app.notify.mailer", "flatpkg.mailer")
            .replace("app.storage.repo", "flatpkg.repo")
            .replace("app.worker.jobs", "flatpkg.jobs")
        ),
        "flatpkg/note.py": multi_files["app/local/note.py"],
        "flatpkg/note_use.py": multi_files["app/local/use.py"].replace(
            "app.local.note", "flatpkg.note"
        ),
    }

    multi_dir = _write_tree(tmp_path / "multi", multi_files)
    flat_dir = _write_tree(tmp_path / "flat", flat_files)
    _, multi_rep = analyze_paths([multi_dir], AnalyzeOptions(min_modules=1))
    _, flat_rep = analyze_paths([flat_dir], AnalyzeOptions(min_modules=1))

    multi_ev = _concept_by_shell(multi_rep, "LedgerEvent")
    flat_ev = _concept_by_shell(flat_rep, "LedgerEvent")
    assert abs(multi_ev.spine_score - flat_ev.spine_score) <= 1.0
    assert multi_ev.spine_score >= 60.0 and multi_ev.zone == "healthy_spine"
    assert flat_ev.spine_score >= 60.0 and flat_ev.zone == "healthy_spine"
    assert multi_ev.spine_metrics.component_reach > flat_ev.spine_metrics.component_reach == 1

    multi_note = _concept_by_shell(multi_rep, "LocalNote")
    flat_note = _concept_by_shell(flat_rep, "LocalNote")
    assert multi_note.spine_score < 45.0
    assert flat_note.spine_score < 45.0

    # Multi-root scan provides a gentle cross-repo boost when root_scope_reach > 1.
    peer_root = _write_tree(
        tmp_path / "peer_repo",
        {
            "peer_pkg/__init__.py": "",
            "peer_pkg/consumer.py": """
from flatpkg.event import LedgerEvent

def forward(ev: LedgerEvent) -> str:
    return ev.event_id
""",
        },
    )
    _, dual_rep = analyze_paths([flat_dir, peer_root], AnalyzeOptions(min_modules=1))
    dual_ev = _concept_by_shell(dual_rep, "LedgerEvent")
    assert dual_ev.spine_metrics.root_scope_reach == 2
    assert dual_ev.spine_score > flat_ev.spine_score


def test_spine_score_deduplicates_entrypoints_by_module(tmp_path: Path) -> None:
    model_src = """
from dataclasses import dataclass

@dataclass(frozen=True)
class Item:
    item_id: str
    label: str
"""
    shared_src = """
from app.models import Item

def fetch_item(item_id: str) -> Item:
    return Item(item_id=item_id, label="ok")
"""
    routes_20 = "\n".join(
        [
            "from fastapi import FastAPI",
            "from app.service import fetch_item",
            "app = FastAPI()",
            *[
                f'@app.get("/r{i}")\ndef route_{i}() -> str:\n'
                f'    return fetch_item("{i}").item_id\n'
                for i in range(20)
            ],
        ]
    )
    single_main = """
from app.service import fetch_item

def main() -> str:
    return fetch_item("0").item_id

if __name__ == "__main__":
    _ = main()
"""
    base_files = {
        "app/__init__.py": "",
        "app/models.py": model_src,
        "app/service.py": shared_src,
    }
    routes_dir = _write_tree(tmp_path / "routes20", {**base_files, "app/entry.py": routes_20})
    single_dir = _write_tree(tmp_path / "single1", {**base_files, "app/entry.py": single_main})

    _, rep_20 = analyze_paths([routes_dir], AnalyzeOptions(min_modules=1))
    _, rep_1 = analyze_paths([single_dir], AnalyzeOptions(min_modules=1))

    item_20 = _concept_by_shell(rep_20, "Item")
    item_1 = _concept_by_shell(rep_1, "Item")
    assert item_20.spine_metrics.entrypoint_reach == 20
    assert len(item_20.reachable_entrypoints) == 20
    assert item_1.spine_metrics.entrypoint_reach == 1
    assert item_20.spine_score == item_1.spine_score


def test_flat_package_config_sprawl_and_carrier_sprawl(tmp_path: Path) -> None:
    root = _write_tree(
        tmp_path / "flatcfg",
        {
            "flatcfg/__init__.py": "",
            "flatcfg/config.py": """
import os

def load_dedicated() -> str:
    return os.getenv("DEDICATED_KEY", "")
""",
            "flatcfg/worker_a.py": """
import os

def read_a() -> str:
    return os.getenv("SHARED_FLAT_ENV", "")
""",
            "flatcfg/worker_b.py": """
import os

def read_b() -> str:
    return os.getenv("SHARED_FLAT_ENV", "")
""",
            "flatcfg/raw_loader.py": """
import yaml

def load_runtime_cfg() -> dict:
    with open("configs/runtime.yaml") as fh:
        raw = yaml.safe_load(fh)
    return raw
""",
            "flatcfg/step_a.py": """
from flatcfg.raw_loader import load_runtime_cfg

def run_step_a() -> str:
    cfg = load_runtime_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
            "flatcfg/step_b.py": """
from flatcfg.raw_loader import load_runtime_cfg

def run_step_b() -> str:
    cfg = load_runtime_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
        },
    )
    _, report = analyze_paths([root], AnalyzeOptions(min_modules=1))

    shared_env = _concept_by_shell(report, "SHARED_FLAT_ENV")
    assert "CONFIG_SPRAWL" in shared_env.pattern_tags
    assert shared_env.friction_breakdown.contract_leak >= 20.0
    assert all(
        "components" not in site.detail
        for site in shared_env.friction_sites
        if site.kind == "config_sprawl"
    )

    dedicated_entries = [ci for ci in report.config_ingress if ci.key == "DEDICATED_KEY"]
    assert len(dedicated_entries) == 1
    assert dedicated_entries[0].status == "centralized_raw"
    assert not any(
        "DEDICATED_KEY" in c.canonical_name or any(s.name == "DEDICATED_KEY" for s in c.shells)
        for c in report.concepts
    )

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    assert carriers == []

    # Test modules must be excluded from carrier sprawl counts and sites when include_tests=True.
    test_only_dir = _write_tree(
        tmp_path / "flatcfg_test",
        {
            "fc/__init__.py": "",
            "fc/raw_loader.py": """
import yaml

def load_runtime_cfg() -> dict:
    with open("configs/runtime.yaml") as fh:
        raw = yaml.safe_load(fh)
    return raw
""",
            "fc/test_cfg.py": """
from fc.raw_loader import load_runtime_cfg

def test_read() -> str:
    cfg = load_runtime_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
        },
    )
    _, rep_test = analyze_paths([test_only_dir], AnalyzeOptions(min_modules=1, include_tests=True))
    assert not any(
        "CONFIG_SPRAWL" in c.pattern_tags for c in rep_test.concepts if c.primary_kind == "carrier"
    )
    mixed_dir = _write_tree(
        tmp_path / "flatcfg_mixed",
        {
            "fc/__init__.py": "",
            "fc/raw_loader.py": """
import yaml

def load_runtime_cfg() -> dict:
    with open("configs/runtime.yaml") as fh:
        raw = yaml.safe_load(fh)
    return raw
""",
            "fc/worker.py": """
from fc.raw_loader import load_runtime_cfg

def run_worker() -> str:
    cfg = load_runtime_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
            "fc/test_cfg.py": """
from fc.raw_loader import load_runtime_cfg

def test_read() -> str:
    cfg = load_runtime_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
        },
    )
    _, rep_mixed = analyze_paths([mixed_dir], AnalyzeOptions(min_modules=1, include_tests=True))
    mixed_carriers = [c for c in rep_mixed.concepts if c.primary_kind == "carrier"]
    assert mixed_carriers == []


def test_cohesion_bloat_module_threshold_and_explicit_components(tmp_path: Path) -> None:
    base_files = {
        "flatapp/__init__.py": "",
        "flatapp/model.py": _wide_model_src("WideModel", 16),
        "flatapp/r1.py": (
            "from flatapp.model import WideModel\n"
            "def f1(m: WideModel) -> str:\n    return m.f01 + m.f02\n"
        ),
        "flatapp/r2.py": (
            "from flatapp.model import WideModel\n"
            "def f2(m: WideModel) -> str:\n    return m.f05 + m.f06\n"
        ),
        "flatapp/r3.py": (
            "from flatapp.model import WideModel\n"
            "def f3(m: WideModel) -> str:\n    return m.f09 + m.f10\n"
            "def f3b(m: WideModel) -> str:\n    return m.f11\n"
        ),
    }
    dir_3 = _write_tree(tmp_path / "three_mods", base_files)
    _, rep_3 = analyze_paths([dir_3], AnalyzeOptions(min_modules=1))
    assert "COHESION_BLOAT" not in _concept_by_shell(rep_3, "WideModel").pattern_tags

    dir_4 = _write_tree(
        tmp_path / "four_mods",
        {
            **base_files,
            "flatapp/r4.py": (
                "from flatapp.model import WideModel\n"
                "def f4(m: WideModel) -> str:\n    return m.f13 + m.f14\n"
            ),
        },
    )
    _, rep_4 = analyze_paths([dir_4], AnalyzeOptions(min_modules=1))
    assert "COHESION_BLOAT" in _concept_by_shell(rep_4, "WideModel").pattern_tags

    # Explicit .codespine.toml components lower the threshold back to 3 explicit components.
    dir_3_exp = _write_tree(
        tmp_path / "three_explicit",
        {
            **base_files,
            ".codespine.toml": (
                'components = ["flatapp.r1", "flatapp.r2", "flatapp.r3", "flatapp.model"]\n'
            ),
        },
    )
    _, rep_3_exp = analyze_paths([dir_3_exp], AnalyzeOptions(min_modules=1))
    assert "COHESION_BLOAT" in _concept_by_shell(rep_3_exp, "WideModel").pattern_tags

    # Orthogonal-slice table carrier follows the same 3-vs-4 module rule.
    writes = "\n    ".join(f'bag["k{i:02d}"] = "v"' for i in range(1, 11))
    carrier_base = {
        "cp/__init__.py": "",
        "cp/prod.py": f"""
from pandas import DataFrame
from cp.c1 import r1
from cp.c2 import r2, r2b
from cp.c3 import r3, r3b

def build(bag: DataFrame) -> str:
    {writes}
    return r1(bag) + r2(bag) + r2b(bag) + r3(bag) + r3b(bag)
""",
        "cp/c1.py": (
            "from pandas import DataFrame\n"
            'def r1(bag: DataFrame) -> str:\n    return str(bag["k01"]) + str(bag["k02"])\n'
        ),
        "cp/c2.py": (
            "from pandas import DataFrame\n"
            'def r2(bag: DataFrame) -> str:\n    return str(bag["k03"]) + str(bag["k04"])\n'
            'def r2b(bag: DataFrame) -> str:\n    return str(bag["k05"]) + str(bag["k06"])\n'
        ),
        "cp/c3.py": (
            "from pandas import DataFrame\n"
            'def r3(bag: DataFrame) -> str:\n    return str(bag["k07"]) + str(bag["k08"])\n'
            'def r3b(bag: DataFrame) -> str:\n    return str(bag["k09"]) + str(bag["k10"])\n'
        ),
    }
    carrier_3_dir = _write_tree(tmp_path / "carrier3", carrier_base)
    _, rep_c3 = analyze_paths([carrier_3_dir], AnalyzeOptions(min_modules=1))
    c3 = next(c for c in rep_c3.concepts if c.primary_kind == "carrier")
    assert "COHESION_BLOAT" not in c3.pattern_tags

    carrier_4_dir = _write_tree(
        tmp_path / "carrier4",
        {
            **carrier_base,
            "cp/prod.py": carrier_base["cp/prod.py"].replace(
                "from cp.c3 import r3, r3b", "from cp.c3 import r3\nfrom cp.c4 import r3b"
            ),
            "cp/c3.py": (
                "from pandas import DataFrame\n"
                'def r3(bag: DataFrame) -> str:\n    return str(bag["k07"]) + str(bag["k08"])\n'
            ),
            "cp/c4.py": (
                "from pandas import DataFrame\n"
                'def r3b(bag: DataFrame) -> str:\n    return str(bag["k09"]) + str(bag["k10"])\n'
            ),
        },
    )
    _, rep_c4 = analyze_paths([carrier_4_dir], AnalyzeOptions(min_modules=1))
    c4 = next(c for c in rep_c4.concepts if c.primary_kind == "carrier")
    assert "COHESION_BLOAT" in c4.pattern_tags

    # Explicit components lower the carrier orthogonal-slice threshold back to 3 components.
    carrier_3_exp_dir = _write_tree(
        tmp_path / "carrier3_explicit",
        {
            **carrier_base,
            ".codespine.toml": 'components = ["cp.c1", "cp.c2", "cp.c3", "cp.prod"]\n',
        },
    )
    _, rep_c3_exp = analyze_paths([carrier_3_exp_dir], AnalyzeOptions(min_modules=1))
    c3_exp = next(c for c in rep_c3_exp.concepts if c.primary_kind == "carrier")
    assert "COHESION_BLOAT" in c3_exp.pattern_tags


def test_encapsulation_boundaries_flat_cross_pkg_and_explicit_components(tmp_path: Path) -> None:
    flat_files = {
        "flatpkg/__init__.py": "",
        "flatpkg/_internal.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class SecretToken:
    token_id: str
    issuer: str
    scope: str
""",
        "flatpkg/items.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class GuardedItem:
    item_id: str
    label: str

    @classmethod
    def from_dict(cls, raw: dict) -> "GuardedItem":
        return cls(**raw)
""",
        "flatpkg/consumer.py": """
from flatpkg._internal import SecretToken
from flatpkg.items import GuardedItem

def read_secret(tok: SecretToken) -> str:
    return tok.issuer

def load_unsafe(payload: dict) -> str:
    item = GuardedItem(**payload)
    return item.item_id
""",
        "flatpkg/sub/__init__.py": "",
        "flatpkg/sub/child.py": """
from flatpkg._internal import SecretToken

def read_from_child(tok: SecretToken) -> str:
    return tok.scope
""",
    }
    flat_dir = _write_tree(tmp_path / "flat_default", flat_files)
    _, rep_flat = analyze_paths([flat_dir], AnalyzeOptions(min_modules=1))
    # Same flat package & child->parent (same_or_ancestor_pkg) do not trigger bypasses.
    assert "PRIVATE_BYPASS" not in _concept_by_shell(rep_flat, "SecretToken").pattern_tags
    assert "CONSTRUCTOR_BYPASS" not in _concept_by_shell(rep_flat, "GuardedItem").pattern_tags

    # Explicit components split a flat package and trigger both bypass rules.
    flat_exp_dir = _write_tree(
        tmp_path / "flat_explicit",
        {
            **flat_files,
            ".codespine.toml": (
                'components = ["flatpkg.consumer", "flatpkg._internal", "flatpkg.items"]\n'
            ),
        },
    )
    _, rep_flat_exp = analyze_paths([flat_exp_dir], AnalyzeOptions(min_modules=1))
    assert "PRIVATE_BYPASS" in _concept_by_shell(rep_flat_exp, "SecretToken").pattern_tags
    assert "CONSTRUCTOR_BYPASS" in _concept_by_shell(rep_flat_exp, "GuardedItem").pattern_tags

    # Cross-subpackage access without explicit components triggers both bypasses.
    multi_dir = _write_tree(
        tmp_path / "multi_pkg",
        {
            "ws/__init__.py": "",
            "ws/auth/__init__.py": "",
            "ws/auth/_internal.py": flat_files["flatpkg/_internal.py"],
            "ws/items/__init__.py": "",
            "ws/items/models.py": flat_files["flatpkg/items.py"],
            "ws/api/__init__.py": "",
            "ws/api/consumer.py": flat_files["flatpkg/consumer.py"]
            .replace("flatpkg._internal", "ws.auth._internal")
            .replace("flatpkg.items", "ws.items.models"),
        },
    )
    _, rep_multi = analyze_paths([multi_dir], AnalyzeOptions(min_modules=1))
    assert "PRIVATE_BYPASS" in _concept_by_shell(rep_multi, "SecretToken").pattern_tags
    assert "CONSTRUCTOR_BYPASS" in _concept_by_shell(rep_multi, "GuardedItem").pattern_tags


def test_explicit_data_markers_override_method_count_with_suffix_guard(tmp_path: Path) -> None:
    files = {
        "domain/__init__.py": "",
        "domain/models.py": """
from dataclasses import dataclass
from pydantic import BaseModel

@dataclass(frozen=True)
class MoneyAmount:
    amount_minor: int
    currency_code: str
    scale_digits: int

    def add(self, other: "MoneyAmount") -> "MoneyAmount":
        return MoneyAmount(
            self.amount_minor + other.amount_minor, self.currency_code, self.scale_digits
        )

    def sub(self, other: "MoneyAmount") -> "MoneyAmount":
        return MoneyAmount(
            self.amount_minor - other.amount_minor, self.currency_code, self.scale_digits
        )

    def mul(self, k: int) -> "MoneyAmount":
        return MoneyAmount(self.amount_minor * k, self.currency_code, self.scale_digits)

    def neg(self) -> "MoneyAmount":
        return MoneyAmount(-self.amount_minor, self.currency_code, self.scale_digits)

class PricePlan(BaseModel):
    base_minor: int
    plan_code: str
    billing_cycle: str

    def annual(self) -> int:
        return self.base_minor * 12

    def quarterly(self) -> int:
        return self.base_minor * 3

    def monthly(self) -> int:
        return self.base_minor

@dataclass
class OrderService:
    order_ref: str
    endpoint: str
    timeout_s: int

    def dispatch(self) -> str:
        return self.endpoint

class PlainEntity:
    def __init__(self, entity_id: str, title: str) -> None:
        self.entity_id = entity_id
        self.title = title

    def mutate(self) -> None:
        self.title = self.title.upper()
""",
        "reporting/__init__.py": "",
        "reporting/twins.py": """
from dataclasses import dataclass
from domain.models import MoneyAmount, OrderService, PlainEntity, PricePlan

@dataclass(frozen=True)
class LedgerMoney:
    amount_minor: int
    currency_code: str
    scale_digits: int

@dataclass(frozen=True)
class PlanCopy:
    base_minor: int
    plan_code: str
    billing_cycle: str

def use_all(
    m: MoneyAmount, p: PricePlan, s: OrderService, e: PlainEntity
) -> tuple[LedgerMoney, PlanCopy]:
    return (
        LedgerMoney(m.amount_minor, m.currency_code, m.scale_digits),
        PlanCopy(p.base_minor, p.plan_code, p.billing_cycle),
    )
""",
    }
    default_dir = _write_tree(tmp_path / "default_cfg", files)
    _, rep = analyze_paths([default_dir], AnalyzeOptions(min_modules=1))

    assert "PARALLEL_SHADOWS" in _concept_by_shell(rep, "MoneyAmount").pattern_tags
    assert "PARALLEL_SHADOWS" in _concept_by_shell(rep, "PricePlan").pattern_tags
    names = {sh.name for c in rep.concepts for sh in c.shells}
    assert "OrderService" not in names
    assert "PlainEntity" not in names

    # Overriding ignore_types=[] allows suffix-only @dataclass OrderService to be kept as data.
    unignored_dir = _write_tree(
        tmp_path / "no_ignore",
        {**files, ".codespine.toml": "ignore_types = []\n"},
    )
    _, rep_unignored = analyze_paths([unignored_dir], AnalyzeOptions(min_modules=1))
    unignored_names = {sh.name for c in rep_unignored.concepts for sh in c.shells}
    assert "OrderService" in unignored_names
    assert "PlainEntity" not in unignored_names


def test_v4_ir_roundtrip_preserves_readonly_observation_fields() -> None:
    facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=("python",),
        roots=(".",),
        modules=(
            ModuleFacts(
                module_id="pkg.a",
                package_id="pkg",
                file_path="pkg/a.py",
                language="python",
                root_scope="pkg",
                component_id="pkg.custom",
            ),
        ),
    )
    assert CodeFacts.from_json(facts.to_json()) == facts

    metrics = SpineMetrics(
        root_scope_reach=2,
        component_reach=4,
        package_reach=3,
        module_reach=6,
        function_touch_count=7,
        boundary_edge_count=5,
        producer_count=2,
        consumer_count=4,
        entrypoint_reach=20,
    )
    report = AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=(".",),
        concepts=(
            DataConcept(
                concept_id="typed:pkg.a.Item",
                canonical_name="Item",
                primary_kind="typed",
                spine_score=60.87,
                spine_metrics=metrics,
                friction_score=0.0,
                friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0),
                zone="healthy_spine",
                pattern_tags=("HEALTHY_SPINE",),
                aliases={},
                shells=(),
                relations=(),
                field_diff=FieldDiff((), {}, ()),
                producers=(),
                consumers=(),
                friction_sites=(),
                reachable_entrypoints=("ep:1", "ep:2"),
            ),
        ),
    )
    roundtripped = AnalysisReport.from_json(report.to_json())
    assert roundtripped == report
    assert roundtripped.concepts[0].spine_metrics.component_reach == 4
    assert roundtripped.concepts[0].spine_metrics.root_scope_reach == 2
    assert roundtripped.concepts[0].spine_metrics.entrypoint_reach == 20
