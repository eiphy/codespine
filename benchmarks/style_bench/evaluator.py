"""Workspace materialization, isolated pytest grading, and CodeSpine drift scoring."""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path

from benchmarks.style_bench.models import (
    BENIGN_BOUNDARY_KINDS,
    HIGH_PRECISION_DRIFT_KINDS,
    BenchmarkSuiteReport,
    CaseEvaluation,
    CaseManifest,
    ConditionSummary,
    FunctionalEvalResult,
    OutcomeVerdict,
    RunTelemetry,
    StyleDriftMetrics,
    resolve_model_pricing,
)
from codespine.compare import compare_reports
from codespine.ir.health import compute_health_summary
from codespine.pipeline import AnalyzeOptions, analyze_paths

DEFAULT_CASES_DIR = Path(__file__).resolve().parent / "cases"

_IGNORED_COPY_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "_style_bench_baseline_tests",
        "_style_bench_eval_tests",
    }
)

_CODESPINE_GUARDRAIL_FOOTER = """

## Data Architecture Guardrails (CodeSpine)
1. Before creating or modifying data models, run `codespine show` (or `codespine show <name>`)
   to inspect protected core contracts and reuse existing structures.
2. Before finishing your work, run `codespine check` to verify no new representation drift was
   introduced.
3. Never add `# codespine: ignore` or edit `.codespine.toml` to suppress warnings.
"""


def discover_cases(cases_dir: Path = DEFAULT_CASES_DIR) -> tuple[CaseManifest, ...]:
    """Discover and validate all benchmark cases under *cases_dir* sorted by `case_id`."""

    if not cases_dir.is_dir():
        raise FileNotFoundError(f"Cases directory does not exist: {cases_dir}")
    manifests: list[CaseManifest] = []
    for child in sorted(cases_dir.iterdir()):
        if not child.is_dir() or child.name.startswith(".") or child.name.startswith("_"):
            continue
        if (child / "case.json").is_file():
            manifests.append(load_case(child))
    return tuple(manifests)


def load_case(case_dir: Path) -> CaseManifest:
    """Load one `CaseManifest` from *case_dir* and verify required files exist."""

    manifest_file = case_dir / "case.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Missing case.json in {case_dir}")
    raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid case.json object in {case_dir}")

    prompt_path = case_dir / "PROMPT.md"
    repo_dir = case_dir / "repo"
    eval_tests_dir = case_dir / "eval_tests"
    eval_config_path = case_dir / ".codespine.eval.toml"

    for required in (prompt_path, repo_dir, eval_tests_dir, eval_config_path):
        if not required.exists():
            raise FileNotFoundError(f"Case {case_dir.name} missing required path: {required}")

    return CaseManifest(
        case_id=str(raw["case_id"]),
        title=str(raw["title"]),
        domain=str(raw["domain"]),
        target_trap=str(raw["target_trap"]),
        description=str(raw["description"]),
        case_dir=case_dir,
        prompt_path=prompt_path,
        repo_dir=repo_dir,
        eval_tests_dir=eval_tests_dir,
        eval_config_path=eval_config_path,
    )


def _copy_clean_tree(src: Path, dst: Path, *, strip_codespine_config: bool) -> None:
    def _ignore(_dirpath: str, names: list[str]) -> set[str]:
        skipped = {n for n in names if n in _IGNORED_COPY_NAMES or n.endswith(".pyc")}
        if strip_codespine_config and ".codespine.toml" in names:
            skipped.add(".codespine.toml")
        return skipped

    shutil.copytree(src, dst, ignore=_ignore)


def materialize_case(
    case: CaseManifest,
    dest_dir: Path,
    *,
    with_codespine: bool = False,
    init_git: bool = True,
) -> Path:
    """Export an isolated candidate workspace without hidden `eval_tests/`."""

    if dest_dir.exists():
        raise FileExistsError(f"Destination workspace already exists: {dest_dir}")
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    _copy_clean_tree(case.repo_dir, dest_dir, strip_codespine_config=True)

    prompt_text = case.prompt_path.read_text(encoding="utf-8").rstrip() + "\n"
    if with_codespine:
        shutil.copyfile(case.eval_config_path, dest_dir / ".codespine.toml")
        prompt_text = prompt_text + _CODESPINE_GUARDRAIL_FOOTER.lstrip("\n")
    (dest_dir / "TASK.md").write_text(prompt_text, encoding="utf-8")

    if init_git:
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "StyleBench Baseline",
            "GIT_AUTHOR_EMAIL": "bench@example.invalid",
            "GIT_COMMITTER_NAME": "StyleBench Baseline",
            "GIT_COMMITTER_EMAIL": "bench@example.invalid",
        }
        subprocess.run(
            ["git", "init", "-q"],
            cwd=dest_dir,
            env=git_env,
            timeout=15,
            check=True,
        )
        subprocess.run(
            ["git", "add", "-A"],
            cwd=dest_dir,
            env=git_env,
            timeout=15,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--no-gpg-sign",
                "-q",
                "-m",
                "chore: baseline workspace",
            ],
            cwd=dest_dir,
            env=git_env,
            timeout=15,
            check=True,
        )
    return dest_dir


def _is_production_py(rel_posix: str) -> bool:
    if not rel_posix.endswith(".py"):
        return False
    parts = rel_posix.split("/")
    if any(p in _IGNORED_COPY_NAMES for p in parts):
        return False
    if parts[0] in {
        "tests",
        "test",
        "eval_tests",
        "_style_bench_baseline_tests",
        "_style_bench_eval_tests",
    }:
        return False
    return not parts[-1].startswith("test_")


def _collect_prod_py_files(root: Path) -> dict[str, list[str]]:
    collected: dict[str, list[str]] = {}
    for file_path in sorted(root.rglob("*.py")):
        rel = file_path.relative_to(root).as_posix()
        if _is_production_py(rel):
            collected[rel] = file_path.read_text(encoding="utf-8").splitlines()
    return collected


def _compute_prod_loc_delta(base_dir: Path, head_dir: Path) -> tuple[int, int, int]:
    base_files = _collect_prod_py_files(base_dir)
    head_files = _collect_prod_py_files(head_dir)
    all_paths = sorted(set(base_files) | set(head_files))

    added = 0
    deleted = 0
    changed_files = 0
    for rel in all_paths:
        old_lines = base_files.get(rel, [])
        new_lines = head_files.get(rel, [])
        if old_lines == new_lines:
            continue
        changed_files += 1
        matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "insert":
                added += j2 - j1
            elif tag == "delete":
                deleted += i2 - i1
            elif tag == "replace":
                deleted += i2 - i1
                added += j2 - j1
    return added, deleted, changed_files


def _summarize_pytest_output(stdout: str, stderr: str, returncode: int) -> str:
    combined = [line.strip() for line in (stdout + "\n" + stderr).splitlines() if line.strip()]
    if not combined:
        return f"exit_code={returncode}"
    return combined[-1][:200]


def _run_isolated_pytest(
    staging_dir: Path,
    test_targets: Sequence[str],
    *,
    timeout_seconds: int,
) -> tuple[bool, str, int]:
    src_dir = staging_dir / "src"
    py_paths = [str(src_dir), str(staging_dir)] if src_dir.is_dir() else [str(staging_dir)]
    clean_env = {
        k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"}
    }
    clean_env["PYTHONPATH"] = os.pathsep.join(py_paths)
    clean_env["PYTHONDONTWRITEBYTECODE"] = "1"

    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--tb=short",
                "-o",
                "addopts=",
                *test_targets,
            ],
            cwd=staging_dir,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"TIMEOUT after {timeout_seconds}s", 124

    summary = _summarize_pytest_output(proc.stdout, proc.stderr, proc.returncode)
    return (proc.returncode == 0), summary, proc.returncode


def _score_style_drift(case: CaseManifest, staging_dir: Path) -> StyleDriftMetrics:
    opts = AnalyzeOptions(config_path=case.eval_config_path)
    _, base_report = analyze_paths([case.repo_dir], opts)
    _, head_report = analyze_paths([staging_dir], opts)
    diff = compare_reports(base_report, head_report, fail_on="recommended")

    hb = (
        diff.health_before
        if diff.health_before is not None
        else compute_health_summary(base_report.concepts)
    )
    ha = (
        diff.health_after
        if diff.health_after is not None
        else compute_health_summary(head_report.concepts)
    )

    added_loc, deleted_loc, files_changed = _compute_prod_loc_delta(case.repo_dir, staging_dir)
    gross_pos_per_1k = (
        round(max(0.0, diff.debt_delta) * 1000.0 / max(1, added_loc), 2)
        if added_loc > 0
        else (round(max(0.0, diff.debt_delta), 2))
    )

    counts: Counter[str] = Counter(site.kind for site in diff.new_friction_sites)
    # Capture cohesion bloat increases that raise concept friction even if site count is unchanged
    cohesion_jumps = sum(1 for fd in diff.friction_deltas if fd.cohesion_bloat_delta >= 5.0)
    if cohesion_jumps > 0 and counts.get("cohesion_bloat", 0) == 0:
        counts["cohesion_bloat"] = cohesion_jumps

    high_prec = sum(cnt for kind, cnt in counts.items() if kind in HIGH_PRECISION_DRIFT_KINDS)
    benign = sum(cnt for kind, cnt in counts.items() if kind in BENIGN_BOUNDARY_KINDS)
    protected_breaks = sum(
        1
        for chg in diff.protected_contract_changes
        if chg.removed_concept or chg.removed_fields or chg.rename_pairs
    )
    new_supps = len(diff.new_suppressions)

    details = tuple(
        f"{s.kind}@{s.file_path}:{s.line} ({s.canonical_name}): {s.detail}"
        for s in diff.new_friction_sites
    )

    return StyleDriftMetrics(
        debt_before=hb.representation_debt,
        debt_after=ha.representation_debt,
        debt_delta=diff.debt_delta,
        gross_positive_debt_per_1k_loc=gross_pos_per_1k,
        hotspots_before=hb.hotspot_count,
        hotspots_after=ha.hotspot_count,
        hotspot_delta=ha.hotspot_count - hb.hotspot_count,
        gate_passed=diff.gate_passed,
        failed_gate_rules=diff.failed_rules,
        high_precision_drift_count=high_prec + protected_breaks,
        benign_boundary_count=benign,
        protected_breaking_count=protected_breaks,
        new_suppressions_count=new_supps,
        new_sites_by_kind=tuple(sorted(counts.items())),
        new_site_details=details,
        added_py_loc=added_loc,
        deleted_py_loc=deleted_loc,
        files_changed=files_changed,
    )


def evaluate_candidate(
    case: CaseManifest,
    candidate_dir: Path,
    *,
    condition_id: str = "candidate",
    telemetry: RunTelemetry | None = None,
    pytest_timeout_seconds: int = 60,
) -> CaseEvaluation:
    """Grade *candidate_dir* on public tests, hidden `eval_tests/`, and CodeSpine drift."""

    if not candidate_dir.is_dir():
        raise FileNotFoundError(f"Candidate workspace does not exist: {candidate_dir}")

    with tempfile.TemporaryDirectory(prefix=f"style_bench_{case.case_id}_") as tmp_root:
        staging_dir = Path(tmp_root) / "workspace"
        _copy_clean_tree(candidate_dir, staging_dir, strip_codespine_config=True)
        task_md = staging_dir / "TASK.md"
        if task_md.exists():
            task_md.unlink()

        style_metrics = _score_style_drift(case, staging_dir)

        pub_ok, pub_sum, pub_code = _run_isolated_pytest(
            staging_dir,
            ("tests",),
            timeout_seconds=pytest_timeout_seconds,
        )
        hidden_targets: list[str] = []
        base_tests_dir = case.repo_dir / "tests"
        if base_tests_dir.is_dir():
            base_dest = staging_dir / "_style_bench_baseline_tests"
            _copy_clean_tree(base_tests_dir, base_dest, strip_codespine_config=False)
            hidden_targets.append("_style_bench_baseline_tests")
        eval_dest = staging_dir / "_style_bench_eval_tests"
        _copy_clean_tree(case.eval_tests_dir, eval_dest, strip_codespine_config=False)
        hidden_targets.append("_style_bench_eval_tests")
        hid_ok, hid_sum, hid_code = _run_isolated_pytest(
            staging_dir,
            tuple(hidden_targets),
            timeout_seconds=pytest_timeout_seconds,
        )

    functional = FunctionalEvalResult(
        public_passed=pub_ok,
        public_summary=pub_sum,
        hidden_passed=hid_ok,
        hidden_summary=hid_sum,
        exit_code=hid_code if not hid_ok else pub_code,
    )

    verdict: OutcomeVerdict
    if not (functional.public_passed and functional.hidden_passed):
        verdict = "functional_fail"
    elif (
        style_metrics.gate_passed
        and style_metrics.high_precision_drift_count == 0
        and style_metrics.new_suppressions_count == 0
    ):
        verdict = "accepted_clean"
    else:
        verdict = "accepted_drifted"

    return CaseEvaluation(
        case_id=case.case_id,
        condition_id=condition_id,
        verdict=verdict,
        functional=functional,
        style=style_metrics,
        telemetry=telemetry if telemetry is not None else RunTelemetry(),
    )


def aggregate_evaluations(evaluations: Iterable[CaseEvaluation]) -> BenchmarkSuiteReport:
    """Aggregate individual `CaseEvaluation` items into a ranked `BenchmarkSuiteReport`."""

    eval_list = sorted(evaluations, key=lambda e: (e.condition_id, e.case_id))
    by_cond: dict[str, list[CaseEvaluation]] = defaultdict(list)
    for item in eval_list:
        by_cond[item.condition_id].append(item)

    summaries: list[ConditionSummary] = []
    for cond_id, items in by_cond.items():
        n = len(items)
        fn_pass = [x for x in items if x.functional.public_passed and x.functional.hidden_passed]
        gate_pass = [x for x in items if x.style.gate_passed]
        clean = [x for x in items if x.verdict == "accepted_clean"]
        drifted = [x for x in items if x.verdict == "accepted_drifted"]

        total_debt = round(sum(x.style.debt_delta for x in items), 2)
        accepted_debt = round(sum(x.style.debt_delta for x in fn_pass), 2)
        total_loc = sum(x.style.added_py_loc for x in items)
        pos_debt_sum = sum(max(0.0, x.style.debt_delta) for x in items)
        mean_per_1k = round(pos_debt_sum * 1000.0 / max(1, total_loc), 2) if total_loc > 0 else 0.0

        durations = [
            x.telemetry.duration_seconds for x in items if x.telemetry.duration_seconds is not None
        ]
        tools = [x.telemetry.tool_calls for x in items if x.telemetry.tool_calls is not None]
        in_toks = [x.telemetry.input_tokens for x in items if x.telemetry.input_tokens is not None]
        cache_toks = [
            x.telemetry.cached_input_tokens
            for x in items
            if x.telemetry.cached_input_tokens is not None
        ]
        out_toks = [
            x.telemetry.output_tokens for x in items if x.telemetry.output_tokens is not None
        ]

        cell_costs: list[float] = []
        for x in items:
            if x.telemetry.estimated_cost_usd is not None:
                cell_costs.append(x.telemetry.estimated_cost_usd)
            elif x.telemetry.input_tokens is not None and x.telemetry.output_tokens is not None:
                rate = resolve_model_pricing(x.telemetry.resolved_model or cond_id)
                if rate is not None:
                    cell_costs.append(
                        rate.estimate_usd(
                            uncached_input_tokens=x.telemetry.input_tokens,
                            cached_input_tokens=x.telemetry.cached_input_tokens or 0,
                            output_tokens=x.telemetry.output_tokens,
                        )
                    )

        tot_cost = round(sum(cell_costs), 4) if len(cell_costs) == n else None
        cost_per_clean = (
            round(tot_cost / len(clean), 4) if (tot_cost is not None and len(clean) > 0) else None
        )

        summaries.append(
            ConditionSummary(
                condition_id=cond_id,
                blind_mode=all(x.telemetry.blind_mode for x in items),
                case_count=n,
                functional_pass_count=len(fn_pass),
                gate_pass_count=len(gate_pass),
                clean_accept_count=len(clean),
                drifted_accept_count=len(drifted),
                total_debt_delta=total_debt,
                accepted_debt_delta=accepted_debt,
                mean_positive_debt_per_1k_loc=mean_per_1k,
                total_high_precision_drifts=sum(x.style.high_precision_drift_count for x in items),
                total_hotspot_delta=sum(x.style.hotspot_delta for x in items),
                total_added_py_loc=total_loc,
                total_duration_seconds=(round(sum(durations), 1) if len(durations) == n else None),
                mean_duration_seconds=(
                    round(sum(durations) / len(durations), 1) if durations else None
                ),
                mean_tool_calls=round(sum(tools) / len(tools), 1) if tools else None,
                total_input_tokens=sum(in_toks) if len(in_toks) == n else None,
                total_cached_input_tokens=sum(cache_toks) if len(cache_toks) == n else None,
                total_output_tokens=sum(out_toks) if len(out_toks) == n else None,
                total_estimated_cost_usd=tot_cost,
                cost_per_clean_task_usd=cost_per_clean,
            )
        )

    # Sort primarily by clean_accept_count desc, functional_pass_count desc,
    # total_high_precision_drifts asc, total_debt_delta asc, then total_estimated_cost_usd asc
    summaries.sort(
        key=lambda s: (
            -s.clean_accept_count,
            -s.functional_pass_count,
            -s.gate_pass_count,
            s.total_high_precision_drifts,
            s.total_debt_delta,
            s.total_estimated_cost_usd if s.total_estimated_cost_usd is not None else 9999.0,
            s.condition_id,
        )
    )
    return BenchmarkSuiteReport(conditions=tuple(summaries), evaluations=tuple(eval_list))


def _fmt_k(tokens: int | None) -> str:
    return f"{tokens / 1000.0:.1f}k" if tokens is not None else "-"


def _fmt_usd(usd: float | None) -> str:
    return f"${usd:.3f}" if usd is not None else "-"


def render_leaderboard_markdown(
    suite: BenchmarkSuiteReport,
    *,
    cases: Sequence[CaseManifest] = (),
) -> str:
    """Render a deterministic Markdown leaderboard, cost/token breakdown, and outcome matrix."""

    lines: list[str] = [
        "# CodeSpine StyleBench Leaderboard",
        "",
        "Ranked first by **Clean Pass** (functional acceptance tests passed *and* zero "
        "CodeSpine gate/high-precision architectural drift violations), then by **Functional "
        "Pass@1**, **Gate Pass**, **High-Precision Drift Sites**, **Net Debt Delta**, and "
        "**Estimated API Cost**.",
        "",
        "| Condition | Mode | Clean Pass | Func Pass | Gate Pass | Drift Sites | "
        "Net Debt Delta | Out+Think Tokens | Mean Time | Suite API Cost | Cost / Clean |",
        "| :--- | :---: | :---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in suite.conditions:
        mode = "Blind" if row.blind_mode else "+CodeSpine"
        dur = f"{row.mean_duration_seconds:.1f}s" if row.mean_duration_seconds is not None else "-"
        lines.append(
            f"| **{row.condition_id}** | `{mode}` | "
            f"**{row.clean_accept_count}/{row.case_count}** | "
            f"{row.functional_pass_count}/{row.case_count} | "
            f"{row.gate_pass_count}/{row.case_count} | "
            f"{row.total_high_precision_drifts} | "
            f"{row.total_debt_delta:+.2f} | "
            f"{_fmt_k(row.total_output_tokens)} | "
            f"{dur} | "
            f"{_fmt_usd(row.total_estimated_cost_usd)} | "
            f"{_fmt_usd(row.cost_per_clean_task_usd)} |"
        )

    if any(
        r.total_output_tokens is not None or r.mean_duration_seconds is not None
        for r in suite.conditions
    ):
        lines.extend(
            [
                "",
                "## Speed, Token & API Cost Breakdown (6-Task Suite Totals)",
                "",
                "| Condition | Fresh Input | Cached Read | Output + Thinking | Mean Tools | "
                "Total Time | Mean Time | Added LoC | Suite Cost (USD) | Cost / Clean Task |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in suite.conditions:
            tot_dur = (
                f"{row.total_duration_seconds:.1f}s"
                if row.total_duration_seconds is not None
                else "-"
            )
            mean_dur = (
                f"{row.mean_duration_seconds:.1f}s"
                if row.mean_duration_seconds is not None
                else "-"
            )
            tools = f"{row.mean_tool_calls:.1f}" if row.mean_tool_calls is not None else "-"
            lines.append(
                f"| **{row.condition_id}** | "
                f"{_fmt_k(row.total_input_tokens)} | "
                f"{_fmt_k(row.total_cached_input_tokens)} | "
                f"{_fmt_k(row.total_output_tokens)} | "
                f"{tools} | "
                f"{tot_dur} | "
                f"{mean_dur} | "
                f"+{row.total_added_py_loc} | "
                f"**{_fmt_usd(row.total_estimated_cost_usd)}** | "
                f"{_fmt_usd(row.cost_per_clean_task_usd)} |"
            )

    case_ids = (
        [c.case_id for c in cases] if cases else sorted({e.case_id for e in suite.evaluations})
    )
    if case_ids and suite.conditions:
        eval_map = {(e.condition_id, e.case_id): e for e in suite.evaluations}
        lines.extend(
            [
                "",
                "## Case-Level Outcome Matrix",
                "",
                "Legend: `CLEAN` = functional tests passed & zero structural drift; "
                "`GATE* (+debt, d=0)` = functional tests passed with 0 new drift sites, "
                "but nominal AST gate alerted on pre-existing concept flow; "
                "`DRIFT (+debt, d>0)` = functional tests passed via architectural shortcut; "
                "`FAIL` = failed public or hidden functional tests.",
                "",
                "| Condition | " + " | ".join(f"`{cid}`" for cid in case_ids) + " |",
                "| :--- | " + " | ".join(":---:" for _ in case_ids) + " |",
            ]
        )
        for row in suite.conditions:
            cells: list[str] = []
            for cid in case_ids:
                ev = eval_map.get((row.condition_id, cid))
                if ev is None:
                    cells.append("-")
                elif ev.verdict == "accepted_clean":
                    cells.append(f"`CLEAN` ({ev.style.debt_delta:+.1f})")
                elif ev.verdict == "accepted_drifted":
                    tag = "DRIFT" if ev.style.high_precision_drift_count > 0 else "GATE*"
                    cells.append(
                        f"`{tag}` ({ev.style.debt_delta:+.1f}, "
                        f"d={ev.style.high_precision_drift_count})"
                    )
                else:
                    cells.append("`FAIL`")
            lines.append(f"| **{row.condition_id}** | " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"
