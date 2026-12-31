"""Focused regression tests for pre-v0.1.0 calibration: hubs, inheritance, discovery, and gates."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from codespine.ir.facts import CodeFacts
from codespine.ir.report import AnalysisReport
from codespine.pipeline import AnalyzeOptions, analyze_paths

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def test_return_hub_barrier_blocks_disjoint_dict_snowball_and_preserves_single_chain(
    tmp_path: Path,
) -> None:
    src = _write_tree(
        tmp_path / "hub_repo",
        {
            "pkg/__init__.py": "",
            "pkg/common/yaml_loader.py": """
from pathlib import Path
import yaml

def load_mapping_file(path: Path) -> dict[str, object]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return raw
""",
            "pkg/board/loader.py": """
from pathlib import Path
from pkg.common.yaml_loader import load_mapping_file

def read_board_cfg(p: Path) -> str:
    doc = load_mapping_file(p)
    return str(doc["vault_root"]) + str(doc["board_column"]) + str(doc["focus_limit"])
""",
            "pkg/scheduler/loader.py": """
from pathlib import Path
from pkg.common.yaml_loader import load_mapping_file

def read_schedule_cfg(p: Path) -> str:
    doc = load_mapping_file(p)
    return str(doc["cron_expr"]) + str(doc["pool_name"]) + str(doc["max_workers"])
""",
            "pkg/notify/loader.py": """
from pathlib import Path
from pkg.common.yaml_loader import load_mapping_file

def read_notify_cfg(p: Path) -> str:
    doc = load_mapping_file(p)
    return str(doc["channel_id"]) + str(doc["bot_handle"]) + str(doc["mute_hours"])
""",
            "pkg/passthrough/producer.py": """
from pkg.passthrough.bridge import forward_envelope

def emit_order_table(df):
    payload = df.select("order_key", "venue_code", "notional_usd")
    return forward_envelope(payload)
""",
            "pkg/passthrough/bridge.py": """
from pkg.passthrough.consumer import consume_envelope

def forward_envelope(box):
    alias_box = box
    return consume_envelope(alias_box)

def shared_passthrough_gate(item):
    return item
""",
            "pkg/passthrough/consumer.py": """
from pkg.passthrough.bridge import shared_passthrough_gate

def consume_envelope(env):
    return env.filter("order_key", "venue_code", "notional_usd")

def branch_alpha(df):
    a = df.select("alpha_k1", "alpha_k2", "alpha_k3")
    out_a = shared_passthrough_gate(a)
    return out_a.filter("alpha_k1")

def branch_beta(df):
    b = df.select("beta_k1", "beta_k2", "beta_k3")
    out_b = shared_passthrough_gate(b)
    return out_b.filter("beta_k1")
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]

    # Disjoint YAML callers must never merge into one stitched carrier concept or CONFIG_SPRAWL
    for c in report.concepts:
        all_fields = {f for sh in c.shells for f in sh.fields}
        assert not ({"vault_root", "cron_expr"} <= all_fields)
        assert not ({"vault_root", "channel_id"} <= all_fields)
        assert not ({"alpha_k1", "beta_k1"} <= all_fields)
        assert "CONFIG_SPRAWL" not in c.pattern_tags

    # Single-chain 0-key passthrough still merges end-to-end with 0 write-only keys
    order_cs = [
        c
        for c in carriers
        if {"order_key", "venue_code", "notional_usd"} <= {f for sh in c.shells for f in sh.fields}
    ]
    assert len(order_cs) == 1
    assert order_cs[0].spine_metrics.module_reach == 3
    assert order_cs[0].field_usage.write_only_keys == ()


def test_in_repo_inheritance_expansion_zero_field_subclass_liskov_reads_and_nearest_match(
    tmp_path: Path,
) -> None:
    src = _write_tree(
        tmp_path / "oop_repo",
        {
            "domain/__init__.py": "",
            "domain/errors.py": """
from enum import Enum

class BaseDomainError(Exception):
    code: str

class BaseCodeEnum(Enum):
     pass
""",
            "domain/base_models.py": """
from dataclasses import dataclass

@dataclass
class BaseOrder:
    order_id: str
    symbol: str
    side: str
    price: float
    base_unread: str = ""
""",
            "domain/sub_models.py": """
from dataclasses import dataclass
from domain.base_models import BaseOrder
from domain.errors import BaseCodeEnum, BaseDomainError

class OrderRejectError(BaseDomainError):
    reason: str

class VenueEnum(BaseCodeEnum):
    SPOT = "spot"

@dataclass
class LimitOrder(BaseOrder):
    time_in_force: str = "GTC"
    limit_unread: str = ""

@dataclass
class CompositeOrder(LimitOrder):
    pass
""",
            "wire/__init__.py": "",
            "wire/dto.py": """
from dataclasses import dataclass

@dataclass
class WireLimitOrder:
    order_id: str
    symbol: str
    side: str
    price: float
    time_in_force: str
""",
            "engine/__init__.py": "",
            "engine/audit.py": """
from domain.sub_models import LimitOrder

def check_limit_tif(order: LimitOrder) -> str:
    return order.time_in_force
""",
            "engine/processor.py": """
from domain.sub_models import CompositeOrder, LimitOrder
from wire.dto import WireLimitOrder

def execute_limit(order: LimitOrder, comp: CompositeOrder, wire: WireLimitOrder) -> str:
    return (
        f"{order.order_id}:{order.symbol}:{order.time_in_force}:"
        f"{comp.side}:{comp.price}:{wire.symbol}"
    )
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    by_name = {c.canonical_name: c for c in report.concepts}
    all_shell_qnames = {sh.identifier for c in report.concepts for sh in c.shells}

    # Cross-file exception and enum subclasses are excluded from data concepts
    assert "domain.sub_models.OrderRejectError" not in all_shell_qnames
    assert "domain.sub_models.VenueEnum" not in all_shell_qnames

    # Zero-own-field data subclass CompositeOrder is preserved as a typed data concept
    assert "domain.sub_models.CompositeOrder" in all_shell_qnames
    comp_c = by_name["CompositeOrder"]
    assert {"order_id", "symbol", "side", "price", "time_in_force"} <= set(comp_c.shells[0].fields)
    assert comp_c.field_usage.unused_fields == ()

    # Liskov reads on LimitOrder & CompositeOrder credit BaseOrder fields
    base_c = by_name["BaseOrder"]
    assert base_c.field_usage.unused_fields == ("base_unread",)

    # WireLimitOrder merges ONLY with nearest match LimitOrder, never dragging BaseOrder/Composite
    limit_concepts = [
        c
        for c in report.concepts
        if "domain.sub_models.LimitOrder" in {sh.identifier for sh in c.shells}
    ]
    assert len(limit_concepts) == 1
    limit_shell_ids = {sh.identifier for sh in limit_concepts[0].shells}
    assert limit_shell_ids == {"domain.sub_models.LimitOrder", "wire.dto.WireLimitOrder"}
    assert limit_concepts[0].field_usage.unused_fields == ("limit_unread",)


def test_multi_root_collision_disambiguation_and_gitignore_peripheral_discovery(
    tmp_path: Path,
) -> None:
    svc_a = _write_tree(
        tmp_path / "multi" / "billing_svc" / "src",
        {
            "api/__init__.py": "",
            "api/schemas.py": """
from dataclasses import dataclass

@dataclass
class InvoicePayload:
    invoice_id: str
    customer_id: str
    amount_cents: int
    currency_code: str
""",
            "api/handlers.py": """
from api.schemas import InvoicePayload

def handle_a(p: InvoicePayload) -> str:
    return f"{p.invoice_id}:{p.amount_cents}"
""",
        },
    )
    svc_b = _write_tree(
        tmp_path / "multi" / "ledger_svc" / "src",
        {
            "api/__init__.py": "",
            "api/schemas.py": """
from dataclasses import dataclass

@dataclass
class InvoicePayload:
    invoice_id: str
    customer_id: str
    amount_cents: int
    currency_code: str
""",
            "api/handlers.py": """
from api.schemas import InvoicePayload

def handle_b(p: InvoicePayload) -> str:
    return f"{p.customer_id}:{p.currency_code}"
""",
        },
    )

    facts_multi, report_multi = analyze_paths([svc_a, svc_b], AnalyzeOptions(min_modules=2))
    assert len(facts_multi.modules) == 6
    assert len({m.module_id for m in facts_multi.modules}) == 6
    assert len({m.root_scope for m in facts_multi.modules}) == 2
    inv = next(c for c in report_multi.concepts if c.canonical_name == "InvoicePayload")
    assert len(inv.shells) == 2
    assert "PARALLEL_SHADOWS" in inv.pattern_tags
    assert inv.spine_metrics.root_scope_reach == 2

    # Repo-root discovery with .gitignore, hidden dirs, migrations, and peripheral top dirs
    repo_root = _write_tree(
        tmp_path / "full_repo",
        {
            ".git/HEAD": "ref: refs/heads/main\n",
            ".gitignore": "data/cache/\n*.ignored.py\n!keep.ignored.py\n",
            ".hidden_dir/secret.py": "X = 1\n",
            "src/corepkg/__init__.py": "",
            "src/corepkg/models.py": """
from dataclasses import dataclass

@dataclass
class ActiveJob:
    job_id: str
    queue_name: str
    retry_limit: int
""",
            "src/corepkg/ignored_mod.ignored.py": "BAD = 1\n",
            "src/corepkg/keep.ignored.py": """
from corepkg.models import ActiveJob

def check_keep(j: ActiveJob) -> str:
    return j.job_id
""",
            "src/corepkg/migrations/0001_initial.py": "MIG = 1\n",
            "apps/worker.py": """
from corepkg.models import ActiveJob

def run_worker(j: ActiveJob) -> str:
    return f"{j.queue_name}:{j.retry_limit}"
""",
            "data/cache/dump.py": "syntax error (((",
            "docs_src/tutorial.py": "syntax error (((",
            "examples/demo.py": "DEMO = 1\n",
            "benchmarks/bench_run.py": "BENCH = 1\n",
            "scripts/local_helper.py": "SCRIPT = 1\n",
        },
    )

    facts_repo, report_repo = analyze_paths([repo_root], AnalyzeOptions(min_modules=2))
    assert facts_repo.parse_errors == ()
    discovered_paths = {Path(m.file_path).name for m in facts_repo.modules}
    assert {"__init__.py", "models.py", "keep.ignored.py", "worker.py"} == discovered_paths
    assert any(c.canonical_name == "ActiveJob" for c in report_repo.concepts)

    # Explicitly targeting `examples/` directly still scans it
    facts_ex, _ = analyze_paths([repo_root / "examples"], AnalyzeOptions(min_modules=1))
    assert [Path(m.file_path).name for m in facts_ex.modules] == ["demo.py"]


def test_false_positive_calibrations_kwargs_renames_dto_unidir_and_closed_dead_carrier(
    tmp_path: Path,
) -> None:
    src = _write_tree(
        tmp_path / "cal_repo",
        {
            "pkg/__init__.py": """
from pkg.carriers import public_status_dict

__all__ = ["public_status_dict"]
""",
            "pkg/plots/spec.py": """
from dataclasses import dataclass

@dataclass
class ChartSpec:
    title: str
    width: int = 800
    height: int = 400

    def to_dict(self) -> dict[str, object]:
        return {"title": self.title, "width": self.width, "height": self.height}
""",
            "pkg/views/helpers.py": """
from pkg.plots.spec import ChartSpec

def make_chart_panel(title: str, **kwargs: object) -> ChartSpec:
    return ChartSpec(title=title, **kwargs)

def build_shared_panels() -> list[ChartSpec]:
    shared_opts = dict(width=1024, height=512)
    first = make_chart_panel("Alpha", **shared_opts)
    second = make_chart_panel("Beta", **shared_opts)
    return [first, second]
""",
            "pkg/domain/records.py": """
from dataclasses import dataclass, field

@dataclass
class RawExecution:
    exec_id: str
    status: str
    elapsed_ms: int
    raw_meta: dict[str, object] = field(default_factory=dict)

@dataclass
class AccountEntity:
    account_id: str
    email: str
    display_name: str
    tier: str
    password_hash: str

@dataclass
class FilterSpec:
    author_name: str
    label_filter: str
    since_ts: int
    limit_rows: int

@dataclass
class TaskRecord:
    task_key: str
    runner_host: str
    queue_name: str
    attempt_num: int
    started_ms: int
    finished_ms: int
    exit_code: int
    duration_sec: float
""",
            "pkg/api/projections.py": """
from dataclasses import dataclass
from pkg.domain.records import AccountEntity, FilterSpec, RawExecution, TaskRecord

@dataclass
class ExecutionSummary:
    exec_id: str
    response_text: str
    turn_count: int
    status_upper: str
    status_lower: str

@dataclass
class AccountPublic:
    account_id: str
    email: str
    display_name: str
    tier: str

@dataclass
class QueryCondition:
    author_name: str
    label_filter: str
    since_ts: int
    limit_rows: int

@dataclass
class SlotRecord:
    slot_key: str
    worker_host: str
    queue_name: str
    attempt_num: int
    started_ms: int
    finished_ms: int
    exit_code: int
    duration_sec: float

def build_exec_summary(item: RawExecution) -> ExecutionSummary:
    return ExecutionSummary(
        exec_id=item.exec_id,
        response_text=str(item.raw_meta.get("response", "")),
        turn_count=int(item.raw_meta["turns"]),
        status_upper=item.status.upper(),
        status_lower=item.status.lower(),
    )

def to_account_public(acc: AccountEntity) -> AccountPublic:
    return AccountPublic(
        account_id=acc.account_id,
        email=acc.email,
        display_name=acc.display_name,
        tier=acc.tier,
    )

def normalize_filter(spec: FilterSpec) -> QueryCondition:
    return QueryCondition(
        author_name=spec.author_name,
        label_filter=spec.label_filter,
        since_ts=spec.since_ts,
        limit_rows=spec.limit_rows,
    )

def convert_task_to_slot(rec: TaskRecord) -> SlotRecord:
    return SlotRecord(
        slot_key=rec.task_key,
        worker_host=rec.runner_host,
        queue_name=rec.queue_name,
        attempt_num=rec.attempt_num,
        started_ms=rec.started_ms,
        finished_ms=rec.finished_ms,
        exit_code=rec.exit_code,
        duration_sec=rec.duration_sec,
    )
""",
            "pkg/carriers.py": """
from dataclasses import dataclass

@dataclass
class EnvelopeHolder:
    meta: dict[str, object]

def public_status_dict() -> dict[str, object]:
    return {"pub_a": 1, "pub_b": 2, "pub_c": 3}

def _build_ctor_dict() -> dict[str, object]:
    return {"ctor_a": 1, "ctor_b": 2, "ctor_c": 3}

def _build_list_dict() -> dict[str, object]:
    return {"lst_a": 1, "lst_b": 2, "lst_c": 3}

def _build_sub_dict() -> dict[str, object]:
    return {"sub_a": 1, "sub_b": 2, "sub_c": 3}

def _build_truly_dead() -> dict[str, object]:
    return {"truly_dead_a": 1, "truly_dead_b": 2, "truly_dead_c": 3}

def exercise_carriers(out_box: dict[str, object]) -> EnvelopeHolder:
    rows: list[dict[str, object]] = []
    rows.append(_build_list_dict())
    out_box["nested"] = _build_sub_dict()
    _dropped = _build_truly_dead()
    return EnvelopeHolder(meta=_build_ctor_dict())
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    by_name = {c.canonical_name: c for c in report.concepts}

    # 1. **kwargs formal parameter forwarding must NOT trigger CONSTRUCTOR_BYPASS
    chart = by_name["ChartSpec"]
    assert "CONSTRUCTOR_BYPASS" not in chart.pattern_tags
    assert chart.friction_score == 0.0

    # 2. Container lookup (.get / [...]) and 1-to-many derivations emit zero false field renames
    for name in ("RawExecution", "ExecutionSummary"):
        if name in by_name:
            assert by_name[name].field_diff.rename_pairs == ()
            assert "SCHEMA_CHURN" not in by_name[name].pattern_tags

    # 3a. Strict-subset unidirectional DTO projection stays separate with 0 friction relation
    acc_ent = by_name["AccountEntity"]
    acc_pub = by_name["AccountPublic"]
    assert acc_ent.concept_id != acc_pub.concept_id
    assert "PARALLEL_SHADOWS" not in acc_ent.pattern_tags
    assert "PARALLEL_SHADOWS" not in acc_pub.pattern_tags
    assert any(
        r.kind == "layered_projection" and r.target_concept_id == acc_pub.concept_id
        for r in acc_ent.relations
    )

    # 3b. Clean unidirectional typed->typed scores 12.0 (< 20.0 hotspot), while renamed >= 20.0
    filt = next(
        c
        for c in report.concepts
        if {"pkg.domain.records.FilterSpec", "pkg.api.projections.QueryCondition"}
        <= {sh.identifier for sh in c.shells}
    )
    assert filt.shell_flow_pattern == "unidirectional"
    assert filt.friction_breakdown.split_identity == 12.0
    assert filt.friction_score == 12.0
    assert filt.zone != "refactor_hotspot"

    task_slot = next(
        c
        for c in report.concepts
        if {"pkg.domain.records.TaskRecord", "pkg.api.projections.SlotRecord"}
        <= {sh.identifier for sh in c.shells}
    )
    assert set(task_slot.field_diff.rename_pairs) == {
        ("task_key", "slot_key"),
        ("runner_host", "worker_host"),
    }
    assert task_slot.friction_breakdown.split_identity == 24.0
    assert task_slot.friction_breakdown.schema_churn == 12.0
    assert task_slot.friction_score == 36.0

    # 4. DEAD_CARRIER is retired for standalone bare-dict mapping carriers.
    dead_carriers = [c for c in report.concepts if "DEAD_CARRIER" in c.pattern_tags]
    assert dead_carriers == []


def test_architecture_line_cap_english_purity_and_repo_root_self_scan() -> None:
    src_root = REPO_ROOT / "src" / "codespine"
    allowed_ast_dir = (src_root / "parsers").resolve()
    allowed_ast_extra = {
        (src_root / "analysis" / "_hygiene_ast.py").resolve(),
        (src_root / "analysis" / "hygiene.py").resolve(),
    }
    cjk_re = re.compile(r"[\u4e00-\u9fff]")

    for py_file in sorted(src_root.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert len(lines) < 800, f"{py_file} has {len(lines)} lines (must be < 800)"
        assert cjk_re.search(text) is None, f"Non-English CJK characters found in {py_file}"
        tree = ast.parse(text, filename=str(py_file))
        resolved_py = py_file.resolve()
        if allowed_ast_dir not in resolved_py.parents and resolved_py not in allowed_ast_extra:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all(a.name != "ast" for a in node.names), f"ast imported in {py_file}"
                elif isinstance(node, ast.ImportFrom):
                    assert node.module != "ast", f"ast imported in {py_file}"

    for doc_or_test in [REPO_ROOT / "README.md", *sorted((REPO_ROOT / "tests").rglob("*.py"))]:
        text = doc_or_test.read_text(encoding="utf-8")
        assert cjk_re.search(text) is None, f"Non-English CJK characters found in {doc_or_test}"

    # Self-scan on repository root must honor .gitignore/tests skipping and yield 0 hotspots/zombies
    facts, report = analyze_paths([REPO_ROOT], AnalyzeOptions(min_modules=2))
    assert facts.parse_errors == ()
    assert report.summary.zone_counts.get("refactor_hotspot", 0) == 0
    assert report.summary.zone_counts.get("zombie", 0) == 0
    assert CodeFacts.from_json(facts.to_json()) == facts
    assert AnalysisReport.from_json(report.to_json()) == report


def test_reviewer_boundary_regressions_multi_root_hubs_containers_gitignore_and_cache(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from codespine.analysis._carrier_flow import detect_return_hub_barriers
    from codespine.analysis._models import (
        build_function_index,
        build_type_resolver,
        resolve_callee_fn,
        resolve_type_ref,
    )
    from codespine.ir.facts import ImportFact

    # 1. Multi-root with scope_label == top_pkg ("billing"), local var "billing", intra-pkg _private
    v1_src = _write_tree(
        tmp_path / "cmp" / "billing" / "src",
        {
            "billing/__init__.py": "",
            "billing/_internal.py": """
def _format_code(code: str) -> str:
    return code.strip()
""",
            "billing/models.py": """
from dataclasses import dataclass

@dataclass
class LedgerEntry:
    entry_id: str
    account_ref: str
    amount_minor: int
""",
            "billing/service.py": """
import json
from billing._internal import _format_code
from billing.models import LedgerEntry

def run_v1(entry: LedgerEntry) -> str:
    billing = {"v1_k1": _format_code(entry.entry_id), "v1_k2": entry.account_ref, "v1_k3": "ok"}
    return json.dumps(billing)
""",
        },
    )
    v2_src = _write_tree(
        tmp_path / "cmp" / "billing_next" / "src",
        {
            "billing/__init__.py": "",
            "billing/models.py": """
from dataclasses import dataclass

@dataclass
class LedgerEntry:
    entry_id: str
    account_ref: str
    amount_minor: int

    def to_dict(self) -> dict[str, object]:
        return {
            "entry_id": self.entry_id,
            "account_ref": self.account_ref,
            "amount_minor": self.amount_minor,
        }
""",
            "billing/ext_caller.py": """
import billing.models
from billing.models import LedgerEntry

def bypass_in_v2(raw: dict[str, object]) -> LedgerEntry:
    _ = billing.models
    return LedgerEntry(**raw)
""",
        },
    )
    facts_cmp, report_cmp = analyze_paths([v1_src, v2_src], AnalyzeOptions(min_modules=1))
    assert not any(
        imp.is_private
        for m in facts_cmp.modules
        if m.module_id.endswith("billing.service")
        for imp in m.imports
    )
    assert not any("DEAD_CARRIER" in c.pattern_tags for c in report_cmp.concepts)
    ledger_c = next(c for c in report_cmp.concepts if c.canonical_name == "LedgerEntry")
    assert ledger_c.spine_metrics.root_scope_reach == 2

    # 2. 0-arg fixed-config loader is NOT a Return Hub; >=8 scalar-return calls is NOT a hub
    hub_edge = _write_tree(
        tmp_path / "hub_edge",
        {
            "app/__init__.py": "",
            "app/cfg/loader.py": """
from pathlib import Path
import yaml

def get_raw_app_cfg() -> dict[str, object]:
    return yaml.safe_load(Path("configs/app_settings.yaml").read_text(encoding="utf-8"))
""",
            "app/orders/model.py": """
from dataclasses import dataclass

@dataclass
class OrderItem:
    oid: str
    qty: int
    sku: str

def save_order_flag(item: OrderItem) -> bool:
    return bool(item.oid)
""",
            "app/comp_a/use_a.py": """
from app.cfg.loader import get_raw_app_cfg
from app.orders.model import OrderItem, save_order_flag

def run_a(o: OrderItem) -> str:
    cfg = get_raw_app_cfg()
    r1 = save_order_flag(o)
    r2 = save_order_flag(o)
    r3 = save_order_flag(o)
    r4 = save_order_flag(o)
    return f"{cfg['db_dsn']}:{cfg['db_pool']}:{cfg['db_timeout']}:{r1 and r2 and r3 and r4}"
""",
            "app/comp_b/use_b.py": """
from app.cfg.loader import get_raw_app_cfg
from app.orders.model import OrderItem, save_order_flag

def run_b(o: OrderItem) -> str:
    cfg = get_raw_app_cfg()
    r5 = save_order_flag(o)
    r6 = save_order_flag(o)
    r7 = save_order_flag(o)
    r8 = save_order_flag(o)
    return f"{cfg['redis_url']}:{cfg['redis_db']}:{cfg['redis_ttl']}:{r5 and r6 and r7 and r8}"
""",
            "app/comp_c/use_c.py": """
from app.cfg.loader import get_raw_app_cfg

def run_c() -> str:
    cfg = get_raw_app_cfg()
    return f"{cfg['db_dsn']}:{cfg['db_pool']}:{cfg['db_timeout']}"
""",
        },
    )
    facts_he, report_he = analyze_paths([hub_edge], AnalyzeOptions(min_modules=1))
    by_q, by_n, _ = build_type_resolver(facts_he)
    fn_q, fn_n = build_function_index(facts_he)
    ret_barriers = detect_return_hub_barriers(facts_he, by_q, by_n, fn_q, fn_n)
    assert "app.cfg.loader.get_raw_app_cfg" not in ret_barriers
    assert "app.orders.model.save_order_flag" not in ret_barriers
    assert not any(c.primary_kind == "carrier" for c in report_he.concepts)
    assert any(
        ci.key == "configs/app_settings.yaml" and ci.status == "centralized_raw"
        for ci in report_he.config_ingress
    )

    # 3. Container literal ([d], {"k": d}) and deep subscript (box["a"]["b"] = d) escape
    box_repo = _write_tree(
        tmp_path / "box_repo",
        {
            "mod.py": """
def _make_list_item() -> dict[str, int]:
    return {"li_a": 1, "li_b": 2, "li_c": 3}

def _make_dict_val() -> dict[str, int]:
    return {"dv_a": 1, "dv_b": 2, "dv_c": 3}

def _make_deep_sub() -> dict[str, int]:
    return {"ds_a": 1, "ds_b": 2, "ds_c": 3}

def collect_all(tree: dict[str, dict[str, object]]) -> tuple[list[object], dict[str, object]]:
    a = _make_list_item()
    b = _make_dict_val()
    c = _make_deep_sub()
    tree["outer"]["inner"] = c
    return [a], {"wrapped": b}
""",
        },
    )
    _, report_box = analyze_paths([box_repo], AnalyzeOptions(min_modules=1))
    assert not any("DEAD_CARRIER" in c.pattern_tags for c in report_box.concepts)

    # 4. .gitignore special bracket classes + single-file target inside ignored parent directory
    gi_repo = _write_tree(
        tmp_path / "gi_edge",
        {
            ".git/HEAD": "ref: refs/heads/main\n",
            ".gitignore": "[]a]*.py\n[!]]_skip.py\n[z-a]_bad_range.py\ndata/cache/\n",
            "ok_mod.py": "OK = 1\n",
            "]_hit.py": "syntax error (((",
            "x_skip.py": "syntax error (((",
            "data/cache/single.py": "syntax error (((",
        },
    )
    facts_gi, _ = analyze_paths([gi_repo], AnalyzeOptions(min_modules=1))
    assert [Path(m.file_path).name for m in facts_gi.modules] == ["ok_mod.py"]
    facts_single, _ = analyze_paths(
        [gi_repo / "data" / "cache" / "single.py"], AnalyzeOptions(min_modules=1)
    )
    assert facts_single.modules == ()

    # 5. Memoization cache keys distinguish replaced ModuleFacts instances with same module_id
    mod_orig = next(m for m in facts_he.modules if m.module_id == "app.cfg.loader")
    assert resolve_type_ref("OrderItem", mod=mod_orig, by_qname=by_q, by_name=by_n) is None
    assert (
        resolve_callee_fn("save_order_flag", caller_mod=mod_orig, fn_by_qname=fn_q, fn_by_name=fn_n)
        is None
    )
    mod_with_imp = replace(
        mod_orig,
        imports=(
            ImportFact("app.orders.model", "OrderItem", None, False, 1),
            ImportFact("app.orders.model", "save_order_flag", None, False, 2),
        ),
    )
    assert (
        resolve_type_ref("OrderItem", mod=mod_with_imp, by_qname=by_q, by_name=by_n)
        == "app.orders.model.OrderItem"
    )
    resolved_fn = resolve_callee_fn(
        "save_order_flag", caller_mod=mod_with_imp, fn_by_qname=fn_q, fn_by_name=fn_n
    )
    assert (
        resolved_fn is not None
        and resolved_fn[1].qualified_name == "app.orders.model.save_order_flag"
    )
