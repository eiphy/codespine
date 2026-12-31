"""Focused tests for explicit components validation, Spine bonus, mode metadata, and CLI flags."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import pytest

from codespine._cli_commands import resolve_git_base_report
from codespine.analysis import analyze_entrypoints_and_config, cluster_concepts, score_concepts
from codespine.analysis.scoring import _raw_spine_value
from codespine.cli import main
from codespine.compare.matching import normalize_report
from codespine.config import CodeSpineConfig
from codespine.ir.facts import (
    CodeFacts,
    ImportFact,
    ModuleFacts,
    TypeFact,
    assign_component_hierarchy,
)
from codespine.ir.report import (
    REPORT_SCHEMA_VERSION,
    AnalysisReport,
    DataConcept,
    SpineMetrics,
)
from codespine.pipeline import AnalyzeOptions, analyze_paths
from codespine.renderers import BundleRenderer, MarkdownRenderer


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _concept_by_name(report: AnalysisReport, name: str) -> DataConcept:
    for concept in report.concepts:
        if concept.canonical_name == name:
            return concept
    names = [c.canonical_name for c in report.concepts]
    raise AssertionError(f"Concept {name!r} not found in {names}")


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _expected_spine_score(metrics: SpineMetrics, ep_mod_reach: int, exp_comp_reach: int) -> float:
    raw = _raw_spine_value(
        metrics,
        ep_module_reach=ep_mod_reach,
        explicit_component_reach=exp_comp_reach,
    )
    return round(100.0 * (1.0 - math.exp(-raw / 2.2)), 2)


def _multi_component_files(comp_names: tuple[str, ...]) -> dict[str, str]:
    files: dict[str, str] = {
        "pkg/__init__.py": "",
        "pkg/core/__init__.py": "",
        "pkg/core/models.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class LedgerItem:
    item_id: str
    account_ref: str
    amount_minor: int
""",
        "pkg/cli/__init__.py": "",
        "pkg/cli/main.py": """
from pkg.core.models import LedgerItem

def main() -> str:
    item = LedgerItem("i1", "a1", 10)
    return item.item_id

if __name__ == "__main__":
    _ = main()
""",
        "pkg/orphan/__init__.py": "",
        "pkg/orphan/unused.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class UnusedRecord:
    unused_key: str
    detail_text: str
""",
        "pkg/orphan_ext/__init__.py": "",
        "pkg/orphan_ext/use.py": """
from pkg.orphan.unused import UnusedRecord

def render_unused(rec: UnusedRecord) -> str:
    return rec.unused_key
""",
    }
    for name in comp_names:
        files[f"pkg/{name}/__init__.py"] = ""
        files[f"pkg/{name}/use.py"] = f"""
from pkg.core.models import LedgerItem

def handle_{name}(item: LedgerItem) -> str:
    return f"{{item.item_id}}:{{item.account_ref}}:{{item.amount_minor}}"
"""
    return files


def test_explicit_components_bonus_bounds_unmatched_fallback_and_zombie(tmp_path: Path) -> None:
    files_4 = _multi_component_files(("api", "billing", "worker"))
    toml_2 = 'components = ["pkg.core.*", "pkg.api.*"]\n'
    toml_4 = (
        'components = ["pkg.core.*", "pkg.api.*", "pkg.billing.*", "pkg.worker.*", '
        '"pkg.orphan.*", "pkg.orphan_ext.*"]\n'
    )
    toml_1 = 'components = ["pkg.core.*"]\n'

    base_dir = _write_tree(tmp_path / "base", files_4)
    dir_1 = _write_tree(tmp_path / "one_comp", {**files_4, ".codespine.toml": toml_1})
    dir_2 = _write_tree(tmp_path / "two_comp", {**files_4, ".codespine.toml": toml_2})
    dir_4 = _write_tree(tmp_path / "four_comp", {**files_4, ".codespine.toml": toml_4})

    _, rep_base = analyze_paths([base_dir], AnalyzeOptions(min_modules=1))
    _, rep_1 = analyze_paths([dir_1], AnalyzeOptions(min_modules=1))
    _, rep_2 = analyze_paths([dir_2], AnalyzeOptions(min_modules=1))
    _, rep_4 = analyze_paths([dir_4], AnalyzeOptions(min_modules=1))

    assert rep_base.component_mode == "none"
    assert rep_1.component_mode == "explicit"
    assert rep_2.component_mode == "explicit"
    assert rep_4.component_mode == "explicit"
    assert not any("component pattern" in w for w in rep_4.scope_warnings)

    base_item = _concept_by_name(rep_base, "LedgerItem")
    one_item = _concept_by_name(rep_1, "LedgerItem")
    two_item = _concept_by_name(rep_2, "LedgerItem")
    four_item = _concept_by_name(rep_4, "LedgerItem")
    zombie_item = _concept_by_name(rep_4, "UnusedRecord")

    # Unmatched modules fall back to package_id but must not count toward explicit bonus.
    assert one_item.spine_score == base_item.spine_score
    assert zombie_item.zone == "zombie"
    assert "UNREACHABLE_ISLAND" in zombie_item.pattern_tags
    assert zombie_item.spine_score == 0.0

    delta_2 = two_item.spine_score - base_item.spine_score
    delta_4 = four_item.spine_score - base_item.spine_score
    assert 0.0 < delta_2 <= 6.5
    assert 0.0 < delta_4 <= 6.5
    assert delta_4 > delta_2
    assert two_item.spine_score == _expected_spine_score(two_item.spine_metrics, 1, 2)
    assert four_item.spine_score == _expected_spine_score(four_item.spine_metrics, 1, 4)

    # Bonus saturates at min(0.28, 0.14 * log(reach)) once reach >= 8.
    probe = SpineMetrics(1, 1, 1, 8, 8, 8, 1, 8, 0)
    raw_8 = _raw_spine_value(probe, ep_module_reach=0, explicit_component_reach=8)
    raw_12 = _raw_spine_value(probe, ep_module_reach=0, explicit_component_reach=12)
    raw_0 = _raw_spine_value(probe, ep_module_reach=0, explicit_component_reach=0)
    assert math.isclose(raw_8 - raw_0, 0.28, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(raw_12, raw_8, rel_tol=0.0, abs_tol=1e-12)


def test_partial_invalid_patterns_test_only_exclusion_and_order_preserving_dedup(
    tmp_path: Path,
) -> None:
    files = _multi_component_files(("api",))
    files["pkg/test_only/__init__.py"] = ""
    files["pkg/test_only/test_sample.py"] = """
from pkg.core.models import LedgerItem

def test_uses_item() -> None:
    item = LedgerItem("1", "a", 10)
    assert item.item_id == "1"
"""
    files["pkg/mixed/__init__.py"] = ""
    files["pkg/mixed/unrelated.py"] = """
def ping() -> str:
    return "pong"
"""
    files["pkg/mixed/test_mixed_use.py"] = """
from pkg.core.models import LedgerItem

def test_mixed_uses_item() -> None:
    item = LedgerItem("2", "b", 20)
    assert item.account_ref == "b"
"""
    root = _write_tree(
        tmp_path / "partial",
        {
            **files,
            ".codespine.toml": (
                'components = ["pkg.core.*", "pkg.api.*", "pkg.ghost.*", '
                '"pkg.test_only.*", "pkg.mixed.*"]\n'
            ),
        },
    )
    _, report = analyze_paths([root], AnalyzeOptions(min_modules=1, include_tests=True))
    assert report.component_mode == "explicit"
    assert "Configured component pattern 'pkg.ghost.*' matched 0 scanned modules." in (
        report.scope_warnings
    )
    assert "Configured component pattern 'pkg.test_only.*' matched 0 scanned modules." in (
        report.scope_warnings
    )
    assert not any("'pkg.core.*'" in w for w in report.scope_warnings)
    assert not any("'pkg.api.*'" in w for w in report.scope_warnings)
    assert not any("'pkg.mixed.*'" in w for w in report.scope_warnings)

    # Test module inside an active mixed component must not inflate explicit_component_reach.
    item = _concept_by_name(report, "LedgerItem")
    _, base_rep = analyze_paths(
        [root], AnalyzeOptions(min_modules=1, include_tests=True, ignore_components=True)
    )
    base_item = _concept_by_name(base_rep, "LedgerItem")
    assert item.spine_score == _expected_spine_score(item.spine_metrics, 1, 2)
    assert item.spine_score > base_item.spine_score

    # Warnings surface in Markdown and Bundle index.json.
    md = MarkdownRenderer(token_budget=10000).render(report)
    assert "## Scope Warnings" in md
    assert "pkg.ghost.*" in md
    bundle_index = json.loads(BundleRenderer().render_files(report)["index.json"])
    assert bundle_index["component_mode"] == "explicit"
    assert bundle_index["scope_warnings"] == list(report.scope_warnings)

    # Programmatic CodeSpineConfig whitespace/blank/duplicate patterns preserve first-match order.
    cfg_ws = CodeSpineConfig(
        components=("  pkg.api.*  ", "", "pkg.*", "pkg.api.*", "   ", "pkg.missing.*")
    )
    facts_ws, rep_ws = analyze_paths([root], AnalyzeOptions(min_modules=1, config=cfg_ws))
    mod_by_id = {m.module_id: m for m in facts_ws.modules}
    assert mod_by_id["pkg.api.use"].component_id == "pkg.api"
    assert mod_by_id["pkg.core.models"].component_id == "pkg"
    assert rep_ws.component_mode == "explicit"
    assert rep_ws.scope_warnings == (
        "Configured component pattern 'pkg.missing.*' matched 0 scanned modules.",
    )


def test_all_invalid_component_patterns_fall_back_to_none_without_bonus(tmp_path: Path) -> None:
    files = _multi_component_files(("api", "billing"))
    root = _write_tree(
        tmp_path / "all_bad",
        {
            **files,
            ".codespine.toml": 'components = ["myapp.gone.*", "myapp.moved.*"]\n',
        },
    )
    _, rep_bad = analyze_paths([root], AnalyzeOptions(min_modules=1))
    _, rep_ign = analyze_paths([root], AnalyzeOptions(min_modules=1, ignore_components=True))

    assert rep_bad.component_mode == "none"
    assert rep_bad.scope_warnings == (
        "Configured component pattern 'myapp.gone.*' matched 0 scanned modules.",
        "Configured component pattern 'myapp.moved.*' matched 0 scanned modules.",
    )
    assert _concept_by_name(rep_bad, "LedgerItem").spine_score == (
        _concept_by_name(rep_ign, "LedgerItem").spine_score
    )
    assert rep_ign.component_mode == "none"
    assert rep_ign.scope_warnings == ()


def test_cli_ignore_components_preserves_other_config_and_is_symmetric_across_git_base(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    files = _multi_component_files(("api", "billing", "worker"))
    files["pkg/excluded_dir/__init__.py"] = ""
    files["pkg/excluded_dir/skip_me.py"] = """
from dataclasses import dataclass

@dataclass(frozen=True)
class ExcludedModel:
    skip_id: str
"""
    files["pkg/api/shadow.py"] = """
from dataclasses import dataclass

@dataclass(frozen=True)
class LedgerShadow:
    item_id: str
    account_ref: str
    amount_minor: int
"""
    files[".codespine.toml"] = """
exclude = ["pkg/excluded_dir/*"]
components = ["pkg.core.*", "pkg.api.*", "pkg.billing.*", "pkg.worker.*", "pkg.ghost.*"]

[[suppress]]
concept = "LedgerItem"
tags = ["PARALLEL_SHADOWS"]
reason = "Intentional boundary projection for test"
"""
    _write_tree(repo, files)
    _init_git_repo(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    # Baseline with explicit components enabled (has ghost warning & explicit mode).
    out_with_json = tmp_path / "with.json"
    rc_with = main(["analyze", str(repo), "--min-modules", "1", "--json", str(out_with_json)])
    assert rc_with == 0
    cap_with = capsys.readouterr()
    assert "pkg.ghost.*" in cap_with.err
    rep_with = AnalysisReport.from_json(out_with_json.read_text(encoding="utf-8"))
    assert rep_with.component_mode == "explicit"

    # analyze --ignore-components keeps exclude & suppress while clearing components and warnings.
    out_ign_json = tmp_path / "ign.json"
    out_ign_bundle = tmp_path / "ign_bundle"
    rc_ign = main(
        [
            "analyze",
            str(repo),
            "--min-modules",
            "1",
            "--ignore-components",
            "--json",
            str(out_ign_json),
            "--bundle-dir",
            str(out_ign_bundle),
        ]
    )
    assert rc_ign == 0
    cap_ign = capsys.readouterr()
    assert "component pattern" not in cap_ign.err
    rep_ign = AnalysisReport.from_json(out_ign_json.read_text(encoding="utf-8"))
    assert rep_ign.component_mode == "none"
    assert rep_ign.scope_warnings == ()
    names_ign = {c.canonical_name for c in rep_ign.concepts}
    assert "ExcludedModel" not in names_ign
    item_ign = _concept_by_name(rep_ign, "LedgerItem")
    item_with = _concept_by_name(rep_with, "LedgerItem")
    assert any(sup.tag == "PARALLEL_SHADOWS" for sup in item_ign.suppressions)
    assert item_ign.spine_score < item_with.spine_score
    bundle_idx = json.loads((out_ign_bundle / "index.json").read_text(encoding="utf-8"))
    assert bundle_idx["component_mode"] == "none"
    assert bundle_idx["scope_warnings"] == []

    # show --ignore-components exits 0 without component warnings and preserves exclude.
    rc_show = main(
        ["show", "ExcludedModel", "-t", str(repo), "--min-modules", "1", "--ignore-components"]
    )
    assert rc_show == 0
    cap_show = capsys.readouterr()
    assert "component pattern" not in cap_show.err
    assert "No data concepts" in cap_show.out

    # check --ignore-components --base HEAD and analyze --git-base HEAD --ignore-components pass.
    rc_check = main(
        ["check", str(repo), "--min-modules", "1", "--base", "HEAD", "--ignore-components"]
    )
    assert rc_check == 0
    cap_check = capsys.readouterr()
    assert "component pattern" not in cap_check.err
    assert "PASS" in cap_check.out

    rc_git_base = main(
        ["analyze", str(repo), "--min-modules", "1", "--git-base", "HEAD", "--ignore-components"]
    )
    assert rc_git_base == 0
    cap_git_base = capsys.readouterr()
    assert "component pattern" not in cap_git_base.err
    assert "PASS" in cap_git_base.out

    # Direct resolve_git_base_report check confirms base snapshot drops components symmetrically.
    base_ign_rep = resolve_git_base_report(
        [repo],
        "HEAD",
        AnalyzeOptions(min_modules=1, ignore_components=True),
    )
    assert base_ign_rep.component_mode == "none"
    assert base_ign_rep.scope_warnings == ()
    assert _concept_by_name(base_ign_rep, "LedgerItem").spine_score == item_ign.spine_score

    # Explicit --config outside repo also strips components symmetrically on both sides.
    ext_cfg = tmp_path / "external.toml"
    ext_cfg.write_text(
        'exclude = ["pkg/excluded_dir/*"]\n'
        'components = ["pkg.core.*", "pkg.api.*", "pkg.gone.*"]\n',
        encoding="utf-8",
    )
    rc_check_cfg = main(
        [
            "check",
            str(repo),
            "--min-modules",
            "1",
            "--base",
            "HEAD",
            "--config",
            str(ext_cfg),
            "--ignore-components",
        ]
    )
    assert rc_check_cfg == 0
    cap_check_cfg = capsys.readouterr()
    assert "component pattern" not in cap_check_cfg.err
    assert "PASS" in cap_check_cfg.out

    rc_git_base_cfg = main(
        [
            "analyze",
            str(repo),
            "--min-modules",
            "1",
            "--git-base",
            "HEAD",
            "--config",
            str(ext_cfg),
            "--ignore-components",
        ]
    )
    assert rc_git_base_cfg == 0
    cap_git_base_cfg = capsys.readouterr()
    assert "component pattern" not in cap_git_base_cfg.err
    assert "PASS" in cap_git_base_cfg.out

    # Direct resolve_git_base_report check for explicit --config symmetry.
    base_ext_ign_rep = resolve_git_base_report(
        [repo],
        "HEAD",
        AnalyzeOptions(min_modules=1, config_path=ext_cfg, ignore_components=True),
    )
    assert base_ext_ign_rep.component_mode == "none"
    assert base_ext_ign_rep.scope_warnings == ()
    assert "ExcludedModel" not in {c.canonical_name for c in base_ext_ign_rep.concepts}
    assert _concept_by_name(base_ext_ign_rep, "LedgerItem").spine_score == item_ign.spine_score


def test_report_and_bundle_component_mode_serialization_and_v4_compat() -> None:
    rep_explicit = AnalysisReport(schema_version=REPORT_SCHEMA_VERSION, component_mode="explicit")
    serialized = rep_explicit.to_dict()
    assert serialized["component_mode"] == "explicit"
    assert AnalysisReport.from_json(rep_explicit.to_json()) == rep_explicit

    idx_explicit = json.loads(BundleRenderer().render_files(rep_explicit)["index.json"])
    assert idx_explicit["component_mode"] == "explicit"

    # Legacy codespine-report/v4 JSON without component_mode defaults to "none".
    legacy_dict = dict(serialized)
    legacy_dict.pop("component_mode")
    legacy_report = AnalysisReport.from_dict(legacy_dict)
    assert legacy_report.component_mode == "none"

    for invalid_value in ("guessed", "", 123, None):
        bad_dict = dict(serialized)
        bad_dict["component_mode"] = invalid_value
        with pytest.raises(ValueError):
            AnalysisReport.from_dict(bad_dict)


def test_multi_root_prefix_validation_and_score_concepts_legacy_default(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class SharedDoc:
    doc_id: str
    title: str
""",
        "pkg/b.py": """
from pkg.a import SharedDoc

def render_doc(doc: SharedDoc) -> str:
    return doc.title
""",
    }
    root_alpha = _write_tree(tmp_path / "root_alpha", files)
    root_beta = _write_tree(tmp_path / "root_beta", files)

    _, rep_unprefixed = analyze_paths(
        [root_alpha, root_beta],
        AnalyzeOptions(min_modules=1, config=CodeSpineConfig(components=("pkg.*",))),
    )
    assert rep_unprefixed.component_mode == "none"
    assert rep_unprefixed.scope_warnings == (
        "Configured component pattern 'pkg.*' matched 0 scanned modules.",
    )

    _, rep_prefixed = analyze_paths(
        [root_alpha, root_beta],
        AnalyzeOptions(min_modules=1, config=CodeSpineConfig(components=("root_alpha.pkg.*",))),
    )
    assert rep_prefixed.component_mode == "explicit"
    assert rep_prefixed.scope_warnings == ()

    # Direct score_concepts caller omitting component_mode defaults to "none" with zero bonus.
    mods = assign_component_hierarchy(
        (
            ModuleFacts(
                module_id="pkg.core.models",
                package_id="pkg.core",
                file_path="pkg/core/models.py",
                language="python",
                types=(
                    TypeFact(
                        qualified_name="pkg.core.models.Item",
                        name="Item",
                        kind="record",
                        fields=("item_id", "amount"),
                        is_private=False,
                        line=1,
                    ),
                ),
            ),
            ModuleFacts(
                module_id="pkg.api.views",
                package_id="pkg.api",
                file_path="pkg/api/views.py",
                language="python",
                imports=(
                    ImportFact(
                        source_module="pkg.core.models",
                        symbol="Item",
                        alias=None,
                        is_private=False,
                        line=1,
                    ),
                ),
                functions=(),
            ),
        ),
        components=("pkg.core.*", "pkg.api.*"),
    )
    facts = CodeFacts(languages=("python",), roots=(".",), modules=mods)
    cfg = CodeSpineConfig(components=("pkg.core.*", "pkg.api.*"))
    clusters = cluster_concepts(facts, config=cfg)
    boundary = analyze_entrypoints_and_config(clusters, facts, config=cfg)
    legacy_scored = score_concepts(clusters, facts, min_modules=1, boundary=boundary, config=cfg)
    explicit_scored = score_concepts(
        clusters,
        facts,
        min_modules=1,
        boundary=boundary,
        config=cfg,
        component_mode="explicit",
    )
    assert legacy_scored.component_mode == "none"
    assert explicit_scored.component_mode == "explicit"
    legacy_item = _concept_by_name(legacy_scored, "Item")
    explicit_item = _concept_by_name(explicit_scored, "Item")
    assert legacy_item.zone != "zombie"
    assert explicit_item.spine_score > legacy_item.spine_score
    assert legacy_item.spine_score == _expected_spine_score(legacy_item.spine_metrics, 0, 0)
    assert explicit_item.spine_score == _expected_spine_score(explicit_item.spine_metrics, 0, 2)


def _init_committed_git_repo(repo: Path, files: dict[str, str]) -> Path:
    _write_tree(repo, files)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "baseline")
    return repo


def test_git_base_aligns_workspace_config_scale_and_preserves_new_suppression(
    tmp_path: Path, capsys
) -> None:
    repo = _init_committed_git_repo(
        tmp_path / "repo_scale",
        {
            "pkg/__init__.py": "",
            "pkg/models.py": """
from dataclasses import dataclass

@dataclass
class Order:
    order_id: str
    symbol: str
    qty: float
""",
            "pkg/shadow.py": """
from dataclasses import dataclass

@dataclass
class OrderShadow:
    order_id: str
    symbol: str
    qty: float
    venue: str
""",
            "pkg/api.py": """
from pkg.models import Order

def accept(order: Order) -> str:
    return order.order_id

def summarize(order: Order) -> float:
    return order.qty

if __name__ == "__main__":
    _ = accept(Order("1", "BTC", 1.0))
""",
            "pkg/legacy.py": """
from dataclasses import dataclass

@dataclass
class LegacyDrop:
    a: str
    b: str
""",
        },
    )

    _, no_cfg_rep = analyze_paths([repo], AnalyzeOptions(min_modules=2, no_config=True))
    no_cfg_order = _concept_by_name(no_cfg_rep, "Order")
    assert no_cfg_order.zone == "local_friction"

    # Add .codespine.toml (zero .py changes) whose components push Order across >= 45 hotspot line.
    (repo / ".codespine.toml").write_text(
        'preset = "default"\n'
        'exclude = ["pkg/legacy.py"]\n'
        'components = ["pkg.models", "pkg.shadow", "pkg.api"]\n',
        encoding="utf-8",
    )
    _, with_cfg_rep = analyze_paths([repo], AnalyzeOptions(min_modules=2))
    assert _concept_by_name(with_cfg_rep, "Order").zone == "refactor_hotspot"

    capsys.readouterr()
    diff_json = tmp_path / "diff_clean.json"
    rc = main(["check", str(repo), "--base", "main", "--diff-json", str(diff_json)])
    out = capsys.readouterr().out
    assert rc == 0, out
    diff_data = json.loads(diff_json.read_text(encoding="utf-8"))
    assert diff_data["failed_rules"] == []
    assert diff_data["zone_transitions"] == []
    assert diff_data["new_suppressions"] == []

    # Adding [[suppress]] in workspace must keep baseline unsuppressed so audit still triggers.
    (repo / ".codespine.toml").write_text(
        'preset = "default"\n'
        'exclude = ["pkg/legacy.py"]\n'
        'components = ["pkg.models", "pkg.shadow", "pkg.api"]\n\n'
        "[[suppress]]\n"
        'concept = "Order"\n'
        'tags = ["PARALLEL_SHADOWS"]\n'
        'reason = "tracked cleanup"\n',
        encoding="utf-8",
    )
    diff_sup_json = tmp_path / "diff_sup.json"
    rc_sup = main(["check", str(repo), "--base", "main", "--diff-json", str(diff_sup_json)])
    out_sup = capsys.readouterr().out
    assert rc_sup == 0, out_sup
    sup_data = json.loads(diff_sup_json.read_text(encoding="utf-8"))
    assert len(sup_data["new_suppressions"]) == 1
    assert sup_data["new_suppressions"][0]["canonical_name"] == "Order"
    assert sup_data["new_suppressions"][0]["tag"] == "PARALLEL_SHADOWS"
    assert "## New Suppressions (REVIEW REQUIRED)" in out_sup


def test_git_base_multi_target_new_dir_and_single_pkg_init_anchors(
    tmp_path: Path, capsys
) -> None:
    repo = _init_committed_git_repo(
        tmp_path / "repo_targets",
        {
            "pkg_old/models.py": """
from dataclasses import dataclass

@dataclass
class Trade:
    trade_id: str
    symbol: str
    qty: float
    venue: str
""",
            "pkg_old/shadow.py": """
from dataclasses import dataclass
from pkg_old.models import Trade

@dataclass
class TradeDto:
    trade_id: str
    symbol: str
    qty: float
    venue: str
    tag: str

def use_trade(t: Trade) -> str:
    return t.trade_id
""",
            "src/my_pkg/__init__.py": "",
            "src/my_pkg/models.py": """
from dataclasses import dataclass

@dataclass
class LedgerEntry:
    entry_id: str
    amount: float
""",
            "src/my_pkg/service.py": """
from src.my_pkg.models import LedgerEntry

def post_entry(item: LedgerEntry) -> float:
    return item.amount
""",
        },
    )

    # New peer target directory absent at git baseline must keep pkg_old normalized identically.
    _write_tree(
        repo / "pkg_new",
        {
            "fresh.py": """
from dataclasses import dataclass

@dataclass
class FreshNote:
    note_id: str
    text: str
"""
        },
    )
    capsys.readouterr()
    diff_json = tmp_path / "multi_diff.json"
    rc = main(
        [
            "check",
            str(repo / "pkg_old"),
            str(repo / "pkg_new"),
            "--base",
            "main",
            "--diff-json",
            str(diff_json),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    diff_data = json.loads(diff_json.read_text(encoding="utf-8"))
    assert diff_data["failed_rules"] == []
    assert diff_data["zone_transitions"] == []
    assert diff_data["moved_concepts"] == []
    assert diff_data["new_friction_sites"] == []

    # Single package with __init__.py keeps parent import root anchor (e.g. `src/my_pkg` -> `src`).
    pkg_dir = repo / "src" / "my_pkg"
    base_pkg_rep = resolve_git_base_report([pkg_dir], "main", AnalyzeOptions(min_modules=1))
    _, head_pkg_rep = analyze_paths([pkg_dir], AnalyzeOptions(min_modules=1))
    assert Path(base_pkg_rep.targets[0]).name == "src"
    assert Path(head_pkg_rep.targets[0]).name == "src"
    assert {
        c.concept_id: [sh.file_path for sh in c.shells]
        for c in normalize_report(base_pkg_rep).concepts
    } == {
        c.concept_id: [sh.file_path for sh in c.shells]
        for c in normalize_report(head_pkg_rep).concepts
    }

    single_file_base = resolve_git_base_report(
        [pkg_dir / "models.py"], "main", AnalyzeOptions(min_modules=1)
    )
    assert Path(single_file_base.targets[0]).name == "src"
