"""Focused calibration tests for OSS flat packages, subpackages, OOP, codegen, and dicts."""

from __future__ import annotations

import json
from pathlib import Path

from codespine.cli import main
from codespine.discovery import discover_project_scripts
from codespine.ir.facts import (
    FACTS_SCHEMA_VERSION,
    CodeFacts,
    FlowEdge,
    FunctionFact,
    ModuleFacts,
    TypeFact,
)
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_pkg(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def test_flat_package_import_root_rollback_isolation_and_pyproject_scripts(tmp_path: Path) -> None:
    repo = _write_pkg(
        tmp_path / "flat_repo",
        {
            "pyproject.toml": """
[project]
name = "mypkg"
version = "0.1.0"

[project.scripts]
mycli = "mypkg.sub.api:run_cli"
""",
            "mypkg/__init__.py": """
from mypkg.sub.api import run_cli

__all__ = ["run_cli"]
""",
            "mypkg/_models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class Item:
    item_id: str
    title: str
    count: int
""",
            "mypkg/sub/__init__.py": "",
            "mypkg/sub/api.py": """
from .._models import Item

def run_cli(item: Item) -> str:
    return f"{item.item_id}:{item.title}"
""",
            "docs_src/noise.py": """
from dataclasses import dataclass

@dataclass
class DocsNoise:
    snippet_a: str
    snippet_b: int
""",
        },
    )

    facts, report = analyze_paths([repo / "mypkg"], AnalyzeOptions(min_modules=1))
    mod_ids = {m.module_id for m in facts.modules}
    assert mod_ids == {"mypkg", "mypkg._models", "mypkg.sub", "mypkg.sub.api"}
    assert not any("docs_src" in m.module_id or "noise" in m.file_path for m in facts.modules)

    api_mod = next(m for m in facts.modules if m.module_id == "mypkg.sub.api")
    assert any(
        imp.source_module == "mypkg._models" and imp.symbol == "Item" for imp in api_mod.imports
    )

    ep_ids = {ep.entrypoint_id for ep in facts.entrypoints}
    assert "cli_script:mycli" in ep_ids
    assert "public_export:mypkg" in ep_ids

    direct_scripts = discover_project_scripts([repo / "mypkg"], facts.modules)
    assert any(ep.entrypoint_id == "cli_script:mycli" for ep in direct_scripts)

    by_name = {c.canonical_name: c for c in report.concepts}
    assert "DocsNoise" not in by_name
    assert "PRIVATE_BYPASS" not in by_name["Item"].pattern_tags


def test_public_subpackage_entrypoints_and_unreachable_island(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path / "sdk_repo",
        {
            "pkg/__init__.py": """
from pkg.core import CoreItem

__all__ = ["CoreItem"]
""",
            "pkg/core.py": """
from dataclasses import dataclass

@dataclass
class CoreItem:
    item_id: str
    label: str
""",
            "pkg/cli.py": """
from pkg.core import CoreItem

def main() -> str:
    item = CoreItem(item_id="1", label="ok")
    return item.label

if __name__ == "__main__":
    _ = main()
""",
            "pkg/realtime/__init__.py": """
from pkg.realtime.events import RealtimeEvent

__all__ = ["RealtimeEvent"]
""",
            "pkg/realtime/events.py": """
from dataclasses import dataclass

@dataclass
class RealtimeEvent:
    event_id: str
    channel: str
""",
            "pkg/realtime/handler.py": """
from pkg.realtime.events import RealtimeEvent

def handle_event(ev: RealtimeEvent) -> str:
    return ev.channel
""",
            "pkg/reexport_only/__init__.py": """
from pkg.reexport_only.models import SubExported
""",
            "pkg/reexport_only/models.py": """
from dataclasses import dataclass

@dataclass
class SubExported:
    sub_id: str
    label: str
""",
            "pkg/reexport_only/use.py": """
from pkg.reexport_only.models import SubExported

def read_sub(s: SubExported) -> str:
    return s.label
""",
            "pkg/empty_sub/__init__.py": '"""Empty docstring subpackage."""\n',
            "pkg/_internal_sub/__init__.py": """
from pkg._internal_sub.secret import HiddenModel

__all__ = ["HiddenModel"]
""",
            "pkg/_internal_sub/secret.py": """
from dataclasses import dataclass

@dataclass
class HiddenModel:
    secret_id: str
    scope: str
""",
            "pkg/_internal_sub/use.py": """
from pkg._internal_sub.secret import HiddenModel

def read_hidden(h: HiddenModel) -> str:
    return h.scope
""",
            "orphan_pkg/dead.py": """
from dataclasses import dataclass

@dataclass
class DeadOrphan:
    orphan_id: str
    note: str
""",
            "orphan_pkg/dead_use.py": """
from orphan_pkg.dead import DeadOrphan

def read_orphan(o: DeadOrphan) -> str:
    return o.note
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    ep_ids = {ep.entrypoint_id for ep in facts.entrypoints}
    assert "public_export:pkg" in ep_ids
    assert "public_export:pkg.realtime" in ep_ids
    assert "public_export:pkg.reexport_only" in ep_ids
    assert "public_export:pkg.empty_sub" not in ep_ids
    assert "public_export:pkg._internal_sub" not in ep_ids

    by_name = {c.canonical_name: c for c in report.concepts}
    realtime = by_name["RealtimeEvent"]
    assert realtime.reachable_entrypoints == ("public_export:pkg.realtime",)
    assert realtime.zone != "zombie"
    assert "UNREACHABLE_ISLAND" not in realtime.pattern_tags
    assert by_name["SubExported"].reachable_entrypoints == ("public_export:pkg.reexport_only",)
    assert "UNREACHABLE_ISLAND" not in by_name["SubExported"].pattern_tags

    for dead_name in ("DeadOrphan", "HiddenModel"):
        assert by_name[dead_name].zone == "zombie"
        assert "UNREACHABLE_ISLAND" in by_name[dead_name].pattern_tags


def test_enum_exclusion_inheritance_lineage_and_bidir_coverage(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path / "oop_repo",
        {
            "enums_a/types.py": """
from enum import StrEnum

class CustomStrEnum(StrEnum):
    pass

class ParamTypes(CustomStrEnum):
    query = "query"
    header = "header"
    cookie = "cookie"
    path = "path"
""",
            "enums_b/types.py": """
from enum import Enum

class APIKeyIn(str, Enum):
    query = "query"
    header = "header"
    cookie = "cookie"
    path = "path"
""",
            "security/base.py": """
from abc import ABC, abstractmethod

class SecurityBase(ABC):
    @abstractmethod
    def scheme(self) -> str: ...

class AuthMiddleware:
    app: object
    prefix: str
    strict: bool

class PayloadDecoder:
    encoding: str
    strict: bool

class PayloadEncoder:
    encoding: str
    indent: int
""",
            "security/oauth.py": """
from dataclasses import dataclass
from security.base import SecurityBase

@dataclass
class OAuth2(SecurityBase):
    scheme_name: str
    description: str
    auto_error: bool
    realm: str

    def scheme(self) -> str:
        return self.scheme_name
""",
            "security/basic.py": """
from dataclasses import dataclass
from security.base import SecurityBase

@dataclass
class HTTPBasic(SecurityBase):
    scheme_name: str
    description: str
    auto_error: bool
    realm: str

    def scheme(self) -> str:
        return self.scheme_name
""",
            "security/bearer.py": """
from dataclasses import dataclass
from security.base import SecurityBase

@dataclass
class HTTPBearer(SecurityBase):
    scheme_name: str
    description: str
    auto_error: bool
    realm: str

    def scheme(self) -> str:
        return self.scheme_name
""",
            "ext_base/ext.py": """
from dataclasses import dataclass

@dataclass
class ServerExtension:
    uri: str
    description: str
    required: bool
    params: dict[str, object]
""",
            "ext_child/ext.py": """
from dataclasses import dataclass
from ext_base.ext import ServerExtension

@dataclass
class A2UIServerExtension(ServerExtension):
    uri: str
    description: str
    required: bool
    params: dict[str, object]
    protocol_version: str
""",
            "crew/task.py": """
from dataclasses import dataclass

@dataclass
class Task:
    name: str
    description: str
    config: dict[str, object]
    expected_output: str
    async_execution: bool
    output_file: str
    callback: str
    human_input: bool
    markdown: bool
    guardrail_max_retries: int
""",
            "crew/agent.py": """
from dataclasses import dataclass
from crew.task import Task

@dataclass
class BaseAgent:
    name: str
    description: str
    config: dict[str, object]
    role: str
    goal: str
    backstory: str
    verbose: bool
    allow_delegation: bool
    max_iter: int
    cache: bool

def assign_task_agent(task: Task) -> BaseAgent:
    return BaseAgent(
        name=task.name, description=task.description, config=task.config,
        role="r", goal="g", backstory="b", verbose=False,
        allow_delegation=False, max_iter=1, cache=True,
    )

def agent_to_task(agent: BaseAgent) -> Task:
    return Task(
        name=agent.name, description=agent.description, config=agent.config,
        expected_output="o", async_execution=False, output_file="",
        callback="", human_input=False, markdown=False, guardrail_max_retries=1,
    )
""",
            "dto_a/order.py": """
from pydantic import BaseModel

class ExternalOrderReq(BaseModel):
    order_ref: str
    account_code: str
    instrument: str
    quantity: float
""",
            "dto_b/order.py": """
from pydantic import BaseModel

class ExternalOrderCopy(BaseModel):
    order_ref: str
    account_code: str
    instrument: str
    quantity: float
""",
            "conv_a/turn.py": """
from dataclasses import dataclass

@dataclass
class TurnResult:
    status: str
    error: str
    duration_sec: float
    session_ref: str
    exit_signal: str
    num_turns: int
    transcript: str
""",
            "conv_b/launch.py": """
from dataclasses import dataclass
from conv_a.turn import TurnResult

@dataclass
class LaunchResult:
    status: str
    error: str
    duration_sec: float
    session_ref: str
    exit_signal: str
    exit_code: int
    output_path: str

def turn_to_launch(t: TurnResult) -> LaunchResult:
    return LaunchResult(t.status, t.error, t.duration_sec, t.session_ref, t.exit_signal, 0, "")

def launch_to_turn(l_res: LaunchResult) -> TurnResult:
    return TurnResult(
        l_res.status, l_res.error, l_res.duration_sec, l_res.session_ref, l_res.exit_signal, 1, ""
    )
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    types_by_name = {t.name: t for m in facts.modules for t in m.types}
    assert types_by_name["ParamTypes"].role == "interface"
    assert types_by_name["APIKeyIn"].role == "interface"
    assert types_by_name["AuthMiddleware"].role == "behavior"
    assert types_by_name["PayloadDecoder"].role == "behavior"
    assert types_by_name["PayloadEncoder"].role == "behavior"
    assert types_by_name["OAuth2"].bases == ("security.base.SecurityBase",)
    assert types_by_name["ExternalOrderReq"].bases == ("pydantic.BaseModel",)
    assert report.stats.excluded_non_data_types >= 6

    by_name = {c.canonical_name: c for c in report.concepts}
    assert "ParamTypes" not in by_name
    assert "APIKeyIn" not in by_name
    assert "PARALLEL_SHADOWS" not in by_name["OAuth2"].pattern_tags
    assert "PARALLEL_SHADOWS" not in by_name["HTTPBasic"].pattern_tags
    assert "PARALLEL_SHADOWS" not in by_name["HTTPBearer"].pattern_tags
    assert "PARALLEL_SHADOWS" not in by_name["ServerExtension"].pattern_tags
    assert "PARALLEL_SHADOWS" not in by_name["A2UIServerExtension"].pattern_tags

    # Low-overlap (< 0.4) bidirectional Task <-> BaseAgent must NOT merge
    assert "Task" in by_name and "BaseAgent" in by_name
    assert "PARALLEL_SHADOWS" not in by_name["Task"].pattern_tags
    assert "PARALLEL_SHADOWS" not in by_name["BaseAgent"].pattern_tags

    # Negative: independent external BaseModel parallel classes STILL report PARALLEL_SHADOWS
    ext_shadow = next(
        c
        for c in report.concepts
        if {s.name for s in c.shells} == {"ExternalOrderReq", "ExternalOrderCopy"}
    )
    assert "PARALLEL_SHADOWS" in ext_shadow.pattern_tags

    # Negative: >= 0.4 coverage bidirectional classes STILL report PARALLEL_SHADOWS
    turn_shadow = next(
        c for c in report.concepts if {s.name for s in c.shells} == {"TurnResult", "LaunchResult"}
    )
    assert "PARALLEL_SHADOWS" in turn_shadow.pattern_tags


def test_codegen_skip_default_and_include_generated_opt_in(tmp_path: Path, capsys) -> None:
    src = _write_pkg(
        tmp_path / "gen_repo",
        {
            "pkg/handwritten.py": """
# Report generated cleanly by user code.
from dataclasses import dataclass

@dataclass
class HandwrittenItem:
    item_id: str
    name: str
""",
            "pkg/schema_pb2.py": """
from dataclasses import dataclass

@dataclass
class ProtoStub:
    pb_id: str
    pb_val: int
""",
            "pkg/svc_pb2_grpc.py": """
from dataclasses import dataclass

@dataclass
class GrpcStub:
    rpc_id: str
    rpc_val: int
""",
            "pkg/types_v1.py": '''
"""Generated; do not edit."""
from dataclasses import dataclass

@dataclass
class GenModelOne:
    gen_id: str
    gen_val: int
''',
            "pkg/types_v2.py": """
# generated by datamodel-codegen:
#   filename: schema.json
from dataclasses import dataclass

@dataclass
class GenModelTwo:
    gen_id: str
    gen_val: int
""",
        },
    )

    facts_default, _ = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert {m.module_id for m in facts_default.modules} == {"pkg.handwritten"}

    facts_single_skip, _ = analyze_paths(
        [src / "pkg" / "types_v1.py"], AnalyzeOptions(min_modules=1)
    )
    assert facts_single_skip.modules == ()
    facts_single_inc, _ = analyze_paths(
        [src / "pkg" / "types_v1.py"], AnalyzeOptions(min_modules=1, include_generated=True)
    )
    assert {m.module_id for m in facts_single_inc.modules} == {"types_v1"}

    facts_inc, _ = analyze_paths([src], AnalyzeOptions(min_modules=1, include_generated=True))
    assert {m.module_id for m in facts_inc.modules} == {
        "pkg.handwritten",
        "pkg.schema_pb2",
        "pkg.svc_pb2_grpc",
        "pkg.types_v1",
        "pkg.types_v2",
    }

    facts_out = tmp_path / "cli_gen_facts.json"
    rc = main(["analyze", str(src), "--include-generated", "--facts-json", str(facts_out)])
    assert rc == 0
    _ = capsys.readouterr()
    cli_loaded = json.loads(facts_out.read_text(encoding="utf-8"))
    assert {m["module_id"] for m in cli_loaded["modules"]} == {
        "pkg.handwritten",
        "pkg.schema_pb2",
        "pkg.svc_pb2_grpc",
        "pkg.types_v1",
        "pkg.types_v2",
    }


def test_dict_consumption_unpack_with_percent_format_map_kwargs_and_dunders(
    tmp_path: Path,
) -> None:
    src = _write_pkg(
        tmp_path / "dict_repo",
        {
            "producer.py": """
from dataclasses import dataclass
from typing import Iterator

@dataclass
class StreamResponse:
    status_code: int
    unread_meta: str

class HttpClient:
    def stream(self) -> Iterator[StreamResponse]:
        yield StreamResponse(status_code=200, unread_meta="m")

    def source_vars(self) -> dict[str, str]:
        vars_map = {"host_k": "example", "port_k": "8080", "scheme_k": "https"}
        return vars_map

    def render_self_vars(self, template: str) -> str:
        return template % self.source_vars()

    def __getstate__(self) -> dict[str, object]:
        state_d = {"state_a": 1, "state_b": 2, "state_c": 3}
        return state_d

def build_var_mod_ctx() -> dict[str, str]:
    mod_ctx = {"mv_one": "1", "mv_two": "2", "mv_three": "3"}
    return mod_ctx

def encode_req() -> tuple[dict[str, str], object]:
    headers = {"accept_h": "json", "agent_h": "cs", "trace_h": "1"}
    return headers, object()

def build_ctx_vars() -> dict[str, str]:
    ctx = {"ctx_a": "1", "ctx_b": "2", "ctx_c": "3"}
    return ctx

def build_client_params() -> dict[str, object]:
    params = {"timeout_p": 5.0, "verify_p": True, "retries_p": 2}
    return params

def _build_dead_carrier() -> dict[str, int]:
    dead_only = {"dead_x": 1, "dead_y": 2, "dead_z": 3}
    return dead_only

def _build_dead_pair() -> tuple[dict[str, int], str]:
    dead_pair_d = {"dp_one": 1, "dp_two": 2, "dp_three": 3}
    return dead_pair_d, "tag"

class SchemaHook:
    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler) -> dict[str, object]:
        schema_d = {"schema_type": "string", "schema_fmt": "uuid", "schema_title": "ID"}
        return schema_d
""",
            "consumer.py": """
from producer import (
    HttpClient,
    _build_dead_carrier,
    _build_dead_pair,
    build_client_params,
    build_ctx_vars,
    build_var_mod_ctx,
    encode_req,
)

def external_pair():
    return {}, {}

def use_left(d: dict[str, int]) -> int:
    return d["left_a"] + d["left_b"] + d["left_c"]

def use_right(d: dict[str, int]) -> int:
    return d["right_a"] + d["right_b"] + d["right_c"]

def run_all(client: HttpClient, external_fn) -> None:
    headers, _stream = encode_req()
    for _k, _v in headers.items():
        pass

    _s1 = "%(host_k)s:%(port_k)s" % client.source_vars()
    var_mod_ctx = build_var_mod_ctx()
    _s1b = "%(mv_one)s:%(mv_two)s" % var_mod_ctx
    ctx_vars = build_ctx_vars()
    _s2 = "{ctx_a}-{ctx_b}".format_map(ctx_vars)

    client_params = build_client_params()
    _ = external_fn(**client_params)

    with client.stream() as resp:
        _ = resp.status_code

    _dead_single = _build_dead_carrier()
    _dead_tuple, tag = _build_dead_pair()
    _ = tag

    left_d, right_d = external_pair()
    left_d["left_a"] = 1
    left_d["left_b"] = 2
    left_d["left_c"] = 3
    right_d["right_a"] = 4
    right_d["right_b"] = 5
    right_d["right_c"] = 6
    _ = use_left(left_d) + use_right(right_d)
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    by_name = {c.canonical_name: c for c in report.concepts}

    resp_c = by_name["StreamResponse"]
    assert "status_code" not in resp_c.field_usage.unused_fields
    assert resp_c.field_usage.unused_fields == ("unread_meta",)

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    dead_carriers = [c for c in carriers if "DEAD_CARRIER" in c.pattern_tags]
    dead_keys = {k for c in dead_carriers for sh in c.shells for k in sh.fields}
    assert {"dead_x", "dead_y", "dead_z", "dp_one", "dp_two", "dp_three"} <= dead_keys
    assert len(dead_carriers) == 2

    alive_keys = {
        "accept_h",
        "host_k",
        "mv_one",
        "ctx_a",
        "timeout_p",
        "schema_type",
        "state_a",
    }
    assert not (alive_keys & dead_keys)

    # Distinct-schema tuple unpack must NOT merge left_d and right_d in UnionFind
    left_c = next(c for c in carriers if any("left_a" in sh.fields for sh in c.shells))
    right_c = next(c for c in carriers if any("right_a" in sh.fields for sh in c.shells))
    assert left_c.concept_id != right_c.concept_id
    assert not ({"left_a", "right_a"} <= {k for sh in left_c.shells for k in sh.fields})


def test_unused_fields_advisory_only_and_v4_ir_backward_compat(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path / "advisory_repo",
        {
            "models.py": """
from dataclasses import dataclass

@dataclass
class SparseRecord:
    used_a: str
    used_b: str
    dead_1: str
    dead_2: str
    dead_3: str

@dataclass
class GodObj:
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
""",
            "comp_a/use.py": """
from comp_b.use import read_wo
from models import GodObj, SparseRecord

def r1(rec: SparseRecord, g: GodObj) -> str:
    return rec.used_a + g.f01

def make_wo() -> str:
    bag = {"c_read": "1", "c_dead1": "2", "c_dead2": "3"}
    return read_wo(bag)
""",
            "comp_b/use.py": """
from models import GodObj, SparseRecord

def r2(rec: SparseRecord, g: GodObj) -> str:
    return rec.used_b + g.f05

def r2_extra(g: GodObj) -> str:
    return g.f06

def read_wo(bag: dict[str, str]) -> str:
    return bag["c_read"]
""",
            "comp_c/use.py": """
from models import GodObj

def r3(g: GodObj) -> str:
    return g.f09
""",
            "comp_d/use.py": """
from models import GodObj

def r4(g: GodObj) -> str:
    return g.f12
""",
        },
    )

    _, report = analyze_paths([src], AnalyzeOptions(min_modules=2))
    sparse = next(c for c in report.concepts if c.canonical_name == "SparseRecord")
    assert sparse.field_usage.unused_fields == ("dead_1", "dead_2", "dead_3")
    assert sparse.friction_breakdown.cohesion_bloat == 0.0
    assert "COHESION_BLOAT" not in sparse.pattern_tags
    assert not any(s.kind == "cohesion_bloat" for s in sparse.friction_sites)

    god = next(c for c in report.concepts if c.canonical_name == "GodObj")
    assert "COHESION_BLOAT" in god.pattern_tags
    assert god.friction_breakdown.cohesion_bloat >= 10.0

    wo_c = next(
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("c_read" in sh.fields for sh in c.shells)
    )
    assert "COHESION_BLOAT" in wo_c.pattern_tags
    assert wo_c.friction_breakdown.cohesion_bloat >= 6.0

    # Legacy v4 CodeFacts without TypeFact.bases or unpack_ret must roundtrip cleanly
    legacy_payload = {
        "schema_version": FACTS_SCHEMA_VERSION,
        "modules": [
            {
                "module_id": "pkg.mod",
                "package_id": "pkg",
                "root_scope": "pkg",
                "component_id": "pkg",
                "file_path": "pkg/mod.py",
                "language": "python",
                "types": [
                    {
                        "qualified_name": "pkg.mod.Item",
                        "name": "Item",
                        "kind": "record",
                        "role": "data",
                        "fields": ["title"],
                        "is_private": False,
                        "line": 1,
                        "method_count": 0,
                        "serialization_methods": [],
                    }
                ],
                "functions": [
                    {
                        "qualified_name": "pkg.mod.fn",
                        "name": "fn",
                        "line": 5,
                        "assignments": [{"source": "a", "target": "b", "line": 6}],
                    }
                ],
            }
        ],
    }
    loaded = CodeFacts.from_dict(legacy_payload)
    assert loaded.modules[0].types[0].bases == ()
    assert CodeFacts.from_json(loaded.to_json()) == loaded

    modern = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        modules=(
            ModuleFacts(
                module_id="pkg.mod",
                package_id="pkg",
                file_path="pkg/mod.py",
                language="python",
                root_scope="pkg",
                component_id="pkg",
                types=(
                    TypeFact(
                        qualified_name="pkg.mod.Child",
                        name="Child",
                        kind="record",
                        fields=("title",),
                        is_private=False,
                        line=2,
                        bases=("pkg.base.Parent",),
                    ),
                ),
                functions=(
                    FunctionFact(
                        qualified_name="pkg.mod.fn",
                        name="fn",
                        line=5,
                        assignments=(FlowEdge("<ret:pkg.mod.pair>", "h", 6, kind="unpack_ret"),),
                    ),
                ),
            ),
        ),
    )
    roundtripped = CodeFacts.from_json(modern.to_json())
    assert roundtripped == modern
    assert roundtripped.modules[0].types[0].bases == ("pkg.base.Parent",)
    assert roundtripped.modules[0].functions[0].assignments[0].kind == "unpack_ret"
