from __future__ import annotations

import json
from pathlib import Path

import pytest

from codespine.ir.facts import (
    FACTS_SCHEMA_VERSION,
    CodeFacts,
    FlowEdge,
    FunctionFact,
    KeyAccessFact,
    ModuleFacts,
    TypeFact,
)
from codespine.parsers import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_pkg(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def test_serialization_sink_hub_wrapper_isolated_and_exempt(tmp_path: Path) -> None:
    files: dict[str, str] = {
        "io_utils.py": """
import json
from pathlib import Path

def atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    text = json.dumps(dict(payload), indent=2)
    path.write_text(text, encoding="utf-8")
""",
        "mod_alpha_build.py": """
def make_alpha() -> dict[str, object]:
    alpha_payload = {
        "alpha_status": "ok",
        "alpha_count": 3,
        "alpha_elapsed_ms": 12.5,
    }
    return alpha_payload
""",
        "mod_alpha.py": """
from pathlib import Path
from io_utils import atomic_write_json
from mod_alpha_build import make_alpha

def emit_alpha(out: Path) -> None:
    p = make_alpha()
    atomic_write_json(out, p)
""",
        "mod_beta_build.py": """
def make_beta() -> dict[str, object]:
    beta_payload = {
        "beta_target": "main",
        "beta_dirty": False,
        "beta_ahead": 1,
    }
    return beta_payload
""",
        "mod_beta.py": """
from pathlib import Path
from io_utils import atomic_write_json
from mod_beta_build import make_beta

def emit_beta(out: Path) -> None:
    p = make_beta()
    atomic_write_json(out, p)
""",
    }
    for idx in range(9):
        files[f"caller_{idx}.py"] = f"""
from dataclasses import dataclass
from pathlib import Path
from io_utils import atomic_write_json

@dataclass
class DummyModel{idx}:
    field_{idx}: int
    extra_{idx}: str

def send_{idx}(out: Path, model: DummyModel{idx}) -> None:
    rec = model
    payload_{idx} = {{"model": rec.field_{idx}, "e": rec.extra_{idx}}}
    atomic_write_json(out, payload_{idx})
"""
    src = _write_pkg(tmp_path, files)
    _, report = analyze_paths([src])

    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    alpha_cs = [
        c
        for c in carriers
        if "alpha_status" in c.aliases or any("alpha_status" in sh.fields for sh in c.shells)
    ]
    beta_cs = [c for c in carriers if any("beta_target" in sh.fields for sh in c.shells)]
    assert len(alpha_cs) == 1
    assert len(beta_cs) == 1
    assert alpha_cs[0].concept_id != beta_cs[0].concept_id

    for c in (alpha_cs[0], beta_cs[0]):
        assert "DEAD_CARRIER" not in c.pattern_tags
        assert c.zone != "zombie"
        assert c.field_usage.write_only_keys == ()
        assert c.friction_breakdown.cohesion_bloat == 0.0
    assert alpha_cs[0].field_usage.serialized_only_fields == (
        "alpha_count",
        "alpha_elapsed_ms",
        "alpha_status",
    )
    assert beta_cs[0].field_usage.serialized_only_fields == (
        "beta_ahead",
        "beta_dirty",
        "beta_target",
    )


def test_serialization_sink_direct_return_traversal_merged_and_dead_negative(
    tmp_path: Path,
) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "core/producer.py": """
from dataclasses import dataclass

__all__ = [
    "ExportRecord",
    "build_cli_payload",
    "build_standalone_partial",
    "collect_keys_table",
    "collect_sections",
    "collect_values_table",
]

def build_cli_payload(name: str) -> dict[str, object]:
    out = {
        "cli_branch": name,
        "cli_clean": True,
        "cli_Ahead": 0,
    }
    return out

def collect_sections(header: str) -> dict[str, str]:
    sections = {
        "sec_head": header,
        "sec_body": "ok",
        "sec_tail": "done",
    }
    for _k, v in sections.items():
        _ = len(v)
    return sections

def collect_values_table(tag: str) -> dict[str, str]:
    tbl = {"val_a": tag, "val_b": "two", "val_c": "three"}
    for val in tbl.values():
        _ = val.strip()
    return tbl

def collect_keys_table(tag: str) -> dict[str, str]:
    tbl = {"key_a": tag, "key_b": "two", "key_c": "three"}
    for k in tbl.keys():
        _ = k.upper()
    return tbl

def from_payload(tag: str) -> dict[str, object]:
    raw = {"fp_alpha": tag, "fp_beta": 2, "fp_gamma": False}
    return raw

def build_standalone_partial(uid: str) -> dict[str, object]:
    box = {
        "s_read1": uid,
        "s_read2": "ok",
        "s_only3": 10,
        "s_only4": 20,
    }
    return box

def build_dead_carrier(tag: str) -> dict[str, object]:
    dead_box = {
        "dead_alpha": tag,
        "dead_beta": 2,
        "dead_gamma": False,
    }
    return dead_box

@dataclass
class ExportRecord:
    rec_id: str
    rec_mode: str
    rec_note: str
    rec_debug: str
""",
            "core/consumer.py": """
import json
from core.producer import (
    ExportRecord,
    build_cli_payload,
    build_dead_carrier,
    build_standalone_partial,
    collect_keys_table,
    collect_sections,
    collect_values_table,
    from_payload,
)

def run_cli(name: str) -> None:
    print(json.dumps(build_cli_payload(name)))
    _ = collect_sections("h")
    _ = collect_values_table("v")
    _ = collect_keys_table("k")
    _d = build_dead_carrier("x")
    _fp = from_payload("y")
    sp = build_standalone_partial(name)
    if sp["s_read1"] and sp["s_read2"]:
        print(json.dumps(sp))

def use_record(r: ExportRecord) -> None:
    _ = (r.rec_id, r.rec_mode, r.rec_note, r.rec_debug)
""",
            "ext_out/adapter.py": """
import json

def build_partial_payload(uid: str, mode: str) -> dict[str, object]:
    payload = {
        "rec_id": uid,
        "rec_mode": mode,
        "rec_note": "n",
        "rec_debug": "dbg",
    }
    return payload

def emit_partial_payload(uid: str, mode: str) -> None:
    p = build_partial_payload(uid, mode)
    if p["rec_id"] and p["rec_mode"]:
        json.dumps(p)
""",
        },
    )
    _, report = analyze_paths([src], options=AnalyzeOptions(min_modules=1))

    cli_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("cli_branch" in sh.fields for sh in c.shells)
    ]
    assert len(cli_cs) == 1
    assert "DEAD_CARRIER" not in cli_cs[0].pattern_tags
    assert cli_cs[0].zone != "zombie"
    assert cli_cs[0].field_usage.write_only_keys == ()
    assert cli_cs[0].field_usage.serialized_only_fields == (
        "cli_Ahead",
        "cli_branch",
        "cli_clean",
    )

    sec_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("sec_head" in sh.fields for sh in c.shells)
    ]
    assert len(sec_cs) == 1
    assert "DEAD_CARRIER" not in sec_cs[0].pattern_tags
    assert sec_cs[0].zone != "zombie"
    assert sec_cs[0].field_usage.write_only_keys == ()

    val_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("val_a" in sh.fields for sh in c.shells)
    ]
    assert len(val_cs) == 1
    assert "DEAD_CARRIER" not in val_cs[0].pattern_tags
    assert val_cs[0].zone != "zombie"

    key_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("key_a" in sh.fields for sh in c.shells)
    ]
    assert len(key_cs) == 1
    assert "DEAD_CARRIER" not in key_cs[0].pattern_tags
    assert key_cs[0].zone != "zombie"

    fp_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("fp_alpha" in sh.fields for sh in c.shells)
    ]
    assert len(fp_cs) == 1
    assert "DEAD_CARRIER" in fp_cs[0].pattern_tags
    assert fp_cs[0].zone == "zombie"

    sp_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("s_read1" in sh.fields for sh in c.shells)
    ]
    assert len(sp_cs) == 1
    assert sp_cs[0].field_usage.write_only_keys == ()
    assert sp_cs[0].field_usage.serialized_only_fields == ("s_only3", "s_only4")
    assert sp_cs[0].friction_breakdown.cohesion_bloat == 0.0

    dead_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("dead_alpha" in sh.fields for sh in c.shells)
    ]
    assert len(dead_cs) == 1
    assert "DEAD_CARRIER" in dead_cs[0].pattern_tags
    assert dead_cs[0].zone == "zombie"

    rec_cs = [c for c in report.concepts if c.canonical_name == "ExportRecord"]
    assert len(rec_cs) == 1
    assert rec_cs[0].field_usage.write_only_keys == ()
    assert set(rec_cs[0].field_usage.serialized_only_fields) >= {"rec_note", "rec_debug"}
    assert rec_cs[0].friction_breakdown.cohesion_bloat == 0.0


def test_container_iter_elem_propagation_and_guards(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "models.py": """
from dataclasses import dataclass, field

@dataclass
class Comment:
    comment_id: int
    author: str
    never_read: str = ""

@dataclass
class Issue:
    title: str
    state: str
    stale_flag: bool = False

@dataclass
class TagInfo:
    label: str
    unused_tag: str = ""

@dataclass
class Snapshot:
    comments_by_issue: dict[int, tuple[Comment, ...]] = field(default_factory=dict)
""",
            "bags.py": """
def build_bag(seed: str) -> dict[str, str]:
    bag = {"raw_a": seed, "raw_b": "b", "raw_c": "c"}
    return bag

def build_bag_index(seed: str) -> dict[str, dict[str, str]]:
    first = build_bag(seed)
    second = build_bag(seed)
    idx = {"first_k": first, "second_k": second, "third_k": first}
    return idx
""",
            "manager.py": """
from bags import build_bag_index
from models import Comment, Issue, Snapshot, TagInfo

class IssueManager:
    def __init__(self, issues: list[Issue]) -> None:
        self.issues = issues

    @property
    def tags(self) -> list[TagInfo]:
        return []

    def list_titles(self) -> list[str]:
        out: list[str] = []
        for item in self.issues:
            out.append(item.title)
        return out

    async def collect_tag_labels(self, source: list[TagInfo]) -> list[str]:
        labels: list[str] = []
        async for tg in self.tags:
            labels.append(tg.label)
        async for stg in source:
            _ = stg
        return labels

def summarize_comments(
    comments: list[Comment],
    by_id: dict[str, Comment],
    snapshot: Snapshot,
    issue_num: int,
    raw_bags: dict[str, dict[str, str]],
) -> tuple[list[str], int]:
    authors: list[str] = []
    for comment in sorted(comments, key=lambda item: item.comment_id):
        authors.append(comment.author)
    for k, c in by_id.items():
        _ = k.upper()
        authors.append(c.author)
    for idx, elem in enumerate(comments):
        _ = idx + 1
        authors.append(elem.author)
    first = comments[0]
    picked = by_id.get("primary")
    if picked is not None:
        authors.append(first.author)
    latest = max(sc.comment_id for sc in snapshot.comments_by_issue.get(issue_num, ()))
    _ = raw_bags["first_k"]
    _ = raw_bags["second_k"]
    _ = raw_bags["third_k"]
    for _bag_key, bag in raw_bags.items():
        _ = bag["raw_a"]
        _ = bag["raw_b"]
        _ = bag["raw_c"]
    return authors, latest

def run_bag_check() -> None:
    _ = build_bag_index("s")
""",
        },
    )
    extractor = PythonAstExtractor()
    mgr_mod, err = extractor.extract_file(src / "manager.py", module_id="manager", package_id="pkg")
    assert err is None
    fn = next(f for f in mgr_mod.functions if f.name == "summarize_comments")
    iter_edges = [e for e in fn.assignments if e.kind == "iter_elem"]
    iter_pairs = {(e.source, e.target) for e in iter_edges}
    assert ("comments", "item") in iter_pairs
    assert ("comments", "comment") in iter_pairs
    assert ("by_id", "c") in iter_pairs
    assert ("comments", "elem") in iter_pairs
    assert ("comments", "first") in iter_pairs
    assert ("by_id", "picked") in iter_pairs
    assert ("snapshot.comments_by_issue", "sc") in iter_pairs
    assert ("by_id", "k") not in iter_pairs
    assert ("comments", "idx") not in iter_pairs

    _, report = analyze_paths([src], options=AnalyzeOptions(min_modules=1))
    comment_c = next(c for c in report.concepts if c.canonical_name == "Comment")
    assert "comment_id" not in comment_c.field_usage.unused_fields
    assert "author" not in comment_c.field_usage.unused_fields
    assert comment_c.field_usage.unused_fields == ("never_read",)

    issue_c = next(c for c in report.concepts if c.canonical_name == "Issue")
    assert "title" not in issue_c.field_usage.unused_fields
    assert set(issue_c.field_usage.unused_fields) == {"state", "stale_flag"}

    tag_c = next(c for c in report.concepts if c.canonical_name == "TagInfo")
    assert "label" not in tag_c.field_usage.unused_fields
    assert tag_c.field_usage.unused_fields == ("unused_tag",)

    raw_bag_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("raw_a" in sh.fields for sh in c.shells)
    ]
    idx_bag_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("first_k" in sh.fields for sh in c.shells)
    ]
    assert len(raw_bag_cs) == 1
    assert len(idx_bag_cs) == 1
    assert raw_bag_cs[0].concept_id != idx_bag_cs[0].concept_id
    assert raw_bag_cs[0].canonical_name != "Comment"


def test_nested_closure_free_var_propagation_and_shadowing(tmp_path: Path) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "cfg.py": """
from dataclasses import dataclass

@dataclass
class AppCfg:
    endpoint: str
    unused_opt: str = ""
""",
            "service.py": """
from cfg import AppCfg

def check_flag(enabled_services: dict[str, bool], target: str) -> bool:
    _ = enabled_services.get("alpha", False)

    def _is_enabled(service_name: str) -> bool:
        def _deep() -> bool:
            return bool(enabled_services.get(service_name, False))
        return _deep()

    return _is_enabled(target)

def inspect_cfg(cfg: AppCfg) -> str:
    def _read_endpoint() -> str:
        return cfg.endpoint
    return _read_endpoint()

def shadowed_closures(services: dict[str, bool], key: str) -> bool:
    def _shadow_param(services: dict[str, bool]) -> bool:
        return bool(services.get(key, False))

    def _shadow_local() -> bool:
        services = {"alpha": True}
        return bool(services.get(key, False))

    class _InnerClass:
        def method(self) -> bool:
            return bool(services.get(key, False))

    return bool(services["alpha"]) and _shadow_local()

def nonlocal_closure_reader(cfg_map: dict[str, str], target: str) -> str:
    outer_box = cfg_map
    def _mutate_and_read() -> str:
        nonlocal outer_box
        outer_box = dict(outer_box)
        return str(outer_box.get(target, ""))
    return _mutate_and_read()

class SelfHolder:
    def items(self) -> list[str]:
        return []
    @classmethod
    def keys(cls) -> list[str]:
        return []
    def inspect(self) -> int:
        return len(self.items()) + len(self.keys())

def true_trivial_reader(flag_box: dict[str, bool]) -> bool:
    return bool(flag_box.get("only_flag", False))
""",
            "bridge.py": """
from service import check_flag, shadowed_closures, true_trivial_reader

def build_and_check(target: str) -> tuple[bool, bool, bool]:
    enabled_services = {"alpha": True}
    services = {"alpha": False}
    box = {"only_flag": True}
    return (
        check_flag(enabled_services, target),
        shadowed_closures(services, target),
        true_trivial_reader(box),
    )
""",
        },
    )
    extractor = PythonAstExtractor()
    svc_mod, err = extractor.extract_file(src / "service.py", module_id="service", package_id="pkg")
    assert err is None
    fn_check = next(f for f in svc_mod.functions if f.name == "check_flag")
    assert any(
        ka.var_name == "enabled_services" and ka.has_dynamic_key for ka in fn_check.key_accesses
    )
    fn_shadow = next(f for f in svc_mod.functions if f.name == "shadowed_closures")
    assert not any(
        ka.var_name == "services" and ka.has_dynamic_key for ka in fn_shadow.key_accesses
    )

    fn_nonlocal = next(f for f in svc_mod.functions if f.name == "nonlocal_closure_reader")
    assert any(
        ka.var_name in {"cfg_map", "outer_box"} and ka.has_dynamic_key
        for ka in fn_nonlocal.key_accesses
    )
    fn_self_inspect = next(f for f in svc_mod.functions if f.name == "inspect")
    assert not any(ka.var_name in {"self", "cls"} for ka in fn_self_inspect.key_accesses)

    _, report = analyze_paths([src])
    app_cfg = next(c for c in report.concepts if c.canonical_name == "AppCfg")
    assert "endpoint" not in app_cfg.field_usage.unused_fields
    assert app_cfg.field_usage.unused_fields == ("unused_opt",)

    trivial_cs = [c for c in report.concepts if "TRIVIAL_CARRIER" in c.pattern_tags]
    trivial_keys = {k for c in trivial_cs for sh in c.shells for k in sh.fields}
    assert "only_flag" in trivial_keys
    assert "alpha" in trivial_keys
    for c in trivial_cs:
        assert not any(sh.name == "check_flag" for sh in c.shells)
        assert "enabled_services" not in c.aliases


def test_legacy_v4_codefacts_roundtrip_backward_compatibility() -> None:
    legacy_payload = {
        "schema_version": FACTS_SCHEMA_VERSION,
        "parse_errors": [],
        "modules": [
            {
                "module_id": "pkg.mod",
                "package_id": "pkg",
                "root_scope": "pkg",
                "component_id": "pkg",
                "file_path": "pkg/mod.py",
                "language": "python",
                "exported_symbols": ["Item", "copy_item"],
                "entrypoints": [],
                "config_reads": [],
                "imports": [],
                "types": [
                    {
                        "qualified_name": "pkg.mod.Item",
                        "name": "Item",
                        "kind": "record",
                        "role": "data",
                        "fields": ["title"],
                        "is_private": False,
                        "line": 3,
                        "method_count": 0,
                        "serialization_methods": [],
                    }
                ],
                "functions": [
                    {
                        "qualified_name": "pkg.mod.copy_item",
                        "name": "copy_item",
                        "line": 10,
                        "is_constructor_for": None,
                        "params": [],
                        "return_type_refs": [],
                        "assignments": [{"source": "src", "target": "dst", "line": 11}],
                        "calls": [],
                        "key_accesses": [],
                        "renames": [],
                        "roundtrips": [],
                        "attr_accesses": [],
                        "field_mappings": [],
                        "anchor_refs": [],
                    }
                ],
                "schema_anchors": [],
                "intra_file_type_refs": {},
            }
        ],
    }
    loaded = CodeFacts.from_dict(legacy_payload)
    assert loaded.modules[0].types[0].field_type_refs == {}
    edge = loaded.modules[0].functions[0].assignments[0]
    assert edge.kind == "assign"
    assert loaded.modules[0].functions[0].serialized_vars == ()
    assert CodeFacts.from_json(loaded.to_json()) == loaded

    enriched = CodeFacts(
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
                        qualified_name="pkg.mod.Box",
                        name="Box",
                        kind="record",
                        role="data",
                        is_private=False,
                        line=1,
                        fields=("items",),
                        field_type_refs={"items": ("pkg.mod.Item",)},
                    ),
                ),
                functions=(
                    FunctionFact(
                        qualified_name="pkg.mod.dump_box",
                        name="dump_box",
                        line=5,
                        assignments=(FlowEdge("box.items", "it", 6, kind="iter_elem"),),
                        key_accesses=(
                            KeyAccessFact(
                                var_name="payload",
                                keys=("a",),
                                carrier_kind="mapping",
                                line=7,
                                access_kind="write",
                            ),
                        ),
                        serialized_vars=("payload",),
                    ),
                ),
            ),
        ),
    )
    roundtripped = CodeFacts.from_json(enriched.to_json())
    assert roundtripped == enriched
    raw = json.loads(enriched.to_json())
    assert raw["modules"][0]["types"][0]["field_type_refs"] == {"items": ["pkg.mod.Item"]}
    assert raw["modules"][0]["functions"][0]["assignments"][0]["kind"] == "iter_elem"
    assert raw["modules"][0]["functions"][0]["serialized_vars"] == ["payload"]

    bad_edge = dict(legacy_payload["modules"][0]["functions"][0]["assignments"][0])
    bad_edge["kind"] = "unknown_flow"
    with pytest.raises(ValueError):
        FlowEdge.from_dict(bad_edge)


def test_serialized_nested_raw_config_call_does_not_taint_unrelated_carrier(
    tmp_path: Path,
) -> None:
    src = _write_pkg(
        tmp_path,
        {
            "cfg/raw.py": """
import os

def load_raw_cfg() -> dict[str, str]:
    return {"env_mode": os.getenv("APP_ENV_MODE", "dev")}
""",
            "svc/worker.py": """
import json
from cfg.raw import load_raw_cfg

def emit_and_work(job: dict[str, object]) -> None:
    print(json.dumps(load_raw_cfg()))
    _ = (job["job_id"], job["job_kind"], job["job_state"])
""",
            "cli/caller.py": """
from svc.worker import emit_and_work

def submit_job(name: str) -> None:
    job = {"job_id": name, "job_kind": "sync", "job_state": "ok"}
    emit_and_work(job)
""",
        },
    )
    _, report = analyze_paths([src])
    job_cs = [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any("job_id" in sh.fields for sh in c.shells)
    ]
    assert len(job_cs) == 1
    assert "CONFIG_SPRAWL" not in job_cs[0].pattern_tags
    assert job_cs[0].friction_breakdown.contract_leak == 0.0
