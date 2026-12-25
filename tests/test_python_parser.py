"""Focused tests for PythonAstExtractor v3, role gate, component hierarchy, and CodeFacts v3."""

from __future__ import annotations

from pathlib import Path

from codespine.discovery import discover_files
from codespine.ir.facts import FACTS_SCHEMA_VERSION, CodeFacts
from codespine.parsers.python import PythonAstExtractor, assign_component_hierarchy


def test_python_extractor_models_constructors_types_and_ops(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        """
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple, Optional, Protocol, TypedDict, TypeVar
from pydantic import BaseModel
from other_pkg.internal import _secret_helper
from my_pkg.helpers import _local_ok

T = TypeVar("T")
SCHEMA_VER = "orders-payload/v1"
CFG_PATH = "configs/trading.yaml"

@dataclass(frozen=True)
class OrderRecord:
    order_id: str
    symbol: str
    qty: float

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "OrderRecord":
        return cls(**raw)

class LegacyTuple(NamedTuple):
    order_id: str
    symbol: str

class ApiOrder(BaseModel):
    order_id: str
    qty: float

class OrderMapping(TypedDict):
    order_id: str
    symbol: str

class OrderPort(Protocol):
    order_id: str

class PlainOrder:
    channel: str

    def __init__(self, order_id: str, qty: float) -> None:
        self.order_id = order_id
        self.qty = qty

def build_order(items: Optional[list[OrderRecord]], ts: datetime, path: Path) -> OrderRecord:
    raw = {"order_id": "1", "symbol": "BTC", "qty": 2.0}
    sym = raw["symbol"]
    amt = raw.get("qty")
    dumped = asdict(items[0])
    d2 = items[0].to_dict()
    rebuilt = OrderRecord(**raw)
    return rebuilt

def process_frame(df: Any, unknown_x) -> None:
    df2 = df.select("order_id", "symbol", pl.col("qty"))
    df3 = df2.rename({"qty": "quantity"})
    _ = sym if False else (df3, unknown_x)
""",
        encoding="utf-8",
    )

    extractor = PythonAstExtractor()
    mod, err = extractor.extract_file(sample, module_id="my_pkg.sample", package_id="my_pkg")
    assert err is None
    assert mod is not None
    assert mod.root_scope == "my_pkg"
    assert mod.component_id == "my_pkg"
    assert {"OrderRecord", "LegacyTuple", "build_order", "process_frame"} <= set(
        mod.exported_symbols
    )

    types_by_name = {t.name: t for t in mod.types}
    assert types_by_name["OrderRecord"].kind == "record"
    assert types_by_name["OrderRecord"].role == "data"
    assert types_by_name["OrderRecord"].method_count == 0
    assert types_by_name["OrderRecord"].fields == ("order_id", "symbol", "qty")
    assert types_by_name["LegacyTuple"].kind == "record"
    assert types_by_name["LegacyTuple"].role == "data"
    assert types_by_name["ApiOrder"].kind == "record"
    assert types_by_name["ApiOrder"].role == "data"
    assert types_by_name["OrderMapping"].kind == "mapping_schema"
    assert types_by_name["OrderMapping"].role == "data"
    assert types_by_name["OrderPort"].kind == "interface"
    assert types_by_name["OrderPort"].role == "interface"
    assert types_by_name["PlainOrder"].kind == "class"
    assert types_by_name["PlainOrder"].role == "data"
    assert types_by_name["PlainOrder"].method_count == 0
    assert set(types_by_name["PlainOrder"].fields) == {"channel", "order_id", "qty"}

    assert mod.intra_file_type_refs["OrderRecord"] >= 3
    assert mod.intra_file_type_refs["LegacyTuple"] == 0

    priv_imports = {imp.symbol: imp.is_private for imp in mod.imports}
    assert priv_imports["_secret_helper"] is True
    assert priv_imports["_local_ok"] is False

    anchors = {(a.kind, a.value, a.access_kind) for a in mod.schema_anchors}
    assert ("schema_version", "orders-payload/v1", "unknown") in anchors
    assert ("config_file", "configs/trading.yaml", "unknown") in anchors

    funcs = {fn.name: fn for fn in mod.functions}
    assert funcs["from_raw"].is_constructor_for == "my_pkg.sample.OrderRecord"
    assert funcs["build_order"].is_constructor_for == "my_pkg.sample.OrderRecord"

    build_params = {p.name: p for p in funcs["build_order"].params}
    assert build_params["items"].type_refs == ("my_pkg.sample.OrderRecord",)
    assert build_params["items"].is_generic_or_untyped is False
    assert build_params["ts"].type_refs == ()
    assert build_params["path"].type_refs == ()

    pf_params = {p.name: p for p in funcs["process_frame"].params}
    assert pf_params["df"].is_generic_or_untyped is True
    assert pf_params["unknown_x"].is_generic_or_untyped is True

    key_sets = [set(ka.keys) for ka in funcs["build_order"].key_accesses]
    assert {"order_id", "symbol", "qty"} in key_sets
    assert {"symbol"} in key_sets
    assert {"qty"} in key_sets

    vias = {rt.via for rt in funcs["build_order"].roundtrips}
    assert {"asdict", "to_dict", "**unpack"} <= vias

    frame_keys = set().union(*(ka.keys for ka in funcs["process_frame"].key_accesses))
    assert {"order_id", "symbol", "qty"} <= frame_keys
    assert any(
        r.old_key == "qty" and r.new_key == "quantity" for r in funcs["process_frame"].renames
    )

    facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=("python",),
        roots=(str(tmp_path),),
        modules=(mod,),
        parse_errors=(),
    )
    restored = CodeFacts.from_json(facts.to_json())
    assert restored == facts
    assert restored.to_dict() == facts.to_dict()
    assert restored.schema_version == "codespine-facts/v4"


def test_python_extractor_records_syntax_and_decode_errors(tmp_path: Path) -> None:
    bad_syntax = tmp_path / "broken.py"
    bad_syntax.write_text("def broken(:\n    pass\n", encoding="utf-8")

    bad_bytes = tmp_path / "binary.py"
    bad_bytes.write_bytes(b"\xff\xfe\x00\x80")

    extractor = PythonAstExtractor()
    mod1, err1 = extractor.extract_file(bad_syntax, module_id="broken", package_id="broken")
    assert mod1 is None
    assert err1 is not None
    assert err1.line == 1

    mod2, err2 = extractor.extract_file(bad_bytes, module_id="binary", package_id="binary")
    assert mod2 is None
    assert err2 is not None
    assert err2.file_path == str(bad_bytes)


def test_python_extractor_assign_targets_chained_calls_and_non_factory_methods(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "extra.py"
    sample.write_text(
        """
from dataclasses import dataclass

@dataclass
class SummaryTarget:
    name: str

    def build_summary(self) -> str:
        return self.name

    def load_cache(self):
        return None

def mutate_and_chain(payload: dict, df) -> None:
    payload["symbol"] = "BTC"
    payload["side"] = "BUY"
    payload["qty"] = 1.0
    out = df.select("timestamp", "close", "volume").rename({"close": "close_px"})
    _ = out
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.extra", package_id="pkg")
    assert err is None
    assert mod is not None

    funcs = {fn.name: fn for fn in mod.functions}
    assert funcs["build_summary"].is_constructor_for is None
    assert funcs["load_cache"].is_constructor_for is None

    mutate_fn = funcs["mutate_and_chain"]
    payload_keys = {k for ka in mutate_fn.key_accesses if ka.var_name == "payload" for k in ka.keys}
    assert {"symbol", "side", "qty"} <= payload_keys
    df_keys = {k for ka in mutate_fn.key_accesses if ka.var_name == "df" for k in ka.keys}
    assert {"timestamp", "close", "volume"} <= df_keys
    assert any(
        r.var_name == "df" and r.old_key == "close" and r.new_key == "close_px"
        for r in mutate_fn.renames
    )


def test_python_extractor_role_gate_props_serialization_and_field_primitives(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "roles.py"
    sample.write_text(
        """
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from functools import cached_property
import json
from pathlib import Path

__all__ = ["ExportedData"]

class BaseDomainFailure(RuntimeError):
    pass

class ChildDomainProblem(BaseDomainFailure):
    detail: str

class SuffixError:
    pass

@dataclass
class ErrorSummary:
    code: int
    message: str

class AbstractRepo(ABC):
    @abstractmethod
    def fetch(self, key: str) -> str:
        ...

class MetricsClient:
    timeout: float
    session: object

class ActiveHandle:
    def __init__(self, path: str, content: str) -> None:
        self._path = path
        self._content = content

    @property
    def content(self) -> str:
        return self._content

    def save(self) -> None: ...
    def publish(self) -> None: ...
    def delete(self) -> None: ...
    def validate(self) -> None: ...

@dataclass(frozen=True)
class SampleRenderer:
    @property
    def name(self) -> str:
        return "sample"

    def render(self, item: object) -> str:
        return str(item)

@dataclass(frozen=True)
class EmptyDataclass:
    pass

class RichStrategyConfig:
    def __init__(self, values: dict[str, object]) -> None:
        self._values = values

    @property
    def leverage(self) -> float:
        return 1.0

    @property
    def offset(self) -> str:
        return "0m"

    @cached_property
    def summary_key(self) -> str:
        return "k"

    @classmethod
    def from_native(cls, raw: dict[str, object]) -> "RichStrategyConfig":
        return cls(raw)

    @staticmethod
    def validate_offset(val: str) -> bool:
        return bool(val)

    def with_overrides(self) -> "RichStrategyConfig":
        return self

    def to_native(self) -> dict[str, object]:
        return dict(self._values)

class EmptyMarker:
    pass

@dataclass
class ExportedData:
    value: int
    _cache: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "ExportedData":
        return cls(**data)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

@dataclass
class SelfUsedData:
    item: int

    def touch(self: "SelfUsedData") -> int:
        return self.item

@dataclass
class ReallyDead:
    dead_field: str

def use_and_mutate(x: "SelfUsedData", src: "ExportedData") -> int:
    x.item += 1
    del x.item
    return x.item

def parse_payload(raw: object, *, label: str) -> object:
    return raw

def convert_msg(msg: object) -> "ExportedData":
    payload = parse_payload(msg.payload_json, label=f"message#{msg.id}")
    return ExportedData(
        value=msg.raw_val if msg.raw_val is not None else 0,
        _cache=payload,
    )

def anchor_io(root: Path) -> None:
    Path("configs/write_only.yaml").write_text("k: v", encoding="utf-8")
    with open("configs/open_write.json", "w", encoding="utf-8") as handle:
        handle.write("{}")
    _ = yaml.safe_load((root / "configs/read_only.yaml").read_text(encoding="utf-8"))
    _ = json.load(open("configs/open_read.json", "r", encoding="utf-8"))
    raw_ref = "configs/unclassified.yaml"
    _ = raw_ref
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.roles", package_id="pkg")
    assert err is None
    assert mod is not None
    assert mod.exported_symbols == ("ExportedData",)

    by_name = {t.name: t for t in mod.types}
    assert by_name["BaseDomainFailure"].role == "exception"
    assert by_name["ChildDomainProblem"].role == "exception"
    assert by_name["SuffixError"].role == "exception"
    assert by_name["ErrorSummary"].role == "data"
    assert by_name["AbstractRepo"].role == "interface"
    assert by_name["AbstractRepo"].kind == "interface"
    assert by_name["MetricsClient"].role == "behavior"
    assert by_name["ActiveHandle"].role == "behavior"
    assert by_name["ActiveHandle"].method_count == 4
    assert by_name["SampleRenderer"].role == "behavior"
    assert by_name["EmptyDataclass"].role == "behavior"
    # Unmarked classes exposing public non-property methods are behavior, not data.
    assert by_name["RichStrategyConfig"].role == "behavior"
    assert by_name["RichStrategyConfig"].fields == ("leverage", "offset", "summary_key")
    assert by_name["RichStrategyConfig"].method_count == 2
    assert by_name["EmptyMarker"].role == "behavior"
    assert by_name["ExportedData"].fields == ("value",)
    assert by_name["ExportedData"].serialization_methods == ("from_dict", "to_dict")

    funcs = {fn.name: fn for fn in mod.functions}
    # Standard serialization methods never become domain factories or emit self roundtrips
    assert funcs["from_dict"].is_constructor_for is None
    assert funcs["from_dict"].roundtrips == ()
    assert funcs["to_dict"].roundtrips == ()

    # attr_accesses captures read and mutate (AugAssign + Del), skipping method calls
    access_modes = {(a.var_name, a.attr, a.mode) for a in funcs["use_and_mutate"].attr_accesses}
    assert ("x", "item", "mutate") in access_modes
    assert ("x", "item", "read") in access_modes

    # field_mappings captures ternary wrap and single-source local variable skipping f-string label
    fms = {(fm.src_var, fm.src_field, fm.dst_field) for fm in funcs["convert_msg"].field_mappings}
    assert ("msg", "raw_val", "value") in fms
    assert ("msg", "payload_json", "_cache") in fms

    # function-level anchor_refs only holds anchors inside anchor_io
    assert len(funcs["anchor_io"].anchor_refs) == 5
    assert funcs["convert_msg"].anchor_refs == ()

    assert mod.intra_file_type_refs["ExportedData"] >= 1
    assert mod.intra_file_type_refs["SelfUsedData"] == 1
    assert mod.intra_file_type_refs["ReallyDead"] == 0

    anchor_map = {a.value: a.access_kind for a in mod.schema_anchors}
    assert anchor_map["configs/write_only.yaml"] == "write"
    assert anchor_map["configs/open_write.json"] == "write"
    assert anchor_map["configs/read_only.yaml"] == "read"
    assert anchor_map["configs/open_read.json"] == "read"
    assert anchor_map["configs/unclassified.yaml"] == "unknown"


def test_component_hierarchy_and_init_reexports(tmp_path: Path) -> None:
    init_file = tmp_path / "__init__.py"
    init_file.write_text(
        """
from .sub_a.mod import PublicType, _HiddenType
from .sub_b import Helper as ExportedAlias
""",
        encoding="utf-8",
    )
    extractor = PythonAstExtractor()
    init_mod, err = extractor.extract_file(
        init_file, module_id="corp.container", package_id="corp.container"
    )
    assert err is None and init_mod is not None
    assert init_mod.exported_symbols == ("PublicType", "ExportedAlias")

    # Container with >= 3 child subpackages uses 3 segments; < 3 stays at 2
    s1, _ = extractor.extract_file(
        init_file, module_id="corp.container.s1.a", package_id="corp.container.s1"
    )
    s2, _ = extractor.extract_file(
        init_file, module_id="corp.container.s2.b", package_id="corp.container.s2"
    )
    s3, _ = extractor.extract_file(
        init_file, module_id="corp.container.s3.c", package_id="corp.container.s3"
    )
    f1, _ = extractor.extract_file(
        init_file, module_id="app.feature.sub1.x", package_id="app.feature.sub1"
    )
    f2, _ = extractor.extract_file(
        init_file, module_id="app.feature.sub2.y", package_id="app.feature.sub2"
    )
    assert s1 and s2 and s3 and f1 and f2
    assigned = assign_component_hierarchy([init_mod, s1, s2, s3, f1, f2])
    comp_map = {m.module_id: m.component_id for m in assigned}
    assert comp_map["corp.container"] == "corp.container"
    assert comp_map["corp.container.s1.a"] == "corp.container.s1"
    assert comp_map["corp.container.s2.b"] == "corp.container.s2"
    assert comp_map["corp.container.s3.c"] == "corp.container.s3"
    assert comp_map["app.feature.sub1.x"] == "app.feature"
    assert comp_map["app.feature.sub2.y"] == "app.feature"


def test_v31_constructors_extended_serializers_anchors_behavior_gate_and_single_file_discovery(
    tmp_path: Path,
) -> None:
    pkg_dir = tmp_path / "src" / "acme" / "sub"
    pkg_dir.mkdir(parents=True)
    (tmp_path / "src" / "acme" / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    target = pkg_dir / "module.py"
    target.write_text(
        """
from dataclasses import dataclass

SCHEMA_VER = "payload-item/v2"
BARE_NOISE = ("state.json", "run.json", "result.json", "config.json")
NAMED_KEEP = ("configs/state.json", "live_strategies.yaml", "simu_analysis.yaml")

@dataclass
class CapitalFlow:
    flow_id: str
    amount: float

    @classmethod
    def from_mapping(cls, raw: dict) -> "CapitalFlow":
        return cls(flow_id=str(raw["flow_id"]), amount=float(raw["amount"]))

    def to_batch_dict(self) -> dict:
        return {"flow_id": self.flow_id, "amount": self.amount}

    @classmethod
    def from_row(cls, row: dict) -> "CapitalFlow":
        return cls(flow_id=str(row["flow_id"]), amount=float(row["amount"]))

    def to_payload(self) -> dict:
        return {"flow_id": self.flow_id, "amount": self.amount}

def _parse_collector(raw: dict) -> CapitalFlow:
    return CapitalFlow(flow_id=raw["flow_id"], amount=raw["amount"])

def _build_entry(raw: dict) -> CapitalFlow:
    return CapitalFlow(flow_id=raw["flow_id"], amount=raw["amount"])

class PrivateOnlyService:
    def __init__(self, client: object, session: object) -> None:
        self._client = client
        self._session = session

class OrdersAPI:
    endpoint: str

class EventRouter:
    prefix: str

@dataclass
class MethodHeavyWorker:
    item_id: str

    def step_one(self) -> str:
        return self.item_id

    def step_two(self) -> str:
        return self.item_id

    def step_three(self) -> str:
        return self.item_id

@dataclass
class MethodHeavyService:
    endpoint_url: str

    def call_one(self) -> str:
        return self.endpoint_url
""",
        encoding="utf-8",
    )

    _, discovered = discover_files([target])
    assert len(discovered) == 1
    assert discovered[0].module_id == "acme.sub.module"
    assert discovered[0].package_id == "acme.sub"

    mod, err = PythonAstExtractor().extract_file(
        target,
        module_id=discovered[0].module_id,
        package_id=discovered[0].package_id,
    )
    assert err is None and mod is not None

    types_by_name = {t.name: t for t in mod.types}
    assert set(types_by_name["CapitalFlow"].serialization_methods) == {
        "from_mapping",
        "to_batch_dict",
        "from_row",
        "to_payload",
    }
    assert types_by_name["PrivateOnlyService"].fields == ()
    assert types_by_name["PrivateOnlyService"].role == "behavior"
    assert types_by_name["OrdersAPI"].role == "behavior"
    assert types_by_name["EventRouter"].role == "behavior"
    assert types_by_name["MethodHeavyWorker"].role == "data"
    assert types_by_name["MethodHeavyService"].role == "behavior"

    funcs = {fn.name: fn for fn in mod.functions}
    assert funcs["_parse_collector"].is_constructor_for == "acme.sub.module.CapitalFlow"
    assert funcs["_build_entry"].is_constructor_for == "acme.sub.module.CapitalFlow"
    assert funcs["from_mapping"].is_constructor_for is None
    assert funcs["from_row"].is_constructor_for is None
    assert funcs["to_batch_dict"].roundtrips == ()

    anchor_vals = {(a.kind, a.value) for a in mod.schema_anchors}
    assert ("schema_version", "payload-item/v2") in anchor_vals
    for keep in ("configs/state.json", "live_strategies.yaml", "simu_analysis.yaml"):
        assert ("config_file", keep) in anchor_vals
    for drop in ("state.json", "run.json", "result.json", "config.json"):
        assert ("config_file", drop) not in anchor_vals


def test_v4_entrypoints_and_config_reads_extraction(tmp_path: Path) -> None:
    proj_dir = tmp_path / "demo_proj"
    src_dir = proj_dir / "src"
    pkg_dir = src_dir / "acme"
    pkg_dir.mkdir(parents=True)

    (proj_dir / "pyproject.toml").write_text(
        """
[project]
name = "acme"
version = "0.1.0"

[project.scripts]
acme-cli = "acme.cli:main"
missing-mod = "external.tool:run"

[project.gui-scripts]
acme-gui = "acme.handlers:launch_gui"
""",
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(
        """
from acme.settings import AppSettings

__all__ = ["AppSettings"]
""",
        encoding="utf-8",
    )
    (pkg_dir / "__main__.py").write_text(
        """
from acme.cli import main

raise SystemExit(main())
""",
        encoding="utf-8",
    )
    (pkg_dir / "cli.py").write_text(
        """
import argparse
import os
import sys

def main() -> int:
    parser = argparse.ArgumentParser()
    argv_copy = sys.argv
    port = os.getenv("PORT")
    opt = os.getenv("OPT", None)
    timeout = int(os.getenv("TIMEOUT", "30"))
    retries = os.environ.get("RETRIES", 3)
    api_key = os.environ["API_KEY"]
    mode = os.environ.setdefault("MODE", "prod")
    dyn_name = "DYN"
    dyn_val = os.getenv(dyn_name)
    _ = (parser, argv_copy, port, opt, timeout, retries, api_key, mode, dyn_val)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
""",
        encoding="utf-8",
    )
    (pkg_dir / "handlers.py").write_text(
        """
from dataclasses import dataclass
import json
import tomllib
from configparser import ConfigParser
import yaml
from dotenv import load_dotenv
import click
import typer

@dataclass
class DataBox:
    x: int

    @classmethod
    def from_dict(cls, raw: dict) -> "DataBox":
        _ = json.loads("{}")
        return cls(x=int(raw["x"]))

    @classmethod
    def task(cls) -> None:
        pass

class ApiRouter:
    def __init__(self) -> None:
        self.prefix = "/v1"

    @app.get("/items")
    def list_items(self) -> list:
        return []

@click.command()
@click.option("--dry-run")
def run_job(dry_run: bool = False) -> None:
    cfg_y = yaml.safe_load("a: 1")
    with open("configs/settings.toml", "rb") as f:
        cfg_t = tomllib.load(f)
    cfg_j = json.loads(open("configs/app.json").read())
    non_cfg = json.loads('{"ok": true}')
    cp = ConfigParser()
    cp.read("configs/app.ini")
    load_dotenv(".env")
    _ = (dry_run, cfg_y, cfg_t, cfg_j, non_cfg, typer.Option("default"))

def launch_gui() -> None:
    return None
""",
        encoding="utf-8",
    )
    (pkg_dir / "settings.py").write_text(
        """
from pydantic_settings import BaseSettings

class AppSettings(BaseSettings):
    host: str = "127.0.0.1"
    port: int = 8000
""",
        encoding="utf-8",
    )

    from codespine.discovery import discover_project_scripts
    from codespine.pipeline import AnalyzeOptions, analyze_paths

    facts, _ = analyze_paths([src_dir], AnalyzeOptions(min_modules=1))
    ep_ids = {ep.entrypoint_id for ep in facts.entrypoints}
    assert "cli_script:acme-cli" in ep_ids
    assert "cli_script:acme-gui" in ep_ids
    assert "cli_script:missing-mod" not in ep_ids
    assert "module_main:acme.__main__" in ep_ids
    assert "main_guard:acme.cli" in ep_ids
    assert "public_export:acme" in ep_ids
    assert "handler_decorator:acme.handlers.run_job" in ep_ids
    assert "handler_decorator:acme.handlers.ApiRouter.list_items" in ep_ids
    assert "handler_decorator:acme.handlers.DataBox.task" not in ep_ids

    cli_ep = next(ep for ep in facts.entrypoints if ep.entrypoint_id == "main_guard:acme.cli")
    assert cli_ep.symbol == "main"

    mod_by_id = {m.module_id: m for m in facts.modules}
    guard_fn = next(f for f in mod_by_id["acme.cli"].functions if f.name == "__main_guard__")
    assert any(c.callee.endswith("main") for c in guard_fn.calls)

    cli_reads = {(cr.source_kind, cr.key): cr for cr in mod_by_id["acme.cli"].config_reads}
    assert cli_reads[("cli_args", "argparse.ArgumentParser")].enclosing_symbol == "acme.cli.main"
    assert cli_reads[("cli_args", "sys.argv")].target_var == "argv_copy"
    assert cli_reads[("env_var", "PORT")].has_default is False
    assert cli_reads[("env_var", "PORT")].default_repr is None
    assert cli_reads[("env_var", "OPT")].has_default is True
    assert cli_reads[("env_var", "OPT")].default_repr == "None"
    assert cli_reads[("env_var", "TIMEOUT")].has_default is True
    assert cli_reads[("env_var", "TIMEOUT")].default_repr == "'30'"
    assert cli_reads[("env_var", "TIMEOUT")].target_var == "timeout"
    assert cli_reads[("env_var", "RETRIES")].default_repr == "3"
    assert cli_reads[("env_var", "API_KEY")].has_default is False
    assert cli_reads[("env_var", "MODE")].default_repr == "'prod'"
    assert ("env_var", "<dynamic_env>") in cli_reads

    handler_reads = mod_by_id["acme.handlers"].config_reads
    cfg_keys = {(cr.source_kind, cr.key) for cr in handler_reads}
    # Loader calls without a resolvable path anchor never use the loader name as a config key.
    assert ("config_file", "yaml.safe_load") not in cfg_keys
    assert ("config_file", "configs/settings.toml") in cfg_keys
    assert ("config_file", "configs/app.json") in cfg_keys
    assert ("config_file", "configs/app.ini") in cfg_keys
    assert ("config_file", ".env") in cfg_keys
    assert ("cli_args", "--dry-run") in cfg_keys
    assert all(cr.enclosing_symbol != "acme.handlers.DataBox.from_dict" for cr in handler_reads)
    assert sum(1 for cr in handler_reads if cr.source_kind == "config_file") == 4

    settings_reads = mod_by_id["acme.settings"].config_reads
    assert any(
        cr.source_kind == "settings_class" and cr.key == "AppSettings" for cr in settings_reads
    )

    # Also verify direct script helper returns empty when scanning isolated subpackage
    scripts_only_settings = discover_project_scripts([proj_dir], [mod_by_id["acme.settings"]])
    assert scripts_only_settings == ()

    restored = CodeFacts.from_json(facts.to_json())
    assert restored == facts
    assert restored.schema_version == "codespine-facts/v4"
