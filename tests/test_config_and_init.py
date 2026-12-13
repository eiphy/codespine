"""Tests for `.codespine.toml` / `[tool.codespine]` discovery, schema, presets, and `init`."""

from __future__ import annotations

from pathlib import Path

import pytest

from codespine import AnalyzeOptions, analyze_paths
from codespine.cli import main
from codespine.config import (
    DEFAULT_CONFIG_MODULES,
    DEFAULT_IGNORE_TYPES,
    ConfigError,
    load_config,
)
from codespine.ir.boundary import BEHAVIOR_CLASS_SUFFIXES


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def test_codespine_init_creates_template_and_guards_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc_bad_dir = main(["init", str(tmp_path / "missing_dir")])
    assert rc_bad_dir == 2
    assert "does not exist" in capsys.readouterr().err

    rc_create = main(["init", str(tmp_path)])
    assert rc_create == 0
    out = capsys.readouterr().out
    cfg_file = tmp_path / ".codespine.toml"
    assert cfg_file.is_file()
    assert ".codespine.toml" in out

    cfg = load_config([tmp_path])
    assert cfg.preset == "default"
    assert cfg.ignore_types == DEFAULT_IGNORE_TYPES
    assert len(cfg.ignore_types) == len(BEHAVIOR_CLASS_SUFFIXES)
    assert cfg.config_modules == DEFAULT_CONFIG_MODULES
    assert cfg.config_modules == (
        "config",
        "configs",
        "configuration",
        "settings",
        "cli",
        "env",
        "environment",
        "options",
        "bootstrap",
        "args",
    )

    cfg_file.write_text('preset = "none"\n', encoding="utf-8")
    rc_refuse = main(["init", str(tmp_path)])
    assert rc_refuse == 2
    assert "Refusing to overwrite" in capsys.readouterr().err
    assert cfg_file.read_text(encoding="utf-8") == 'preset = "none"\n'

    rc_force = main(["init", str(tmp_path), "--force"])
    assert rc_force == 0
    assert 'preset = "default"' in cfg_file.read_text(encoding="utf-8")

    custom_path = tmp_path / "nested" / "custom.toml"
    rc_output = main(["init", "--output", str(custom_path)])
    assert rc_output == 0
    assert custom_path.is_file()


def test_config_lookup_precedence_and_pyproject_fallback(tmp_path: Path) -> None:
    parent = tmp_path / "outer"
    proj = parent / "repo"
    sub = proj / "src" / "pkg"
    sub.mkdir(parents=True)
    (sub / "mod.py").write_text("class Demo:\n    x: int\n", encoding="utf-8")

    (parent / ".codespine.toml").write_text('ignore_types = ["*OuterIgnore"]\n', encoding="utf-8")
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n\n[tool.codespine]\nignore_types = ["*FromPyproject"]\n',
        encoding="utf-8",
    )

    # Stops at pyproject.toml root (does not walk above to outer/.codespine.toml).
    cfg_py = load_config([sub])
    assert cfg_py.ignore_types == ("*FromPyproject",)

    # .codespine.toml in the same directory takes precedence over pyproject.toml.
    (proj / ".codespine.toml").write_text('ignore_types = ["*FromDotFile"]\n', encoding="utf-8")
    cfg_dot = load_config([sub])
    assert cfg_dot.ignore_types == ("*FromDotFile",)

    # Explicit --config overrides directory lookup, including explicit pyproject.toml.
    explicit = tmp_path / "override.toml"
    explicit.write_text('ignore_types = ["*Explicit"]\n', encoding="utf-8")
    cfg_exp = load_config([sub], config_path=explicit)
    assert cfg_exp.ignore_types == ("*Explicit",)

    cfg_exp_py = load_config([sub], config_path=proj / "pyproject.toml")
    assert cfg_exp_py.ignore_types == ("*FromPyproject",)
    assert main(["analyze", str(sub), "--config", str(proj / "pyproject.toml")]) == 0

    no_tool_py = tmp_path / "empty_py" / "pyproject.toml"
    no_tool_py.parent.mkdir(parents=True)
    no_tool_py.write_text('[project]\nname = "bare"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config([sub], config_path=no_tool_py)
    assert main(["analyze", str(sub), "--config", str(no_tool_py)]) == 2

    # --no-config bypasses all files on disk.
    cfg_none = load_config([sub], no_config=True)
    assert cfg_none.config_path is None
    assert cfg_none.ignore_types == DEFAULT_IGNORE_TYPES


def test_config_validation_errors_return_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "mod.py").write_text("class Demo:\n    x: int\n", encoding="utf-8")

    bad_cases = [
        'unknown_key = ["x"]\n',
        'preset = "invalid"\n',
        'exclude = "not_a_list"\n',
        "ignore_types = [123]\n",
        '[[suppress]]\nconcept = "Demo"\n',
        '[[suppress]]\nconcept = "Demo"\nreason = "   "\n',
        '[[suppress]]\nconcept = "Demo"\ntags = ["HEALTHY_SPINE"]\nreason = "bad tag"\n',
        '[[suppress]]\nconcept = "Demo"\nextra = 1\nreason = "unknown key"\n',
    ]
    for content in bad_cases:
        cfg_path = tmp_path / ".codespine.toml"
        cfg_path.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config([tmp_path])
        rc = main(["analyze", str(tmp_path)])
        assert rc == 2
        assert capsys.readouterr().err.startswith("error:")

    rc_missing_cfg = main(["analyze", str(tmp_path), "--config", str(tmp_path / "nope.toml")])
    assert rc_missing_cfg == 2
    assert "does not exist" in capsys.readouterr().err

    rc_conflict = main(
        ["analyze", str(tmp_path), "--config", str(tmp_path / ".codespine.toml"), "--no-config"]
    )
    assert rc_conflict == 2
    assert "cannot be used together" in capsys.readouterr().err


def test_explicit_boundaries_exclude_components_ignore_types_and_preset_none(
    tmp_path: Path,
) -> None:
    _write_tree(
        tmp_path,
        {
            ".codespine.toml": """
preset = "default"
exclude = ["pkg/legacy/*"]
components = ["pkg.api.*", "pkg.core.*"]
ignore_types = ["CustomInfra"]
config_modules = ["*custom_cfg*"]
""",
            "pkg/__init__.py": "",
            "pkg/api/__init__.py": "",
            "pkg/api/routes.py": """
from dataclasses import dataclass
from pkg.core.billing.models import OrderRecord

@dataclass
class CustomInfra:
    host: str

def route(order: OrderRecord) -> str:
    return order.order_id
""",
            "pkg/core/__init__.py": "",
            "pkg/core/billing/__init__.py": "",
            "pkg/core/billing/models.py": """
from dataclasses import dataclass

@dataclass
class OrderRecord:
    order_id: str

@dataclass
class HttpClient:
    base_url: str

def touch_client(client: HttpClient) -> str:
    return client.base_url
""",
            "pkg/legacy/old.py": """
from dataclasses import dataclass

@dataclass
class ExcludedLegacy:
    value: int
""",
            "pkg/custom_cfg.py": """
import os

PORT = os.getenv("PORT", "8080")
""",
            "pkg/helper_service.py": """
import os

API_URL = os.getenv("API_URL", "https://example.invalid")
API_KEY = os.getenv("API_KEY", "dev")
API_TIMEOUT = os.getenv("API_TIMEOUT", "5")
""",
        },
    )

    facts, report = analyze_paths([tmp_path], AnalyzeOptions(min_modules=1))
    mod_by_id = {m.module_id: m for m in facts.modules}
    assert "pkg.legacy.old" not in mod_by_id
    assert mod_by_id["pkg.api.routes"].component_id == "pkg.api"
    assert mod_by_id["pkg.core.billing.models"].component_id == "pkg.core"

    # Explicit `ignore_types = ["CustomInfra"]` replaces default suffix list completely:
    # CustomInfra is excluded as behavior even with @dataclass; HttpClient stays a DataConcept.
    concept_names = {c.canonical_name for c in report.concepts}
    assert "CustomInfra" not in concept_names
    assert "HttpClient" in concept_names
    assert report.stats.excluded_non_data_types >= 1

    # Explicit `config_modules = ["*custom_cfg*"]` allows custom_cfg while catching helper_service.
    cfg_by_key = {ci.key: ci for ci in report.config_ingress}
    assert cfg_by_key["PORT"].status == "centralized_raw"
    assert cfg_by_key["API_URL"].status != "centralized_raw"

    # Verify `preset = "none"` stops skipping peripheral `scripts/` directory and clears defaults.
    none_root = tmp_path / "preset_none"
    _write_tree(
        none_root,
        {
            ".codespine.toml": 'preset = "none"\n',
            "app/__init__.py": "",
            "app/main.py": """
from dataclasses import dataclass

@dataclass
class MainModel:
    name: str
""",
            "scripts/task.py": """
from dataclasses import dataclass

@dataclass
class ScriptPayload:
    tag: str
""",
        },
    )
    facts_none, _ = analyze_paths([none_root], AnalyzeOptions(min_modules=1))
    assert any(m.module_id == "scripts.task" for m in facts_none.modules)


def test_default_config_modules_exact_segment_prevents_client_false_allow(
    tmp_path: Path,
) -> None:
    _write_tree(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/client.py": """
import os

SECRET_A = os.getenv("SECRET_A")
SECRET_B = os.getenv("SECRET_B")
SECRET_C = os.getenv("SECRET_C")
""",
            "pkg/_settings.py": """
import os

APP_A = os.getenv("APP_A", "prod")
APP_B = os.getenv("APP_B", "1")
APP_C = os.getenv("APP_C", "2")
""",
        },
    )

    _, report = analyze_paths([tmp_path], AnalyzeOptions(min_modules=1))
    cfg_by_key = {ci.key: ci for ci in report.config_ingress}
    # `_settings` normalizes leading underscore -> `settings`, so allowed in default preset.
    assert cfg_by_key["APP_A"].status == "centralized_raw"
    # `client` is NOT in exact segment word list -> `scattered` rather than misclassified as config.
    assert cfg_by_key["SECRET_A"].status == "scattered"
