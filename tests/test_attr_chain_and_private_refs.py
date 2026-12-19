"""Tests for recursive attribute-chain type relay and private member field_type_refs."""

from __future__ import annotations

import ast
from pathlib import Path

from codespine.analysis._attr_chains import build_holder_by_qname, resolve_attr_chain_type
from codespine.analysis._inheritance import (
    build_typed_read_index,
    expand_in_repo_inheritance,
)
from codespine.analysis._models import UnionFind, build_type_resolver
from codespine.analysis.clustering import cluster_concepts
from codespine.ir.facts import AttrAccessFact, CodeFacts, FunctionFact, ModuleFacts, TypeFact
from codespine.parsers._python_chains import (
    extract_attr_chain,
    extract_chain_source,
    iter_chain_attr_accesses,
)
from codespine.parsers.python import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _concept_by_name(report, name: str):
    return next(c for c in report.concepts if c.canonical_name == name)


def _base_models_file() -> str:
    return """
from dataclasses import dataclass

@dataclass
class PoolConfig:
    max_conn: int
    timeout_sec: int
    idle_limit: int

@dataclass
class DbConfig:
    host: str
    port: int
    pool: PoolConfig

@dataclass
class AppContext:
    env: str
    db: DbConfig
"""


def test_python_chains_ast_helpers_and_no_duplicates(tmp_path: Path) -> None:
    expr_chain = ast.parse("ctx.db.pool.host", mode="eval").body
    assert extract_attr_chain(expr_chain) == ("ctx", ("db", "pool", "host"))
    assert extract_chain_source(expr_chain) == "ctx.db.pool.host"

    expr_var = ast.parse("pool", mode="eval").body
    assert extract_attr_chain(expr_var) is None
    assert extract_chain_source(expr_var) == "pool"

    for non_pure in (
        "get_db().host",
        "items[0].host",
        "ctx.__class__.name",
        "ctx.__class__.db.host",
        "ctx.db.__dict__",
    ):
        node = ast.parse(non_pure, mode="eval").body
        assert extract_attr_chain(node) is None
        assert extract_chain_source(node) is None

    assign_stmt = ast.parse("ctx.db.host = 'localhost'").body[0]
    assert isinstance(assign_stmt, ast.Assign)
    target = assign_stmt.targets[0]
    assert isinstance(target, ast.Attribute)
    accesses = iter_chain_attr_accesses(target, is_trackable_var=lambda v: v == "ctx")
    assert [(a.var_name, a.attr, a.mode) for a in accesses] == [
        ("ctx", "db", "read"),
        ("ctx.db", "host", "mutate"),
    ]
    assert iter_chain_attr_accesses(target, is_trackable_var=lambda _: False) == []

    del_stmt = ast.parse("del ctx.db.host").body[0]
    assert isinstance(del_stmt, ast.Delete)
    del_target = del_stmt.targets[0]
    assert isinstance(del_target, ast.Attribute)
    del_accesses = iter_chain_attr_accesses(del_target, is_trackable_var=lambda v: v == "ctx")
    assert [(a.var_name, a.attr, a.mode) for a in del_accesses] == [
        ("ctx", "db", "read"),
        ("ctx.db", "host", "mutate"),
    ]

    sample = tmp_path / "chains.py"
    sample.write_text(
        """
def read_three(ctx) -> str:
    return ctx.db.pool.host

def assign_chain(ctx):
    pool = ctx.db.pool
    return pool.max_conn

def non_pure_chains(ctx, items, get_db):
    a = get_db(ctx.db).host
    b = items["primary"].host
    c = items[0].host
    return a, b, c
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.chains", package_id="pkg")
    assert err is None and mod is not None
    funcs = {fn.name: fn for fn in mod.functions}

    assert [(a.var_name, a.attr, a.mode) for a in funcs["read_three"].attr_accesses] == [
        ("ctx", "db", "read"),
        ("ctx.db", "pool", "read"),
        ("ctx.db.pool", "host", "read"),
    ]
    assert [(e.source, e.target) for e in funcs["assign_chain"].assignments] == [
        ("ctx.db.pool", "pool"),
        ("pool.max_conn", "<return>"),
    ]
    non_pure_attrs = [(a.var_name, a.attr, a.mode) for a in funcs["non_pure_chains"].attr_accesses]
    assert non_pure_attrs == [("ctx", "db", "read")]
    assert any(c.callee == "get_db" for c in funcs["non_pure_chains"].calls)
    assert any(
        k.var_name == "items" and k.keys == ("primary",)
        for k in funcs["non_pure_chains"].key_accesses
    )


def test_two_and_three_hop_equivalence_with_split_variables(tmp_path: Path) -> None:
    chained_2 = _write_tree(
        tmp_path / "chained_2",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/reader.py": """
from pkg.models import AppContext

def read_host(ctx: AppContext) -> str:
    return ctx.db.host
""",
        },
    )
    split_2 = _write_tree(
        tmp_path / "split_2",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/reader.py": """
from pkg.models import AppContext

def read_host(ctx: AppContext) -> str:
    db = ctx.db
    return db.host
""",
        },
    )

    f_c2, r_c2 = analyze_paths([chained_2], AnalyzeOptions(min_modules=1))
    f_s2, r_s2 = analyze_paths([split_2], AnalyzeOptions(min_modules=1))
    assert not f_c2.parse_errors and not f_s2.parse_errors

    cc_c2 = {c.canonical_name: c for c in cluster_concepts(f_c2)}["DbConfig"]
    cc_s2 = {c.canonical_name: c for c in cluster_concepts(f_s2)}["DbConfig"]
    dc_c2 = _concept_by_name(r_c2, "DbConfig")
    dc_s2 = _concept_by_name(r_s2, "DbConfig")

    assert "host" not in dc_c2.field_usage.unused_fields
    assert "port" in dc_c2.field_usage.unused_fields
    assert dc_c2.field_usage == dc_s2.field_usage
    assert dc_c2.consumers == ("pkg.reader.read_host",)
    assert dc_c2.consumers == dc_s2.consumers
    assert cc_c2.touched_modules == ("pkg.models", "pkg.reader")
    assert cc_c2.touched_modules == cc_s2.touched_modules
    assert cc_c2.cross_file_ref_count == cc_s2.cross_file_ref_count == 1
    assert cc_c2.boundary_edges == cc_s2.boundary_edges == 1
    assert dc_c2.spine_score == dc_s2.spine_score

    chained_3 = _write_tree(
        tmp_path / "chained_3",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/reader.py": """
from pkg.models import AppContext

def read_deep(ctx: AppContext) -> int:
    return ctx.db.pool.max_conn
""",
        },
    )
    split_3 = _write_tree(
        tmp_path / "split_3",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/reader.py": """
from pkg.models import AppContext

def read_deep(ctx: AppContext) -> int:
    db = ctx.db
    pool = db.pool
    return pool.max_conn
""",
        },
    )

    f_c3, r_c3 = analyze_paths([chained_3], AnalyzeOptions(min_modules=1))
    f_s3, r_s3 = analyze_paths([split_3], AnalyzeOptions(min_modules=1))
    for model_name, expected_used in (("DbConfig", "pool"), ("PoolConfig", "max_conn")):
        c_cl = {c.canonical_name: c for c in cluster_concepts(f_c3)}[model_name]
        s_cl = {c.canonical_name: c for c in cluster_concepts(f_s3)}[model_name]
        c_dc = _concept_by_name(r_c3, model_name)
        s_dc = _concept_by_name(r_s3, model_name)
        assert expected_used not in c_dc.field_usage.unused_fields
        assert c_dc.field_usage == s_dc.field_usage
        assert c_dc.consumers == ("pkg.reader.read_deep",)
        assert c_dc.consumers == s_dc.consumers
        assert c_cl.touched_modules == ("pkg.models", "pkg.reader")
        assert c_cl.touched_modules == s_cl.touched_modules
        assert c_cl.cross_file_ref_count == s_cl.cross_file_ref_count == 1
        assert c_cl.boundary_edges == s_cl.boundary_edges == 1
        assert c_dc.spine_score == s_dc.spine_score


def test_chained_assignment_and_union_common_ancestor_relay(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "pkg/models.py": _base_models_file()
            + """
@dataclass
class BaseHolder:
    db: DbConfig

@dataclass
class HolderA(BaseHolder):
    flag_a: bool = False

@dataclass
class HolderB(BaseHolder):
    flag_b: bool = False
""",
            "pkg/reader.py": """
from pkg.models import AppContext, HolderA, HolderB

def read_pool_via_assign(ctx: AppContext) -> int:
    pool = ctx.db.pool
    return pool.max_conn

def read_union_chain(holder: HolderA | HolderB) -> str:
    return holder.db.host
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors

    pool_c = _concept_by_name(report, "PoolConfig")
    assert "max_conn" not in pool_c.field_usage.unused_fields
    assert "timeout_sec" in pool_c.field_usage.unused_fields
    assert "pkg.reader.read_pool_via_assign" in pool_c.consumers

    db_c = _concept_by_name(report, "DbConfig")
    assert "host" not in db_c.field_usage.unused_fields
    assert "port" in db_c.field_usage.unused_fields
    assert "pkg.reader.read_union_chain" in db_c.consumers


def test_private_member_refs_preserved_without_public_field_leak(tmp_path: Path) -> None:
    chained_src = _write_tree(
        tmp_path / "worker_chain",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/worker.py": """
from pydantic import BaseModel, Field
from pkg.models import DbConfig, PoolConfig

class OrderWorker:
    _class_cfg: DbConfig

    def __init__(self, cfg: DbConfig, pool: PoolConfig) -> None:
        self._cfg = cfg
        self._explicit: PoolConfig = pool
        self.__custom__ = cfg

    def get_host(self) -> str:
        return self._cfg.host

    def get_pool_limit(self) -> int:
        return self._cfg.pool.max_conn

    def get_explicit_timeout(self) -> int:
        return self._explicit.timeout_sec

class SecretEnvelope(BaseModel):
    title: str
    _secret_cfg: DbConfig = Field(alias="secretCfg")
""",
        },
    )
    split_src = _write_tree(
        tmp_path / "worker_split",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/worker.py": """
from pkg.models import DbConfig, PoolConfig

class OrderWorker:
    def __init__(self, cfg: DbConfig) -> None:
        self._cfg = cfg

    def get_host(self) -> str:
        cfg = self._cfg
        return cfg.host
""",
        },
    )
    chained_host_only = _write_tree(
        tmp_path / "worker_chain_host_only",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/worker.py": """
from pkg.models import DbConfig

class OrderWorker:
    def __init__(self, cfg: DbConfig) -> None:
        self._cfg = cfg

    def get_host(self) -> str:
        return self._cfg.host
""",
        },
    )

    facts, report = analyze_paths([chained_src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    worker_mod = next(m for m in facts.modules if m.module_id == "pkg.worker")
    types = {t.name: t for t in worker_mod.types}

    worker_tf = types["OrderWorker"]
    assert worker_tf.fields == ()
    assert worker_tf.field_aliases == {}
    assert worker_tf.field_type_refs["_class_cfg"] == ("pkg.models.DbConfig",)
    assert worker_tf.field_type_refs["_cfg"] == ("pkg.models.DbConfig",)
    assert worker_tf.field_type_refs["_explicit"] == ("pkg.models.PoolConfig",)
    assert "__custom__" not in worker_tf.field_type_refs

    env_tf = types["SecretEnvelope"]
    assert env_tf.fields == ("title",)
    assert env_tf.field_aliases == {}
    assert env_tf.field_type_refs["_secret_cfg"] == ("pkg.models.DbConfig",)
    env_concept = _concept_by_name(report, "SecretEnvelope")
    assert "_secret_cfg" not in env_concept.shells[0].fields
    assert "_secret_cfg" not in env_concept.field_usage.unused_fields

    db_c = _concept_by_name(report, "DbConfig")
    pool_c = _concept_by_name(report, "PoolConfig")
    assert "host" not in db_c.field_usage.unused_fields
    assert "pool" not in db_c.field_usage.unused_fields
    assert "port" in db_c.field_usage.unused_fields
    assert "pkg.worker.OrderWorker.get_host" in db_c.consumers
    assert "pkg.worker.OrderWorker.get_pool_limit" in db_c.consumers
    assert "max_conn" not in pool_c.field_usage.unused_fields
    assert "timeout_sec" not in pool_c.field_usage.unused_fields
    assert "idle_limit" in pool_c.field_usage.unused_fields
    assert all(c.canonical_name != "OrderWorker" for c in report.concepts)

    # Direct equivalence between `return self._cfg.host` and `cfg = self._cfg; return cfg.host`.
    f_ch, r_ch = analyze_paths([chained_host_only], AnalyzeOptions(min_modules=1))
    f_sp, r_sp = analyze_paths([split_src], AnalyzeOptions(min_modules=1))
    db_ch_cl = {c.canonical_name: c for c in cluster_concepts(f_ch)}["DbConfig"]
    db_sp_cl = {c.canonical_name: c for c in cluster_concepts(f_sp)}["DbConfig"]
    db_ch = _concept_by_name(r_ch, "DbConfig")
    db_sp = _concept_by_name(r_sp, "DbConfig")
    assert db_ch.field_usage == db_sp.field_usage
    assert db_ch.consumers == db_sp.consumers
    assert db_ch_cl.touched_modules == db_sp_cl.touched_modules
    assert db_ch_cl.cross_file_ref_count == db_sp_cl.cross_file_ref_count
    assert db_ch_cl.boundary_edges == db_sp_cl.boundary_edges
    assert db_ch.spine_score == db_sp.spine_score


def test_cross_file_inheritance_of_private_member_refs(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/base_worker.py": """
from pkg.models import DbConfig

class BaseWorker:
    def __init__(self, cfg: DbConfig) -> None:
        self._cfg: DbConfig = cfg
""",
            "pkg/child_worker.py": """
from pkg.base_worker import BaseWorker

class ChildWorker(BaseWorker):
    def read_host(self) -> str:
        return self._cfg.host
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    child_mod_raw = next(m for m in facts.modules if m.module_id == "pkg.child_worker")
    assert all("DbConfig" not in imp.symbol for imp in child_mod_raw.imports)

    expanded, _ = expand_in_repo_inheritance(facts)
    child_mod = next(m for m in expanded.modules if m.module_id == "pkg.child_worker")
    child_tf = next(t for t in child_mod.types if t.name == "ChildWorker")
    assert child_tf.fields == ()
    assert child_tf.field_aliases == {}
    assert child_tf.field_type_refs["_cfg"] == ("pkg.models.DbConfig",)

    db_cl = {c.canonical_name: c for c in cluster_concepts(facts)}["DbConfig"]
    db_c = _concept_by_name(report, "DbConfig")
    assert "host" not in db_c.field_usage.unused_fields
    assert "port" in db_c.field_usage.unused_fields
    assert "pkg.child_worker.ChildWorker.read_host" in db_c.consumers
    assert "pkg.child_worker" in db_cl.touched_modules


def test_self_referential_cycle_guard_and_backward_compat(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "pkg/tree.py": """
from dataclasses import dataclass

@dataclass
class Node:
    value: int
    label: str
    next: "Node | None" = None
""",
            "pkg/walker.py": """
from pkg.tree import Node

def read_one_hop(node: Node) -> int:
    return node.next.value

def read_two_hop_cycle(node: Node) -> int:
    return node.next.next.value
""",
        },
    )
    two_hop_only = _write_tree(
        tmp_path / "two_hop_only",
        {
            "pkg/tree.py": """
from dataclasses import dataclass

@dataclass
class Node:
    value: int
    label: str
    next: "Node | None" = None
""",
            "pkg/walker.py": """
from pkg.tree import Node

def read_two_hop_cycle(node: Node) -> int:
    return node.next.next.value
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    walker_mod = next(m for m in facts.modules if m.module_id == "pkg.walker")
    funcs = {fn.name: fn for fn in walker_mod.functions}
    assert [(a.var_name, a.attr, a.mode) for a in funcs["read_two_hop_cycle"].attr_accesses] == [
        ("node", "next", "read"),
        ("node.next", "next", "read"),
        ("node.next.next", "value", "read"),
    ]

    node_c = _concept_by_name(report, "Node")
    assert "next" not in node_c.field_usage.unused_fields
    assert "value" not in node_c.field_usage.unused_fields
    assert "label" in node_c.field_usage.unused_fields

    # End-to-end check: repeated edge stops at seen_steps so `value` stays unread in isolation.
    _, two_hop_report = analyze_paths([two_hop_only], AnalyzeOptions(min_modules=1))
    two_hop_node = _concept_by_name(two_hop_report, "Node")
    assert "next" not in two_hop_node.field_usage.unused_fields
    assert "value" in two_hop_node.field_usage.unused_fields

    # Direct unit test verifying seen_steps terminates repeated edge resolution as None.
    node_mod = next(m for m in facts.modules if m.module_id == "pkg.tree")
    node_tf = node_mod.types[0]
    holder = {node_tf.qualified_name: (node_mod, node_tf)}
    fq = "pkg.walker.read_two_hop_cycle"
    vtype = {(fq, "node"): node_tf.qualified_name}

    def _resolve(ref: str, _m: ModuleFacts) -> str | None:
        return ref if ref in holder else None

    assert (
        resolve_attr_chain_type(
            fq, "node.next", var_to_type=vtype, holder_by_qname=holder, resolve_ref=_resolve
        )
        == node_tf.qualified_name
    )
    assert (
        resolve_attr_chain_type(
            fq, "node.next.next", var_to_type=vtype, holder_by_qname=holder, resolve_ref=_resolve
        )
        is None
    )

    # build_typed_read_index remains callable without optional chain-resolution arguments.
    empty_facts = CodeFacts(
        modules=(
            ModuleFacts(
                module_id="m",
                package_id="m",
                file_path="m.py",
                language="python",
                types=(TypeFact("m.T", "T", "record", ("a",), False, 1),),
                functions=(
                    FunctionFact(
                        qualified_name="m.f",
                        name="f",
                        line=1,
                        attr_accesses=(AttrAccessFact("x.y", "a", "read", 2),),
                    ),
                ),
            ),
        )
    )
    idx = build_typed_read_index(
        empty_facts,
        var_to_root={},
        var_to_shell={},
        uf=UnionFind(["m.T"]),
        by_qname={},
        lineage=None,
        is_test_fn_mod={"m": False},
    )
    assert idx.reads_by_root == {}


def test_private_member_excluded_from_self_consumption_and_cohesion_bloat(tmp_path: Path) -> None:
    fields_def = "\n".join(f"    f{i:02d}: str" for i in range(1, 13))
    readers = {
        f"pkg/r{i}.py": (
            f"from pkg.models import BigEnvelope\n\n"
            f"def read_{i}(env: BigEnvelope) -> str:\n"
            f"    return env.f{(i - 1) * 3 + 1:02d} + env.f{(i - 1) * 3 + 2:02d}\n"
        )
        for i in range(1, 5)
    }
    src = _write_tree(
        tmp_path / "src",
        {
            "pkg/models.py": _base_models_file()
            + f"""
@dataclass
class BigEnvelope:
{fields_def}
    _cfg: DbConfig | None = None

    def internal_host(self) -> str:
        return self._cfg.host if self._cfg else ""
""",
            **readers,
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    mod = next(m for m in facts.modules if m.module_id == "pkg.models")
    env_tf = next(t for t in mod.types if t.name == "BigEnvelope")
    assert len(env_tf.fields) == 12
    assert "_cfg" not in env_tf.fields
    assert env_tf.field_type_refs["_cfg"] == ("pkg.models.DbConfig",)

    env_c = _concept_by_name(report, "BigEnvelope")
    assert "_cfg" not in env_c.field_usage.unused_fields
    bloat_sites = [s for s in env_c.friction_sites if s.kind == "cohesion_bloat"]
    assert bloat_sites and "(12 fields," in bloat_sites[0].detail

    # `self._cfg` hop must be skipped by IGNORED_ALIASES and never credited as reading BigEnvelope.
    env_q = env_tf.qualified_name
    host_fq = "pkg.models.BigEnvelope.internal_host"
    by_qname, _, _ = build_type_resolver(facts)
    holder = build_holder_by_qname(facts)

    def _resolve_holder(ref: str, _m: ModuleFacts) -> str | None:
        return ref if ref in holder else None

    read_idx = build_typed_read_index(
        facts,
        var_to_root={(host_fq, "self"): env_q},
        var_to_shell={(host_fq, "self"): env_q},
        uf=UnionFind(list(by_qname)),
        by_qname=by_qname,
        lineage=None,
        is_test_fn_mod={"pkg.models": False},
        var_to_type={(host_fq, "self"): env_q},
        holder_by_qname=holder,
        resolve_ref=_resolve_holder,
    )
    assert env_q in by_qname
    assert env_q not in read_idx.reads_by_root
    db_q = "pkg.models.DbConfig"
    assert read_idx.reads_by_root[db_q] == [(host_fq, "pkg", "pkg.models", {"host"})]

    db_c = _concept_by_name(report, "DbConfig")
    assert "host" not in db_c.field_usage.unused_fields
    assert "pkg.models.BigEnvelope.internal_host" in db_c.consumers


def test_liskov_ancestor_credit_on_chained_read(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "pkg/models.py": """
from dataclasses import dataclass

@dataclass
class BaseCfg:
    endpoint: str
    unused_base: str

@dataclass
class ChildCfg(BaseCfg):
    region: str

@dataclass
class OuterCtx:
    cfg: ChildCfg
""",
            "pkg/reader.py": """
from pkg.models import OuterCtx

def read_endpoint(ctx: OuterCtx) -> str:
    return ctx.cfg.endpoint
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    base_c = _concept_by_name(report, "BaseCfg")
    assert "endpoint" not in base_c.field_usage.unused_fields
    assert "unused_base" in base_c.field_usage.unused_fields


def test_direct_fn_roots_unrelated_calls_mangled_inheritance_discard_and_mutate(
    tmp_path: Path,
) -> None:
    # 1. Tuple / discarded / expression-return calls must not suppress ctx.db.host boundary_edges.
    base_files = {
        "pkg/models.py": _base_models_file(),
        "pkg/helpers.py": """
from pkg.models import AppContext, DbConfig

def pair(ctx: AppContext) -> tuple[DbConfig, AppContext]:
    return ctx.db, ctx

def get_db(ctx: AppContext) -> DbConfig:
    return ctx.db
""",
    }
    plain = _write_tree(
        tmp_path / "plain",
        {
            **base_files,
            "pkg/use.py": """
from pkg.models import AppContext

def read_it(ctx: AppContext) -> str:
    return ctx.db.host
""",
        },
    )
    with_noise_calls = _write_tree(
        tmp_path / "with_noise_calls",
        {
            **base_files,
            "pkg/use.py": """
from pkg.helpers import get_db, pair
from pkg.models import AppContext

def read_it(ctx: AppContext) -> str:
    res = pair(ctx)
    _ = get_db(ctx)
    _ = res
    return ctx.db.host
""",
        },
    )
    f_plain, _ = analyze_paths([plain], AnalyzeOptions(min_modules=1))
    f_noise, _ = analyze_paths([with_noise_calls], AnalyzeOptions(min_modules=1))
    be_plain = {c.canonical_name: c for c in cluster_concepts(f_plain)}["DbConfig"].boundary_edges
    be_noise = {c.canonical_name: c for c in cluster_concepts(f_noise)}["DbConfig"].boundary_edges
    assert be_noise == be_plain

    # 2. Double-underscore name-mangled members must not be inherited across classes.
    mangled = _write_tree(
        tmp_path / "mangled",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/base.py": """
from pkg.models import DbConfig

class BaseSvc:
    def __init__(self, cfg: DbConfig) -> None:
        self.__cfg = cfg

    def own_host(self) -> str:
        return self.__cfg.host
""",
            "pkg/sub.py": """
from pkg.base import BaseSvc

class ChildSvc(BaseSvc):
    def fake_host(self) -> str:
        return self.__cfg.port
""",
        },
    )
    f_m, r_m = analyze_paths([mangled], AnalyzeOptions(min_modules=1))
    exp_m, _ = expand_in_repo_inheritance(f_m)
    child_mod = next(m for m in exp_m.modules if m.module_id == "pkg.sub")
    child_tf = next(t for t in child_mod.types if t.name == "ChildSvc")
    assert "__cfg" not in child_tf.field_type_refs
    db_m = _concept_by_name(r_m, "DbConfig")
    assert "pkg.base.BaseSvc.own_host" in db_m.consumers
    assert "pkg.sub.ChildSvc.fake_host" not in db_m.consumers
    assert "port" in db_m.field_usage.unused_fields

    # 3. Discarded `_` root must not leak chained reads; Store/Del mutate leaves must not mark read.
    discard_mut = _write_tree(
        tmp_path / "discard_mut",
        {
            "pkg/models.py": _base_models_file(),
            "pkg/ops.py": """
from pkg.models import AppContext

def ignore_discard(_: AppContext) -> str:
    return _.db.host

def mutate_leaves(ctx: AppContext) -> None:
    ctx.db.host = "override"
    del ctx.db.port
""",
        },
    )
    _, r_dm = analyze_paths([discard_mut], AnalyzeOptions(min_modules=1))
    db_dm = _concept_by_name(r_dm, "DbConfig")
    assert "pkg.ops.ignore_discard" not in db_dm.consumers
    assert "pkg.ops.mutate_leaves" not in db_dm.consumers
    assert {"host", "port"} <= set(db_dm.field_usage.unused_fields)
