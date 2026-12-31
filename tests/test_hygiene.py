"""Focused tests for v0.2.1 Implementation Hygiene, unified debt, and dual-track gating."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from codespine import (
    AnalyzeOptions,
    BundleRenderer,
    DiffMarkdownRenderer,
    HtmlRenderer,
    MarkdownRenderer,
    ShowMarkdownRenderer,
    analyze_paths,
    compare_reports,
)
from codespine.cli import main
from codespine.config import ConfigError, HygieneConfig, load_config, render_init_template
from codespine.ir.diff import DIFF_SCHEMA_VERSION, DiffReport
from codespine.ir.hygiene import (
    CloneGroup,
    CloneSite,
    OversizedFunction,
    compute_hygiene_summary,
)
from codespine.ir.report import REPORT_SCHEMA_VERSION, AnalysisReport


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _make_branched_function(
    name: str,
    *,
    branches_target: int,
    extra_flat_lines: int = 0,
    data_table_lines: int = 0,
    step_salt: int = 0,
) -> str:
    lines = [
        f"def {name}(items: list[int], mode: str) -> int:",
        '    """Multi-line docstring ignored by exec_lines.',
        "    More documentation here.",
        '    """',
        "    total = 0",
    ]
    if data_table_lines > 0:
        lines.append("    LOOKUP = {")
        for idx in range(data_table_lines):
            lines.append(f'        "k_{idx}": {idx},')
        lines.append("    }")
        lines.append("    total += len(LOOKUP)")
    for idx in range(max(0, branches_target - 1)):
        lines.append(f"    if len(items) > {idx + step_salt}:")
        lines.append(f"        total += items[0] + {idx + step_salt}")
    for idx in range(extra_flat_lines):
        lines.append(f"    total += {idx + 1 + step_salt}")
    lines.append("    return total")
    return "\n".join(lines) + "\n"


def _make_clone_body(
    name: str,
    var_prefix: str,
    *,
    stmt_count: int,
    literal_tag: str = '"fixed_tag"',
) -> str:
    lines = [
        f"def {name}({var_prefix}_items: list[int], {var_prefix}_scale: int) -> int:",
        '    """Clone helper docstring."""',
        f"    {var_prefix}_acc = 0",
        f"    {var_prefix}_bias = 10",
    ]
    for idx in range(stmt_count):
        lines.append(
            f"    if len({var_prefix}_items) > {idx} and {var_prefix}_scale != {idx + 100}:"
        )
        lines.append(
            f"        {var_prefix}_acc += ({var_prefix}_items[0] + {idx}) * {var_prefix}_scale "
            f"+ len({literal_tag})"
        )
        lines.append(f"    {var_prefix}_bias += {idx + 1}")
    lines.append(f"    return {var_prefix}_acc + {var_prefix}_bias")
    return "\n".join(lines) + "\n"


def test_strict_exact_function_clones_alpha_rename_literals_and_severity(tmp_path: Path) -> None:
    hard_a = _make_clone_body("compute_alpha", "alpha", stmt_count=6)
    hard_b = _make_clone_body("compute_beta", "beta", stmt_count=6)

    # 12 exec lines (< 15 exact_clone_gate_lines) -> advisory exact_function clone
    adv_a = "\n".join(
        [
            "def norm_item_a(records: list[str], prefix: str) -> list[str]:",
            "    out_a = []",
            "    for rec_a in records:",
            "        clean_a = rec_a.strip()",
            "        if not clean_a:",
            "            continue",
            '        if clean_a.startswith("x_"):',
            '            out_a.append(prefix + ":" + clean_a)',
            "        else:",
            '            out_a.append(prefix + "=" + clean_a)',
            "    out_a.sort()",
            "    out_a.reverse()",
            "    return out_a",
        ]
    )
    adv_b = "\n".join(
        [
            "def norm_item_b(items: list[str], label: str) -> list[str]:",
            "    out_b = []",
            "    for row_b in items:",
            "        val_b = row_b.strip()",
            "        if not val_b:",
            "            continue",
            '        if val_b.startswith("x_"):',
            '            out_b.append(label + ":" + val_b)',
            "        else:",
            '            out_b.append(label + "=" + val_b)',
            "    out_b.sort()",
            "    out_b.reverse()",
            "    return out_b",
        ]
    )
    # Different literal -> must NOT merge into exact_function, goes to structural_function
    struct_c = adv_b.replace('"x_"', '"y_"').replace("norm_item_b", "norm_item_c")

    # Same-file duplicate must NOT trigger cross-file clone
    same_file = hard_a + "\n" + hard_a.replace("compute_alpha", "compute_alpha_dup")

    repo = _write_tree(
        tmp_path / "repo",
        {
            "pkg/__init__.py": "",
            "pkg/mod_a.py": same_file + "\n" + adv_a + "\n",
            "pkg/mod_b.py": hard_b + "\n" + adv_b + "\n",
            "pkg/mod_c.py": struct_c + "\n",
        },
    )

    _, report = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    clones = report.hygiene.clones
    exact_fns = [g for g in clones if g.kind == "exact_function"]
    assert any(
        g.severity == "hard"
        and g.exec_lines >= 15
        and {s.symbol for s in g.sites}
        == {"compute_alpha", "compute_alpha_dup", "compute_beta"}
        for g in exact_fns
    )
    assert any(
        g.severity == "advisory"
        and 10 <= g.exec_lines < 15
        and {s.symbol for s in g.sites} == {"norm_item_a", "norm_item_b"}
        for g in exact_fns
    )
    assert any(
        g.kind == "structural_function"
        and g.severity == "advisory"
        and {s.symbol for s in g.sites} == {"norm_item_a", "norm_item_b", "norm_item_c"}
        for g in clones
    )

    # Same-file-only duplicate detects exact_function by default and hides when disabled
    single_repo = _write_tree(
        tmp_path / "single_repo",
        {"only.py": same_file},
    )
    _, single_rep = analyze_paths([single_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_function"
        and g.severity == "hard"
        and {s.symbol for s in g.sites} == {"compute_alpha", "compute_alpha_dup"}
        for g in single_rep.hygiene.clones
    )
    (single_repo / ".codespine.toml").write_text(
        "[hygiene]\ninclude_intra_file = false\n", encoding="utf-8"
    )
    _, single_rep_disabled = analyze_paths([single_repo], AnalyzeOptions(min_modules=1))
    assert single_rep_disabled.hygiene.clones == ()


def test_exact_block_containment_pruning_and_sliding_window_merging(tmp_path: Path) -> None:
    # 1. Larger exact_function clone with nested compound block must NOT emit inner exact_block
    fn_with_if = "\n".join(
        [
            "def process_batch(rows: list[int], flag: bool) -> int:",
            "    total = 0",
            "    if flag:",
            "        for idx, val in enumerate(rows):",
            "            step = val * 2 + idx",
            "            if step > 10:",
            "                total += step + 1",
            "            elif step > 5:",
            "                total += step + 2",
            "            elif step > 1:",
            "                total += step + 3",
            "            else:",
            "                total += 1",
            "            total += idx",
            "            total -= 1",
            "    return total",
        ]
    )

    # 2. Two distinct outer functions sharing a 9-statement top-level block (18 lines)
    # Every 6-statement sliding window has 12 exec_lines (>= min_block_lines) and merges into 18L.
    shared_stmts = "\n".join(
        [
            f"    if len(items) > {idx}:\n        acc += len(items) * {idx + 2} + {idx + 1}"
            for idx in range(9)
        ]
    )
    outer_a = (
        "def pipeline_a(items: list[int]) -> int:\n"
        "    prefix_a = 100\n"
        "    prefix_a += 200\n"
        "    prefix_a += 300\n"
        "    prefix_a += 400\n"
        "    prefix_a += 500\n"
        "    acc = 0\n"
        f"{shared_stmts}\n"
        "    return acc + prefix_a\n"
    )
    outer_b = (
        "def pipeline_b(items: list[int]) -> int:\n"
        "    suffix_b = 500\n"
        "    suffix_b += 600\n"
        "    suffix_b += 700\n"
        "    suffix_b += 800\n"
        "    suffix_b += 900\n"
        "    score = 0\n"
        f"{shared_stmts.replace('acc', 'score')}\n"
        "    return score - suffix_b\n"
    )

    repo = _write_tree(
        tmp_path / "blocks_repo",
        {
            "pkg/__init__.py": "",
            "pkg/one.py": fn_with_if + "\n\n" + outer_a,
            "pkg/two.py": fn_with_if.replace("process_batch", "process_batch_copy")
            + "\n\n"
            + outer_b,
        },
    )

    _, report = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    exact_fn_groups = [g for g in report.hygiene.clones if g.kind == "exact_function"]
    exact_blk_groups = [g for g in report.hygiene.clones if g.kind == "exact_block"]

    assert len(exact_fn_groups) == 1
    assert {s.symbol for s in exact_fn_groups[0].sites} == {"process_batch", "process_batch_copy"}
    # Containment pruning suppresses nested compound block inside exact_function clone
    assert not any(
        any(s.symbol in {"process_batch", "process_batch_copy"} for s in g.sites)
        for g in exact_blk_groups
    )

    # Overlapping 6-statement sliding windows merge into a SINGLE exact_block group spanning >= 15L
    pipe_blocks = [
        g for g in exact_blk_groups if {s.symbol for s in g.sites} == {"pipeline_a", "pipeline_b"}
    ]
    assert len(pipe_blocks) == 1
    assert pipe_blocks[0].severity == "hard"
    assert pipe_blocks[0].exec_lines >= 15


def test_near_clone_shingle_jaccard_and_high_freq_bucket_skip(tmp_path: Path) -> None:
    near_a = _make_clone_body("near_worker_a", "wa", stmt_count=6)
    # Tweak one statement so strict/loose hashes differ while Jaccard >= 0.78
    near_b = _make_clone_body("near_worker_b", "wb", stmt_count=6).replace(
        "wb_bias += 5", "wb_bias += 5\n    wb_bias *= 1"
    )
    # Add 27 boilerplate modules sharing the same 15-line core loop (shingle bucket 27 > 25)
    # plus unique per-module attributes so pairs exceed 0.78 Jaccard without bucket skip.
    files: dict[str, str] = {
        "pkg/__init__.py": "",
        "pkg/a.py": near_a,
        "pkg/b.py": near_b,
    }
    shared_core = "\n".join(
        [
            "    total = 0",
            "    for step in rows:",
            "        if step > 10:",
            "            total += step * 2",
            "        elif step > 5:",
            "            total += step + 3",
            "        else:",
            "            total -= 1",
            "    if total > 100:",
            "        total += 17",
            "    elif total > 50:",
            "        total += 9",
            "    else:",
            "        total += 1",
        ]
    )
    for idx in range(27):
        files[f"pkg/mod_{idx:02d}.py"] = (
            f"def template_{idx:02d}(rows: list[int], obj: object) -> int:\n"
            f"{shared_core}\n"
            f"    extra = getattr(obj, 'attr_{idx:02d}', 0) + obj.slot_{idx:02d}\n"
            f"    return total + extra\n"
        )
    repo = _write_tree(tmp_path / "near_repo", files)
    _, report = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    near_groups = [g for g in report.hygiene.clones if g.kind == "near_function"]
    assert len(near_groups) == 1
    assert {s.symbol for s in near_groups[0].sites} == {"near_worker_a", "near_worker_b"}
    assert near_groups[0].severity == "advisory"
    assert near_groups[0].similarity >= 0.78


def test_oversized_functions_data_tables_elif_depth_and_flat_builders(tmp_path: Path) -> None:
    flat_350 = _make_branched_function("flat_builder", branches_target=1, extra_flat_lines=350)
    flat_520 = _make_branched_function("huge_flat_builder", branches_target=1, extra_flat_lines=520)
    data_table_fn = _make_branched_function(
        "table_loader", branches_target=16, extra_flat_lines=100, data_table_lines=220
    )
    advisory_complex = _make_branched_function(
        "mid_complex_fn", branches_target=16, extra_flat_lines=280
    )
    hard_complex = _make_branched_function(
        "god_complex_fn", branches_target=18, extra_flat_lines=480
    )

    # Check elif-flat depth behavior directly
    elif_lines = ["def elif_chain(x: int) -> int:", "    if x == 0:", "        return 0"]
    for idx in range(1, 20):
        elif_lines.append(f"    elif x == {idx}:")
        elif_lines.append(f"        return {idx}")
    for idx in range(280):
        elif_lines.append(f"    val_{idx} = {idx}")
    elif_lines.append("    return x")
    elif_fn = "\n".join(elif_lines) + "\n"

    repo = _write_tree(
        tmp_path / "oversized_repo",
        {
            "pkg/__init__.py": "",
            "pkg/builders.py": flat_350 + "\n" + flat_520 + "\n" + data_table_fn,
            "pkg/complex.py": advisory_complex + "\n" + hard_complex + "\n" + elif_fn,
        },
    )

    _, report = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    by_name = {fn.qualname: fn for fn in report.hygiene.oversized_functions}

    # Flat 350L builder (branches=1) is NOT flagged under 300L rule; 220-line pure data table is
    # excluded from non_data_lines so table_loader (~140 non_data_lines) is also NOT flagged.
    assert "flat_builder" not in by_name
    assert "table_loader" not in by_name

    # Flat 520L builder is advisory only (not hard)
    assert by_name["huge_flat_builder"].severity == "advisory"
    assert by_name["huge_flat_builder"].branches == 1

    # 300+ non-data lines with >= 15 branches -> advisory
    assert by_name["mid_complex_fn"].severity == "advisory"
    assert by_name["mid_complex_fn"].branches >= 15

    # >= 500 non-data lines with >= 15 branches -> hard
    assert by_name["god_complex_fn"].severity == "hard"
    assert by_name["god_complex_fn"].non_data_lines >= 500
    assert by_name["god_complex_fn"].branches >= 15

    # elif chain does NOT stack nesting depth
    assert by_name["elif_chain"].max_depth == 1
    assert by_name["elif_chain"].branches >= 20
    assert by_name["elif_chain"].severity == "advisory"


def test_hygiene_debt_formula_and_representation_debt_isolation(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/models.py": (
            "from dataclasses import dataclass\n\n"
            "@dataclass\nclass Account:\n    account_id: str\n    balance: float\n"
        ),
        "pkg/use_a.py": (
            "from pkg.models import Account\n\n"
            "def read_a(acc: Account) -> float:\n    return acc.balance\n"
        ),
        "pkg/use_b.py": (
            "from pkg.models import Account\n\n"
            "def read_b(acc: Account) -> str:\n    return acc.account_id\n"
        ),
    }
    clean_repo = _write_tree(tmp_path / "clean", files)
    _, clean_rep = analyze_paths([clean_repo], AnalyzeOptions(min_modules=1))

    dirty_files = {
        **files,
        "pkg/use_a.py": (
            files["pkg/use_a.py"] + "\n" + _make_clone_body("dup_a", "da", stmt_count=6)
        ),
        "pkg/use_b.py": (
            files["pkg/use_b.py"] + "\n" + _make_clone_body("dup_b", "db", stmt_count=6)
        ),
    }
    dirty_repo = _write_tree(tmp_path / "dirty", dirty_files)
    _, dirty_rep = analyze_paths([dirty_repo], AnalyzeOptions(min_modules=1))

    assert clean_rep.health is not None and dirty_rep.health is not None
    assert dirty_rep.health.representation_debt == clean_rep.health.representation_debt
    assert dirty_rep.health.debt_per_module == clean_rep.health.debt_per_module
    assert dirty_rep.health.hygiene_debt > 0.0
    assert dirty_rep.health.total_debt == round(
        dirty_rep.health.representation_debt + dirty_rep.health.hygiene_debt, 2
    )

    # Exact formula check via compute_hygiene_summary
    summary = compute_hygiene_summary(
        (
            CloneGroup(
                group_id="exact_function:1",
                kind="exact_function",
                severity="hard",
                exec_lines=20,
                ast_nodes=60,
                similarity=1.0,
                sites=(
                    CloneSite("a.py", "a", "f1", 1, 20, 20),
                    CloneSite("b.py", "b", "f2", 1, 20, 20),
                    CloneSite("c.py", "c", "f3", 1, 20, 20),
                ),
            ),
            CloneGroup(
                group_id="near_function:2",
                kind="near_function",
                severity="advisory",
                exec_lines=15,
                ast_nodes=60,
                similarity=0.80,
                sites=(
                    CloneSite("a.py", "a", "n1", 30, 45, 15),
                    CloneSite("b.py", "b", "n2", 30, 45, 15),
                ),
            ),
        ),
        (
            OversizedFunction(
                function_id="a:god",
                file_path="a.py",
                module_id="a",
                qualname="god",
                line=50,
                end_line=600,
                raw_lines=551,
                exec_lines=550,
                non_data_lines=550,
                branches=25,
                max_depth=4,
                severity="hard",
            ),
        ),
    )
    # 2*20*0.25 + 1*15*0.10 + (550-250)*0.05 + (25-15)*0.20 = 10.0 + 1.5 + 15.0 + 2.0 = 28.5
    assert summary.hygiene_debt == 28.5
    assert summary.exact_clone_count == 1
    assert summary.structural_clone_count == 1
    assert summary.oversized_function_count == 1
    assert summary.severe_oversized_count == 1


def test_incremental_hygiene_diff_thresholds_and_recommended_gate(tmp_path: Path) -> None:
    base_clone_a = _make_clone_body("legacy_clone_a", "lca", stmt_count=6)
    base_clone_b = _make_clone_body("legacy_clone_b", "lcb", stmt_count=6)
    base_god = _make_branched_function("legacy_god", branches_target=16, extra_flat_lines=500)

    base_repo = _write_tree(
        tmp_path / "base",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": base_clone_a + "\n" + base_god,
            "pkg/b.py": base_clone_b,
        },
    )
    _, base_rep = analyze_paths([base_repo], AnalyzeOptions(min_modules=1))
    assert base_rep.hygiene.summary.exact_clone_count >= 1
    assert base_rep.hygiene.summary.severe_oversized_count == 1

    # 1. Head with +29 lines on legacy_god (< 30 growth_delta_lines) & unchanged clone -> PASS
    head_29_repo = _write_tree(
        tmp_path / "head_29",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": base_clone_a
            + "\n"
            + _make_branched_function("legacy_god", branches_target=16, extra_flat_lines=529),
            "pkg/b.py": base_clone_b,
        },
    )
    _, head_29_rep = analyze_paths([head_29_repo], AnalyzeOptions(min_modules=1))
    diff_29 = compare_reports(base_rep, head_29_rep, fail_on="recommended")
    assert diff_29.gate_passed is True
    assert diff_29.hygiene_diff.new_clones == ()
    assert diff_29.hygiene_diff.worsened_clones == ()
    assert diff_29.hygiene_diff.worsened_oversized == ()

    # 2. Head with +30 lines on legacy_god -> triggers worsened_oversized & new-oversized-func!
    head_30_repo = _write_tree(
        tmp_path / "head_30",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": base_clone_a
            + "\n"
            + _make_branched_function("legacy_god", branches_target=16, extra_flat_lines=530),
            "pkg/b.py": base_clone_b,
        },
    )
    _, head_30_rep = analyze_paths([head_30_repo], AnalyzeOptions(min_modules=1))
    diff_30 = compare_reports(base_rep, head_30_rep, fail_on="recommended")
    assert diff_30.gate_passed is False
    assert diff_30.failed_rules == ("new-oversized-func",)
    assert len(diff_30.hygiene_diff.worsened_oversized) == 1
    assert diff_30.hygiene_diff.worsened_oversized[0].line_delta == 30

    # 3. Adding a 3rd copy of legacy_clone_a in pkg/c.py -> worsened_clones with existing_sites
    head_copy_repo = _write_tree(
        tmp_path / "head_copy",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": base_clone_a + "\n" + base_god,
            "pkg/b.py": base_clone_b,
            "pkg/c.py": _make_clone_body("legacy_clone_c", "lcc", stmt_count=6),
        },
    )
    _, head_copy_rep = analyze_paths([head_copy_repo], AnalyzeOptions(min_modules=1))
    diff_copy = compare_reports(base_rep, head_copy_rep, fail_on="recommended")
    assert diff_copy.gate_passed is False
    assert diff_copy.failed_rules == ("new-exact-clone",)
    assert len(diff_copy.hygiene_diff.worsened_clones) == 1
    w_clone = diff_copy.hygiene_diff.worsened_clones[0]
    assert {s.file_path for s in w_clone.new_sites} == {"pkg/c.py"}
    assert {s.file_path for s in w_clone.existing_sites} == {"pkg/a.py", "pkg/b.py"}

    md_fail = DiffMarkdownRenderer().render(diff_copy)
    assert "## Hygiene Findings" in md_fail
    assert "reuse existing at" in md_fail
    assert "pkg/a.py" in md_fail

    # 4. Advisory-only addition stays non-blocking (exit 0 / gate_passed=True)
    head_adv_repo = _write_tree(
        tmp_path / "head_adv",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": base_clone_a
            + "\n"
            + base_god
            + "\n"
            + _make_branched_function(
                "new_mid_fn", branches_target=16, extra_flat_lines=300, step_salt=5000
            ),
            "pkg/b.py": base_clone_b,
        },
    )
    _, head_adv_rep = analyze_paths([head_adv_repo], AnalyzeOptions(min_modules=1))
    diff_adv = compare_reports(base_rep, head_adv_rep, fail_on="recommended")
    assert diff_adv.gate_passed is True
    md_adv = DiffMarkdownRenderer().render(diff_adv)
    assert "## Review Advisories (non-blocking)" in md_adv
    assert "new_mid_fn" in md_adv

    # 5. Resolved clone & slimmed oversized function in Other Changes
    head_clean_repo = _write_tree(
        tmp_path / "head_clean",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _make_branched_function(
                "legacy_god", branches_target=16, extra_flat_lines=460
            ),
            "pkg/b.py": "def ok() -> int:\n    return 1\n",
        },
    )
    _, head_clean_rep = analyze_paths([head_clean_repo], AnalyzeOptions(min_modules=1))
    diff_clean = compare_reports(base_rep, head_clean_rep, fail_on="recommended")
    assert diff_clean.gate_passed is True
    assert diff_clean.hygiene_diff.resolved_clone_count >= 1
    assert len(diff_clean.hygiene_diff.improved_oversized) == 1

    # Lossless JSON roundtrip for v5 AnalysisReport and v2 DiffReport
    assert head_copy_rep.schema_version == REPORT_SCHEMA_VERSION == "codespine-report/v5"
    assert diff_copy.schema_version == DIFF_SCHEMA_VERSION == "codespine-diff/v2"
    assert AnalysisReport.from_json(head_copy_rep.to_json()) == head_copy_rep
    assert DiffReport.from_json(diff_copy.to_json()) == diff_copy


def test_hygiene_config_validation_exclude_and_renderers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _write_tree(
        tmp_path / "cfg_repo",
        {
            ".codespine.toml": """
[hygiene]
enabled = true
exclude = ["pkg/frozen/**"]
min_clone_lines = 10
exact_clone_gate_lines = 15
""",
            "pkg/__init__.py": "",
            "pkg/a.py": _make_clone_body("live_a", "la", stmt_count=6),
            "pkg/frozen/__init__.py": "",
            "pkg/frozen/b.py": _make_clone_body("frozen_b", "fb", stmt_count=6),
        },
    )
    cfg = load_config([repo])
    assert isinstance(cfg.hygiene, HygieneConfig)
    assert cfg.hygiene.exclude == ("pkg/frozen/**",)
    _, rep_excl = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    assert rep_excl.hygiene.clones == ()

    # Invalid [hygiene] keys/values raise ConfigError (including bool-as-int/float traps)
    bad_toml_cases = [
        "[hygiene]\nunknown_opt = 1\n",
        '[hygiene]\nenabled = "yes"\n',
        "[hygiene]\nmin_clone_lines = 0\n",
        "[hygiene]\nmin_clone_lines = true\n",
        "[hygiene]\nexact_clone_gate_lines = false\n",
        "[hygiene]\nnear_clone_similarity = 1.5\n",
        "[hygiene]\nnear_clone_similarity = 0.0\n",
        "[hygiene]\nnear_clone_similarity = true\n",
        '[hygiene]\nexclude = "not_a_list"\n',
        '[hygiene]\ninclude_intra_file = "yes"\n',
        "[hygiene]\ninclude_intra_file = 1\n",
    ]
    for bad in bad_toml_cases:
        (repo / ".codespine.toml").write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config([repo])

    # [hygiene] enabled = false suppresses hygiene findings completely
    (repo / ".codespine.toml").write_text("[hygiene]\nenabled = false\n", encoding="utf-8")
    _, rep_disabled = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    assert rep_disabled.hygiene.clones == ()
    assert rep_disabled.hygiene.oversized_functions == ()
    assert rep_disabled.health.hygiene_debt == 0.0

    # Valid report with findings renders cleanly across Show, Markdown, Bundle, and Html
    (repo / ".codespine.toml").write_text("[hygiene]\nenabled = true\n", encoding="utf-8")
    _, rep_full = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    assert len(rep_full.hygiene.clones) == 1
    assert rep_full.hygiene.summary.hygiene_debt > 0.0

    show_md = ShowMarkdownRenderer().render(rep_full)
    assert "Hygiene Summary" in show_md
    assert "hygiene_debt=" in show_md
    show_json = json.loads(ShowMarkdownRenderer().render_json(rep_full))
    assert show_json["hygiene"]["summary"]["exact_clone_count"] == 1

    md_text = MarkdownRenderer().render(rep_full)
    assert "## Implementation Hygiene" in md_text
    assert "| Hygiene Debt |" in md_text
    assert "| Total Debt |" in md_text

    bundle_files = BundleRenderer().render_files(rep_full)
    idx = json.loads(bundle_files["index.json"])
    assert idx["hygiene_summary"]["exact_clone_count"] == 1
    assert len(idx["hygiene_clones"]) == 1

    html_text = HtmlRenderer().render(rep_full)
    assert "data-tab='hygiene'" in html_text
    assert "hyg " in html_text
    if shutil.which("node"):
        m_data = re.search(
            r'<script id="codespine-data" type="application/json">(.*?)</script>',
            html_text,
            re.DOTALL,
        )
        m_script = re.search(r"<script>(.*)</script>\s*</body>", html_text, re.DOTALL)
        assert m_data is not None and m_script is not None
        js_harness = "\n".join(
            [
                "const vm = require('vm');",
                "const els = new Map();",
                "const mk = id => { const a = {}, l = {}; return {",
                "  id, style: {setProperty(){}}, innerHTML: '', textContent: '', value: '',",
                "  classList: {add(){}, remove(){}, toggle(){return false;},",
                "    contains(){return false;}},",
                "  setAttribute(k,v){a[k]=String(v);}, getAttribute(k){return a[k]??null;},",
                "  addEventListener(e,fn){(l[e] ||= []).push(fn);},",
                "  trigger(e,p){(l[e]||[]).forEach(fn=>fn(p||{}));},",
                "  querySelectorAll(){return [];}, querySelector(){return null;},",
                "  getBoundingClientRect(){return {width:800,height:600,left:0,top:0};},",
                "};};",
                "const getEl = id => (els.has(id) || els.set(id, mk(id)), els.get(id));",
                f"getEl('codespine-data').textContent = {json.dumps(m_data.group(1))};",
                "const tabs = ['concepts','entrypoints','config','zombies','hygiene'].map(",
                "  t => { const b = mk('tab-'+t); b.setAttribute('data-tab', t); return b; }",
                ");",
                "const docEl = mk('html'); docEl.setAttribute('data-theme', 'dark');",
                "const document = { documentElement: docEl, getElementById: getEl,",
                "  querySelectorAll: s => s === '[data-tab]' ? tabs : [],",
                "  addEventListener(){} };",
                f"vm.runInNewContext({json.dumps(m_script.group(1))}, "
                "{document, window: {addEventListener(){}}, Math, Number, String, "
                "Set, Map, Array, Object, JSON});",
                "tabs.find(b => b.getAttribute('data-tab') === 'hygiene').trigger('click');",
                "console.log(JSON.stringify({panel: getEl('tab-panel').innerHTML, "
                "detail: getEl('detail').innerHTML, label: tabs[4].textContent}));",
            ]
        )
        proc = subprocess.run(["node", "-e", js_harness], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        vm_out = json.loads(proc.stdout)
        assert vm_out["label"] == "Hygiene (1)"
        assert "exact_function" in vm_out["panel"]
        assert "Clone Sites (2)" in vm_out["detail"]
        assert "pkg/a.py" in vm_out["detail"]

    # End-to-end `codespine check` exit 1 on hard clone, exit 0 on advisory clone
    git_repo = tmp_path / "git_hygiene"
    _write_tree(
        git_repo,
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _make_clone_body("base_helper", "bh", stmt_count=6),
            "pkg/b.py": "def ok() -> int:\n    return 1\n",
        },
    )
    _git(git_repo, "init", "-b", "main")
    _git(git_repo, "config", "user.name", "Test User")
    _git(git_repo, "config", "user.email", "test@example.com")
    _git(git_repo, "add", ".")
    _git(git_repo, "commit", "-m", "Baseline")

    # Advisory 11-line exact clone -> exit 0 with Review Advisories
    adv_helper_a = "\n".join(
        [
            "def small_a(items: list[str], tag: str) -> list[str]:",
            "    out = []",
            "    for x in items:",
            "        s = x.strip()",
            "        if not s:",
            "            continue",
            '        if s.startswith("k_"):',
            '            out.append(tag + ":" + s)',
            "        else:",
            '            out.append(tag + "=" + s)',
            "    return out",
        ]
    )
    (git_repo / "pkg" / "a.py").write_text(
        _make_clone_body("base_helper", "bh", stmt_count=6) + "\n" + adv_helper_a + "\n",
        encoding="utf-8",
    )
    (git_repo / "pkg" / "b.py").write_text(
        adv_helper_a.replace("small_a", "small_b").replace("items", "rows") + "\n",
        encoding="utf-8",
    )
    assert main(["check", str(git_repo), "--base", "main"]) == 0
    adv_out = capsys.readouterr().out
    assert "PASS |" in adv_out
    assert "## Review Advisories (non-blocking)" in adv_out

    # Hard 15+ line exact clone -> exit 1 with Hygiene Findings
    (git_repo / "pkg" / "b.py").write_text(
        _make_clone_body("copied_helper", "ch", stmt_count=6),
        encoding="utf-8",
    )
    assert main(["check", str(git_repo), "--base", "main"]) == 1
    fail_out = capsys.readouterr().out
    assert "FAIL |" in fail_out
    assert "`new-exact-clone`" in fail_out
    assert "## Hygiene Findings" in fail_out


def test_ast_normalization_scope_branch_boundaries_and_include_flags(tmp_path: Path) -> None:
    from codespine.analysis._hygiene_ast import _extract_code_lines
    from codespine.analysis.hygiene import analyze_hygiene
    from codespine.discovery import DiscoveredFile

    clone_src = _make_clone_body("shared_logic", "sl", stmt_count=6)
    repo = _write_tree(
        tmp_path / "filter_repo",
        {
            "pkg/__init__.py": "",
            "pkg/prod.py": clone_src,
            # Must be excluded even if AnalyzeOptions(include_tests=True, include_generated=True)
            "pkg/test_helper.py": clone_src.replace("shared_logic", "t_logic"),
            "pkg/helper_test.py": clone_src.replace("shared_logic", "ht_logic"),
            "pkg/conftest.py": clone_src.replace("shared_logic", "c_logic"),
            "pkg/gen_pb2.py": clone_src.replace("shared_logic", "pb_logic"),
            "pkg/gen_header.py": "# Auto-generated by tool - DO NOT EDIT\n\n"
            + clone_src.replace("shared_logic", "gh_logic"),
        },
    )
    _, rep_flags = analyze_paths(
        [repo], AnalyzeOptions(min_modules=1, include_tests=True, include_generated=True)
    )
    assert rep_flags.hygiene.clones == ()

    # Global/nonlocal names, attribute names, and keyword arg names must NOT alpha-collapse
    scope_tpl = "\n".join(
        [
            "G_ONE = 1",
            "G_TWO = 2",
            "def {fn}(obj: object, call_fn: object) -> int:",
            "    {gl}",
            "    acc = 0",
            "    for v in range(6):",
            "        acc += call_fn({kw}=v) + obj.{attr} + {gref}",
            "        acc += v * 2",
            "        acc += v * 3",
            "        acc += v * 4",
            "        acc += v * 5",
            "        acc += v * 6",
            "        acc += v * 7",
            "    return acc",
        ]
    )
    scope_repo = _write_tree(
        tmp_path / "scope_repo",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": scope_tpl.format(
                fn="fa", gl="global G_ONE", kw="mode", attr="alpha", gref="G_ONE"
            ),
            # Exact match except local var renamed (`acc` -> `total`) -> MUST match pkg/a.py
            "pkg/a_copy.py": scope_tpl.format(
                fn="fa_copy", gl="global G_ONE", kw="mode", attr="alpha", gref="G_ONE"
            ).replace("acc", "total"),
            "pkg/b_global.py": scope_tpl.format(
                fn="fb", gl="global G_TWO", kw="mode", attr="alpha", gref="G_TWO"
            ),
            "pkg/c_kw.py": scope_tpl.format(
                fn="fc", gl="global G_ONE", kw="kind", attr="alpha", gref="G_ONE"
            ),
            "pkg/d_attr.py": scope_tpl.format(
                fn="fd", gl="global G_ONE", kw="mode", attr="beta", gref="G_ONE"
            ),
        },
    )
    _, rep_scope = analyze_paths([scope_repo], AnalyzeOptions(min_modules=1))
    scope_exact = [g for g in rep_scope.hygiene.clones if g.kind == "exact_function"]
    assert len(scope_exact) == 1
    assert {s.symbol for s in scope_exact[0].sites} == {"fa", "fa_copy"}

    # Default parameter literals differ -> structural_function catches via normalized defaults
    def_tpl = (
        "def {fn}(items: list[int], scale: int = {dflt}) -> int:\n"
        + "\n".join([f"    total_{k} = len(items) * {k}" for k in range(1, 12)])
        + "\n    return scale + total_1 + total_11\n"
    )
    def_repo = _write_tree(
        tmp_path / "default_repo",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": def_tpl.format(fn="df_a", dflt=10),
            "pkg/b.py": def_tpl.format(fn="df_b", dflt=20),
        },
    )
    _, rep_def = analyze_paths([def_repo], AnalyzeOptions(min_modules=1))
    struct_clones = [g for g in rep_def.hygiene.clones if g.kind == "structural_function"]
    assert len(struct_clones) == 1
    assert struct_clones[0].severity == "advisory"

    # Branches count (IfExp, BoolOp, Try/ExceptHandler, Match/case, comprehension) without
    # penetrating nested def / class / lambda; multiline f-string span via _extract_code_lines.
    branch_file = tmp_path / "branch_mod.py"
    branch_src = "\n".join(
        [
            "def complex_outer(xs: list[int], tag: object) -> int:",
            "    def _nested_ignored(items: list[int]) -> int:",
            "        return sum(1 for x in items if x > 0) if items else 0",
            "    class _InnerClass:",
            "        def meth(self, y: int) -> int:",
            "            return 1 if y > 0 else 2",
            "    fn_val = (lambda z: 1 if (z > 0 and z < 10) else 0)(1)",
            "    val = 1 if xs else 2",
            "    cond = xs and tag and len(xs) > 0",
            "    picked = [x for x in xs if x > 1]",
            "    try:",
            "        ans = len(picked)",
            "    except ValueError:",
            "        ans = 1",
            "    except TypeError:",
            "        ans = 2",
            "    match tag:",
            "        case 1:",
            "            ans += 3",
            "        case _:",
            "            ans += 4",
            '    msg = f"""alpha',
            "beta",
            '{ans}"""',
            "    return fn_val + (1 if cond else 0) + len(msg)",
        ]
    )
    branch_file.write_text(branch_src, encoding="utf-8")
    # Check multiline f-string lines (22..24) are included in code_lines
    code_lines = _extract_code_lines(branch_src)
    assert {22, 23, 24}.issubset(code_lines)
    # 1 base + IfExp(val) + BoolOp(2) + ListComp(1+1) + 2 Except + 2 Match + IfExp(return) = 11
    hyg_rep = analyze_hygiene(
        [
            DiscoveredFile(
                root=tmp_path,
                file_path=branch_file,
                module_id="branch_mod",
                package_id="branch_mod",
                language="python",
            )
        ],
        config=HygieneConfig(advisory_func_lines=5, severe_func_lines=100, min_func_branches=10),
        base_dir=tmp_path,
    )
    outer = [f for f in hyg_rep.oversized_functions if f.qualname == "complex_outer"]
    assert len(outer) == 1
    assert outer[0].branches == 11

    # _split_matched_clone_sites matches unchanged line=50 before new copy at line=5
    base_grp = CloneGroup(
        group_id="exact_block:abcd",
        kind="exact_block",
        severity="hard",
        exec_lines=15,
        ast_nodes=60,
        similarity=1.0,
        sites=(
            CloneSite("pkg/a.py", "pkg.a", "runner", 50, 65, 15),
            CloneSite("pkg/b.py", "pkg.b", "other", 10, 25, 15),
        ),
    )
    head_grp = CloneGroup(
        group_id="exact_block:abcd",
        kind="exact_block",
        severity="hard",
        exec_lines=15,
        ast_nodes=60,
        similarity=1.0,
        sites=(
            CloneSite("pkg/a.py", "pkg.a", "runner", 5, 20, 15),
            CloneSite("pkg/a.py", "pkg.a", "runner", 50, 65, 15),
            CloneSite("pkg/b.py", "pkg.b", "other", 10, 25, 15),
        ),
    )
    from codespine.compare.diff import _split_matched_clone_sites

    new_sites, existing_sites = _split_matched_clone_sites(base_grp, head_grp)
    assert [(s.file_path, s.line) for s in new_sites] == [("pkg/a.py", 5)]
    assert [(s.file_path, s.line) for s in existing_sites] == [("pkg/a.py", 50), ("pkg/b.py", 10)]


def test_hygiene_ast_serializer_no_deepcopy_and_boundaries(tmp_path: Path) -> None:
    import ast

    from codespine.analysis.hygiene import _serialize_normalized

    analysis_dir = Path(__file__).resolve().parents[1] / "src" / "codespine" / "analysis"
    for mod_name in ("hygiene.py", "_hygiene_ast.py"):
        mod_tree = ast.parse((analysis_dir / mod_name).read_text(encoding="utf-8"))
        imported = {
            alias.name
            for node in ast.walk(mod_tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            node.module or ""
            for node in ast.walk(mod_tree)
            if isinstance(node, ast.ImportFrom)
        }
        assert "copy" not in imported
        assert "tokenize" not in imported
        attr_calls = {
            node.attr for node in ast.walk(mod_tree) if isinstance(node, ast.Attribute)
        }
        assert "deepcopy" not in attr_calls
        assert "dump" not in attr_calls
        assert "_AstAlphaNormalizer" not in {
            node.name for node in ast.walk(mod_tree) if isinstance(node, ast.ClassDef)
        }

    def _digest(src: str, locals_set: frozenset[str] = frozenset(), *, strip: bool = False) -> str:
        return _serialize_normalized(ast.parse(src).body, locals_set, strip_literals=strip)[0]

    # Branch body vs orelse slot boundary and try orelse vs finalbody slot boundary
    if_a = "if flag:\n    a = 1\n    b = 2\nelse:\n    c = 3\n"
    if_b = "if flag:\n    a = 1\nelse:\n    b = 2\n    c = 3\n"
    assert _digest(if_a) != _digest(if_b)
    assert _digest(if_a, strip=True) != _digest(if_b, strip=True)

    try_a = "try:\n    x = 1\nexcept RuntimeError:\n    x = 2\nelse:\n    x = 3\n"
    try_b = "try:\n    x = 1\nexcept RuntimeError:\n    x = 2\nfinally:\n    x = 3\n"
    assert _digest(try_a) != _digest(try_b)

    # bool vs int vs float type distinction and Dict key/unpack placement
    assert len({_digest("x = True"), _digest("x = 1"), _digest("x = 1.0")}) == 3
    assert len({_digest("x = True", strip=True), _digest("x = 1", strip=True)}) == 2
    assert _digest("d = {**base, 'k': 1}") != _digest("d = {'k': 1, **base}")

    # Match mapping/as local-variable normalization
    m_a = "match raw:\n    case {'k': item_a, **rest_a}:\n        out_a = item_a + len(rest_a)\n"
    m_b = "match raw:\n    case {'k': item_b, **rest_b}:\n        out_b = item_b + len(rest_b)\n"
    assert _digest(m_a, frozenset({"item_a", "rest_a", "out_a"})) == _digest(
        m_b, frozenset({"item_b", "rest_b", "out_b"})
    )

    # Import / ImportFrom preserve alias names and AST node counts
    imp_os = _serialize_normalized(ast.parse("import os").body, frozenset(), strip_literals=True)
    assert imp_os[1] == 2
    assert "alias" in imp_os[2]
    assert len({
        _digest("import os"), _digest("import sys"), _digest("import os, sys as s")
    }) == 3
    assert len({
        _digest("from pkg import alpha"),
        _digest("from pkg import beta"),
        _digest("from pkg import alpha as a, beta"),
    }) == 3

    # Lambda preserves argument slot separators and kw_defaults None placement
    assert _digest("f = lambda a, /, b: a + b") != _digest("f = lambda a, b: a + b")
    assert _digest("f = lambda *, a, b=1: a + b") != _digest("f = lambda *, a=1, b: a + b")
    assert len({
        _digest("f = lambda a, *b: a"),
        _digest("f = lambda a, **b: a"),
        _digest("f = lambda a, *, b: a"),
    }) == 3

    # PEP 695 TypeAlias and TypeVar/ParamSpec/TypeVarTuple distinction and counts
    import sys

    ta_info = _serialize_normalized(
        ast.parse("type AliasA = int").body, frozenset(), strip_literals=False
    )
    assert ta_info[1] == 5
    assert _digest("type AliasA = list[int]") != _digest("type AliasB = list[int]")
    assert _digest("type _A[T: int] = int") != _digest("type _A[T] = int")
    assert _digest("type _A[**P] = int") != _digest("type _A[*Ts] = int")
    if sys.version_info >= (3, 13):
        assert len({
            _digest("type _A[T: int] = int"),
            _digest("type _A[T = int] = int"),
            _digest("type _A[T] = int"),
        }) == 3
        assert _digest("type _A[**P = [int]] = int") != _digest("type _A[**P] = int")

    # Static annotations are excluded from clone AST digests, while decorators and defaults stay
    assert _digest(
        "def g(x: int, y: Annotated[str, 'doc']) -> bool:\n    return x == 1\n",
        frozenset({"x", "y"}),
    ) == _digest("def g(a, b):\n    return a == 1\n", frozenset({"a", "b"}))
    assert _digest(
        "def g[T: int](x: T) -> T:\n    return x\n", frozenset({"x"})
    ) == _digest("def g(a):\n    return a\n", frozenset({"a"}))
    assert _digest(
        "@route('/a')\ndef g(x):\n    return x\n", frozenset({"x"})
    ) != _digest("@route('/b')\ndef g(x):\n    return x\n", frozenset({"x"}))
    assert _digest(
        "def g(x: int = 1):\n    return x\n", frozenset({"x"})
    ) != _digest("def g(x: int = 2):\n    return x\n", frozenset({"x"}))

    # Functions differing only in imported symbols must not collapse as clones
    imp_body = "\n".join(f"    acc += fn({k}) * {k + 2}" for k in range(1, 13))
    imp_repo = _write_tree(
        tmp_path / "imp_repo",
        {
            "pkg/__init__.py": "",
            "pkg/imp_a.py": (
                f"def use_os(fn: object) -> int:\n    import os\n    from pkg import alpha\n"
                f"    acc = 0\n{imp_body}\n    return acc\n"
            ),
            "pkg/imp_b.py": (
                f"def use_sys(fn: object) -> int:\n    import sys\n    from pkg import beta\n"
                f"    acc = 0\n{imp_body}\n    return acc\n"
            ),
        },
    )
    _, rep_imp = analyze_paths([imp_repo], AnalyzeOptions(min_modules=1))
    assert not [
        g for g in rep_imp.hygiene.clones if g.kind in {"exact_function", "structural_function"}
    ]

    # sync vs async and posonly/kwonly signature discrimination with alpha-renamed match
    body_lines = "\n".join(
        f"    acc = (acc + (alpha + {k}) * 2) ^ (beta + obj.step_{k}(alpha))"
        for k in range(1, 14)
    )
    rename_map = {"acc": "total", "alpha": "x_val", "beta": "y_val"}
    renamed_body = body_lines
    for src_name, dst_name in rename_map.items():
        renamed_body = renamed_body.replace(src_name, dst_name)
    sig_repo = _write_tree(
        tmp_path / "sig_repo",
        {
            "pkg/__init__.py": "",
            "pkg/sync_fn.py": (
                f"def worker(alpha: int, obj: object, beta: int = 1) -> int:\n"
                f"    acc = 0\n{body_lines}\n    return acc\n"
            ),
            "pkg/sync_copy.py": (
                f"def worker_copy(x_val: int, obj: object, y_val: int = 1) -> int:\n"
                f"    total = 0\n{renamed_body}\n    return total\n"
            ),
            "pkg/async_fn.py": (
                f"async def worker_async(alpha: int, obj: object, beta: int = 1) -> int:\n"
                f"    acc = 0\n{body_lines}\n    return acc\n"
            ),
            "pkg/kwonly_fn.py": (
                f"def worker_kwonly(alpha: int, obj: object, *, beta: int = 1) -> int:\n"
                f"    acc = 0\n{body_lines}\n    return acc\n"
            ),
            "pkg/posonly_fn.py": (
                f"def worker_posonly(alpha: int, obj: object, /, beta: int = 1) -> int:\n"
                f"    acc = 0\n{body_lines}\n    return acc\n"
            ),
        },
    )
    _, rep = analyze_paths([sig_repo], AnalyzeOptions(min_modules=1))
    strict_or_struct = [
        g for g in rep.hygiene.clones if g.kind in {"exact_function", "structural_function"}
    ]
    assert [g.kind for g in strict_or_struct] == ["exact_function"]
    assert {s.symbol for s in strict_or_struct[0].sites} == {"worker", "worker_copy"}


def test_hygiene_near_clone_bucket_cap_recall_and_sliding_window(tmp_path: Path) -> None:
    # Shared 9-line prefix across 27+ functions pushes boilerplate shingles past _MAX_SHINGLE_BUCKET
    shared_prefix = "\n".join(
        [
            "    acc = seed + fn.begin(seed)",
            "    acc = (acc * 3 + fn.stage_one(acc)) ^ seed",
            "    acc = (acc * 5 + fn.stage_two(acc)) ^ seed",
            "    acc = (acc * 7 + fn.stage_three(acc)) ^ seed",
            "    acc = (acc * 11 + fn.stage_four(acc)) ^ seed",
            "    acc = (acc * 13 + fn.stage_five(acc)) ^ seed",
            "    acc = (acc * 17 + fn.stage_six(acc)) ^ seed",
            "    acc = (acc * 19 + fn.stage_seven(acc)) ^ seed",
            "    acc = (acc * 23 + fn.stage_eight(acc)) ^ seed",
        ]
    )
    files: dict[str, str] = {"pkg/__init__.py": "", "pkg/fillers/__init__.py": ""}
    for idx in range(28):
        unique_tail = "\n".join(
            f"    acc += fn.filler_{idx}_{row}(acc + {row}) * {idx + row + 2}"
            for row in range(1, 13)
        )
        files[f"pkg/fillers/f_{idx:02d}.py"] = (
            f"def filler_{idx}(seed: int, fn: object) -> int:\n"
            f"{shared_prefix}\n{unique_tail}\n    return acc\n"
        )
    shared_mid = "\n".join(
        f"    acc += fn.shared_mid_{row}(acc, seed + {row}) + (seed * {row})"
        for row in range(1, 11)
    )
    files["pkg/cand_a.py"] = (
        f"def cand_a_fn(seed: int, fn: object) -> int:\n"
        f"{shared_prefix}\n{shared_mid}\n    acc = acc + seed\n    return acc\n"
    )
    files["pkg/cand_b.py"] = (
        f"def cand_b_fn(seed: int, fn: object) -> int:\n"
        f"{shared_prefix}\n{shared_mid}\n    acc = (acc + seed) ^ 3 + 1\n    return acc\n"
    )
    # Much longer function sharing only prefix must be rejected by length-ratio / similarity bound
    long_tail = "\n".join(
        f"    acc += fn.extra_long_{row}(acc, {row}) * {row + 3}" for row in range(1, 36)
    )
    files["pkg/cand_long.py"] = (
        f"def cand_long_fn(seed: int, fn: object) -> int:\n"
        f"{shared_prefix}\n{long_tail}\n    return acc\n"
    )
    near_repo = _write_tree(tmp_path / "near_cap_repo", files)
    _, rep_near = analyze_paths([near_repo], AnalyzeOptions(min_modules=1))
    near_groups = [g for g in rep_near.hygiene.clones if g.kind == "near_function"]
    assert len(near_groups) == 1
    assert {s.symbol for s in near_groups[0].sites} == {"cand_a_fn", "cand_b_fn"}
    assert near_groups[0].similarity >= 0.78

    # Sliding window pre-filtering: merges 8-stmt (16 exec-line) shared slice, skips 6-line windows
    merged_slice = "\n".join(
        f"    total += helper.compute_{k}(\n        item, scale + {k}\n    ) + (scale * {k})"
        for k in range(1, 9)
    )
    prefix_a = "\n".join(f"    total += helper.pre_a_{k}(item)" for k in range(1, 6))
    prefix_b = "\n".join(f"    total += helper.pre_b_{k}(item)" for k in range(1, 6))
    suffix_a = "\n".join(f"    total += helper.post_a_{k}(item)" for k in range(1, 8))
    suffix_b = "\n".join(f"    total += helper.post_b_{k}(item)" for k in range(1, 8))
    short_slice = "\n".join(
        f"    total += helper.short_{k}(item, scale + {k})" for k in range(1, 9)
    )
    win_repo = _write_tree(
        tmp_path / "win_repo",
        {
            "pkg/__init__.py": "",
            "pkg/win_a.py": (
                f"def win_alpha(item: int, scale: int, helper: object) -> int:\n"
                f"    total = 0\n{prefix_a}\n{merged_slice}\n{suffix_a}\n    return total\n"
            ),
            "pkg/win_b.py": (
                f"def win_beta(item: int, scale: int, helper: object) -> int:\n"
                f"    total = 0\n{prefix_b}\n{merged_slice}\n{suffix_b}\n    return total\n"
            ),
            "pkg/short_a.py": (
                f"def short_alpha(item: int, scale: int, helper: object) -> int:\n"
                f"    total = 0\n{prefix_a}\n{short_slice}\n{suffix_a}\n    return total\n"
            ),
            "pkg/short_b.py": (
                f"def short_beta(item: int, scale: int, helper: object) -> int:\n"
                f"    total = 0\n{prefix_b}\n{short_slice}\n{suffix_b}\n    return total\n"
            ),
        },
    )
    _, rep_win = analyze_paths([win_repo], AnalyzeOptions(min_modules=1))
    block_groups = [g for g in rep_win.hygiene.clones if g.kind == "exact_block"]
    assert len(block_groups) == 1
    assert block_groups[0].block_kind == "Window"
    assert block_groups[0].exec_lines == 24
    assert {s.symbol for s in block_groups[0].sites} == {"win_alpha", "win_beta"}

    # _stmt_shape strips nested function docstrings so identical blocks match regardless
    nested_body = "\n".join(
        f"            acc += obj.calc_{k}(val + {k}) * {k + 1}" for k in range(1, 8)
    )
    doc_repo = _write_tree(
        tmp_path / "nested_doc_repo",
        {
            "pkg/__init__.py": "",
            "pkg/doc_a.py": (
                "def outer_a(flag: bool, obj: object) -> int:\n"
                "    acc = obj.init_a()\n    acc += 1\n    acc += 2\n"
                "    if flag:\n        def helper(val: int) -> int:\n"
                '            """Nested doc."""\n'
                f"            acc = val\n{nested_body}\n            return acc\n"
                "        acc += helper(3)\n"
                "    acc += obj.end_a()\n    acc += 4\n    acc += 5\n    acc += 6\n"
                "    return acc\n"
            ),
            "pkg/doc_b.py": (
                "def outer_b(flag: bool, obj: object) -> int:\n"
                "    acc = obj.init_b()\n    acc += 10\n    acc += 20\n"
                "    if flag:\n        def helper(val: int) -> int:\n"
                f"            acc = val\n{nested_body}\n            return acc\n"
                "        acc += helper(3)\n"
                "    acc += obj.end_b()\n    acc += 40\n    acc += 50\n    acc += 60\n"
                "    return acc\n"
            ),
        },
    )
    _, rep_doc = analyze_paths([doc_repo], AnalyzeOptions(min_modules=1))
    assert any(g.kind == "exact_block" and g.block_kind == "If" for g in rep_doc.hygiene.clones)


def test_annotated_multiline_signatures_and_docstring_stubs(tmp_path: Path) -> None:
    from codespine.analysis.hygiene import _extract_file_functions
    from codespine.config import HygieneConfig
    from codespine.discovery import DiscoveredFile

    sig_params = "\n".join(
        f'    param_{idx}: Annotated[str, Doc("Documentation for parameter {idx}.")],'
        for idx in range(1, 525)
    )
    branch_body = "\n".join(
        f"    total += param_{idx} if len(param_{idx}) > {idx} else ''"
        for idx in range(1, 19)
    )
    oversized_sig_src = (
        "def build_endpoint(\n"
        + sig_params
        + "\n) -> str:\n"
        + '    """Long annotated constructor signature with short branchy body."""\n'
        + "    total = ''\n"
        + branch_body
        + "\n    return total\n"
    )

    shared_ann = "\n".join(
        f'    field_{idx}: Annotated[int, Doc("Shared field description {idx}.")] = {idx},'
        for idx in range(1, 65)
    )
    body_a = "\n".join(f"    acc += field_{idx} + {idx}" for idx in range(1, 21))
    body_b = "\n".join(
        f"    out.append(str(field_{idx} * {idx + 5}))" for idx in range(1, 21)
    )

    stub_src = "\n".join(
        [
            "def multi_stub(value: Annotated[int, 'meta']) -> None:",
            '    """Multi-line docstring-only stub.',
            "    Still no executable body statements.",
            '    """',
            "",
            'def single_stub() -> None: """Single-line docstring."""',
            "",
            "def outer_decorated(x: int) -> object:",
            '    """Outer docstring excluded from exec_lines."""',
            "    @wrap_call(x)",
            "    def inner() -> int:",
            "        return x + 1",
            "    return inner",
        ]
    )

    repo = _write_tree(
        tmp_path / "ann_repo",
        {
            "pkg/__init__.py": "",
            "pkg/ctor.py": oversized_sig_src,
            "pkg/stubs.py": stub_src + "\n",
            "pkg/routes_a.py": (
                "def route_a(\n" + shared_ann + "\n) -> int:\n    acc = 0\n"
                + body_a + "\n    return acc\n"
            ),
            "pkg/routes_b.py": (
                "def route_b(\n" + shared_ann + "\n) -> list[str]:\n    out: list[str] = []\n"
                + body_b + "\n    return out\n"
            ),
            "pkg/tiny_a.py": (
                "def tiny_a(\n" + shared_ann + "\n) -> int:\n"
                "    val = field_1 + field_2\n    return val\n"
            ),
            "pkg/tiny_b.py": (
                "def tiny_b(\n" + shared_ann + "\n) -> int:\n"
                "    val = field_1 + field_2\n    return val\n"
            ),
        },
    )

    _, report = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    assert report.hygiene.oversized_functions == ()
    assert report.hygiene.clones == ()

    ctor_item = DiscoveredFile(repo, repo / "pkg" / "ctor.py", "pkg.ctor", "pkg", "python")
    ctor_fns = _extract_file_functions(ctor_item, config=HygieneConfig())
    assert len(ctor_fns) == 1
    assert ctor_fns[0].line == 1
    assert ctor_fns[0].raw_lines > 540
    assert ctor_fns[0].exec_lines == 20
    assert ctor_fns[0].non_data_lines == 20

    stub_item = DiscoveredFile(repo, repo / "pkg" / "stubs.py", "pkg.stubs", "pkg", "python")
    by_name = {f.qualname: f for f in _extract_file_functions(stub_item, config=HygieneConfig())}
    assert by_name["multi_stub"].exec_lines == 0
    assert by_name["multi_stub"].non_data_lines == 0
    assert by_name["multi_stub"].raw_lines == 4
    assert by_name["single_stub"].exec_lines == 0
    assert by_name["outer_decorated"].exec_lines == 4
    assert by_name["outer_decorated.inner"].exec_lines == 1


def test_single_stmt_wrappers_skipped_but_single_compound_blocks_detected(
    tmp_path: Path,
) -> None:
    kw_args = "\n".join(f"        opt_{idx}=opt_{idx}," for idx in range(1, 26))
    wrapper_tpl = (
        "def {name}(self, {params}) -> object:\n"
        '    """Thin single-statement forwarding wrapper."""\n'
        "    return self.router.{verb}(\n"
        + kw_args
        + "\n    )\n"
    )
    params_sig = ", ".join(f"opt_{idx}=None" for idx in range(1, 26))

    single_for_a = "\n".join(
        [
            "def emit_batch_a(items: list[int], sink: list[int], bias: int) -> None:",
            '    """Single compound for statement body."""',
            "    for idx_a, row_a in enumerate(items):",
            "        step_a = row_a + bias + idx_a",
            "        if step_a > 10:",
            "            sink.append(step_a * 2 + 1)",
            "        elif step_a > 5:",
            "            sink.append(step_a * 3 + 2)",
            "        else:",
            "            sink.append(step_a + 3)",
            "        if len(sink) % 2 == 0:",
            "            sink.append(step_a // 2 + idx_a)",
            "        else:",
            "            sink.append(step_a * 4 + idx_a + 4)",
            "        if step_a > 100:",
            "            sink.append(step_a - 50)",
            "        if step_a < 0:",
            "            sink.append(step_a + 50)",
        ]
    )
    single_try_a = "\n".join(
        [
            "def load_safe_a(raw: dict[str, int], key: str, scale: int) -> int:",
            '    """Single compound try statement body."""',
            "    try:",
            "        val_a = raw[key] * scale + 1",
            "        if val_a > 10:",
            "            extra_a = val_a * 2 + 3",
            "        else:",
            "            extra_a = val_a + 4",
            "        return val_a + extra_a + len(raw)",
            "    except KeyError as err_a:",
            "        fallback_a = len(str(err_a)) + scale + 5",
            "        if fallback_a > 8:",
            "            return fallback_a * 2 + 6",
            "        return fallback_a + 7",
            "    except ValueError:",
            "        return scale + 8",
            "    else:",
            "        return scale + 9",
        ]
    )
    single_if_a = "\n".join(
        [
            "def route_branch_a(values: list[int], factor: int) -> int:",
            '    """Single compound if statement body."""',
            "    if len(values) > 3:",
            "        acc_a = values[0] * factor + 11",
            "        bonus_a = values[1] + values[2] + 12",
            "        if acc_a > bonus_a:",
            "            return acc_a + bonus_a + 13",
            "        return acc_a * 2 + 14",
            "    elif len(values) == 2:",
            "        pair_a = values[0] + values[1] * factor + 15",
            "        if pair_a > 20:",
            "            return pair_a - 16",
            "        return pair_a + 17",
            "    else:",
            "        base_a = factor * 3 + 18",
            "        if base_a < 0:",
            "            return -base_a + 19",
            "        return base_a + 20",
        ]
    )

    def _alpha_swap(src: str, mapping: dict[str, str]) -> str:
        out = src
        for k, v in mapping.items():
            out = out.replace(k, v)
        return out

    single_for_b = _alpha_swap(
        single_for_a,
        {
            "emit_batch_a": "emit_batch_b",
            "items": "rows",
            "sink": "bucket",
            "bias": "offset",
            "idx_a": "pos_b",
            "row_a": "elem_b",
            "step_a": "val_b",
        },
    )
    single_try_b = _alpha_swap(
        single_try_a,
        {
            "load_safe_a": "load_safe_b",
            "raw": "mapping",
            "key": "field",
            "scale": "mult",
            "val_a": "num_b",
            "extra_a": "adj_b",
            "err_a": "exc_b",
            "fallback_a": "alt_b",
        },
    )
    single_if_b = _alpha_swap(
        single_if_a,
        {
            "route_branch_a": "route_branch_b",
            "values": "nums",
            "factor": "weight",
            "acc_a": "sum_b",
            "bonus_a": "extra_b",
            "pair_a": "duo_b",
            "base_a": "seed_b",
        },
    )

    repo = _write_tree(
        tmp_path / "wrapper_repo",
        {
            "pkg/__init__.py": "",
            "pkg/mod_one.py": "\n\n".join(
                [
                    wrapper_tpl.format(name="get_a", params=params_sig, verb="dispatch"),
                    wrapper_tpl.format(name="post_a", params=params_sig, verb="dispatch"),
                    single_for_a,
                    single_try_a,
                    single_if_a,
                ]
            )
            + "\n",
            "pkg/mod_two.py": "\n\n".join(
                [
                    wrapper_tpl.format(name="get_b", params=params_sig, verb="dispatch"),
                    wrapper_tpl.format(name="post_b", params=params_sig, verb="dispatch"),
                    single_for_b,
                    single_try_b,
                    single_if_b,
                ]
            )
            + "\n",
        },
    )

    _, report = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    clones = report.hygiene.clones
    all_symbols = {s.symbol for g in clones for s in g.sites}
    assert all_symbols.isdisjoint({"get_a", "get_b", "post_a", "post_b"})

    exact_fn_groups = [g for g in clones if g.kind == "exact_function"]
    detected_pairs = {frozenset(s.symbol for s in g.sites) for g in exact_fn_groups}
    assert frozenset({"emit_batch_a", "emit_batch_b"}) in detected_pairs
    assert frozenset({"load_safe_a", "load_safe_b"}) in detected_pairs
    assert frozenset({"route_branch_a", "route_branch_b"}) in detected_pairs
    assert all(g.severity == "hard" for g in exact_fn_groups)



def test_include_intra_file_template_and_comments_fast_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tokenize

    from codespine.parsers._python_comments import extract_inline_suppressions

    template = render_init_template()
    assert "# include_intra_file = true" in template

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("tokenize.generate_tokens should be skipped without codespine keyword")

    monkeypatch.setattr(tokenize, "generate_tokens", _boom)
    assert extract_inline_suppressions("def clean(x: int) -> int:\n    return x + 1\n") == ()

    monkeypatch.undo()
    supps = extract_inline_suppressions("x = 1  # codespine: ignore[UNUSED_SYMBOL]\n")
    assert len(supps) == 1
    assert supps[0].tags == ("UNUSED_SYMBOL",)


def test_variable_insertion_resilience_dead_assign_and_v0_collision(tmp_path: Path) -> None:
    body_lines = [
        "    acc = 0",
        "    bias = 3",
        "    for idx, val in enumerate(items):",
        "        step = (val + idx) * factor + bias",
        "        if step > 10:",
        "            acc += step - 2",
        "        elif step > 4:",
        "            acc += step + 1",
        "        else:",
        "            acc += idx",
        "        if acc > 50:",
        "            acc -= bias",
        "        acc = acc ^ (idx + factor)",
        "        if val % 2 == 0:",
        "            acc += val + idx",
        "        else:",
        "            acc += bias + idx",
        "        acc += len(items) + factor",
        "    return acc",
    ]
    base_fn = "\n".join(
        ["def score_base(items: list[int], factor: int) -> int:", *body_lines, ""]
    )
    dead_fn = "\n".join(
        [
            "def score_dead(items: list[int], factor: int) -> int:",
            '    tag = "v2"',
            "    _ = 0",
            *body_lines,
            "",
        ]
    )
    dead_repo = _write_tree(
        tmp_path / "dead_assign_repo",
        {"pkg/__init__.py": "", "pkg/a.py": base_fn, "pkg/b.py": dead_fn},
    )
    _, rep_dead = analyze_paths([dead_repo], AnalyzeOptions(min_modules=1))
    assert any(g.kind == "exact_function" and g.severity == "hard" for g in rep_dead.hygiene.clones)

    # Closure-captured outer literal must NOT be stripped as dead assign
    closure_a = "\n".join(
        [
            "def outer_a(items: list[int], factor: int) -> int:",
            '    captured = "alpha_v1"',
            "    def _read() -> str:",
            "        return captured",
            *body_lines[:-1],
            "    return acc + len(_read())",
            "",
        ]
    )
    closure_b = closure_a.replace("outer_a", "outer_b").replace('"alpha_v1"', '"beta_v2"')
    closure_repo = _write_tree(
        tmp_path / "closure_repo",
        {"pkg/__init__.py": "", "pkg/a.py": closure_a, "pkg/b.py": closure_b},
    )
    _, rep_closure = analyze_paths([closure_repo], AnalyzeOptions(min_modules=1))
    assert not any(g.kind == "exact_function" for g in rep_closure.hygiene.clones)

    # Prepended param + local + mid-loop temp split keep near_function Jaccard >= 0.78 / >= 0.85
    param_only_fn = "\n".join(
        [
            "def score_param(ctx: str, items: list[int], factor: int) -> int:",
            *body_lines,
            "",
        ]
    )
    param_local_fn = "\n".join(
        [
            "def score_shifted(ctx: str, items: list[int], factor: int) -> int:",
            "    prep_len = len(ctx)",
            *body_lines[:-1],
            "    return acc + prep_len",
            "",
        ]
    )
    split_loop_lines = [
        line.replace(
            "step = (val + idx) * factor + bias",
            "raw_sum = val + idx\n        step = raw_sum * factor + bias",
        )
        for line in body_lines
    ]
    split_loop_fn = "\n".join(
        ["def score_split(items: list[int], factor: int) -> int:", *split_loop_lines, ""]
    )
    param_repo = _write_tree(
        tmp_path / "param_repo",
        {"pkg/__init__.py": "", "pkg/a.py": base_fn, "pkg/b.py": param_only_fn},
    )
    _, rep_param = analyze_paths([param_repo], AnalyzeOptions(min_modules=1))
    near_param = [g for g in rep_param.hygiene.clones if g.kind == "near_function"]
    assert len(near_param) == 1 and near_param[0].similarity >= 0.85

    shift_repo = _write_tree(
        tmp_path / "shift_repo",
        {"pkg/__init__.py": "", "pkg/a.py": base_fn, "pkg/b.py": param_local_fn},
    )
    _, rep_shift = analyze_paths([shift_repo], AnalyzeOptions(min_modules=1))
    near_shift = [g for g in rep_shift.hygiene.clones if g.kind == "near_function"]
    assert len(near_shift) == 1 and near_shift[0].similarity >= 0.78

    split_repo = _write_tree(
        tmp_path / "split_repo",
        {"pkg/__init__.py": "", "pkg/a.py": base_fn, "pkg/b.py": split_loop_fn},
    )
    _, rep_split = analyze_paths([split_repo], AnalyzeOptions(min_modules=1))
    near_split = [g for g in rep_split.hygiene.clones if g.kind == "near_function"]
    assert len(near_split) == 1 and near_split[0].similarity >= 0.78

    # Global symbol named V0 does not collide with local variable numbering
    g_a = "\n".join(
        [
            "V0 = 42",
            "V1 = 99",
            "def glob_a(items: list[int], factor: int) -> int:",
            "    local_x = factor + V0",
            *body_lines[2:-1],
            "    return acc + local_x",
            "",
        ]
    )
    g_b = g_a.replace("glob_a", "glob_b").replace("local_x = factor + V0", "other_y = factor + V1")
    v0_repo = _write_tree(
        tmp_path / "v0_repo",
        {"pkg/__init__.py": "", "pkg/a.py": g_a, "pkg/b.py": g_b},
    )
    _, rep_v0 = analyze_paths([v0_repo], AnalyzeOptions(min_modules=1))
    assert not any(g.kind == "exact_function" for g in rep_v0.hygiene.clones)


def test_lambda_nested_def_annassign_and_nested_clone_pruning(tmp_path: Path) -> None:
    fn_a = "\n".join(
        [
            "def build_a(rows: list[object]) -> list[object]:",
            "    hint: str",
            "    out: list[int] = []",
            "    rows.sort(key=lambda x: (x.id, x.score))",
            "    def _nested_a(arg_a: object) -> int:",
            "        val = arg_a.id + len(rows)",
            "        if val > 10:",
            "            val += 2",
            "        elif val > 5:",
            "            val += 1",
            "        else:",
            "            val -= 1",
            "        for step in range(3):",
            "            val += step * 2",
            "        if val % 2 == 0:",
            "            val += 4",
            "        return val",
            "    for row in rows:",
            "        out.append(_nested_a(row))",
            "    return out",
            "",
        ]
    )
    fn_b = "\n".join(
        [
            "def build_b(records: list[object]) -> list[object]:",
            "    res = []",
            "    records.sort(key=lambda item: (item.id, item.score))",
            "    def _nested_b(arg_b: object) -> int:",
            "        cur = arg_b.id + len(records)",
            "        if cur > 10:",
            "            cur += 2",
            "        elif cur > 5:",
            "            cur += 1",
            "        else:",
            "            cur -= 1",
            "        for step in range(3):",
            "            cur += step * 2",
            "        if cur % 2 == 0:",
            "            cur += 4",
            "        return cur",
            "    for rec in records:",
            "        res.append(_nested_b(rec))",
            "    return res",
            "",
        ]
    )
    repo = _write_tree(
        tmp_path / "ann_nested_repo",
        {"pkg/__init__.py": "", "pkg/a.py": fn_a, "pkg/b.py": fn_b},
    )
    _, rep = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    assert len(rep.hygiene.clones) == 1
    grp = rep.hygiene.clones[0]
    assert grp.kind == "exact_function"
    assert grp.severity == "hard"
    assert {s.symbol for s in grp.sites} == {"build_a", "build_b"}


def test_block_sampling_inline_helper_decorators_compound_window_and_safe_merge(
    tmp_path: Path,
) -> None:
    # 1. 18-line short helper inlined verbatim into 60-line caller -> exact_block hard
    helper_block = [
        "    total = 0",
        "    for idx, val in enumerate(items):",
        "        scaled = (val + idx) * factor + 3",
        "        if scaled > 20:",
        "            total += scaled - 4",
        "        elif scaled > 10:",
        "            total += scaled + 2",
        "        else:",
        "            total += idx + 1",
        "        if total > 80:",
        "            total -= 5",
        "        if val % 2 == 0:",
        "            total += val",
        "        else:",
        "            total += factor",
        "        total += len(items)",
        "    total += factor * 2",
    ]
    helper_src = "\n".join(
        [
            "def short_helper(items: list[int], factor: int) -> int:",
            *helper_block,
            "    return total",
            "",
        ]
    )
    long_prefix = [f"    pre_{k} = len(items) + {k + 100}" for k in range(22)]
    long_suffix = [f"    post_{k} = total + {k + 200}" for k in range(20)]
    long_src = "\n".join(
        [
            "def long_caller(items: list[int], factor: int) -> int:",
            *long_prefix,
            *helper_block,
            *long_suffix,
            "    return total + post_19",
            "",
        ]
    )
    inline_repo = _write_tree(
        tmp_path / "inline_helper_repo",
        {"pkg/__init__.py": "", "pkg/helpers.py": helper_src, "pkg/caller.py": long_src},
    )
    _, rep_inline = analyze_paths([inline_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_block"
        and g.severity == "hard"
        and {s.symbol for s in g.sites} == {"short_helper", "long_caller"}
        for g in rep_inline.hygiene.clones
    )

    # 2. Different route decorators wrapping identical single `with` body -> exact_block hard
    with_lines = [
        "    with lock_ctx():",
        "        acc = 0",
        *[
            f"        if len(rows) > {k}:\n            acc += (rows[0] + {k}) * 2"
            for k in range(11)
        ],
        "        return acc",
    ]
    route_a = "\n".join(
        ['@router.post("/v1/orders")', "def route_v1(rows: list[int]) -> int:", *with_lines, ""]
    )
    route_b = "\n".join(
        [
            '@router.post("/v2/orders")',
            "def route_v2(items: list[int]) -> int:",
            *[ln.replace("rows", "items") for ln in with_lines],
            "",
        ]
    )
    route_repo = _write_tree(
        tmp_path / "route_repo",
        {"pkg/__init__.py": "", "pkg/v1.py": route_a, "pkg/v2.py": route_b},
    )
    _, rep_route = analyze_paths([route_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_block" and g.severity == "hard" and g.block_kind == "With"
        for g in rep_route.hygiene.clones
    )

    # 3. Compound block internal sliding window: first 8 inner stmts shared, tail differs
    shared_inner = [
        "        acc = 0",
        *[
            f"        if len(items) > {k}:\n            acc += items[{k - 1}] + {k * 10}\n"
            f"            acc += scale"
            for k in range(1, 9)
        ],
        "        acc += scale * 3",
        "        acc -= scale + 1",
    ]
    comp_a = "\n".join(
        [
            "def comp_a(items: list[int], scale: int) -> int:",
            "    with ctx_a():",
            *shared_inner,
            "        acc += 999",
            "        return acc",
            "",
        ]
    )
    comp_b = "\n".join(
        [
            "def comp_b(items: list[int], scale: int) -> int:",
            "    with ctx_b():",
            *shared_inner,
            "        acc ^= 777",
            "        return acc - 1",
            "",
        ]
    )
    comp_repo = _write_tree(
        tmp_path / "comp_inner_repo",
        {"pkg/__init__.py": "", "pkg/a.py": comp_a, "pkg/b.py": comp_b},
    )
    _, rep_comp = analyze_paths([comp_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_block" and g.severity == "hard" and g.block_kind == "Window"
        for g in rep_comp.hygiene.clones
    )

    # 4. Safe sliding-window merge when [0:6] and [1:7] match but [0:7] fails var reuse
    mid_stmts = [
        (
            f"    if len(items) > {k}:\n"
            f"        acc += (items[{k - 1}] + scale) * {k + 1} + {10 + k}\n"
            "        acc += 1"
        )
        for k in range(1, 6)
    ]
    merge_a = "\n".join(
        [
            "def merge_a(items: list[int], scale: int, extra: int) -> int:",
            "    first_a = scale + 7",
            *mid_stmts,
            "    tail = first_a + scale",
            "    return tail + extra",
            "",
        ]
    )
    merge_b = "\n".join(
        [
            "def merge_b(rows: list[int], scale: int, other: int) -> int:",
            "    first_b = scale + 7",
            *[s.replace("items", "rows") for s in mid_stmts],
            "    tail = other + scale",
            "    return tail + first_b",
            "",
        ]
    )
    merge_repo = _write_tree(
        tmp_path / "safe_merge_repo",
        {"pkg/__init__.py": "", "pkg/a.py": merge_a, "pkg/b.py": merge_b},
    )
    _, rep_merge = analyze_paths([merge_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_block" and g.block_kind == "Window" for g in rep_merge.hygiene.clones
    )


def test_near_clone_skewed_windowed_containment_multiset_and_medoid(tmp_path: Path) -> None:
    short_core = [
        "    acc = 0",
        "    bias = 5",
        "    for idx, val in enumerate(items):",
        "        cur = (val + idx) * factor + bias",
        "        if cur > 15:",
        "            acc += cur - 3",
        "        elif cur > 7:",
        "            acc += cur + 2",
        "        else:",
        "            acc += idx + 1",
        "        if acc > 60:",
        "            acc -= bias",
        "        if val % 2 == 0:",
        "            acc += val * 2 + idx",
        "        else:",
        "            acc += factor * 3 + idx",
        "        acc += len(items) + bias",
    ]
    short_fn = "\n".join(
        [
            "def short_proc(items: list[int], factor: int) -> int:",
            *short_core,
            "    return acc",
            "",
        ]
    )
    # Copy short_core into lines ~27..45 of a 65-line function with one small expression edit
    tweaked_core = [
        ln.replace("acc += factor * 3 + idx", "acc += factor * 5 + idx + 1")
        for ln in short_core
    ]
    long_top = [
        f"    if len(items) > {k + 30}:\n        seed_{k} = items[0] + {k + 100}"
        for k in range(12)
    ]
    long_bot = [
        f"    if len(items) > {k + 60}:\n        tail_{k} = acc + {k + 200}"
        for k in range(12)
    ]
    long_fn = "\n".join(
        [
            "def long_proc(items: list[int], factor: int) -> int:",
            "    acc = 1",
            *long_top,
            *tweaked_core[1:],
            *long_bot,
            "    return acc",
            "",
        ]
    )
    skewed_repo = _write_tree(
        tmp_path / "skewed_near_repo",
        {"pkg/__init__.py": "", "pkg/short.py": short_fn, "pkg/long.py": long_fn},
    )
    _, rep_skewed = analyze_paths([skewed_repo], AnalyzeOptions(min_modules=1))
    near_skewed = [g for g in rep_skewed.hygiene.clones if g.kind == "near_function"]
    assert len(near_skewed) == 1
    assert near_skewed[0].severity == "advisory"
    long_site = next(s for s in near_skewed[0].sites if s.symbol == "long_proc")
    assert long_site.line >= 20 and long_site.end_line <= 55

    # Scattered sub-fragments across a 300-line giant function -> eliminated by Windowed Containment
    giant_body = [
        "    total = 0",
        *short_core[2:7],
        *[f"    total += len(items) + {k + 100}" for k in range(120)],
        *short_core[7:12],
        *[f"    total ^= (factor + {k + 500})" for k in range(120)],
        *short_core[12:],
        *[f"    total += {k + 900}" for k in range(30)],
        "    return total",
    ]
    giant_fn = "\n".join(
        ["def giant_host(items: list[int], factor: int) -> int:", *giant_body, ""]
    )
    scattered_repo = _write_tree(
        tmp_path / "scattered_repo",
        {"pkg/__init__.py": "", "pkg/short.py": short_fn, "pkg/giant.py": giant_fn},
    )
    _, rep_scattered = analyze_paths([scattered_repo], AnalyzeOptions(min_modules=1))
    assert not any(g.kind == "near_function" for g in rep_scattered.hygiene.clones)

    # 1B-i negative case (a): Peer size — 1 branch + unique tail vs 4x isomorphic branch
    iso_unit = [
        "    if len(items) > idx_0:",
        "        acc += items[0] + factor",
        "    else:",
        "        acc -= factor",
    ]
    peer_unique = "\n".join(
        [
            "def peer_once(items: list[int], factor: int) -> int:",
            "    acc = 0",
            "    idx_0 = 2",
            *[s.replace("acc", "acc") for s in iso_unit],
            "    try:",
            "        ratio = factor / max(1, len(items))",
            "    except ZeroDivisionError:",
            "        ratio = 0.0",
            "    summary = [int(ratio + k) for k in items if k > 0]",
            "    return acc + len(summary)",
            "",
        ]
    )
    peer_repeat = "\n".join(
        [
            "def peer_four(items: list[int], factor: int) -> int:",
            "    acc = 0",
            "    idx_0 = 2",
            *iso_unit,
            *iso_unit,
            *iso_unit,
            *iso_unit,
            "    return acc",
            "",
        ]
    )
    peer_rep_repo = _write_tree(
        tmp_path / "peer_repeat_repo",
        {"pkg/__init__.py": "", "pkg/a.py": peer_unique, "pkg/b.py": peer_repeat},
    )
    _, rep_peer = analyze_paths([peer_rep_repo], AnalyzeOptions(min_modules=1))
    assert not any(g.kind == "near_function" for g in rep_peer.hygiene.clones)

    # 1B-i negative case (b): Skewed size — 15L single-logic fn vs 55L 5x repeated short fragment
    frag = [
        "    for idx, val in enumerate(items):",
        "        if val > factor:",
        "            acc += (val + idx) * 2",
        "        else:",
        "            acc += idx + 1",
    ]
    single_15 = "\n".join(
        [
            "def flow_single(items: list[int], factor: int) -> int:",
            "    acc = 0",
            *frag,
            "    if len(items) > 10:",
            "        acc = acc * factor + 9",
            "    elif factor > 3:",
            "        acc = acc ^ len(items)",
            "    else:",
            "        acc = acc - 7",
            "    try:",
            "        out = acc + items[0]",
            "    except IndexError:",
            "        out = acc",
            "    return out",
            "",
        ]
    )
    repeat_55 = "\n".join(
        [
            "def flow_repeat(items: list[int], factor: int) -> int:",
            "    acc = 0",
            *(frag * 6),
            *[f"    acc += {k + 1}" for k in range(20)],
            "    return acc",
            "",
        ]
    )
    skewed_rep_repo = _write_tree(
        tmp_path / "skewed_repeat_repo",
        {"pkg/__init__.py": "", "pkg/a.py": single_15, "pkg/b.py": repeat_55},
    )
    _, rep_skewed_rep = analyze_paths([skewed_rep_repo], AnalyzeOptions(min_modules=1))
    assert not any(g.kind == "near_function" for g in rep_skewed_rep.hygiene.clones)

    # Medoid star clustering blocks A~B~C~D transitive snowball chaining
    p_blocks = [
        [
            f"    if len(items) > {k}:",
            f"        acc += (items[0] + {k * 3}) * factor",
            "    else:",
            f"        acc += factor + {k * 7}",
            f"    acc ^= items[0] + {k * 11}",
        ]
        for k in range(1, 9)
    ]
    q_tail = [
        "    while acc > 500:",
        "        acc = (acc // 2) + len(items)",
        "        if acc % 3 == 0:",
        "            break",
        "    acc += 77",
    ]
    r_mid = [
        "    try:",
        "        acc += items[1] * (factor + 9)",
        "    except IndexError:",
        "        acc += factor",
        "    acc -= 13",
    ]
    s_head = [
        "    match factor:",
        "        case 0:",
        "            acc += 101",
        "        case _:",
        "            acc += factor * 19",
    ]

    def _chain_fn(name: str, parts: list[list[str]]) -> str:
        body = [ln for blk in parts for ln in blk]
        hdr = f"def {name}(items: list[int], factor: int) -> int:"
        return "\n".join([hdr, "    acc = 0", *body, "    return acc", ""])

    medoid_repo = _write_tree(
        tmp_path / "medoid_chain_repo",
        {
            "pkg/__init__.py": "",
            "pkg/fa.py": _chain_fn("fn_a", p_blocks),
            "pkg/fb.py": _chain_fn("fn_b", [*p_blocks[:7], q_tail]),
            "pkg/fc.py": _chain_fn("fn_c", [*p_blocks[:6], r_mid, q_tail]),
            "pkg/fd.py": _chain_fn("fn_d", [*p_blocks[:5], s_head, r_mid, q_tail]),
        },
    )
    _, rep_medoid = analyze_paths([medoid_repo], AnalyzeOptions(min_modules=1))
    near_med = [g for g in rep_medoid.hygiene.clones if g.kind == "near_function"]
    assert len(near_med) == 1
    assert len(near_med[0].sites) == 3
    assert not {"fn_a", "fn_d"}.issubset({s.symbol for s in near_med[0].sites})


def test_flat_declarative_calls_suppression_intra_block_and_repo_self_scan(
    tmp_path: Path,
) -> None:
    def _cli_fn(name: str, flag_prefix: str) -> str:
        return "\n".join(
            [
                f"def {name}(parser: object) -> None:",
                "    parser.add_argument(",
                f'        "--{flag_prefix}-input",',
                '        type=str,',
                f'        default="{flag_prefix}_in",',
                '        help="Input file path for run",',
                "    )",
                "    parser.add_argument(",
                f'        "--{flag_prefix}-output",',
                '        type=str,',
                f'        default="{flag_prefix}_out",',
                '        help="Output file path for run",',
                "    )",
                "    parser.add_argument(",
                f'        "--{flag_prefix}-mode",',
                '        type=str,',
                f'        default="{flag_prefix}_mode",',
                '        help="Execution mode for run",',
                "    )",
                "",
            ]
        )

    cli_repo = _write_tree(
        tmp_path / "flat_cli_repo",
        {
            "pkg/__init__.py": "",
            "pkg/cli_a.py": _cli_fn("reg_a", "alpha"),
            "pkg/cli_b.py": _cli_fn("reg_b", "beta"),
        },
    )
    _, rep_cli = analyze_paths([cli_repo], AnalyzeOptions(min_modules=1))
    assert rep_cli.hygiene.clones == ()

    # Intra-file disjoint blocks inside the same function
    loop_block = [
        "        for idx, val in enumerate(items):",
        "            scaled = (val + idx) * factor + 3",
        "            if scaled > 10:",
        "                acc += scaled",
        "            elif scaled > 4:",
        "                acc += idx + 1",
        "            else:",
        "                acc += factor",
        "            if val % 2 == 0:",
        "                acc += val",
        "            else:",
        "                acc += bias",
        "            acc += len(items) + factor",
    ]
    same_fn_disjoint = "\n".join(
        [
            "def two_loops(items: list[int], factor: int) -> int:",
            "    acc = 0",
            "    bias = 5",
            "    if factor > 0:",
            *loop_block,
            "    acc += 100",
            "    if factor < 10:",
            *loop_block,
            "    return acc",
            "",
        ]
    )
    intra_blk_repo = _write_tree(
        tmp_path / "intra_blk_repo",
        {"pkg/__init__.py": "", "pkg/only.py": same_fn_disjoint},
    )
    _, rep_intra_blk = analyze_paths([intra_blk_repo], AnalyzeOptions(min_modules=1))
    assert any(g.kind == "exact_block" for g in rep_intra_blk.hygiene.clones)
    (intra_blk_repo / ".codespine.toml").write_text(
        "[hygiene]\ninclude_intra_file = false\n", encoding="utf-8"
    )
    _, rep_intra_off = analyze_paths([intra_blk_repo], AnalyzeOptions(min_modules=1))
    assert rep_intra_off.hygiene.clones == ()

    # Self-scan across codespine src/ produces zero clones
    src_root = Path(__file__).resolve().parents[1] / "src"
    _, self_rep = analyze_paths([src_root], AnalyzeOptions(min_modules=1))
    assert self_rep.hygiene.clones == ()



def test_reviewer_edge_cases_scope_isolation_windows_and_nested_near(tmp_path: Path) -> None:
    from codespine.analysis._hygiene_ast import _extract_file_functions
    from codespine.discovery import DiscoveredFile

    # 1. Exact identical flat calls (<5 stmts, branches==1) still trigger exact_function
    exact_flat = "\n".join(
        [
            "def add_opts(parser: object) -> None:",
            "    parser.add_argument(",
            '        "--flag-one",',
            "        type=str,",
            '        default="a",',
            '        help="First option",',
            "    )",
            "    parser.add_argument(",
            '        "--flag-two",',
            "        type=int,",
            "        default=2,",
            '        help="Second option",',
            "    )",
            "    parser.add_argument(",
            '        "--flag-three",',
            "        action='store_true',",
            '        help="Third option",',
            "    )",
            "",
        ]
    )
    flat_exact_repo = _write_tree(
        tmp_path / "flat_exact_repo",
        {"pkg/__init__.py": "", "pkg/a.py": exact_flat, "pkg/b.py": exact_flat},
    )
    _, rep_flat_exact = analyze_paths([flat_exact_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_function" and g.severity == "hard" for g in rep_flat_exact.hygiene.clones
    )

    # 2. Nested >=15L helper inside exact_function clone must NOT leak as near_function
    nested_helper = [
        "    def _big_inner(xs: list[int], scale: int) -> int:",
        "        tot = 0",
        *[
            f"        if len(xs) > {k}:\n            tot += (xs[0] + {k}) * scale"
            for k in range(1, 8)
        ],
        "        return tot",
    ]
    outer_tpl = "\n".join(
        [
            "def {fn}(items: list[int], scale: int) -> int:",
            *nested_helper,
            "    acc = _big_inner(items, scale)",
            *[
                f"    if len(items) > {k + 20}:\n        acc += items[0] + {k}"
                for k in range(14)
            ],
            "    return acc",
            "",
        ]
    )
    nested_near_repo = _write_tree(
        tmp_path / "nested_near_leak_repo",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": outer_tpl.format(fn="outer_a"),
            "pkg/b.py": outer_tpl.format(fn="outer_b"),
        },
    )
    _, rep_nested_near = analyze_paths([nested_near_repo], AnalyzeOptions(min_modules=1))
    assert len(rep_nested_near.hygiene.clones) == 1
    assert rep_nested_near.hygiene.clones[0].kind == "exact_function"

    # 3. Dead-assign preserves exec/non_data lines; annotations do not count as reads; lambda keeps
    # closure var; nested ClassDef attr and `global G` with child param `G` are isolated.
    core_15 = [
        "    acc = 0",
        *[
            f"    if len(items) > {k}:\n        acc += (items[0] + {k}) * factor"
            for k in range(1, 7)
        ],
    ]
    fn_dead_a = "\n".join(
        [
            "def inv_a(items: list[int], factor: int) -> int:",
            '    tag = "dead_type"',
            "    typed_v: tag = 1",
            *core_15,
            "    return acc + typed_v",
            "",
        ]
    )
    fn_dead_b = "\n".join(
        [
            "def inv_b(items: list[int], factor: int) -> int:",
            "    typed_v = 1",
            *core_15,
            "    return acc + typed_v",
            "",
        ]
    )
    inv_file_a = tmp_path / "inv_a.py"
    inv_file_b = tmp_path / "inv_b.py"
    inv_file_a.write_text(fn_dead_a, encoding="utf-8")
    inv_file_b.write_text(fn_dead_b, encoding="utf-8")
    pf_a = _extract_file_functions(
        DiscoveredFile(tmp_path, inv_file_a, "inv_a", "inv_a", "python"), config=HygieneConfig()
    )[0]
    pf_b = _extract_file_functions(
        DiscoveredFile(tmp_path, inv_file_b, "inv_b", "inv_b", "python"), config=HygieneConfig()
    )[0]
    assert pf_a.exec_lines == pf_b.exec_lines + 1
    assert pf_a.non_data_lines == pf_b.non_data_lines + 1
    assert pf_a.strict_hash == pf_b.strict_hash

    # Lambda capture, ClassDef attribute isolation, global G vs inner(G), async def & nonlocal
    lam_cap_a = "\n".join(
        [
            "def lam_a(items: list[int], factor: int) -> int:",
            '    cap = "alpha"',
            "    getter = lambda: len(cap)",
            *core_15,
            "    return acc + getter()",
            "",
        ]
    )
    lam_cap_b = lam_cap_a.replace("lam_a", "lam_b").replace('"alpha"', '"beta"')
    cls_iso_a = "\n".join(
        [
            "def cls_a(items: list[int], factor: int) -> int:",
            "    x = 1",
            "    class _Box:",
            "        x = 99",
            *core_15,
            "    return acc + _Box.x",
            "",
        ]
    )
    cls_iso_b = "\n".join(
        [
            "def cls_b(items: list[int], factor: int) -> int:",
            "    x = 1",
            "    class _Box:",
            "        pass",
            *core_15,
            "    return acc + _Box.x",
            "",
        ]
    )
    glob_a = "\n".join(
        [
            "G = 0",
            "H = 0",
            "def glb_a(items: list[int], factor: int) -> int:",
            "    global G",
            "    G = 1",
            "    def _sub(G: int) -> int:",
            "        return G + 1",
            *core_15,
            "    return acc + _sub(factor)",
            "",
        ]
    )
    glob_b = glob_a.replace("glb_a", "glb_b").replace("global G\n    G = 1", "global H\n    H = 1")
    iso_repo = _write_tree(
        tmp_path / "scope_iso_repo",
        {
            "pkg/__init__.py": "",
            "pkg/lam_a.py": lam_cap_a,
            "pkg/lam_b.py": lam_cap_b,
            "pkg/cls_a.py": cls_iso_a,
            "pkg/cls_b.py": cls_iso_b,
            "pkg/glb_a.py": glob_a,
            "pkg/glb_b.py": glob_b,
        },
    )
    _, rep_iso = analyze_paths([iso_repo], AnalyzeOptions(min_modules=1))
    assert not any(g.kind == "exact_function" for g in rep_iso.hygiene.clones)

    # Nested async def + nonlocal scope normalization
    async_a = "\n".join(
        [
            "async def async_outer_a(items: list[int], factor: int) -> int:",
            "    state = 0",
            "    async def _step(delta_a: int) -> int:",
            "        nonlocal state",
            "        state += delta_a",
            "        return state",
            *core_15,
            "    for it in items:",
            "        await _step(it)",
            "    return state + acc",
            "",
        ]
    )
    async_b = (
        async_a.replace("async_outer_a", "async_outer_b")
        .replace("state", "counter")
        .replace("delta_a", "delta_b")
    )
    async_repo = _write_tree(
        tmp_path / "async_nonlocal_repo",
        {"pkg/__init__.py": "", "pkg/a.py": async_a, "pkg/b.py": async_b},
    )
    _, rep_async = analyze_paths([async_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_function" and g.severity == "hard" for g in rep_async.hygiene.clones
    )

    # 4. 4-statement sub-window (>=15L) + intra-file structural/near suppression
    sub4_block = [
        *[
            f"    if len(items) > {k}:\n        acc += (items[0] + {k}) * factor\n"
            f"        acc += factor + {k + 1}\n        acc -= {k}"
            for k in range(1, 5)
        ],
    ]
    win4_a = "\n".join(
        [
            "def win4_a(items: list[int], factor: int) -> int:",
            "    acc = 0",
            *sub4_block,
            '    tag_a = len("alpha_only_tag")',
            "    return acc + tag_a",
            "",
        ]
    )
    win4_b = "\n".join(
        [
            "def win4_b(items: list[int], factor: int) -> int:",
            "    acc = 0",
            *[f"    pad_{k} = len(items) + {k}" for k in range(4)],
            *sub4_block,
            '    tag_b = len("beta_different_tag")',
            "    return acc + tag_b + pad_0",
            "",
        ]
    )
    win4_repo = _write_tree(
        tmp_path / "win4_repo",
        {"pkg/__init__.py": "", "pkg/a.py": win4_a, "pkg/b.py": win4_b},
    )
    _, rep_win4 = analyze_paths([win4_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_block" and g.severity == "hard" for g in rep_win4.hygiene.clones
    )

    same_struct_src = (
        "\n".join(
            [
                "def sf_a(items: list[int], scale: int) -> int:",
                "    acc = 0",
                *[f"    acc += len(items) + {k} + len('aa')" for k in range(1, 16)],
                "    return acc",
                "",
            ]
        )
        + "\n"
        + "\n".join(
            [
                "def sf_b(items: list[int], scale: int) -> int:",
                "    acc = 0",
                *[f"    acc += len(items) + {k} + len('bb')" for k in range(1, 16)],
                "    return acc",
                "",
            ]
        )
    )
    intra_sn_repo = _write_tree(
        tmp_path / "intra_struct_near_repo",
        {"pkg/__init__.py": "", "pkg/only.py": same_struct_src},
    )
    _, rep_intra_sn = analyze_paths([intra_sn_repo], AnalyzeOptions(min_modules=1))
    assert not any(
        g.kind in {"structural_function", "near_function"} for g in rep_intra_sn.hygiene.clones
    )


def _clone_fn_source(
    name: str,
    *,
    extra_guard: bool = False,
    literal_val: int = 10,
    variant: int = 0,
    inline_comment: str = "",
) -> str:
    def_suffix = f"  {inline_comment}" if inline_comment else ""
    lines = [f"def {name}(x: int, flag: bool) -> int:{def_suffix}"]
    if extra_guard:
        lines.extend(["    if x < 0:", "        return 0"])
    lines.extend(["    total = 0", "    if flag:"])
    for k in range(1, 25):
        if variant == 1:
            lines.append(
                f"        total = total ^ ((x << 1) + {k}) if (k_mod := x % {k + 2}) else total"
            )
        elif variant == 2:
            lines.append(f"        total += abs(x - {k}) // (1 + (x & 1)) + {k * 2}")
        else:
            v = literal_val if k == 1 else k
            lines.append(f"        total = (total + x + {v}) * 3 - x")
    lines.append("    return total")
    return "\n".join(lines) + "\n"


def test_cross_kind_clone_degradation_matching(tmp_path: Path) -> None:
    from codespine.compare import compare_reports
    from codespine.pipeline import AnalyzeOptions, analyze_paths

    base_repo = _write_tree(
        tmp_path / "cross_kind_base",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _clone_fn_source("fn_a"),
            "pkg/b.py": _clone_fn_source("fn_b"),
        },
    )
    _, base_rep = analyze_paths([base_repo], AnalyzeOptions(min_modules=1))
    assert any(g.kind == "exact_function" and g.severity == "hard" for g in base_rep.hygiene.clones)

    # 1. Single-sided guard edit degrades exact_function -> exact_block over the same sites.
    head_degraded_repo = _write_tree(
        tmp_path / "cross_kind_head_degraded",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _clone_fn_source("fn_a", extra_guard=True),
            "pkg/b.py": _clone_fn_source("fn_b"),
        },
    )
    _, head_degraded_rep = analyze_paths([head_degraded_repo], AnalyzeOptions(min_modules=1))
    assert any(
        g.kind == "exact_block" and g.severity == "hard" for g in head_degraded_rep.hygiene.clones
    )
    diff_degraded = compare_reports(base_rep, head_degraded_rep, fail_on="recommended")
    assert diff_degraded.gate_passed is True
    assert diff_degraded.failed_rules == ()
    assert diff_degraded.hygiene_diff.new_clones == ()
    assert diff_degraded.hygiene_diff.worsened_clones == ()

    # 2. Single-sided edit degrading to structural_function over the same sites also stays clean.
    head_struct_repo = _write_tree(
        tmp_path / "cross_kind_head_struct",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _clone_fn_source("fn_a", literal_val=999),
            "pkg/b.py": _clone_fn_source("fn_b"),
        },
    )
    _, head_struct_rep = analyze_paths([head_struct_repo], AnalyzeOptions(min_modules=1))
    assert any(g.kind == "structural_function" for g in head_struct_rep.hygiene.clones)
    diff_struct = compare_reports(base_rep, head_struct_rep, fail_on="recommended")
    assert diff_struct.gate_passed is True
    assert diff_struct.hygiene_diff.new_clones == ()
    assert diff_struct.hygiene_diff.worsened_clones == ()

    # 3. Single-sided guard edit PLUS adding a 3rd copy triggers worsened_clones and fails gate.
    head_worsened_repo = _write_tree(
        tmp_path / "cross_kind_head_worsened",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _clone_fn_source("fn_a", extra_guard=True),
            "pkg/b.py": _clone_fn_source("fn_b"),
            "pkg/c.py": _clone_fn_source("fn_c", extra_guard=True),
        },
    )
    _, head_worsened_rep = analyze_paths([head_worsened_repo], AnalyzeOptions(min_modules=1))
    diff_worsened = compare_reports(base_rep, head_worsened_rep, fail_on="recommended")
    assert diff_worsened.gate_passed is False
    assert "new-exact-clone" in diff_worsened.failed_rules
    assert len(diff_worsened.hygiene_diff.worsened_clones) == 1
    worsened = diff_worsened.hygiene_diff.worsened_clones[0]
    assert [s.symbol for s in worsened.new_sites] == ["fn_c"]
    assert {s.symbol for s in worsened.existing_sites} == {"fn_a", "fn_b"}

    # 4. Escalating advisory -> hard or near_function -> exact_function must fail gate.
    from codespine.ir.health import HealthSummary
    from codespine.ir.hygiene import CloneGroup, CloneSite, HygieneReport
    from codespine.ir.report import AnalysisReport

    adv_site_a = CloneSite("pkg/a.py", "pkg.a", "short_fn", 1, 14, 12)
    adv_site_b = CloneSite("pkg/b.py", "pkg.b", "short_fn", 1, 14, 12)
    hard_site_a = CloneSite("pkg/a.py", "pkg.a", "short_fn", 1, 20, 18)
    hard_site_b = CloneSite("pkg/b.py", "pkg.b", "short_fn", 1, 20, 18)
    adv_base = AnalysisReport(
        targets=(".",),
        health=HealthSummary(),
        hygiene=HygieneReport(
            clones=(
                CloneGroup(
                    "exact_function:1111",
                    "exact_function",
                    "advisory",
                    12,
                    40,
                    1.0,
                    (adv_site_a, adv_site_b),
                ),
            )
        ),
    )
    hard_head = AnalysisReport(
        targets=(".",),
        health=HealthSummary(),
        hygiene=HygieneReport(
            clones=(
                CloneGroup(
                    "exact_block:2222",
                    "exact_block",
                    "hard",
                    18,
                    55,
                    1.0,
                    (hard_site_a, hard_site_b),
                    block_kind="If",
                ),
            )
        ),
    )
    diff_sev_up = compare_reports(adv_base, hard_head, fail_on="recommended")
    assert diff_sev_up.gate_passed is False
    assert "new-exact-clone" in diff_sev_up.failed_rules

    near_base = AnalysisReport(
        targets=(".",),
        health=HealthSummary(),
        hygiene=HygieneReport(
            clones=(
                CloneGroup(
                    "near_function:3333",
                    "near_function",
                    "advisory",
                    20,
                    60,
                    0.85,
                    (hard_site_a, hard_site_b),
                ),
            )
        ),
    )
    exact_head = AnalysisReport(
        targets=(".",),
        health=HealthSummary(),
        hygiene=HygieneReport(
            clones=(
                CloneGroup(
                    "exact_function:4444",
                    "exact_function",
                    "hard",
                    20,
                    65,
                    1.0,
                    (hard_site_a, hard_site_b),
                ),
            )
        ),
    )
    diff_tier_up = compare_reports(near_base, exact_head, fail_on="recommended")
    assert diff_tier_up.gate_passed is False
    assert "new-exact-clone" in diff_tier_up.failed_rules

    # 5. Intact exact_block + newly added second exact_block in same functions must NOT be dropped.
    blk_existing = CloneGroup(
        "exact_block:aaaa",
        "exact_block",
        "hard",
        16,
        50,
        1.0,
        (
            CloneSite("pkg/a.py", "pkg.a", "fn_pair", 10, 26, 16),
            CloneSite("pkg/b.py", "pkg.b", "fn_pair", 10, 26, 16),
        ),
        block_kind="If",
    )
    blk_added = CloneGroup(
        "exact_block:bbbb",
        "exact_block",
        "hard",
        24,
        80,
        1.0,
        (
            CloneSite("pkg/a.py", "pkg.a", "fn_pair", 40, 64, 24),
            CloneSite("pkg/b.py", "pkg.b", "fn_pair", 40, 64, 24),
        ),
        block_kind="For",
    )
    diff_second_blk = compare_reports(
        AnalysisReport(
            targets=(".",),
            health=HealthSummary(),
            hygiene=HygieneReport(clones=(blk_existing,)),
        ),
        AnalysisReport(
            targets=(".",),
            health=HealthSummary(),
            hygiene=HygieneReport(clones=(blk_existing, blk_added)),
        ),
        fail_on="recommended",
    )
    assert diff_second_blk.gate_passed is False
    assert "new-exact-clone" in diff_second_blk.failed_rules
    assert len(diff_second_blk.hygiene_diff.new_clones) == 1
    assert diff_second_blk.hygiene_diff.new_clones[0].group_id == "exact_block:bbbb"


def _dispatch_src(
    fn_name: str = "protocol_dispatch", *, directive: str = "", leading_blank_lines: int = 0
) -> str:
    prefix = ["\n" * leading_blank_lines] if leading_blank_lines else []
    body = [
        "def dec(fn):",
        "    return fn",
        "",
        *prefix,
    ]
    if directive:
        body.append(directive)
    body.extend(
        [
            "@dec",
            f"def {fn_name}(cmd: str, payload: int) -> int:",
            "    total = 0",
        ]
    )
    for k in range(1, 22):
        body.append(f"    if cmd == 'k{k}':")
        body.append(f"        total += payload + {k}")
    body.append("    return total")
    return "\n".join(body) + "\n"


def test_inline_hygiene_suppressions_audit_and_compat(tmp_path: Path) -> None:
    import json

    from codespine.analysis.hygiene import analyze_hygiene
    from codespine.compare import compare_reports
    from codespine.config import HygieneConfig
    from codespine.discovery import DiscoveredFile
    from codespine.ir.diff import DiffReport
    from codespine.ir.report import AnalysisReport
    from codespine.pipeline import AnalyzeOptions, analyze_paths
    from codespine.renderers import BundleRenderer, DiffMarkdownRenderer, MarkdownRenderer

    base_repo = _write_tree(
        tmp_path / "hyg_sup_base",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _clone_fn_source("shim_a"),
            "pkg/b.py": _clone_fn_source("shim_b"),
        },
    )
    _, base_rep = analyze_paths([base_repo], AnalyzeOptions(min_modules=1))

    # Head introduces audited EXACT_CLONE (above def + inline def) and OVERSIZED_FUNC (@dec)
    # alongside bare ignore and missing-reason directives.
    head_repo = _write_tree(
        tmp_path / "hyg_sup_head",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": "# codespine: ignore[EXACT_CLONE] -- standalone isolated shim\n"
            + _clone_fn_source("shim_a"),
            "pkg/b.py": _clone_fn_source("shim_b"),
            "pkg/inline_a.py": _clone_fn_source(
                "inline_shim_a",
                variant=1,
                inline_comment="# codespine: ignore[EXACT_CLONE, PRIVATE_BYPASS] -- def-line shim",
            ),
            "pkg/inline_b.py": _clone_fn_source("inline_shim_b", variant=1),
            "pkg/dispatch.py": _dispatch_src(
                directive="# codespine: ignore[OVERSIZED_FUNC] -- protocol dispatch table"
            ),
            "pkg/bare_only.py": _dispatch_src(
                fn_name="bare_dispatch",
                directive="# codespine: ignore -- bare ignore must not exempt hygiene",
            ),
            "pkg/missing_reason.py": "# codespine: ignore[EXACT_CLONE]\n"
            + _clone_fn_source("orphan_copy_a", variant=2),
            "pkg/missing_reason_b.py": _clone_fn_source("orphan_copy_b", variant=2),
            ".codespine.toml": (
                'preset = "default"\n'
                "[hygiene]\n"
                "advisory_func_lines = 40\n"
                "severe_func_lines = 50\n"
                "min_func_branches = 5\n"
            ),
        },
    )
    _, head_rep = analyze_paths([head_repo], AnalyzeOptions(min_modules=1))

    # Missing reason emits scope warning; mixed/explicit hygiene tags emit no unknown-tag warning.
    assert any("Ignored inline suppression without reason" in w for w in head_rep.scope_warnings)
    assert not any("Ignored unknown suppression tag" in w for w in head_rep.scope_warnings)

    sup_tags = {(s.symbol, s.tag, s.reason) for s in head_rep.hygiene.suppressions}
    assert ("shim_a", "EXACT_CLONE", "standalone isolated shim") in sup_tags
    assert ("inline_shim_a", "EXACT_CLONE", "def-line shim") in sup_tags
    assert ("protocol_dispatch", "OVERSIZED_FUNC", "protocol dispatch table") in sup_tags
    assert not any(sym == "orphan_copy_a" for sym, _, _ in sup_tags)

    # shim_a <-> shim_b and inline_shim_a <-> inline_shim_b suppressed; orphan pair NOT suppressed.
    clone_syms = {st.symbol for grp in head_rep.hygiene.clones for st in grp.sites}
    assert "shim_a" not in clone_syms
    assert "shim_b" not in clone_syms
    assert "inline_shim_a" not in clone_syms
    assert "inline_shim_b" not in clone_syms
    assert {"orphan_copy_a", "orphan_copy_b"} <= clone_syms

    # dispatch.py is exempted from oversized_functions, bare_only.py is NOT exempted.
    assert not any("dispatch.py" in fn.file_path for fn in head_rep.hygiene.oversized_functions)
    assert any("bare_only.py" in fn.file_path for fn in head_rep.hygiene.oversized_functions)
    assert head_rep.hygiene.summary.suppressed_count == len(head_rep.hygiene.suppressions)
    assert head_rep.health is not None
    assert head_rep.health.suppressed_count >= len(head_rep.hygiene.suppressions)

    # Direct analyze_hygiene with warnings_sink also records missing-reason warning.
    direct_warnings: list[str] = []
    analyze_hygiene(
        [
            DiscoveredFile(
                root=head_repo,
                file_path=head_repo / "pkg/missing_reason.py",
                module_id="pkg.missing_reason",
                package_id="pkg",
                language="python",
            )
        ],
        config=HygieneConfig(),
        base_dir=head_repo,
        warnings_sink=direct_warnings,
    )
    assert any("Ignored inline suppression without reason" in w for w in direct_warnings)

    # MarkdownRenderer & BundleRenderer include hygiene suppressions.
    md_out = MarkdownRenderer().render(head_rep)
    assert "## Suppressed Findings" in md_out
    assert "standalone isolated shim" in md_out
    bundle_files = BundleRenderer().render_files(head_rep)
    bundle_idx = json.loads(bundle_files["index.json"])
    assert any(
        item["concept_id"].startswith("hygiene:") and item["tag"] == "OVERSIZED_FUNC"
        for item in bundle_idx["suppressed_findings"]
    )

    # DiffReport.new_suppressions surfaces newly added hygiene suppressions (REVIEW REQUIRED).
    diff_rep = compare_reports(base_rep, head_rep, fail_on="recommended")
    diff_hyg_tags = {(s.canonical_name, s.tag) for s in diff_rep.new_suppressions}
    assert ("shim_a", "EXACT_CLONE") in diff_hyg_tags
    assert ("inline_shim_a", "EXACT_CLONE") in diff_hyg_tags
    assert ("protocol_dispatch", "OVERSIZED_FUNC") in diff_hyg_tags
    diff_md = DiffMarkdownRenderer().render(diff_rep)
    assert "## New Suppressions (REVIEW REQUIRED)" in diff_md
    assert "protocol dispatch table" in diff_md

    # DiffReport round-trip preserves hygiene suppression tags.
    diff_rt = DiffReport.from_json(diff_rep.to_json())
    assert diff_rt == diff_rep

    # Line-number drift later in head_v2 does not re-report existing hygiene suppressions.
    head_v2_repo = _write_tree(
        tmp_path / "hyg_sup_head_v2",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": "\n\n# codespine: ignore[EXACT_CLONE] -- standalone isolated shim\n"
            + _clone_fn_source("shim_a"),
            "pkg/b.py": _clone_fn_source("shim_b"),
            "pkg/inline_a.py": "\n"
            + _clone_fn_source(
                "inline_shim_a",
                variant=1,
                inline_comment="# codespine: ignore[EXACT_CLONE, PRIVATE_BYPASS] -- def-line shim",
            ),
            "pkg/inline_b.py": _clone_fn_source("inline_shim_b", variant=1),
            "pkg/dispatch.py": _dispatch_src(
                directive="# codespine: ignore[OVERSIZED_FUNC] -- protocol dispatch table",
                leading_blank_lines=3,
            ),
            "pkg/bare_only.py": _dispatch_src(
                fn_name="bare_dispatch",
                directive="# codespine: ignore -- bare ignore must not exempt hygiene",
            ),
            "pkg/missing_reason.py": "# codespine: ignore[EXACT_CLONE]\n"
            + _clone_fn_source("orphan_copy_a", variant=2),
            "pkg/missing_reason_b.py": _clone_fn_source("orphan_copy_b", variant=2),
            ".codespine.toml": (
                'preset = "default"\n'
                "[hygiene]\n"
                "advisory_func_lines = 40\n"
                "severe_func_lines = 50\n"
                "min_func_branches = 5\n"
            ),
        },
    )
    _, head_v2_rep = analyze_paths([head_v2_repo], AnalyzeOptions(min_modules=1))
    diff_v2 = compare_reports(head_rep, head_v2_rep, fail_on="recommended")
    assert diff_v2.new_suppressions == ()

    # Backward-compatible deserialization of legacy v5 JSON missing hygiene.suppressions.
    raw = json.loads(head_rep.to_json())
    raw["hygiene"].pop("suppressions", None)
    raw["hygiene"]["summary"].pop("suppressed_count", None)
    legacy_loaded = AnalysisReport.from_json(json.dumps(raw))
    assert legacy_loaded.hygiene.suppressions == ()
    assert legacy_loaded.hygiene.summary.suppressed_count == 0


def test_cross_package_private_clone_guidance() -> None:
    from codespine.ir.diff import CloneGroupDiff, DiffReport
    from codespine.ir.health import HealthSummary
    from codespine.ir.hygiene import CloneSite, HygieneDiff
    from codespine.renderers import DiffMarkdownRenderer

    # Case 1: Cross-package private existing site (`pkg_a._internal:_helper` vs `pkg_b.api:run`).
    priv_clone = CloneGroupDiff(
        group_id="exact_function:deadbeef",
        kind="exact_function",
        severity="hard",
        exec_lines=20,
        similarity=1.0,
        new_sites=(CloneSite("pkg_b/api.py", "pkg_b.api", "run", 10, 32, 20),),
        existing_sites=(CloneSite("pkg_a/_internal.py", "pkg_a._internal", "_helper", 5, 27, 20),),
    )
    priv_diff = DiffReport(
        gate_passed=False,
        failed_rules=("new-exact-clone",),
        fail_on_rules=("new-exact-clone",),
        health_before=HealthSummary(),
        health_after=HealthSummary(),
        hygiene_diff=HygieneDiff(worsened_clones=(priv_clone,)),
    )
    priv_md = DiffMarkdownRenderer().render(priv_diff)
    assert "extract shared public helper from" in priv_md
    assert "reuse existing at" not in priv_md

    # Private class / nested private symbol cross-package also prompts extraction.
    priv_cls_clone = CloneGroupDiff(
        group_id="exact_function:feedface",
        kind="exact_function",
        severity="hard",
        exec_lines=20,
        similarity=1.0,
        new_sites=(CloneSite("pkg_b/api.py", "pkg_b.api", "run", 10, 32, 20),),
        existing_sites=(
            CloneSite("pkg_a/helpers.py", "pkg_a.helpers", "_InternalMixin.step", 5, 27, 20),
        ),
    )
    priv_cls_diff = DiffReport(
        gate_passed=False,
        failed_rules=("new-exact-clone",),
        fail_on_rules=("new-exact-clone",),
        health_before=HealthSummary(),
        health_after=HealthSummary(),
        hygiene_diff=HygieneDiff(worsened_clones=(priv_cls_clone,)),
    )
    assert "extract shared public helper from" in DiffMarkdownRenderer().render(priv_cls_diff)

    # Case 2: Same-package private helper stays "reuse existing at".
    same_pkg_clone = CloneGroupDiff(
        group_id="exact_function:deadbeef",
        kind="exact_function",
        severity="hard",
        exec_lines=20,
        similarity=1.0,
        new_sites=(CloneSite("pkg_a/api.py", "pkg_a.api", "run", 10, 32, 20),),
        existing_sites=(CloneSite("pkg_a/_internal.py", "pkg_a._internal", "_helper", 5, 27, 20),),
    )
    same_diff = DiffReport(
        gate_passed=False,
        failed_rules=("new-exact-clone",),
        fail_on_rules=("new-exact-clone",),
        health_before=HealthSummary(),
        health_after=HealthSummary(),
        hygiene_diff=HygieneDiff(worsened_clones=(same_pkg_clone,)),
    )
    assert "reuse existing at" in DiffMarkdownRenderer().render(same_diff)

    # Case 3: Cross-package public helper stays "reuse existing at".
    pub_clone = CloneGroupDiff(
        group_id="exact_function:deadbeef",
        kind="exact_function",
        severity="hard",
        exec_lines=20,
        similarity=1.0,
        new_sites=(CloneSite("pkg_b/api.py", "pkg_b.api", "run", 10, 32, 20),),
        existing_sites=(CloneSite("pkg_a/shared.py", "pkg_a.shared", "public_helper", 5, 27, 20),),
    )
    pub_diff = DiffReport(
        gate_passed=False,
        failed_rules=("new-exact-clone",),
        fail_on_rules=("new-exact-clone",),
        health_before=HealthSummary(),
        health_after=HealthSummary(),
        hygiene_diff=HygieneDiff(worsened_clones=(pub_clone,)),
    )
    assert "reuse existing at" in DiffMarkdownRenderer().render(pub_diff)


def test_show_hygiene_query_and_diff_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from codespine.cli import main
    from codespine.pipeline import AnalyzeOptions, analyze_paths

    repo = _write_tree(
        tmp_path / "show_hygiene_repo",
        {
            "pkg/__init__.py": "",
            "pkg/m1.py": _clone_fn_source("copied_one"),
            "pkg/m2.py": _clone_fn_source("copied_two"),
            "pkg/m3.py": _clone_fn_source("copied_three"),
            "pkg/m4.py": _clone_fn_source("copied_four"),
            "pkg/big.py": _dispatch_src(),
            ".codespine.toml": (
                'preset = "default"\n'
                "[hygiene]\n"
                "advisory_func_lines = 40\n"
                "severe_func_lines = 50\n"
                "min_func_branches = 5\n"
            ),
        },
    )
    _, rep = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    assert len(rep.hygiene.clones) == 1
    grp_id = rep.hygiene.clones[0].group_id
    assert len(rep.hygiene.oversized_functions) == 1

    # Overview includes start-end_line on clone sites.
    assert main(["show", "-t", str(repo)]) == 0
    overview_out = capsys.readouterr().out
    st0 = rep.hygiene.clones[0].sites[0]
    assert f":{st0.line}-{st0.end_line}" in overview_out

    # Query by clone group_id shows all 4 sites untruncated with line-end_line.
    assert main(["show", grp_id, "-t", str(repo)]) == 0
    grp_out = capsys.readouterr().out
    assert "Matching Hygiene Clones" in grp_out
    for fn_name in ("copied_one", "copied_two", "copied_three", "copied_four"):
        assert fn_name in grp_out
    assert "(+1 more)" not in grp_out

    # Query by oversized function name in Markdown & --json.
    assert main(["show", "protocol_dispatch", "-t", str(repo)]) == 0
    ov_out = capsys.readouterr().out
    assert "Matching Oversized Functions" in ov_out
    assert "protocol_dispatch" in ov_out

    assert main(["show", "protocol_dispatch", "-t", str(repo), "--json"]) == 0
    q_json = json.loads(capsys.readouterr().out)
    assert q_json["match_count"] >= 1
    assert len(q_json["hygiene_oversized"]) == 1
    assert q_json["hygiene_oversized"][0]["qualname"] == "protocol_dispatch"

    # CLI `codespine diff --config` & auto-discovery forward growth_delta_lines.
    def _big_repo(dirname: str, extra_lines: int) -> Path:
        lines = ["def huge_router(k: int) -> int:", "    acc = 0"]
        for i in range(1, 20 + extra_lines):
            lines.append(f"    if k == {i}:")
            lines.append(f"        acc += {i}")
        lines.append("    return acc")
        return _write_tree(
            tmp_path / dirname,
            {
                "pkg/__init__.py": "",
                "pkg/router.py": "\n".join(lines) + "\n",
                ".codespine.toml": (
                    'preset = "default"\n'
                    "[hygiene]\n"
                    "advisory_func_lines = 20\n"
                    "severe_func_lines = 30\n"
                    "min_func_branches = 5\n"
                ),
            },
        )

    r_base = _big_repo("diff_cfg_base", 0)
    r_head = _big_repo("diff_cfg_head", 6)
    base_json = tmp_path / "base_rep.json"
    head_dir = tmp_path / "head_anchor"
    head_dir.mkdir()
    head_json = head_dir / "head_rep.json"
    _, base_r = analyze_paths([r_base], AnalyzeOptions(min_modules=1))
    _, head_r = analyze_paths([r_head], AnalyzeOptions(min_modules=1))
    base_json.write_text(base_r.to_json(), encoding="utf-8")
    head_json.write_text(head_r.to_json(), encoding="utf-8")
    capsys.readouterr()

    custom_cfg = tmp_path / "custom.toml"
    custom_cfg.write_text(
        'preset = "default"\n[hygiene]\ngrowth_delta_lines = 5\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    # Without custom config, default growth_delta_lines=30 passes (+12 < 30).
    assert (
        main(
            [
                "diff",
                str(base_json),
                str(head_json),
                "--no-config",
                "--fail-on",
                "recommended",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # With --config setting growth_delta_lines=5, +12 triggers new-oversized-func (exit 1).
    assert (
        main(
            [
                "diff",
                str(base_json),
                str(head_json),
                "--config",
                str(custom_cfg),
                "--fail-on",
                "recommended",
            ]
        )
        == 1
    )
    diff_cfg_out = capsys.readouterr().out
    assert "new-oversized-func" in diff_cfg_out

    # Auto-discovery from head_json directory picks up head_anchor/.codespine.toml.
    (head_dir / ".codespine.toml").write_text(
        'preset = "default"\n[hygiene]\ngrowth_delta_lines = 5\n', encoding="utf-8"
    )
    assert main(["diff", str(base_json), str(head_json), "--fail-on", "recommended"]) == 1
    assert "new-oversized-func" in capsys.readouterr().out


def test_nested_exact_function_pruned_inside_larger_exact_block(tmp_path: Path) -> None:
    inner_lines = [
        "    def _invoke_impl(ctx: object, payload: str) -> list[str]:",
        "        cleaned = payload.strip()",
        "        items: list[str] = []",
        "        for part in cleaned.split(','):",
        "            tok = part.strip()",
        "            if not tok:",
        "                continue",
        "            if tok.startswith('sys_'):",
        "                items.append(f'{ctx}:{tok}')",
        "            else:",
        "                items.append(tok.lower())",
        "        items.sort()",
        "        return items",
    ]
    shared_outer_block = [
        "    if not name:",
        "        raise ValueError('empty handoff name')",
        "    normalized = name.strip().lower()",
        *inner_lines,
        "    tag = f'handoff:{normalized}'",
        "    if strict:",
        "        return (tag, _invoke_impl)",
        "    return (normalized, _invoke_impl)",
    ]
    outer_a = "\n".join(
        [
            "def build_sync_handoff(name: str, strict: bool = True) -> object:",
            "    mode = 'sync_v1'",
            "    _ = len(mode)",
            *shared_outer_block,
            "",
        ]
    )
    outer_b = "\n".join(
        [
            "def build_realtime_handoff(name: str, strict: bool = False, extra: int = 0) -> tuple:",
            "    channel = f'rt_{extra}'",
            "    if extra < 0:",
            "        raise RuntimeError(channel)",
            *shared_outer_block,
            "",
        ]
    )
    repo = _write_tree(
        tmp_path / "nested_in_block_repo",
        {"pkg/__init__.py": "", "pkg/sync_h.py": outer_a, "pkg/rt_h.py": outer_b},
    )
    _, rep = analyze_paths([repo], AnalyzeOptions(min_modules=1))
    clones = rep.hygiene.clones
    assert any(
        g.kind == "exact_block"
        and g.severity == "hard"
        and {s.symbol for s in g.sites} == {"build_sync_handoff", "build_realtime_handoff"}
        for g in clones
    )
    assert not any(
        any(s.symbol.endswith("._invoke_impl") for s in g.sites) for g in clones
    )

    # First-statement nested closure (`o.line == fn.line`) capturing differently-named outer vars
    # must also not leak as `near_function` when enclosed in a larger outer `exact_block`.
    def _first_stmt_outer(fn_name: str, outer_var: str, pre_lines: list[str]) -> str:
        closure_and_tail = [
            "    def _first_inner(items: list[str], factor: int) -> list[str]:",
            "        out: list[str] = []",
            "        bias = len(items) + factor",
            "        for idx, raw in enumerate(items):",
            "            tok = raw.strip()",
            "            if not tok:",
            "                continue",
            "            if idx % 2 == 0 and bias > 2:",
            f"                out.append(f'{{{outer_var}}}:{{tok}}')",
            "            elif tok.startswith('k_'):",
            "                out.append(tok.upper())",
            "            else:",
            "                out.append(tok.lower())",
            "        if len(out) > 10:",
            "            out.reverse()",
            "        out.sort()",
            "        return out",
            f"    tag = f'prefix:{{{outer_var}}}'",
            "    if len(tag) > 3:",
            "        return (tag, _first_inner)",
            "    return ('fallback', _first_inner)",
        ]
        hdr = f"def {fn_name}({outer_var}: str, extra: int = 0) -> tuple:"
        return "\n".join([hdr, *pre_lines, *closure_and_tail, ""])

    repo_first = _write_tree(
        tmp_path / "nested_first_stmt_repo",
        {
            "pkg/__init__.py": "",
            "pkg/a.py": _first_stmt_outer("first_stmt_sync", "sync_label", ["    _ = extra + 1"]),
            "pkg/b.py": _first_stmt_outer(
                "first_stmt_rt",
                "rt_label",
                ["    if extra < 0:", "        raise ValueError('neg')"],
            ),
        },
    )
    _, rep_first = analyze_paths([repo_first], AnalyzeOptions(min_modules=1))
    clones_first = rep_first.hygiene.clones
    assert any(
        g.kind == "exact_block"
        and {s.symbol for s in g.sites} == {"first_stmt_sync", "first_stmt_rt"}
        for g in clones_first
    )
    assert not any(
        any(s.symbol.endswith("._first_inner") for s in g.sites) for g in clones_first
    )
