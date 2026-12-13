"""Focused precision tests for carrier read state and scan-scope rules (A5, A7a-A7d, B5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from codespine.cli import main
from codespine.ir.report import AnalysisReport, DataConcept
from codespine.parsers import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _report(root: Path) -> AnalysisReport:
    _, report = analyze_paths([root], AnalyzeOptions(min_modules=1))
    return report


def _by_shell(report: AnalysisReport, name: str) -> DataConcept | None:
    return next((c for c in report.concepts if any(sh.name == name for sh in c.shells)), None)


def _carriers_with(report: AnalysisReport, key: str) -> list[DataConcept]:
    return [
        c
        for c in report.concepts
        if c.primary_kind == "carrier" and any(key in sh.fields for sh in c.shells)
    ]


def test_a5_carrier_handed_to_polymorphic_consumer_is_not_dead(tmp_path: Path) -> None:
    files = {
        "publish/sink.py": """
def publish(title: str, artifacts) -> int:
    count = 0
    for key, value in artifacts.items():
        count += len(key)
    return count
""",
    }
    for idx, keys in enumerate((("ratio_a", "ratio_b", "basket"), ("p1", "p2", "p3"))):
        body = ", ".join(f'"{k}": {n}' for n, k in enumerate(keys))
        files[f"job_{idx}/run.py"] = f"""
from publish.sink import publish

def run_job_{idx}() -> int:
    charts = {{{body}}}
    return publish("t", charts)
"""
    files["dead_src/build.py"] = """
from dead_sink.consume import consume

def produce() -> None:
    stats = {"hits": 1, "misses": 2, "ratio": 3}
    consume(stats)
"""
    files["dead_sink/consume.py"] = """
def consume(stats) -> None:
    return None
"""
    report = _report(_write_tree(tmp_path / "repo", files))
    # False positive gone: the consumer reads the dict dynamically, so no DEAD_CARRIER.
    for concept in _carriers_with(report, "basket"):
        assert "DEAD_CARRIER" not in concept.pattern_tags
    # True positive kept: a dict handed to a consumer that never reads it is still dead.
    dead = _carriers_with(report, "misses")
    assert dead and "DEAD_CARRIER" in dead[0].pattern_tags


def test_a5_whole_carrier_pass_suppresses_write_only_bloat(tmp_path: Path) -> None:
    def tree(consumer_tail: str) -> dict[str, str]:
        return {
            "prod/build.py": """
def build_row() -> dict:
    row = {"alpha": 1, "beta": 2, "gamma": 3, "delta": 4}
    return row
""",
            "cons/use.py": f"""
from prod.build import build_row

def use_row() -> int:
    row = build_row()
    first = row["alpha"]
{consumer_tail}
    return first
""",
        }

    fp = _report(_write_tree(tmp_path / "fp", tree("    print(sorted(row))")))
    tp = _report(_write_tree(tmp_path / "tp", tree("    first += 1")))
    fp_carrier = _carriers_with(fp, "beta")
    tp_carrier = _carriers_with(tp, "beta")
    # False positive gone: the dict is handed over whole, so its read state is unknown.
    assert fp_carrier and fp_carrier[0].field_usage.write_only_keys == ()
    assert "COHESION_BLOAT" not in fp_carrier[0].pattern_tags
    # True positive kept: keys never read anywhere are still write-only.
    assert tp_carrier and tp_carrier[0].field_usage.write_only_keys == ("beta", "delta", "gamma")


def test_a7a_vendored_package_copy_is_skipped_but_subprojects_are_kept(tmp_path: Path) -> None:
    pkg = {
        "__init__.py": "",
        "core.py": "def core() -> int:\n    return 1\n",
        "util.py": "def util() -> int:\n    return 2\n",
    }
    files: dict[str, str] = {}
    for prefix in ("src/mainpkg", "cases/h2/workspace/src/mainpkg", "sub/proj/mainpkg"):
        files.update({f"{prefix}/{name}": body for name, body in pkg.items()})
    files["sub/proj/pyproject.toml"] = "[project]\nname = 'proj'\n"
    root = _write_tree(tmp_path / "repo", files)
    facts, report = analyze_paths([root], AnalyzeOptions(min_modules=1))
    paths = {Path(m.file_path).relative_to(root).as_posix() for m in facts.modules}
    # False positive source gone: the vendored copy is skipped with a warning.
    assert not any(p.startswith("cases/") for p in paths)
    assert any("skipped vendored copy of package `mainpkg`" in w for w in report.scope_warnings)
    # True positive kept: the primary package and a pyproject sub-project are still scanned.
    assert "src/mainpkg/core.py" in paths
    assert "sub/proj/mainpkg/core.py" in paths


def test_a7b_dynamic_import_facts_are_extracted(tmp_path: Path) -> None:
    sample = tmp_path / "loader.py"
    sample.write_text(
        """
import importlib
from importlib.util import spec_from_file_location

def load(name: str, path: str) -> None:
    importlib.import_module("plugins.alpha")
    __import__("plugins.beta")
    importlib.import_module(".gamma", package=__name__)
    importlib.import_module(name)
    spec_from_file_location("x", path)
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(
        sample, module_id="hostpkg.loader", package_id="hostpkg"
    )
    assert err is None and mod is not None
    found = {(d.call, d.target) for d in mod.dynamic_imports}
    assert found == {
        ("import_module", "plugins.alpha"),
        ("__import__", "plugins.beta"),
        ("import_module", "hostpkg.loader.gamma"),
        ("import_module", None),
        ("spec_from_file_location", None),
    }


def test_a7b_literal_dynamic_import_targets_are_reachable_roots(tmp_path: Path) -> None:
    plugin = """
from dataclasses import dataclass

@dataclass
class {name}:
    {field}: str
    size: int

def build() -> {name}:
    return {name}("x", 1)
"""
    files = {
        "app/main.py": """
import importlib

def main() -> None:
    importlib.import_module("plugins.alpha")

if __name__ == "__main__":
    main()
""",
        "plugins/alpha.py": plugin.format(name="AlphaCfg", field="alpha_ref"),
        "plugins/beta.py": plugin.format(name="BetaCfg", field="beta_ref"),
        "plugins/registry.py": "def noop() -> None:\n    return None\n",
    }
    report = _report(_write_tree(tmp_path / "lit", files))
    alpha = _by_shell(report, "AlphaCfg")
    beta = _by_shell(report, "BetaCfg")
    # False positive gone: the literal dynamic import target is reachable.
    assert alpha is not None and "UNREACHABLE_ISLAND" not in alpha.pattern_tags
    # True positive kept: a plugin nobody imports stays an island, without uncertainty note.
    assert beta is not None and "UNREACHABLE_ISLAND" in beta.pattern_tags
    beta_site = next(s for s in beta.friction_sites if s.kind == "unreachable_island")
    assert "dynamic loading detected" not in beta_site.detail

    files["app/dyn.py"] = """
import importlib

def load_named(name: str) -> None:
    importlib.import_module(name)
"""
    report_dyn = _report(_write_tree(tmp_path / "dyn", files))
    beta_dyn = _by_shell(report_dyn, "BetaCfg")
    assert beta_dyn is not None and "UNREACHABLE_ISLAND" in beta_dyn.pattern_tags
    detail = next(s for s in beta_dyn.friction_sites if s.kind == "unreachable_island").detail
    assert "dynamic loading detected (" in detail and "dyn.py:4" in detail
    assert "reachability is uncertain" in detail


def test_a7c_subtree_scan_warns_without_closing_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg_files = {
        "src/corepkg/__init__.py": "",
        "src/corepkg/models.py": "def f() -> int:\n    return 1\n",
    }
    with_scripts = _write_tree(
        tmp_path / "proj_a",
        {**pkg_files, "pyproject.toml": "[project]\nname = 'a'\n", "scripts/run.py": "x = 1\n"},
    )
    only_pkg = _write_tree(
        tmp_path / "proj_b", {**pkg_files, "pyproject.toml": "[project]\nname = 'b'\n"}
    )
    report = _report(with_scripts / "src" / "corepkg")
    assert len(report.scope_warnings) == 1
    assert "is a subtree of project" in report.scope_warnings[0]
    assert "scripts/run.py" in report.scope_warnings[0]
    assert AnalysisReport.from_json(report.to_json()).scope_warnings == report.scope_warnings

    code = main(["analyze", str(with_scripts / "src" / "corepkg")])
    assert code == 0
    assert "warning: scan target" in capsys.readouterr().err
    # No warning for a full project scan or for a subtree that covers all project code.
    assert _report(with_scripts).scope_warnings == ()
    assert _report(only_pkg / "src" / "corepkg").scope_warnings == ()


def test_a7d_library_mode_exempts_public_types_only(tmp_path: Path) -> None:
    record = """
from dataclasses import dataclass

@dataclass
class {name}:
    {field}: str
    size: int
"""
    files = {
        "lib/api.py": record.format(name="PublicOptions", field="opt_ref"),
        "lib/_impl.py": record.format(name="ImplState", field="impl_ref"),
        "lib/use.py": "def helper() -> int:\n    return 1\n",
    }
    library = _report(_write_tree(tmp_path / "library", files))
    public = _by_shell(library, "PublicOptions")
    private = _by_shell(library, "ImplState")
    # False positive gone: an unused public type of a library is public API, not a zombie.
    assert public is None or "ZOMBIE_MODEL" not in public.pattern_tags
    # True positives kept: private-module types, and public types once an executable exists.
    assert private is not None and "ZOMBIE_MODEL" in private.pattern_tags
    files["lib/cli.py"] = (
        "def main() -> None:\n    print(1)\n\nif __name__ == '__main__':\n    main()\n"
    )
    app = _report(_write_tree(tmp_path / "app", files))
    app_public = _by_shell(app, "PublicOptions")
    assert app_public is not None and "ZOMBIE_MODEL" in app_public.pattern_tags


def test_b5_zero_file_targets_report_cause_and_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _write_tree(
        tmp_path / "repo",
        {
            ".gitignore": "ignored_dir/\n",
            "ignored_dir/pkg/mod.py": "x = 1\n",
            "hidden_only/.cache_dir/mod.py": "x = 1\n",
            "good/mod.py": "def f() -> int:\n    return 1\n",
        },
    )
    (repo / ".git").mkdir()
    (tmp_path / "empty").mkdir()

    assert main(["analyze", str(repo / "ignored_dir" / "pkg")]) == 2
    err = capsys.readouterr().err
    assert "directory ignored by .gitignore" in err
    assert "error: no Python files discovered in any target" in err

    assert main(["analyze", str(repo / "hidden_only")]) == 2
    assert "inside hidden directories" in capsys.readouterr().err

    assert main(["analyze", str(tmp_path / "empty")]) == 2
    assert "no .py files exist under the target" in capsys.readouterr().err

    # True positive kept: a mixed run with at least one file succeeds but still warns.
    assert main(["analyze", str(repo / "good"), str(tmp_path / "empty")]) == 0
    err_mixed = capsys.readouterr().err
    assert "no Python files discovered for" in err_mixed
    assert "error:" not in err_mixed


def test_vendored_copy_requires_init_and_skips_nested_subpackages(tmp_path: Path) -> None:
    pkg_body = {
        "__init__.py": "",
        "core.py": "def core() -> int:\n    return 1\n",
        "util.py": "def util() -> int:\n    return 2\n",
    }
    files: dict[str, str] = {"src/outer_pkg/__init__.py": ""}
    for prefix in ("src/common", "src/outer_pkg/common"):
        files.update({f"{prefix}/{k}": v for k, v in pkg_body.items()})
    # Non-package directory lacking __init__.py must not be skipped as a vendored package copy.
    files["scratch/common/core.py"] = "def core() -> int:\n    return 1\n"
    files["scratch/common/util.py"] = "def util() -> int:\n    return 2\n"

    root = _write_tree(tmp_path / "repo", files)
    facts, report = analyze_paths([root], AnalyzeOptions(min_modules=1))
    paths = {Path(m.file_path).relative_to(root).as_posix() for m in facts.modules}
    assert "src/common/core.py" in paths
    assert "src/outer_pkg/common/core.py" in paths
    assert "scratch/common/core.py" in paths
    assert not any("skipped vendored copy" in w for w in report.scope_warnings)


def test_subtree_scope_ignores_setup_py_subprojects_and_nested_gitignore(tmp_path: Path) -> None:
    import json

    from codespine.renderers import BundleRenderer

    files = {
        "pyproject.toml": "[project]\nname = 'rootproj'\n",
        "setup.py": "from setuptools import setup\nsetup()\n",
        "src/corepkg/__init__.py": "",
        "src/corepkg/models.py": "def f() -> int:\n    return 1\n",
        "subproj/pyproject.toml": "[project]\nname = 'sub'\n",
        "subproj/app.py": "def sub() -> int:\n    return 2\n",
        "scratch/.gitignore": "*.py\n",
        "scratch/generated_local.py": "x = 1\n",
    }
    root = _write_tree(tmp_path / "clean_sub", files)
    (root / ".git").mkdir()
    assert _report(root / "src" / "corepkg").scope_warnings == ()

    # When uncovered code truly exists, BundleRenderer exposes `scope_warnings` in index.json.
    (root / "tools").mkdir()
    (root / "tools" / "cli.py").write_text("x = 1\n", encoding="utf-8")
    warned = _report(root / "src" / "corepkg")
    assert len(warned.scope_warnings) == 1
    idx = json.loads(BundleRenderer().render_files(warned)["index.json"])
    assert idx["scope_warnings"] == list(warned.scope_warnings)


def test_overlapping_targets_and_venv_empty_diagnosis(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _write_tree(
        tmp_path / "repo",
        {
            "pkg/__init__.py": "",
            "pkg/top.py": "def top() -> int:\n    return 1\n",
            "pkg/sub/__init__.py": "",
            "pkg/sub/leaf.py": "def leaf() -> int:\n    return 2\n",
        },
    )
    assert main(["analyze", str(repo / "pkg"), str(repo / "pkg" / "sub")]) == 0
    assert "no Python files discovered" not in capsys.readouterr().err

    venv_only = _write_tree(tmp_path / "venv_only", {".venv/lib/site.py": "x = 1\n"})
    assert main(["analyze", str(venv_only)]) == 2
    err_venv = capsys.readouterr().err
    assert "default-ignored directories" in err_venv
    assert "hidden directories" not in err_venv

    venv_and_tests = _write_tree(
        tmp_path / "venv_tests",
        {".venv/lib/site.py": "x = 1\n", "tests/test_only.py": "def test_x():\n    pass\n"},
    )
    assert main(["analyze", str(venv_and_tests)]) == 2
    err_vt = capsys.readouterr().err
    assert "1 test files (use --include-tests)" in err_vt


def test_test_dynamic_imports_do_not_rescue_islands_and_return_dst_none_not_dead(
    tmp_path: Path,
) -> None:
    files = {
        "app/main.py": """
from dataclasses import dataclass

@dataclass
class BuiltItem:
    a: int
    b: int
    c: int

    @classmethod
    def from_helper(cls) -> "BuiltItem":
        raw = make_raw_dict()
        return cls(a=1, b=2, c=3)

def make_raw_dict() -> dict[str, int]:
    d = {"a": 1, "b": 2, "c": 3}
    return d

def main() -> BuiltItem:
    return BuiltItem.from_helper()

if __name__ == "__main__":
    main()
""",
        "plugins/orphan.py": """
from dataclasses import dataclass

@dataclass
class OrphanCfg:
    ref: str
    count: int

def build() -> OrphanCfg:
    return OrphanCfg("x", 1)
""",
        "plugins/helper.py": "def h() -> int:\n    return 1\n",
        "tests/test_orphan.py": """
import importlib

def test_dyn() -> None:
    importlib.import_module("plugins.orphan")
""",
    }
    root = _write_tree(tmp_path / "repo", files)
    _, report = analyze_paths([root], AnalyzeOptions(min_modules=1, include_tests=True))
    orphan = _by_shell(report, "OrphanCfg")
    assert orphan is not None and "UNREACHABLE_ISLAND" in orphan.pattern_tags
    assert not any("DEAD_CARRIER" in c.pattern_tags for c in report.concepts)
