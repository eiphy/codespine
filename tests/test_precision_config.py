"""Focused precision tests for configuration ingress and anchor reparse rules (A1a-A1e)."""

from __future__ import annotations

from pathlib import Path

from codespine.ir.facts import CodeFacts
from codespine.ir.report import AnalysisReport, DataConcept
from codespine.parsers import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    root = base / "repo"
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _analyze(tmp_path: Path, files: dict[str, str]) -> tuple[CodeFacts, AnalysisReport]:
    return analyze_paths([_write_tree(tmp_path, files)], AnalyzeOptions(min_modules=1))


def _concept(report: AnalysisReport, name: str) -> DataConcept | None:
    return next((c for c in report.concepts if c.canonical_name == name), None)


def test_a1a_loader_without_path_anchor_is_not_a_config_key(tmp_path: Path) -> None:
    files = {
        "alpha_comp/reader.py": """
import yaml

def parse_alpha(text: str) -> dict:
    return yaml.safe_load(text)
""",
        "beta_comp/reader.py": """
import yaml

def parse_beta(text: str) -> dict:
    return yaml.load(text)

def load_beta_cfg() -> dict:
    return yaml.safe_load(open("configs/beta_app.yaml"))
""",
    }
    facts, report = _analyze(tmp_path, files)
    keys = {cr.key for m in facts.modules for cr in m.config_reads}
    # False positive gone: loader names never become configuration keys.
    assert "yaml.safe_load" not in keys
    assert "yaml.load" not in keys
    assert _concept(report, "yaml.safe_load") is None
    # True positive kept: an anchored loader call still records the path key.
    assert "configs/beta_app.yaml" in keys


def test_a1b_anchor_requires_read_evidence(tmp_path: Path) -> None:
    files = {
        "holder_a/model.py": """
from dataclasses import dataclass

@dataclass
class Holder:
    config_path: str = "shared_cfg.yaml"
""",
        "holder_b/deny.py": """
DENIED = ("shared_cfg.yaml", "secret_cfg.json")

def is_denied(name: str) -> bool:
    return name in DENIED
""",
        "holder_c/paths.py": """
from pathlib import Path

def cfg_path(root: Path) -> Path:
    path = root / "shared_cfg.yaml"
    return path
""",
        "reader_d/load.py": """
from pathlib import Path

def read_real(root: Path) -> str:
    path = root / "configs" / "real_cfg.yaml"
    return path.read_text()
""",
        "reader_e/load.py": """
import yaml
from pathlib import Path

def read_real_again(root: Path) -> dict:
    with open(root / "real_cfg.yaml") as handle:
        return yaml.safe_load(handle)
""",
    }
    facts, report = _analyze(tmp_path, files)
    access = {
        (m.module_id, a.value): a.access_kind for m in facts.modules for a in m.schema_anchors
    }
    # False positives gone: defaults, deny-list tuples, and pure path joins are not parses.
    assert access[("holder_a.model", "shared_cfg.yaml")] == "unknown"
    assert access[("holder_b.deny", "shared_cfg.yaml")] == "unknown"
    assert access[("holder_c.paths", "shared_cfg.yaml")] == "unknown"
    assert _concept(report, "shared_cfg.yaml") is None
    # True positive kept: same-function flow into a read call counts as a parse.
    assert access[("reader_d.load", "real_cfg.yaml")] == "read"
    assert access[("reader_e.load", "real_cfg.yaml")] == "read"
    real = _concept(report, "real_cfg.yaml")
    assert real is not None
    assert "CROSS_BOUNDARY_REPARSE" in real.pattern_tags


def test_a1b_module_constant_read_inside_function_counts_as_read(tmp_path: Path) -> None:
    sample = tmp_path / "consts.py"
    sample.write_text(
        """
from pathlib import Path

CONFIG_REL = Path("configs/const_cfg.yaml")
UNUSED_REL = Path("configs/unused_cfg.yaml")

def load(root: Path) -> str:
    target = root / CONFIG_REL
    return target.read_text()
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="consts", package_id="consts")
    assert err is None and mod is not None
    access = {a.value: a.access_kind for a in mod.schema_anchors}
    assert access["configs/const_cfg.yaml"] == "read"
    assert access["configs/unused_cfg.yaml"] == "unknown"


def test_a1c_shared_in_repo_loader_counts_once(tmp_path: Path) -> None:
    loader = """
import yaml
from pathlib import Path

def load_settings(path: Path) -> dict:
    return yaml.safe_load(path.read_text())
"""
    callers = {
        f"svc_{name}/run.py": f"""
from pathlib import Path
from common_io.loader import load_settings

def run_{name}(root: Path) -> dict:
    return load_settings(root / "svc_cfg.yaml")
"""
        for name in ("a", "b", "c")
    }
    _, report = _analyze(tmp_path / "fp", {"common_io/loader.py": loader, **callers})
    # False positive gone: three callers of one in-repo loader are a single parse point.
    assert _concept(report, "svc_cfg.yaml") is None

    direct = """
from pathlib import Path

def read_direct(root: Path) -> str:
    with open(root / "svc_cfg.yaml") as handle:
        return handle.read()
"""
    _, report_tp = _analyze(
        tmp_path / "tp", {"common_io/loader.py": loader, **callers, "svc_d/raw.py": direct}
    )
    # True positive kept: an independent parse next to the shared loader is still a reparse.
    concept = _concept(report_tp, "svc_cfg.yaml")
    assert concept is not None
    assert "CROSS_BOUNDARY_REPARSE" in concept.pattern_tags
    details = [s.detail for s in concept.friction_sites if s.kind == "cross_boundary_reparse"]
    assert any("Shared loader `common_io.loader.load_settings`" in d for d in details)
    assert len(details) == 2


def test_a1d_generic_bare_names_do_not_merge_across_components(tmp_path: Path) -> None:
    def reader(name: str, file_name: str) -> str:
        return f"""
import json
from pathlib import Path

def read_{name}(root: Path) -> dict:
    return json.load(open(root / "{file_name}"))
"""

    files = {
        "comp_a/reader.py": reader("a", "manifest.json"),
        "comp_b/reader.py": reader("b", "manifest.json"),
        "comp_c/reader.py": reader("c", "pipeline_spec.json"),
        "comp_d/reader.py": reader("d", "pipeline_spec.json"),
    }
    _, report = _analyze(tmp_path, files)
    by_key: dict[str, list[str]] = {}
    for ci in report.config_ingress:
        by_key.setdefault(ci.key, []).append(ci.status)
    # False positive gone: `manifest.json` stays per component and never scatters.
    assert sorted(by_key["manifest.json"]) == ["centralized_raw", "centralized_raw"]
    assert _concept(report, "manifest.json") is None
    # True positive kept: a specific file name read across components is still scattered.
    assert by_key["pipeline_spec.json"] == ["scattered"]


def test_a1e_config_sprawl_detail_counts_match_wording(tmp_path: Path) -> None:
    def reader(name: str) -> str:
        return f"""
import json
from pathlib import Path

def read_{name}(root: Path) -> dict:
    return json.load(open(root / "pipeline_spec.json"))
"""

    files = {
        "comp_a/reader.py": reader("a"),
        "comp_b/reader.py": reader("b"),
        "settings/loader.py": reader("dedicated"),
    }
    _, report = _analyze(tmp_path, files)
    concept = _concept(report, "pipeline_spec.json")
    assert concept is not None and "CONFIG_SPRAWL" in concept.pattern_tags
    details = {s.detail for s in concept.friction_sites if s.kind == "config_sprawl"}
    # Wording counts all reading modules and separately those outside dedicated modules.
    assert details == {
        "Config `pipeline_spec.json` read directly in 3 module(s) across 3 components "
        "(2 outside dedicated config modules)"
    }
    assert not any("across 3 components outside dedicated" in d for d in details)


def test_written_runtime_artifacts_do_not_trigger_reparse_or_sprawl(tmp_path: Path) -> None:
    files = {
        "writer_svc/host.py": """
import json
from pathlib import Path

def write_failure(state_dir: Path) -> None:
    err_path = state_dir / "failure_pointer.json"
    err_path.write_text(json.dumps({"ok": False}))
    sub_cfg = Path("sub/config.yaml")
    sub_cfg.write_text("k: 1")
""",
        "reader_a/check.py": """
import json
import yaml
from pathlib import Path

def read_a(state_dir: Path) -> dict:
    other = yaml.safe_load(open("other/config.yaml"))
    raw = json.load(open(state_dir / "failure_pointer.json"))
    return {"a": raw["k1"], "b": raw["k2"], "c": raw["k3"], "o": other}
""",
        "reader_b/check.py": """
import json
import yaml
from pathlib import Path

def read_b(state_dir: Path) -> dict:
    other = yaml.safe_load(open("other/config.yaml"))
    raw = json.load(open(state_dir / "failure_pointer.json"))
    return {"a": raw["k1"], "b": raw["k2"], "c": raw["k3"], "o": other}
""",
    }
    _, report = _analyze(tmp_path, files)
    by_key = {ci.key: ci.status for ci in report.config_ingress}
    # In-repo written artifact is never scattered or reparsed, nor does it taint carriers.
    assert by_key["failure_pointer.json"] == "centralized_raw"
    assert _concept(report, "failure_pointer.json") is None
    for c in report.concepts:
        if c.primary_kind == "carrier":
            assert "CONFIG_SPRAWL" not in c.pattern_tags
    # Exact path matching: writing `sub/config.yaml` does not suppress `other/config.yaml`.
    assert by_key["other/config.yaml"] == "scattered"
    assert _concept(report, "other/config.yaml") is not None


def test_carrier_sprawl_uses_variable_level_taint_not_function_level(tmp_path: Path) -> None:
    files = {
        "svc_a/work.py": """
import json
import os
from pathlib import Path
from svc_b.consume import finish_job, consume_table

def run_work(root: Path, df) -> str:
    mode = os.getenv("WORKER_MODE", "prod")
    _manifest = json.load(open(root / "manifest.json"))
    job = {"job_ref": "j1", "lane": "fast", "attempt": "1"}
    panel = df.select("ts", "ticker", "px")
    consume_table(panel)
    return mode + finish_job(job)
""",
        "svc_b/consume.py": """
def finish_job(job: dict[str, str]) -> str:
    return job["job_ref"] + job["lane"] + job["attempt"]

def consume_table(panel) -> object:
    return panel.filter("ts", "ticker", "px")
""",
    }
    _, report = _analyze(tmp_path, files)
    carriers = [c for c in report.concepts if c.primary_kind == "carrier"]
    assert len(carriers) == 2
    for c in carriers:
        assert "CONFIG_SPRAWL" not in c.pattern_tags


def test_shared_loader_reading_own_constant_anchor_counts_as_one_point(tmp_path: Path) -> None:
    loader = """
import yaml
from pathlib import Path

DEFAULT_CFG = Path("configs/shared_loader_cfg.yaml")

def load_shared(path: Path | None = None) -> dict:
    target = path or DEFAULT_CFG
    return yaml.safe_load(target.read_text())
"""
    caller_a = """
from pathlib import Path
from cfg_io.loader import load_shared

def run_a(root: Path) -> dict:
    return load_shared(root / "configs/shared_loader_cfg.yaml")
"""
    caller_b = """
from pathlib import Path
from cfg_io.loader import load_shared

def run_b(root: Path) -> dict:
    return load_shared(root / "configs/shared_loader_cfg.yaml")
"""
    facts, report = _analyze(
        tmp_path / "fp",
        {"cfg_io/loader.py": loader, "comp_a/run.py": caller_a, "comp_b/run.py": caller_b},
    )
    loader_mod = next(m for m in facts.modules if m.module_id == "cfg_io.loader")
    loader_fn = next(f for f in loader_mod.functions if f.name == "load_shared")
    assert any(
        a.value == "configs/shared_loader_cfg.yaml" and a.access_kind == "read"
        for a in loader_fn.anchor_refs
    )
    assert _concept(report, "configs/shared_loader_cfg.yaml") is None

    rogue = """
from pathlib import Path

def read_rogue(root: Path) -> str:
    return (root / "configs/shared_loader_cfg.yaml").read_text()
"""
    _, report_tp = _analyze(
        tmp_path / "tp",
        {
            "cfg_io/loader.py": loader,
            "comp_a/run.py": caller_a,
            "comp_b/run.py": caller_b,
            "comp_c/rogue.py": rogue,
        },
    )
    tp_concept = _concept(report_tp, "configs/shared_loader_cfg.yaml")
    assert tp_concept is not None and "CROSS_BOUNDARY_REPARSE" in tp_concept.pattern_tags
