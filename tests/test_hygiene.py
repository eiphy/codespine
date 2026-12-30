"""Focused tests for v0.2.0 Implementation Hygiene, unified debt, and dual-track gating."""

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
from codespine.config import ConfigError, HygieneConfig, load_config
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
        lines.append(f"    if len(items) > {idx}:")
        lines.append(f"        total += items[0] + {idx}")
    for idx in range(extra_flat_lines):
        lines.append(f"    total += {idx + 1}")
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

    # Same-file-only duplicate in isolation produces zero clones
    single_repo = _write_tree(
        tmp_path / "single_repo",
        {"only.py": same_file},
    )
    _, single_rep = analyze_paths([single_repo], AnalyzeOptions(min_modules=1))
    assert single_rep.hygiene.clones == ()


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
            + _make_branched_function("new_mid_fn", branches_target=16, extra_flat_lines=300),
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
    from codespine.analysis.hygiene import _tokenize_code_lines, analyze_hygiene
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
    # penetrating nested def / class / lambda; multiline f-string span via _tokenize_code_lines.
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
    code_lines = _tokenize_code_lines(branch_src)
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

    hygiene_path = (
        Path(__file__).resolve().parents[1] / "src" / "codespine" / "analysis" / "hygiene.py"
    )
    hygiene_tree = ast.parse(hygiene_path.read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(hygiene_tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module or ""
        for node in ast.walk(hygiene_tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert "copy" not in imported
    attr_calls = {
        node.attr for node in ast.walk(hygiene_tree) if isinstance(node, ast.Attribute)
    }
    assert "deepcopy" not in attr_calls
    assert "dump" not in attr_calls
    assert "_AstAlphaNormalizer" not in {
        node.name for node in ast.walk(hygiene_tree) if isinstance(node, ast.ClassDef)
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
    ta_info = _serialize_normalized(
        ast.parse("type AliasA = int").body, frozenset(), strip_literals=False
    )
    assert ta_info[1] == 5
    assert _digest("type AliasA = list[int]") != _digest("type AliasB = list[int]")
    assert len({
        _digest("type _A[T: int] = int"),
        _digest("type _A[T = int] = int"),
        _digest("type _A[T] = int"),
    }) == 3
    assert _digest("type _A[**P] = int") != _digest("type _A[*Ts] = int")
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
