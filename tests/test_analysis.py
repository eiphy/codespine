"""Focused tests for codespine v3 IR roundtrip, polymorphic shells, relations, 4-axis & DAG."""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest

import codespine.analysis
import codespine.analysis.clustering
import codespine.analysis.entrypoints
import codespine.analysis.scoring
from codespine.analysis import analyze_facts
from codespine.compare import compare_reports
from codespine.config import CodeSpineConfig
from codespine.ir.facts import (
    FACTS_SCHEMA_VERSION,
    CodeFacts,
    ImportFact,
    ModuleFacts,
    ParamFact,
    TypeFact,
)
from codespine.ir.report import REPORT_SCHEMA_VERSION, AnalysisReport
from codespine.pipeline import AnalyzeOptions, analyze_paths

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def test_alias_propagation_and_hub_barrier_prevent_collapse(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path,
        {
            "shared/validate.py": """
def validate(item):
    return item
""",
            "pkg_alpha/model.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class AlphaSpine:
    alpha_id: str
    symbol: str
    weight: float
""",
            "pkg_alpha/flow.py": """
from pkg_alpha.model import AlphaSpine
from shared.validate import validate

def make_alpha() -> AlphaSpine:
    root = AlphaSpine(alpha_id="1", symbol="BTC", weight=0.5)
    return step_one(root)

def step_one(primary: AlphaSpine) -> AlphaSpine:
    return step_two(primary)

def step_two(node):
    return validate(node)
""",
            "pkg_beta/models.py": """
from dataclasses import dataclass
from shared.validate import validate

@dataclass
class M1:
    f1: int

@dataclass
class M2:
    f2: int

@dataclass
class M3:
    f3: int

@dataclass
class M4:
    f4: int

@dataclass
class M5:
    f5: int

@dataclass
class M6:
    f6: int

@dataclass
class M7:
    f7: int

@dataclass
class M8:
    f8: int

def touch_all() -> None:
    a, b, c, d = M1(1), M2(2), M3(3), M4(4)
    e, f, g, h = M5(5), M6(6), M7(7), M8(8)
    validate(a)
    validate(b)
    validate(c)
    validate(d)
    validate(e)
    validate(f)
    validate(g)
    validate(h)
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    alpha_concepts = [c for c in report.concepts if c.canonical_name == "AlphaSpine"]
    assert len(alpha_concepts) == 1
    alpha = alpha_concepts[0]
    assert {"root", "primary", "node"} <= set(alpha.aliases.keys())
    assert {sh.name for sh in alpha.shells} == {"AlphaSpine"}


def test_parallel_shadows_schema_churn_private_bypass_and_constructors(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path,
        {
            "core/order.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class Order:
    order_id: str
    symbol: str
    qty: float
    price: float

    @classmethod
    def from_raw(cls, raw: dict) -> "Order":
        return cls(**raw)

def _internal_copy(order: Order) -> Order:
    return order
""",
            "shadow/dto.py": """
from dataclasses import dataclass

@dataclass
class OrderShadow:
    order_id: str
    symbol: str
    qty: float
    limit_price: float
""",
            "exec_a/handler.py": """
import yaml
from core.order import Order, _internal_copy

def run_manual(raw: dict) -> Order:
    cfg = yaml.safe_load(open("configs/live.yaml"))
    direct = Order(**raw)
    _internal_copy(direct)
    return direct
""",
            "exec_b/consumer.py": """
import yaml
from core.order import Order

def read_cfg(o: Order) -> str:
    cfg = yaml.safe_load(open("configs/live.yaml"))
    return o.symbol
""",
            "pipeline_a/frames.py": """
def ingest_table(df):
    cols = df.select("timestamp", "symbol", "close", "volume")
    return cols
""",
            "pipeline_b/frames.py": """
def norm_table(frame):
    step = frame.select("timestamp", "symbol", "close", "volume")
    renamed = step.rename({"close": "close_price"})
    return renamed
""",
            "legacy/_unused.py": """
from dataclasses import dataclass

@dataclass
class LegacyOrder:
    legacy_id: str
    amount: float
""",
            "stable/spine.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class AccountBalance:
    account: str
    currency: str
    amount: float
""",
            "stable_use_a/reader.py": """
from stable.spine import AccountBalance

def read_a(account_balance: AccountBalance) -> float:
    return account_balance.amount
""",
            "stable_use_b/writer.py": """
from stable.spine import AccountBalance

def write_b(account_balance: AccountBalance) -> AccountBalance:
    return account_balance
""",
            "stable_use_c/audit.py": """
from stable.spine import AccountBalance

def audit_c(account_balance: AccountBalance) -> str:
    return account_balance.currency
""",
            "stable_use_d/report.py": """
from stable.spine import AccountBalance

def report_d(account_balance: AccountBalance) -> str:
    return f"{account_balance.account}:{account_balance.amount}"
""",
            "stable_use_e/export.py": """
from stable.spine import AccountBalance

def export_e(account_balance: AccountBalance) -> str:
    return f"{account_balance.account}:{account_balance.currency}"
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    assert report.schema_version == REPORT_SCHEMA_VERSION
    assert AnalysisReport.from_json(report.to_json()) == report

    by_name = {c.canonical_name: c for c in report.concepts}

    order_c = by_name["Order"]
    assert "PARALLEL_SHADOWS" in order_c.pattern_tags
    assert "PRIVATE_BYPASS" in order_c.pattern_tags
    assert "CONSTRUCTOR_BYPASS" in order_c.pattern_tags
    assert "CROSS_BOUNDARY_REPARSE" in order_c.pattern_tags
    assert "SCHEMA_CHURN" not in order_c.pattern_tags
    assert order_c.friction_breakdown.schema_churn == 0.0
    assert order_c.friction_breakdown.split_identity == 35.0
    assert order_c.friction_breakdown.contract_leak == 30.0
    assert set(order_c.field_diff.shared_fields) == {"order_id", "symbol", "qty"}
    assert order_c.zone == "refactor_hotspot"
    assert any(
        sh.shell_kind == "anchor" and sh.name == "configs/live.yaml" for sh in order_c.shells
    )

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    assert len(carriers) == 1
    assert all(sh.detail_kind == "table" for sh in carriers[0].shells)
    assert "SCHEMA_CHURN" not in carriers[0].pattern_tags
    assert carriers[0].friction_breakdown.schema_churn == 0.0
    assert carriers[0].field_diff.rename_pairs == ()

    zombie = by_name["LegacyOrder"]
    assert zombie.zone == "zombie"
    assert "ZOMBIE_MODEL" in zombie.pattern_tags
    assert zombie.concept_id in report.summary.zombie_ids

    healthy = by_name["AccountBalance"]
    assert healthy.zone == "healthy_spine"
    assert "HEALTHY_SPINE" in healthy.pattern_tags
    assert healthy.friction_score == 0.0
    assert healthy.concept_id in report.summary.healthy_spine_ids


def test_zero_runtime_deps_and_strict_dependency_dag() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "0.2.1"
    assert pyproject["project"]["dependencies"] == []

    src_root = REPO_ROOT / "src" / "codespine"
    allowed_ast_files = {
        (src_root / "analysis" / "_hygiene_ast.py").resolve(),
        (src_root / "analysis" / "hygiene.py").resolve(),
        (src_root / "parsers" / "python.py").resolve(),
        (src_root / "parsers" / "_python_body.py").resolve(),
        (src_root / "parsers" / "_python_entrypoints.py").resolve(),
        (src_root / "parsers" / "_python_flow.py").resolve(),
        (src_root / "parsers" / "_python_types.py").resolve(),
        (src_root / "parsers" / "_python_anchors.py").resolve(),
        (src_root / "parsers" / "_python_aliases.py").resolve(),
        (src_root / "parsers" / "_python_chains.py").resolve(),
        (src_root / "parsers" / "_python_module.py").resolve(),
    }

    for py_file in sorted(src_root.rglob("*.py")):
        source_text = py_file.read_text(encoding="utf-8")
        assert len(source_text.splitlines()) < 800, f"File exceeds 800 lines: {py_file}"
        tree = ast.parse(source_text, filename=str(py_file))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)

        if py_file.resolve() not in allowed_ast_files:
            assert "ast" not in imports, f"Unexpected `import ast` in {py_file}"

        rel = py_file.relative_to(src_root).as_posix()
        if rel == "parsers/_python_types.py":
            assert "codespine.parsers.python" not in imports
            assert "codespine.parsers._python_body" not in imports
        if rel == "parsers/_python_anchors.py":
            assert "codespine.parsers.python" not in imports
            assert "codespine.parsers._python_body" not in imports
            assert "codespine.parsers._python_types" not in imports
        if rel in {
            "parsers/_python_flow.py",
            "parsers/_python_aliases.py",
            "parsers/_python_chains.py",
            "parsers/_python_module.py",
        }:
            assert "codespine.parsers.python" not in imports
            assert "codespine.parsers._python_body" not in imports
        if rel == "parsers/_python_entrypoints.py":
            assert "codespine.parsers.python" not in imports
            assert "codespine.parsers._python_body" not in imports
        if rel == "parsers/_python_body.py":
            assert "codespine.parsers.python" not in imports
        if rel == "pipeline.py":
            assert "codespine.parsers.python" not in imports
        if rel == "_gitignore.py":
            assert not any(imp.startswith("codespine.") for imp in imports)
        if rel == "_git_snapshot.py":
            assert not any(imp.startswith("codespine.") for imp in imports)
        if rel == "config.py":
            for imp in imports:
                if imp.startswith("codespine."):
                    assert imp in {"codespine.ir.boundary", "codespine.ir.report"}
        if rel == "discovery.py":
            assert not any(
                imp.startswith(
                    (
                        "codespine.parsers",
                        "codespine.analysis",
                        "codespine.renderers",
                        "codespine.compare",
                        "codespine.pipeline",
                    )
                )
                for imp in imports
            )
            for imp in imports:
                if imp.startswith("codespine."):
                    assert imp in {
                        "codespine._gitignore",
                        "codespine.ir.boundary",
                        "codespine.ir.facts",
                    }
        if rel == "analysis/_signals.py":
            assert "codespine.analysis.clustering" not in imports
            assert "codespine.analysis._typed_clustering" not in imports
        if rel == "analysis/entrypoints.py":
            assert "codespine.analysis.clustering" not in imports
            assert "codespine.analysis._typed_clustering" not in imports
            assert "codespine.analysis.scoring" not in imports
        if rel == "analysis/_typed_clustering.py":
            allowed_tc = {
                "codespine.analysis._aliases",
                "codespine.analysis._models",
                "codespine.analysis._inheritance",
                "codespine.analysis.relations",
            }
            for imp in imports:
                if imp.startswith("codespine."):
                    assert imp.startswith("codespine.ir.") or imp in allowed_tc
        if rel.startswith("ir/"):
            assert not any(
                imp.startswith(
                    (
                        "codespine.parsers",
                        "codespine.analysis",
                        "codespine.renderers",
                        "codespine.compare",
                        "codespine.config",
                        "codespine.pipeline",
                    )
                )
                for imp in imports
            )
            if rel in {"ir/_primitives.py", "ir/_report_items.py", "ir/health.py", "ir/hygiene.py"}:
                allowed_ir = set() if rel == "ir/_primitives.py" else {"codespine.ir._primitives"}
                assert not any(
                    imp not in allowed_ir and imp.startswith("codespine.") for imp in imports
                )
            elif rel == "ir/boundary.py":
                assert not any(
                    imp != "codespine.ir._primitives" and imp.startswith("codespine.")
                    for imp in imports
                )
            elif rel == "ir/_facts_items.py":
                assert not any(
                    imp not in {"codespine.ir._primitives", "codespine.ir.boundary"}
                    and imp.startswith("codespine.")
                    for imp in imports
                )
            elif rel == "ir/facts.py":
                assert not any(
                    imp
                    not in {
                        "codespine.ir._primitives",
                        "codespine.ir._facts_items",
                        "codespine.ir.boundary",
                    }
                    and imp.startswith("codespine.")
                    for imp in imports
                )
            elif rel == "ir/report.py":
                assert not any(
                    imp
                    not in {
                        "codespine.ir._primitives",
                        "codespine.ir._report_items",
                        "codespine.ir.boundary",
                        "codespine.ir.facts",
                        "codespine.ir.health",
                        "codespine.ir.hygiene",
                    }
                    and imp.startswith("codespine.")
                    for imp in imports
                )
            elif rel == "ir/diff.py":
                assert not any(
                    imp
                    not in {
                        "codespine.ir._primitives",
                        "codespine.ir._report_items",
                        "codespine.ir.health",
                        "codespine.ir.hygiene",
                    }
                    and imp.startswith("codespine.")
                    for imp in imports
                )
        elif rel.startswith("analysis/"):
            assert not any(
                imp.startswith(
                    (
                        "codespine.parsers",
                        "codespine.renderers",
                        "codespine.compare",
                        "codespine.pipeline",
                    )
                )
                for imp in imports
            )
        elif rel.startswith("compare/"):
            assert not any(
                imp.startswith(
                    (
                        "codespine.parsers",
                        "codespine.analysis",
                        "codespine.renderers",
                        "codespine.pipeline",
                        "codespine.cli",
                        "codespine.discovery",
                        "codespine.config",
                    )
                )
                for imp in imports
            )
            for imp in imports:
                if imp.startswith("codespine."):
                    assert imp.startswith(("codespine.ir.", "codespine.compare."))
        elif rel in {
            "renderers/_html_css.py",
            "renderers/_html_chart_js.py",
            "renderers/_html_js.py",
        }:
            assert not any(imp.startswith("codespine.") for imp in imports)
        elif rel.startswith("renderers/") and rel != "renderers/__init__.py":
            for imp in imports:
                if imp.startswith("codespine."):
                    allowed_ren = {"codespine.ir.report", "codespine.renderers.base"}
                    if rel in {"renderers/markdown.py", "renderers/bundle.py"}:
                        allowed_ren = allowed_ren | {"codespine.renderers._focus"}
                    if rel == "renderers/diff_markdown.py":
                        allowed_ren = {
                            "codespine.ir.diff",
                            "codespine.ir.health",
                            "codespine.renderers.base",
                        }
                    if rel == "renderers/json_renderer.py":
                        allowed_ren = allowed_ren | {"codespine.ir.diff"}
                    if rel == "renderers/html.py":
                        allowed_ren = allowed_ren | {
                            "codespine.renderers._html_css",
                            "codespine.renderers._html_chart_js",
                            "codespine.renderers._html_js",
                        }
                    assert imp in allowed_ren

    assert not (REPO_ROOT / "AGENTS.md").exists()
    forbidden_home = "/" + "home/"
    for text_file in [
        REPO_ROOT / "README.md",
        REPO_ROOT / "pyproject.toml",
        *sorted((REPO_ROOT / "src").rglob("*.py")),
        *sorted((REPO_ROOT / "tests").rglob("*.py")),
    ]:
        content = text_file.read_text(encoding="utf-8")
        assert forbidden_home not in content, f"Local absolute path found in {text_file}"


def test_disjoint_carriers_local_saturation_and_unrelated_method_isolation(
    tmp_path: Path,
) -> None:
    r1, r2 = AnalysisReport(), AnalysisReport()
    r1.summary.zone_counts["normal"] = 99
    assert "normal" not in r2.summary.zone_counts

    src = _write_tree(
        tmp_path,
        {
            "vcs/branch.py": """
from dataclasses import dataclass

@dataclass
class Branch:
    name: str

    def rename(self, new_name: str) -> None:
        self.name = new_name
""",
            "vcs/user.py": """
from vcs.branch import Branch

def show_branch(b: Branch) -> str:
    return b.name
""",
            "etl/bridge.py": """
def bridge(data):
    data["a"] = 1
    data["b"] = 2
    data["c"] = 3
    return data.rename({"a": "a_new"})
""",
            "same_mod/carriers.py": """
def read_orders():
    row = {"order_id": 1, "symbol": "BTC", "qty": 2}
    return row

def read_users():
    row = {"user_id": 1, "email": "a@b", "role": "admin"}
    return row

def has_local_only_dict(flag: str) -> int:
    rank_table = {"high": 0, "mid": 1, "low": 2, "idle": 3}
    return rank_table[flag]
""",
            "widgets/model.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class Widget:
    widget_id: str
    kind: str
""",
            "widgets/factory.py": """
from widgets.model import Widget

def load_widget(raw: dict) -> Widget:
    return Widget(widget_id=raw["id"], kind=raw["kind"])
""",
            "widgets/app.py": """
from widgets.factory import load_widget

def run_app(raw: dict) -> str:
    w = load_widget(raw)
    return w.widget_id
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    ids = [c.concept_id for c in report.concepts]
    assert len(ids) == len(set(ids)), f"Duplicate concept_ids: {ids}"

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    assert carriers == []

    by_name = {c.canonical_name: c for c in report.concepts}
    assert "SCHEMA_CHURN" not in by_name["Branch"].pattern_tags
    assert by_name["Branch"].friction_sites == ()
    assert "CONSTRUCTOR_BYPASS" not in by_name["Widget"].pattern_tags
    # Local 3-module single-component Widget saturates below SPINE_HIGH=45
    assert by_name["Widget"].spine_score < 45.0
    assert by_name["Widget"].zone == "normal"


def test_data_gate_preserves_rich_config_and_excludes_behaviors_and_renderers(
    tmp_path: Path,
) -> None:
    src = _write_tree(
        tmp_path,
        {
            "errors/defs.py": """
class RepoError(ValueError):
    code: int

class SubRepoError(RepoError):
    detail: str
""",
            "clients/a_client.py": """
class AlphaClient:
    timeout: float
    session: object
    base_url: str

    def fetch(self) -> str:
        return "a"
""",
            "renderers/html.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class DemoRenderer:
    @property
    def name(self) -> str:
        return "demo"

    def render(self, obj: object) -> str:
        return str(obj)
""",
            "handles/note_handle.py": """
class ActiveNote:
    def __init__(self, path: str, body: str) -> None:
        self._path = path
        self._body = body

    @property
    def body(self) -> str:
        return self._body

    def save(self) -> None: ...
    def publish(self) -> None: ...
    def render(self) -> None: ...
    def delete(self) -> None: ...
""",
            "configs/strategy.py": """
class RichConfig:
    def __init__(self, values: dict) -> None:
        self._values = values

    @property
    def symbol(self) -> str:
        return "BTC"

    @property
    def leverage(self) -> float:
        return 1.0

    @property
    def offset(self) -> str:
        return "0m"

    @classmethod
    def from_dict(cls, raw: dict) -> "RichConfig":
        return cls(raw)
""",
            "payloads/req.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class ReqData:
    symbol: str
    qty: float
""",
            "services/sender.py": """
from configs.strategy import RichConfig
from payloads.req import ReqData

class HttpStore:
    def __init__(self, cfg: RichConfig) -> None:
        self.cfg = cfg

    def send(self, req: ReqData) -> str:
        return req.symbol
""",
            "apps/caller_a.py": """
from configs.strategy import RichConfig
from services.sender import HttpStore
from payloads.req import ReqData

def run_a(store: HttpStore, cfg: RichConfig) -> str:
    req = ReqData(symbol=cfg.symbol, qty=1.0)
    return store.send(req)
""",
            "apps/caller_b.py": """
from configs.strategy import RichConfig

def run_b(cfg: RichConfig) -> float:
    return cfg.leverage
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    names = {c.canonical_name for c in report.concepts}
    for excluded in (
        "RepoError",
        "SubRepoError",
        "AlphaClient",
        "DemoRenderer",
        "ActiveNote",
        "HttpStore",
    ):
        assert excluded not in names
    assert report.stats.excluded_non_data_types == 6

    by_name = {c.canonical_name: c for c in report.concepts}
    assert "RichConfig" in by_name
    assert by_name["RichConfig"].shells[0].fields == ("symbol", "leverage", "offset")
    # The narrowed protection list (spine >= 60, friction < 10) leaves this mid-spine config normal.
    assert 45.0 <= by_name["RichConfig"].spine_score < 60.0
    assert by_name["RichConfig"].zone == "normal"
    assert by_name["ReqData"].spine_metrics.module_reach >= 2


def test_idf_anti_snowball_cross_comp_conv_bidir_and_layered_projection(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path,
        {
            "mod_g1/a.py": """
from dataclasses import dataclass

@dataclass
class JobStatus:
    id: str
    status: str
    error: str
    summary: str
    job_cron: str
""",
            "mod_g2/b.py": """
from dataclasses import dataclass

@dataclass
class PaymentStatus:
    id: str
    status: str
    error: str
    summary: str
    tx_hash: str
""",
            "chain_a/m.py": """
from dataclasses import dataclass

@dataclass
class ChainA:
    a1: str
    a2: str
    a3: str
    b1: str
""",
            "chain_b/m.py": """
from dataclasses import dataclass

@dataclass
class ChainB:
    a1: str
    a2: str
    a3: str
    b1: str
    c1: str
    c2: str
    c3: str
""",
            "chain_c/m.py": """
from dataclasses import dataclass

@dataclass
class ChainC:
    c1: str
    c2: str
    c3: str
    b1: str
""",
            "exec_pkg/mail.py": """
from dataclasses import dataclass
from sched_pkg.inbox import StoreInboxMsg

def _parse_json(raw: str) -> dict:
    return {"raw": raw}

@dataclass
class MailMsg:
    id: int
    ticket_id: str
    sender: str
    recipient: str
    kind: str
    body: str
    payload: dict
    delivered_at: str
    ref_msg_id: int
    created_at: str
    extra_a: str

    @classmethod
    def from_inbox_message(cls, msg: StoreInboxMsg) -> "MailMsg":
        payload = _parse_json(msg.payload_json)
        return cls(
            id=msg.id,
            ticket_id=msg.task_key,
            sender=msg.author if msg.author is not None else "system",
            recipient=msg.recipient,
            kind=msg.kind,
            body=msg.body,
            payload=payload,
            delivered_at=msg.delivered_at,
            ref_msg_id=msg.ref_msg_id,
            created_at=msg.created_at,
            extra_a="",
        )
""",
            "sched_pkg/inbox.py": """
from dataclasses import dataclass

@dataclass
class StoreInboxMsg:
    id: int
    task_key: str
    author: str
    recipient: str
    kind: str
    body: str
    payload_json: str
    delivered_at: str
    ref_msg_id: int
    created_at: str
    extra_c: str
""",
            # Unidirectional projection Entity -> ViewDTO + composite tuple loader must NOT merge
            "domain_pkg/entity.py": """
from dataclasses import dataclass

@dataclass
class ScheduledEntity:
    task_key: str
    stage: str
    queue: str
    priority: int
    rework_count: int
""",
            "view_pkg/runtime.py": """
from dataclasses import dataclass
from domain_pkg.entity import ScheduledEntity

@dataclass
class EntityRuntimeView:
    stage: str
    queue: str
    rework_count: int
    started: bool
    plan_done: int
    plan_total: int
    latest_kind: str

def build_runtime_view(entity: ScheduledEntity) -> EntityRuntimeView:
    return EntityRuntimeView(
        stage=entity.stage,
        queue=entity.queue,
        rework_count=entity.rework_count,
        started=True,
        plan_done=0,
        plan_total=1,
        latest_kind="ok",
    )

def load_state_tuple() -> tuple[tuple[ScheduledEntity, ...], dict[str, EntityRuntimeView]]:
    return (), {}
""",
            "backend_pkg/turn.py": """
from dataclasses import dataclass

@dataclass
class TurnRes:
    status: str
    error: str
    duration_seconds: float
    session_ref: str
    exit_signal: str
    num_turns: int
    transcript_path: str

def collect_turn() -> TurnRes:
    return TurnRes("ok", "", 1.0, "s", "", 1, "p")
""",
            "dispatch_pkg/launch.py": """
from dataclasses import dataclass
from backend_pkg.turn import TurnRes, collect_turn

@dataclass
class LaunchRes:
    status: str
    error: str
    duration_seconds: float
    session_ref: str
    exit_signal: str
    exit_code: int
    output_path: str

def parse_outcome(task_id: str) -> LaunchRes:
    turn_out: TurnRes = collect_turn()
    return LaunchRes(
        status=turn_out.status, error=turn_out.error,
        duration_seconds=turn_out.duration_seconds,
        session_ref=turn_out.session_ref, exit_signal=turn_out.exit_signal, exit_code=0,
        output_path="",
    )
""",
            "dispatch_pkg/bridge.py": """
from backend_pkg.turn import TurnRes
from dispatch_pkg.launch import LaunchRes

def launch_to_turn(outcome: LaunchRes) -> TurnRes:
    return TurnRes(
        status=outcome.status, error=outcome.error,
        duration_seconds=outcome.duration_seconds,
        session_ref=outcome.session_ref, exit_signal=outcome.exit_signal, num_turns=0,
        transcript_path="",
    )
""",
            "dispatch_pkg/cleanup.py": """
from dataclasses import dataclass

@dataclass
class CleanupRes:
    status: str
    error: str
    quarantine_dir: str
    quarantined_assets: tuple[str, ...]
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    by_name = {c.canonical_name: c for c in report.concepts}

    assert "JobStatus" in by_name and "PaymentStatus" in by_name
    assert len(by_name["JobStatus"].shells) == 1
    assert "PARALLEL_SHADOWS" not in by_name["JobStatus"].pattern_tags

    for c in report.concepts:
        sh_names = {sh.name for sh in c.shells}
        assert not ({"ChainA", "ChainB", "ChainC"} <= sh_names)

    mail_c = next(
        c for c in report.concepts if {s.name for s in c.shells} >= {"MailMsg", "StoreInboxMsg"}
    )
    assert "PARALLEL_SHADOWS" in mail_c.pattern_tags
    assert "SCHEMA_CHURN" in mail_c.pattern_tags
    assert mail_c.friction_breakdown.split_identity >= 24.0
    assert mail_c.friction_breakdown.schema_churn >= 18.0
    assert {
        ("task_key", "ticket_id"),
        ("author", "sender"),
        ("payload_json", "payload"),
    } <= set(mail_c.field_diff.rename_pairs)
    assert mail_c.shell_flow_pattern == "unidirectional"
    assert len(mail_c.shell_flows) == 1
    assert mail_c.shell_flows[0].direction == "unidirectional"
    assert mail_c.shell_flows[0].target_shell == "exec_pkg.mail.MailMsg"

    # Composite tuple loader does NOT falsely merge ScheduledEntity and EntityRuntimeView
    assert "ScheduledEntity" in by_name and "EntityRuntimeView" in by_name
    sched_c = by_name["ScheduledEntity"]
    view_c = by_name["EntityRuntimeView"]
    assert "PARALLEL_SHADOWS" not in sched_c.pattern_tags
    assert any(
        r.kind == "layered_projection"
        and r.direction == "outbound"
        and r.target_concept_id == view_c.concept_id
        for r in sched_c.relations
    )
    assert any(
        r.kind == "layered_projection"
        and r.direction == "inbound"
        and r.target_concept_id == sched_c.concept_id
        for r in view_c.relations
    )

    turn_c = next(
        c for c in report.concepts if {s.name for s in c.shells} & {"TurnRes", "LaunchRes"}
    )
    turn_shells = {s.name for s in turn_c.shells}
    assert turn_shells == {"TurnRes", "LaunchRes"}
    assert "PARALLEL_SHADOWS" in turn_c.pattern_tags
    assert "CleanupRes" not in turn_shells
    assert turn_c.shell_flow_pattern == "bidirectional"
    assert len(turn_c.shell_flows) == 1
    assert turn_c.shell_flows[0].direction == "bidirectional"


def test_v31_denoise_self_parsers_private_bypass_anchors_unpack_and_role_gates(
    tmp_path: Path,
) -> None:
    src = _write_tree(
        tmp_path,
        {
            # 1. Self-parser & same-component dict must NOT produce PARALLEL_SHADOWS or carrier[...]
            "turn_pkg/report.py": """
from dataclasses import dataclass

SCHEMA_TAG = "turn-report/v1"

@dataclass(frozen=True)
class TurnReport:
    task_key: str
    stage_name: str
    elapsed_sec: float

    @classmethod
    def from_row(cls, row: dict) -> "TurnReport":
        return cls(
            task_key=str(row["task_key"]),
            stage_name=str(row["stage_name"]),
            elapsed_sec=float(row["elapsed_sec"]),
        )

def parse_turn_report(obj: dict) -> TurnReport:
    return TurnReport(
        task_key=str(obj["task_key"]),
        stage_name=str(obj["stage_name"]),
        elapsed_sec=float(obj["elapsed_sec"]),
    )
""",
            "turn_pkg/adapter.py": """
def build_internal_dict(row: dict) -> dict:
    copied = {
        "task_key": row["task_key"],
        "stage_name": row["stage_name"],
        "elapsed_sec": row["elapsed_sec"],
    }
    return copied
""",
            "turn_pkg/local_user.py": """
from turn_pkg.report import TurnReport

def forward_turn(**kwargs) -> TurnReport:
    return TurnReport(**kwargs)

def clone_turn(t: TurnReport) -> TurnReport:
    d = t.to_dict()
    return TurnReport(**d)
""",
            # 2. Cross-component unadapted dict STILL triggers PARALLEL_SHADOWS
            "ext_shadow/carrier_only.py": """
def emit_external_turn(task_key: str, stage_name: str, elapsed_sec: float) -> dict:
    payload = {"task_key": task_key, "stage_name": stage_name, "elapsed_sec": elapsed_sec}
    return payload
""",
            # 3. Parent shared internal exemption + target-scoped PRIVATE_BYPASS + tiered scoring
            "corp/container/__init__.py": "",
            "corp/container/_shared.py": """
def _shared_util(x: str) -> str:
    return x.strip()
""",
            "corp/container/s1/__init__.py": "",
            "corp/container/s1/models.py": """
from dataclasses import dataclass

@dataclass
class S1Model:
    item_id: str
    label: str

@dataclass
class _S1Private:
    secret_id: str

def _s1_priv_fn(pub_other: "PublicForeign", local: S1Model) -> S1Model:
    return local
""",
            "corp/container/s1/use.py": """
from corp.container._shared import _shared_util

def clean_use(val: str) -> str:
    return _shared_util(val)
""",
            "corp/container/s2/__init__.py": "",
            "corp/container/s2/caller.py": """
from corp.container.s1.models import _S1Private, _s1_priv_fn
from foreign_pub.model import PublicForeign

def bad_s2(f: PublicForeign, m) -> object:
    _ = _S1Private("x")
    return _s1_priv_fn(f, m)
""",
            "corp/container/s3/__init__.py": "",
            "corp/container/s3/caller.py": """
from corp.container.s1.models import S1Model

def ok_s3(m: S1Model) -> str:
    return m.label
""",
            "foreign_pub/model.py": """
from dataclasses import dataclass

@dataclass
class PublicForeign:
    fid: str
    code: str
""",
            "foreign_pub/use.py": """
from foreign_pub.model import PublicForeign

def read_foreign(f: PublicForeign) -> str:
    return f.fid
""",
            # 4. Two-site private_bypass reaches 20.0 independently
            "two_priv/defs.py": """
from dataclasses import dataclass

@dataclass
class TwoPrivModel:
    key: str

def _priv_gate(m: TwoPrivModel) -> TwoPrivModel:
    return m
""",
            "two_priv_a/use.py": """
from two_priv.defs import _priv_gate, TwoPrivModel

def a(m: TwoPrivModel) -> str:
    return _priv_gate(m).key
""",
            "two_priv_b/use.py": """
from two_priv.defs import _priv_gate, TwoPrivModel

def b(m: TwoPrivModel) -> str:
    return _priv_gate(m).key
""",
            # 5. External **unpack does NOT double-count into split_identity;
            #    external from_dict/from_mapping call & json.dumps(local_dict) stay clean
            "unpack_only/defs.py": """
from dataclasses import dataclass

@dataclass
class UnpackOnlyModel:
    item_id: str

    @classmethod
    def from_dict(cls, raw: dict) -> "UnpackOnlyModel":
        return cls(**raw)
""",
            "unpack_ext/caller.py": """
from unpack_only.defs import UnpackOnlyModel

def bypass_unpack(raw: dict) -> UnpackOnlyModel:
    return UnpackOnlyModel(**raw)
""",
            "unpack_only_b/reader.py": """
import json
from unpack_only.defs import UnpackOnlyModel

def decode_ext(raw: dict) -> UnpackOnlyModel:
    local_d = {"k_one": 1, "k_two": 2, "k_three": 3}
    _ = json.dumps(local_d)
    return UnpackOnlyModel.from_dict(raw)
""",
            # 6. Multi-module bystander anchor gate, Protocol/ABC exclusion, non-healthy carrier
            "bystander/schema.py": """
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol

class MyProto(Protocol):
    key: str

class MyAbc(ABC):
    @abstractmethod
    def run(self) -> str: ...

@dataclass
class BystanderModel:
    name: str
    value: int
""",
            "bystander/m1.py": """
import yaml
from pathlib import Path
from bystander.schema import BystanderModel

SCHEMA_TAG = "turn-report/v1"

def load_one() -> BystanderModel:
    _ = yaml.safe_load(Path("configs/shared_app.yaml").read_text())
    return BystanderModel("a", 1)
""",
            "bystander/m2.py": """
import yaml
from pathlib import Path

def read_two() -> dict:
    return yaml.safe_load(Path("configs/shared_app.yaml").read_text())
""",
            "bystander/m3.py": """
import yaml
from pathlib import Path

def read_three() -> dict:
    return yaml.safe_load(Path("configs/shared_app.yaml").read_text())
""",
            "carrier_spine_a/m.py": """
def step_a(df):
    return df.select("c1", "c2", "c3")
""",
            "carrier_spine_b/m.py": """
from carrier_spine_a.m import step_a

def step_b(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
            "carrier_spine_c/m.py": """
from carrier_spine_a.m import step_a

def step_c(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
            "carrier_spine_d/m.py": """
from carrier_spine_a.m import step_a

def step_d(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
            "carrier_spine_e/m.py": """
from carrier_spine_a.m import step_a

def step_e(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
            "carrier_spine_f/m.py": """
from carrier_spine_a.m import step_a

def step_f(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
            "carrier_spine_g/m.py": """
from carrier_spine_a.m import step_a

def step_g(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
            "carrier_spine_h/m.py": """
from carrier_spine_a.m import step_a

def step_h(df):
    out = step_a(df)
    return out.filter("c1", "c2", "c3")
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    by_name = {c.canonical_name: c for c in report.concepts}

    # Protocol + ABC excluded from concepts and counted in excluded_non_data_types
    assert "MyProto" not in by_name
    assert "MyAbc" not in by_name
    assert report.stats.excluded_non_data_types >= 2

    # schema_version constant never triggers CROSS_BOUNDARY_REPARSE
    assert "turn-report/v1" not in by_name
    assert not any(
        site.symbol == "turn-report/v1" for c in report.concepts for site in c.friction_sites
    )

    # S1Model gets 1 private_bypass -> 14.0; _S1Private gets none; PublicForeign gets none!
    assert "_S1Private" in by_name
    assert "PRIVATE_BYPASS" not in by_name["_S1Private"].pattern_tags
    assert "PRIVATE_BYPASS" not in by_name["PublicForeign"].pattern_tags
    s1 = by_name["S1Model"]
    assert "PRIVATE_BYPASS" in s1.pattern_tags
    assert s1.friction_breakdown.contract_leak == 14.0

    # TwoPrivModel has 2 private_bypass sites -> exactly 20.0 (no constructor_bypass mix)
    tp = by_name["TwoPrivModel"]
    assert "PRIVATE_BYPASS" in tp.pattern_tags
    assert "CONSTRUCTOR_BYPASS" not in tp.pattern_tags
    assert tp.friction_breakdown.contract_leak == 20.0

    # UnpackOnlyModel external **unpack adds contract_leak=20.0 with split_identity=0.0;
    # external from_dict call & json.dumps(local_d) add zero friction or carrier
    uo = by_name["UnpackOnlyModel"]
    assert "CONSTRUCTOR_BYPASS" in uo.pattern_tags
    assert uo.friction_breakdown.contract_leak == 20.0
    assert uo.friction_breakdown.split_identity == 0.0
    assert not any(
        c.primary_kind == "carrier" and "k_one" in c.canonical_name for c in report.concepts
    )

    # BystanderModel must NOT hijack configs/shared_app.yaml when 3 readers exist & 1 binds
    assert "CROSS_BOUNDARY_REPARSE" not in by_name["BystanderModel"].pattern_tags
    assert by_name["configs/shared_app.yaml"].primary_kind == "anchor"

    # Untyped carrier never enters healthy_spine even when spine_score >= 45
    high_spine_carriers = [
        c for c in report.concepts if c.primary_kind == "carrier" and c.spine_score >= 45.0
    ]
    assert high_spine_carriers
    for c in report.concepts:
        if c.primary_kind != "typed":
            assert c.zone != "healthy_spine"
            assert "HEALTHY_SPINE" not in c.pattern_tags

    # TurnReport has external carrier only from ext_shadow, NOT internal parse_turn_report/from_row
    turn_c = by_name["TurnReport"]
    carrier_shells = [sh for sh in turn_c.shells if sh.shell_kind == "carrier"]
    assert len(carrier_shells) == 1
    assert carrier_shells[0].module_id == "ext_shadow.carrier_only"
    # Internal clone_turn (to_dict + **unpack) yields roundtrip_pts=5.0 (export exempted)
    assert turn_c.friction_breakdown.split_identity == 29.0

    # Pure self-parser + same-component adapter dict -> 0 PARALLEL_SHADOWS, 0 carriers;
    # same-component table .rename() does not trigger SCHEMA_CHURN either
    src2 = _write_tree(
        tmp_path / "self_only",
        {
            "mod_a/model.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class SelfParsed:
    alpha: str
    beta: str
    gamma: str

    @classmethod
    def from_row(cls, row: dict) -> "SelfParsed":
        return cls(alpha=row["alpha"], beta=row["beta"], gamma=row["gamma"])

def _parse_self(obj: dict) -> SelfParsed:
    return SelfParsed(alpha=obj["alpha"], beta=obj["beta"], gamma=obj["gamma"])
""",
            "mod_a/helper.py": """
from mod_a.model import SelfParsed

def make_dict(raw: dict) -> dict:
    out = {"alpha": raw["alpha"], "beta": raw["beta"], "gamma": raw["gamma"]}
    return out

def forward_kw(s: SelfParsed, **kwargs) -> SelfParsed:
    return SelfParsed(**kwargs)

def rename_internal_frame(frame: object) -> object:
    step = frame.select("alpha", "beta", "gamma")
    return step.rename({"beta": "beta_renamed"})
""",
        },
    )
    _, rep2 = analyze_paths([src2], AnalyzeOptions(min_modules=1))
    assert not any(c.primary_kind == "carrier" for c in rep2.concepts)
    sp = next(c for c in rep2.concepts if c.canonical_name == "SelfParsed")
    assert "PARALLEL_SHADOWS" not in sp.pattern_tags
    assert "SCHEMA_CHURN" not in sp.pattern_tags
    assert sp.field_diff.rename_pairs == ()
    assert sp.friction_breakdown.split_identity == 0.0
    assert sp.friction_breakdown.schema_churn == 0.0


def test_analyze_facts_normalizes_hierarchy_and_preserves_explicit_component_id() -> None:
    def _mk_mod(
        mod_id: str, pkg_id: str, comp_id: str, types: tuple[TypeFact, ...] = ()
    ) -> ModuleFacts:
        return ModuleFacts(
            module_id=mod_id,
            package_id=pkg_id,
            file_path=f"{mod_id.replace('.', '/')}.py",
            language="python",
            root_scope="corp",
            component_id=comp_id,
            types=types,
        )

    m_s1 = _mk_mod(
        "corp.container.s1.a",
        "corp.container.s1",
        "corp.container",
        types=(TypeFact("corp.container.s1.a.Item", "Item", "record", ("x", "y"), False, 1),),
    )
    m_s2 = _mk_mod("corp.container.s2.b", "corp.container.s2", "corp.container")
    m_s3 = _mk_mod(
        "corp.container.s3.c",
        "corp.container.s3",
        "custom.explicit",
        types=(),
    )
    # Import private helper across s1 and s2 (misses cross-comp if naive corp.container kept)
    m_s1_priv = ModuleFacts(
        module_id="corp.container.s1.priv",
        package_id="corp.container.s1",
        file_path="corp/container/s1/priv.py",
        language="python",
        root_scope="corp",
        component_id="corp.container",
        functions=(),
    )
    m_s2_imp = ModuleFacts(
        module_id="corp.container.s2.use",
        package_id="corp.container.s2",
        file_path="corp/container/s2/use.py",
        language="python",
        root_scope="corp",
        component_id="corp.container",
        imports=(ImportFact("corp.container.s1.a", "_PrivHelper", None, True, 1),),
        functions=(),
    )
    # Also attach a type reference so Item reaches >= 2 modules
    from codespine.ir.facts import FunctionFact

    m_s2_ref = ModuleFacts(
        module_id="corp.container.s2.ref",
        package_id="corp.container.s2",
        file_path="corp/container/s2/ref.py",
        language="python",
        root_scope="corp",
        component_id="corp.container",
        imports=(ImportFact("corp.container.s1.a", "Item", None, False, 1),),
        functions=(
            FunctionFact(
                "corp.container.s2.ref.use_item",
                "use_item",
                3,
                params=(ParamFact("it", ("corp.container.s1.a.Item",), False),),
            ),
        ),
    )
    facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=("python",),
        roots=(".",),
        modules=(m_s1, m_s1_priv, m_s2, m_s2_imp, m_s2_ref, m_s3),
    )
    report = analyze_facts(facts, min_modules=2)
    item = next(c for c in report.concepts if c.canonical_name == "Item")
    assert item.spine_metrics.component_reach == 2
    from codespine.ir.facts import assign_component_hierarchy

    norm = {m.module_id: m.component_id for m in assign_component_hierarchy(facts.modules)}
    assert norm["corp.container.s1.a"] == "corp.container.s1"
    assert norm["corp.container.s2.b"] == "corp.container.s2"
    assert norm["corp.container.s3.c"] == "custom.explicit"


def test_entrypoint_reachability_blast_radius_and_unreachable_island(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path,
        {
            "app_pkg/__init__.py": """
from app_pkg.sdk import PublicToken

__all__ = ["PublicToken"]
""",
            "app_pkg/sdk.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class PublicToken:
    token: str
    scope: str
""",
            "app_pkg/sdk_use.py": """
from app_pkg.sdk import PublicToken

def format_token(tok: PublicToken) -> str:
    return f"{tok.scope}:{tok.token}"
""",
            "app_pkg/core.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class RunConfig:
    env: str
    workers: int

@dataclass(frozen=True)
class CoreJob:
    job_id: str
    symbol: str
""",
            "app_pkg/engine.py": """
from app_pkg.core import CoreJob, RunConfig

def execute(cfg: RunConfig, job: CoreJob) -> str:
    return f"{cfg.env}:{job.job_id}"
""",
            "app_pkg/cli.py": """
import os
from app_pkg.core import CoreJob, RunConfig
from app_pkg.engine import execute

def main() -> int:
    cfg = RunConfig(env=os.getenv("APP_ENV", "prod"), workers=2)
    job = CoreJob(job_id="1", symbol="BTC")
    _ = execute(cfg, job)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
""",
            "app_pkg/worker.py": """
from app_pkg.core import CoreJob
from app_pkg.engine import execute
from app_pkg.core import RunConfig

def run_task(job: CoreJob) -> str:
    return execute(RunConfig(env="worker", workers=1), job)

if __name__ == "__main__":
    _ = run_task(CoreJob(job_id="2", symbol="ETH"))
""",
            "legacy_pkg/dead_a.py": """
from dataclasses import dataclass

@dataclass
class DeadIsland:
    dead_id: str
    note: str
""",
            "legacy_pkg/dead_b.py": """
from legacy_pkg.dead_a import DeadIsland

def use_dead(item: DeadIsland) -> str:
    return item.dead_id
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    by_name = {c.canonical_name: c for c in report.concepts}

    core = by_name["CoreJob"]
    assert set(core.reachable_entrypoints) == {
        "main_guard:app_pkg.cli",
        "main_guard:app_pkg.worker",
    }
    assert core.spine_metrics.entrypoint_reach == 2

    sdk = by_name["PublicToken"]
    assert sdk.reachable_entrypoints == ("public_export:app_pkg",)
    assert sdk.zone != "zombie"
    assert "UNREACHABLE_ISLAND" not in sdk.pattern_tags

    island = by_name["DeadIsland"]
    assert island.zone == "zombie"
    assert "UNREACHABLE_ISLAND" in island.pattern_tags
    assert island.concept_id in report.summary.zombie_ids
    assert any(st.kind == "unreachable_island" for st in island.friction_sites)

    cli_ep = next(ep for ep in report.entrypoints if ep.entrypoint_id == "main_guard:app_pkg.cli")
    assert by_name["RunConfig"].concept_id in cli_ep.config_concept_ids
    assert core.concept_id in cli_ep.core_concept_ids

    # No executable root -> unreachable island check stays disabled (no false positive zombies)
    no_root_src = _write_tree(
        tmp_path / "no_root",
        {
            "mod_a/m.py": """
from dataclasses import dataclass

@dataclass
class SnippetModel:
    a: str
    b: int
""",
            "mod_b/u.py": """
from mod_a.m import SnippetModel

def read_s(x: SnippetModel) -> str:
    return x.a
""",
            "mod_c/v.py": """
from mod_a.m import SnippetModel

def read_v(x: SnippetModel) -> int:
    return x.b
""",
        },
    )
    _, rep_no_root = analyze_paths([no_root_src], AnalyzeOptions(min_modules=2))
    assert rep_no_root.summary.zombie_ids == ()
    assert (
        "UNREACHABLE_ISLAND"
        not in next(
            c for c in rep_no_root.concepts if c.canonical_name == "SnippetModel"
        ).pattern_tags
    )


def test_config_ingress_crystallized_centralized_scattered_conflict_and_raw_carrier(
    tmp_path: Path,
) -> None:
    src = _write_tree(
        tmp_path,
        {
            "my_app/config.py": """
import os
from dataclasses import dataclass

@dataclass(frozen=True)
class DbConfig:
    url: str

def load_db_config() -> DbConfig:
    return DbConfig(url=os.getenv("DB_URL", "sqlite:///local.db"))
""",
            "my_app/db_use.py": """
from my_app.config import DbConfig

def ping(cfg: DbConfig) -> str:
    return cfg.url
""",
            "my_app/cli.py": """
import os

def main() -> int:
    _ = os.getenv("CLI_DEBUG", "0")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
""",
            "comp_a/service.py": """
import os

def run_a() -> str:
    flag = os.getenv("SHARED_FLAG")
    wait = os.getenv("RETRY_WAIT", "10")
    return f"{flag}:{wait}"
""",
            "comp_b/job.py": """
import os

def run_b() -> str:
    flag = os.getenv("SHARED_FLAG")
    wait = os.getenv("RETRY_WAIT", "30")
    return f"{flag}:{wait}"
""",
            "comp_c/worker.py": """
import os

def run_c() -> str:
    return f"{os.getenv('K1')}:{os.getenv('K2')}:{os.getenv('K3')}"
""",
            "loader/cfg.py": """
import yaml

def load_raw_cfg() -> dict:
    with open("configs/runtime.yaml") as f:
        raw = yaml.safe_load(f)
    return raw
""",
            "pipe_alpha/step.py": """
from loader.cfg import load_raw_cfg

def step_alpha() -> str:
    cfg = load_raw_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
            "pipe_beta/step.py": """
from loader.cfg import load_raw_cfg

def step_beta() -> str:
    cfg = load_raw_cfg()
    return f"{cfg['api_key']}:{cfg['endpoint']}:{cfg['region']}"
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    ingress = {ci.ingress_id: ci for ci in report.config_ingress}

    assert ingress["env_var:DB_URL"].status == "crystallized"
    assert ingress["env_var:CLI_DEBUG"].status == "centralized_raw"
    assert ingress["env_var:SHARED_FLAG"].status == "scattered"
    assert ingress["env_var:RETRY_WAIT"].status == "default_conflict"
    assert ingress["env_var:RETRY_WAIT"].default_values == ("'10'", "'30'")
    assert ingress["env_var:K1"].status == "scattered"
    assert ingress["env_var:K2"].status == "scattered"
    assert ingress["env_var:K3"].status == "scattered"

    by_id = {c.concept_id: c for c in report.concepts}
    assert "CONFIG_SPRAWL" not in by_id["typed:my_app.config.DbConfig"].pattern_tags
    assert by_id["typed:my_app.config.DbConfig"].friction_score == 0.0

    retry_c = (
        by_id["env_var:RETRY_WAIT"]
        if "env_var:RETRY_WAIT" in by_id
        else by_id["anchor:env:RETRY_WAIT"]
    )
    assert retry_c.primary_kind == "anchor"
    assert "CONFIG_SPRAWL" in retry_c.pattern_tags
    assert retry_c.friction_breakdown.contract_leak >= 20.0
    assert any(st.kind == "config_sprawl" and st.line > 0 for st in retry_c.friction_sites)

    shared_c = by_id["anchor:env:SHARED_FLAG"]
    assert "CONFIG_SPRAWL" in shared_c.pattern_tags
    assert shared_c.friction_breakdown.contract_leak >= 20.0

    k1_c = by_id["anchor:env:K1"]
    assert "CONFIG_SPRAWL" in k1_c.pattern_tags
    assert k1_c.friction_breakdown.contract_leak == 14.0

    # Standalone bare-dict config carriers are retired; env-var ingress anchors remain active.
    assert not any(c.primary_kind == "carrier" for c in report.concepts)


def test_one_way_serialization_exports_exempted_while_roundtrip_unpack_retained(
    tmp_path: Path,
) -> None:
    from codespine.ir.facts import ConversionFact, FunctionFact

    src = _write_tree(
        tmp_path,
        {
            "pkg/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class ToDictModel:
    alpha: str
    beta: str

@dataclass(frozen=True)
class AsDictModel:
    gamma: str
    delta: str

@dataclass(frozen=True)
class DumpModel:
    epsilon: str
    zeta: str

@dataclass(frozen=True)
class DictModel:
    eta: str
    theta: str

@dataclass(frozen=True)
class RoundtripToDict:
    item_id: str
    label: str

@dataclass(frozen=True)
class RoundtripAsDict:
    code: str
    value: int

@dataclass(frozen=True)
class RoundtripDump:
    key: str
    note: str
""",
            "pkg_ext/exports.py": """
from dataclasses import asdict
from pkg.models import AsDictModel, DictModel, DumpModel, ToDictModel

def export_all(
    m1: ToDictModel,
    m2: AsDictModel,
    m3: DumpModel,
    m4: DictModel,
) -> tuple[dict, dict, dict, dict]:
    return m1.to_dict(), asdict(m2), m3.model_dump(), m4.dict()
""",
            "pkg/clones.py": """
from dataclasses import asdict
from pkg.models import RoundtripAsDict, RoundtripDump, RoundtripToDict

def clone_via_to_dict(m: RoundtripToDict) -> RoundtripToDict:
    d = m.to_dict()
    return RoundtripToDict(**d)

def clone_via_asdict(m: RoundtripAsDict) -> RoundtripAsDict:
    d = asdict(m)
    return RoundtripAsDict(**d)

def clone_via_dump(m: RoundtripDump) -> RoundtripDump:
    d = m.model_dump()
    return RoundtripDump(**d)
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    by_name = {c.canonical_name: c for c in report.concepts}

    for name, expected_fields in (
        ("ToDictModel", ("alpha", "beta")),
        ("AsDictModel", ("delta", "gamma")),
        ("DumpModel", ("epsilon", "zeta")),
        ("DictModel", ("eta", "theta")),
    ):
        concept = by_name[name]
        assert concept.friction_breakdown.split_identity == 0.0
        assert not any(site.kind == "split_identity" for site in concept.friction_sites)
        assert concept.field_usage.serialized_only_fields == expected_fields

    for name in ("RoundtripToDict", "RoundtripAsDict", "RoundtripDump"):
        concept = by_name[name]
        split_sites = [site for site in concept.friction_sites if site.kind == "split_identity"]
        assert len(split_sites) == 1
        assert "**unpack" in split_sites[0].detail
        assert concept.friction_breakdown.split_identity == 5.0

    # IR-level check covers the remaining one-way serialization verbs.
    ir_methods = ("to_json", "as_dict", "to_mapping", "to_row", "to_payload")
    types = tuple(
        TypeFact(
            f"ir_pkg.models.Rec{i}",
            f"Rec{i}",
            "record",
            (f"f{i}_a", f"f{i}_b"),
            False,
            i + 1,
        )
        for i, via in enumerate(ir_methods)
    )
    funcs = tuple(
        FunctionFact(
            f"ir_pkg.exports.export_{i}",
            f"export_{i}",
            i + 1,
            params=(ParamFact("rec", (f"ir_pkg.models.Rec{i}",), False),),
            roundtrips=(ConversionFact("rec", "record", "out", "mapping", via, i + 1),),
        )
        for i, via in enumerate(ir_methods)
    )
    ir_facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=("python",),
        roots=(".",),
        modules=(
            ModuleFacts(
                module_id="ir_pkg.models",
                package_id="ir_pkg",
                file_path="ir_pkg/models.py",
                language="python",
                types=types,
            ),
            ModuleFacts(
                module_id="ir_pkg.exports",
                package_id="ir_pkg",
                file_path="ir_pkg/exports.py",
                language="python",
                imports=tuple(
                    ImportFact("ir_pkg.models", f"Rec{i}", None, False, i + 1)
                    for i in range(len(ir_methods))
                ),
                functions=funcs,
            ),
        ),
    )
    ir_report = analyze_facts(ir_facts, min_modules=2)
    ir_by_name = {c.canonical_name: c for c in ir_report.concepts}
    for i in range(len(ir_methods)):
        concept = ir_by_name[f"Rec{i}"]
        assert concept.friction_breakdown.split_identity == 0.0
        assert not any(site.kind == "split_identity" for site in concept.friction_sites)
        assert concept.field_usage.serialized_only_fields == (f"f{i}_a", f"f{i}_b")


def test_retired_df_renames_preserve_legacy_ir_compat_and_mapping_drift(tmp_path: Path) -> None:
    from codespine.analysis._models import ClusterShell, ConceptCluster
    from codespine.analysis.scoring import score_concepts
    from codespine.ir.facts import CallBinding, FunctionFact, KeyAccessFact, RenameFact

    # Legacy IR 1 payloads carrying RenameFact still deserialize cleanly, and analysis ignores them.
    legacy_facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=("python",),
        roots=(".",),
        modules=(
            ModuleFacts(
                module_id="tbl.stage_a",
                package_id="tbl",
                file_path="tbl/stage_a.py",
                language="python",
                imports=(ImportFact("tbl.stage_b", "consume", None, False, 1),),
                functions=(
                    FunctionFact(
                        "tbl.stage_a.prepare",
                        "prepare",
                        1,
                        params=(ParamFact("df", (), True),),
                        calls=(CallBinding("tbl.stage_b.consume", "df", "df", 0, None, 5),),
                        key_accesses=(
                            KeyAccessFact(
                                "df",
                                ("timestamp", "symbol", "px", "qty"),
                                "table",
                                3,
                                access_kind="read",
                            ),
                        ),
                        renames=(RenameFact("df", "px", "price", 4),),
                    ),
                ),
            ),
            ModuleFacts(
                module_id="tbl.stage_b",
                package_id="tbl",
                file_path="tbl/stage_b.py",
                language="python",
                functions=(
                    FunctionFact(
                        "tbl.stage_b.consume",
                        "consume",
                        1,
                        params=(ParamFact("df", (), True),),
                        key_accesses=(
                            KeyAccessFact(
                                "df",
                                ("timestamp", "symbol", "price", "qty"),
                                "table",
                                2,
                                access_kind="read",
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    restored = CodeFacts.from_json(legacy_facts.to_json())
    assert restored.modules[0].functions[0].renames == (RenameFact("df", "px", "price", 4),)
    legacy_report = analyze_facts(restored, min_modules=2)
    table_carriers = [c for c in legacy_report.concepts if c.primary_kind == "carrier"]
    assert len(table_carriers) == 1
    assert "SCHEMA_CHURN" not in table_carriers[0].pattern_tags
    assert table_carriers[0].friction_breakdown.schema_churn == 0.0
    assert table_carriers[0].field_diff.rename_pairs == ()

    # Live extraction of col().alias() and .rename() across modules emits no SCHEMA_CHURN.
    src = _write_tree(
        tmp_path / "df_alias_and_rename",
        {
            "flow_a/selects.py": """
from polars import col
from flow_b.joins import join_quotes

def select_quotes(df):
    selected = df.select(col("px").alias("price"), "timestamp", "symbol", "qty")
    return join_quotes(selected)
""",
            "flow_b/joins.py": """
def join_quotes(frame):
    return frame.rename({"px": "price"}).filter("timestamp", "symbol", "price", "qty")
""",
        },
    )
    live_facts, live_report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    assert all(fn.renames == () for mod in live_facts.modules for fn in mod.functions)
    live_carriers = [c for c in live_report.concepts if c.primary_kind == "carrier"]
    assert len(live_carriers) == 1
    assert all(sh.detail_kind == "table" for sh in live_carriers[0].shells)
    assert "SCHEMA_CHURN" not in live_carriers[0].pattern_tags
    assert live_carriers[0].friction_breakdown.schema_churn == 0.0
    assert live_carriers[0].field_diff.rename_pairs == ()

    # Cross-module mapping key-set drift still produces SCHEMA_CHURN, while table skips it.
    drift_map = {"mod_a.one": ("a", "b", "c", "only_a"), "mod_b.two": ("a", "b", "c", "only_b")}
    clusters = (
        ConceptCluster(
            concept_id="c_mapping",
            canonical_name="PayloadMap",
            primary_kind="carrier",
            shells=(
                ClusterShell(
                    shell_kind="carrier",
                    identifier="mod_a.one:payload",
                    name="payload",
                    detail_kind="mapping",
                    module_id="mod_a.one",
                    package_id="mod_a",
                    component_id="mod_a",
                    root_scope="mod_a",
                    file_path="mod_a/one.py",
                    line=10,
                    fields=("a", "b", "c", "only_a"),
                ),
                ClusterShell(
                    shell_kind="carrier",
                    identifier="mod_b.two:payload",
                    name="payload",
                    detail_kind="mapping",
                    module_id="mod_b.two",
                    package_id="mod_b",
                    component_id="mod_b",
                    root_scope="mod_b",
                    file_path="mod_b/two.py",
                    line=20,
                    fields=("a", "b", "c", "only_b"),
                ),
            ),
            touched_modules=("mod_a.one", "mod_b.two"),
            touched_packages=("mod_a", "mod_b"),
            touched_components=("mod_a", "mod_b"),
            touched_root_scopes=("mod_a", "mod_b"),
            key_sets_by_module=drift_map,
        ),
        ConceptCluster(
            concept_id="c_table",
            canonical_name="QuoteFrame",
            primary_kind="carrier",
            shells=(
                ClusterShell(
                    shell_kind="carrier",
                    identifier="mod_a.one:df",
                    name="df",
                    detail_kind="table",
                    module_id="mod_a.one",
                    package_id="mod_a",
                    component_id="mod_a",
                    root_scope="mod_a",
                    file_path="mod_a/one.py",
                    line=30,
                    fields=("a", "b", "c", "only_a"),
                ),
                ClusterShell(
                    shell_kind="carrier",
                    identifier="mod_b.two:df",
                    name="df",
                    detail_kind="table",
                    module_id="mod_b.two",
                    package_id="mod_b",
                    component_id="mod_b",
                    root_scope="mod_b",
                    file_path="mod_b/two.py",
                    line=40,
                    fields=("a", "b", "c", "only_b"),
                ),
            ),
            touched_modules=("mod_a.one", "mod_b.two"),
            touched_packages=("mod_a", "mod_b"),
            touched_components=("mod_a", "mod_b"),
            touched_root_scopes=("mod_a", "mod_b"),
            key_sets_by_module=drift_map,
        ),
    )
    drift_report = score_concepts(
        clusters,
        CodeFacts(schema_version=FACTS_SCHEMA_VERSION, languages=("python",), roots=(".",)),
        min_modules=2,
    )
    by_cid = {c.concept_id: c for c in drift_report.concepts}
    assert "SCHEMA_CHURN" in by_cid["c_mapping"].pattern_tags
    assert by_cid["c_mapping"].friction_breakdown.schema_churn > 0.0
    assert any(
        s.kind == "schema_churn" and s.file_path.endswith(".py")
        for s in by_cid["c_mapping"].friction_sites
    )
    assert "SCHEMA_CHURN" not in by_cid["c_table"].pattern_tags
    assert by_cid["c_table"].friction_breakdown.schema_churn == 0.0


def test_cross_boundary_private_func_param_root_triggers_private_bypass(
    tmp_path: Path,
) -> None:
    base_dir = _write_tree(
        tmp_path / "base_repo",
        {
            "pkg_a/__init__.py": "",
            "pkg_a/models.py": """
from dataclasses import dataclass

@dataclass
class Order:
    order_id: str
    symbol: str
    qty: float

@dataclass
class SideNote:
    note_id: str
    text: str
""",
            "pkg_a/_internal.py": """
from pkg_a.models import Order, SideNote

def _validate_order(order: Order) -> bool:
    return order.qty > 0

def _format_and_return(note: SideNote) -> Order:
    return Order(order_id=note.note_id, symbol="BTC", qty=1.0)
""",
            "pkg_b/__init__.py": "",
            "pkg_b/api.py": """
from pkg_a.models import Order

def submit(order: Order) -> bool:
    return order.qty > 0
""",
        },
    )
    head_dir = _write_tree(
        tmp_path / "head_repo",
        {
            "pkg_a/__init__.py": "",
            "pkg_a/models.py": (base_dir / "pkg_a/models.py").read_text(encoding="utf-8"),
            "pkg_a/_internal.py": (base_dir / "pkg_a/_internal.py").read_text(encoding="utf-8"),
            "pkg_b/__init__.py": "",
            "pkg_b/api.py": """
from pkg_a.models import Order
from pkg_a._internal import _validate_order

def submit(order: Order) -> bool:
    return _validate_order(order)
""",
        },
    )
    cfg = CodeSpineConfig(components=("pkg_a", "pkg_b"))
    _, base_rep = analyze_paths([base_dir], AnalyzeOptions(min_modules=2, config=cfg))
    _, head_rep = analyze_paths([head_dir], AnalyzeOptions(min_modules=2, config=cfg))

    by_name = {c.canonical_name: c for c in head_rep.concepts}
    assert "Order" in by_name
    order_concept = by_name["Order"]
    assert "PRIVATE_BYPASS" in order_concept.pattern_tags
    assert any(
        s.kind == "private_bypass" and s.symbol == "_validate_order"
        for s in order_concept.friction_sites
    )
    diff = compare_reports(base_rep, head_rep, fail_on=("new-private-bypass",))
    assert not diff.gate_passed
    assert "new-private-bypass" in diff.failed_rules

    # Return-type concept precedence stays ahead of owned param fallback when both exist.
    prec_dir = _write_tree(
        tmp_path / "prec_repo",
        {
            "pkg_a/__init__.py": "",
            "pkg_a/models.py": (base_dir / "pkg_a/models.py").read_text(encoding="utf-8"),
            "pkg_a/_internal.py": (base_dir / "pkg_a/_internal.py").read_text(encoding="utf-8"),
            "pkg_b/__init__.py": "",
            "pkg_b/api.py": """
from pkg_a.models import Order, SideNote
from pkg_a._internal import _format_and_return

def run(note: SideNote) -> Order:
    return _format_and_return(note)
""",
        },
    )
    _, prec_rep = analyze_paths([prec_dir], AnalyzeOptions(min_modules=2, config=cfg))
    prec_by_name = {c.canonical_name: c for c in prec_rep.concepts}
    assert "PRIVATE_BYPASS" in prec_by_name["Order"].pattern_tags
    assert "PRIVATE_BYPASS" not in prec_by_name["SideNote"].pattern_tags


def test_pep695_generic_class_and_recursive_type_alias_extraction(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "pep695_repo",
        {
            "pkg/__init__.py": "",
            "pkg/models.py": """
from dataclasses import dataclass

@dataclass
class Order:
    order_id: str

@dataclass
class LineItem:
    sku: str

class Page[T]:
    items: list[T]
    owner: Order
    node: "JsonVal"

    def head(self) -> T:
        return self.items[0]

    def zip_with[U](self, item: T, extra: U, order: Order) -> U:
        return extra

type OrderOrItem = Order | LineItem
type Boxed[T] = list[T] | LineItem
type JsonVal = list[JsonVal] | dict[str, JsonVal] | Order
type MutualA = MutualB | Order
type MutualB = MutualA | LineItem
type PureCycle = list[PureCycle]

def consume(
    payload: OrderOrItem,
    boxed: Boxed[int],
    data: JsonVal,
    cyc: MutualA,
    dead: PureCycle,
) -> JsonVal:
    return data
""",
        },
    )
    facts, _ = analyze_paths([src], AnalyzeOptions(min_modules=1))
    mod = next(m for m in facts.modules if m.module_id == "pkg.models")
    page_type = next(t for t in mod.types if t.name == "Page")
    assert page_type.field_type_refs["owner"] == ("pkg.models.Order",)
    assert page_type.field_type_refs["node"] == ("pkg.models.Order",)
    assert "items" not in page_type.field_type_refs
    all_field_refs = {ref for refs in page_type.field_type_refs.values() for ref in refs}
    assert not any(ref.endswith("T") for ref in all_field_refs)

    fns = {f.qualified_name: f for f in mod.functions}
    assert fns["pkg.models.Page.head"].return_type_refs == ()
    zip_fn = fns["pkg.models.Page.zip_with"]
    assert zip_fn.return_type_refs == ()
    zip_params = {p.name: p.type_refs for p in zip_fn.params}
    assert zip_params["item"] == ()
    assert zip_params["extra"] == ()
    assert zip_params["order"] == ("pkg.models.Order",)

    consume_fn = fns["pkg.models.consume"]
    c_params = {p.name: p.type_refs for p in consume_fn.params}
    assert c_params["payload"] == ("pkg.models.Order", "pkg.models.LineItem")
    assert c_params["boxed"] == ("pkg.models.LineItem",)
    assert c_params["data"] == ("pkg.models.Order",)
    assert c_params["cyc"] == ("pkg.models.LineItem", "pkg.models.Order")
    assert c_params["dead"] == ()
    assert consume_fn.return_type_refs == ("pkg.models.Order",)


def test_single_pass_reexport_and_config_expansion_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _write_tree(
        tmp_path / "perf_repo",
        {
            "pkg_a/__init__.py": "from pkg_a.models import Asset\n",
            "pkg_a/models.py": """
from dataclasses import dataclass

@dataclass
class Asset:
    asset_id: str
    symbol: str
""",
            "pkg_b/__init__.py": "",
            "pkg_b/use.py": """
from pkg_a import Asset

def read_asset(a: Asset) -> str:
    return a.symbol
""",
        },
    )
    from codespine.analysis._config_apply import expand_and_apply_config as orig_expand
    from codespine.analysis._models import build_reexport_index as orig_reexport

    counts = {"reexport": 0, "expand": 0}

    def counted_reexport(*args, **kwargs):
        counts["reexport"] += 1
        return orig_reexport(*args, **kwargs)

    def counted_expand(*args, **kwargs):
        counts["expand"] += 1
        return orig_expand(*args, **kwargs)

    for mod in (
        codespine.analysis,
        codespine.analysis.clustering,
        codespine.analysis.entrypoints,
        codespine.analysis.scoring,
    ):
        monkeypatch.setattr(mod, "build_reexport_index", counted_reexport)
        if hasattr(mod, "expand_and_apply_config"):
            monkeypatch.setattr(mod, "expand_and_apply_config", counted_expand)

    facts, _ = analyze_paths([src], AnalyzeOptions(min_modules=2))
    assert counts == {"reexport": 1, "expand": 1}

    counts["reexport"] = 0
    counts["expand"] = 0
    analyze_facts(facts, min_modules=2)
    assert counts == {"reexport": 1, "expand": 1}
