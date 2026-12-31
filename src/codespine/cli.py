"""Command-line entrypoint for codespine analysis, show, check, config init, and diff gates."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from codespine import __version__
from codespine._cli_commands import (
    AGENT_ONBOARDING_GUIDE,
    format_init_output,
    open_html_in_browser,
    resolve_git_base_report,
    run_check,
    run_show,
    write_html_for_open,
    write_text_output,
)
from codespine._git_snapshot import GitSnapshotError
from codespine.compare import GateRuleError, compare_reports, parse_fail_on_rules
from codespine.config import ConfigError, load_config, write_init_config
from codespine.discovery import TargetPathError
from codespine.ir.report import AnalysisReport, DataConcept
from codespine.pipeline import AnalyzeOptions, analyze_paths
from codespine.renderers import (
    BundleRenderer,
    DiffMarkdownRenderer,
    HtmlRenderer,
    JsonRenderer,
    MarkdownRenderer,
)

_FAIL_ON_HELP = (
    "Comma-separated gate rules (new-hotspot, worse-hotspot, new-shadow, "
    "new-private-bypass, new-exact-clone, new-oversized-func, debt-increase, "
    "recommended, any; recommended expands to "
    "new-hotspot,worse-hotspot,new-shadow,new-private-bypass,"
    "new-exact-clone,new-oversized-func)."
)


def _add_common_scan_args(
    subparser: argparse.ArgumentParser,
    *,
    default_min_modules: int | None,
    min_modules_help: str,
) -> None:
    subparser.add_argument(
        "--min-modules",
        type=int,
        default=default_min_modules,
        help=min_modules_help,
    )
    subparser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude paths matching glob pattern (repeatable).",
    )
    subparser.add_argument(
        "--include-tests",
        action="store_true",
        help="Include test directories and test_*.py files during discovery.",
    )
    subparser.add_argument(
        "--include-generated",
        action="store_true",
        help="Include auto-generated files (*_pb2.py and generated headers; skipped by default).",
    )
    subparser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Explicit path to .codespine.toml or pyproject.toml configuration.",
    )
    subparser.add_argument(
        "--no-config",
        action="store_true",
        help="Ignore config files on disk and run with built-in default preset.",
    )
    subparser.add_argument(
        "--ignore-components",
        action="store_true",
        help="Ignore configured components patterns while keeping all other config settings.",
    )


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level CLI parser for codespine."""

    parser = argparse.ArgumentParser(
        prog="codespine",
        description="Static analyzer for core data representations and representation friction.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    analyze_p = subparsers.add_parser(
        "analyze",
        help="Analyze one or more repository roots or Python files.",
    )
    analyze_p.add_argument(
        "targets",
        nargs="*",
        default=[Path(".")],
        type=Path,
        metavar="target_path",
        help="Target root directory or .py file(s) to scan (default: .).",
    )
    analyze_p.add_argument("--html", type=Path, help="Output path for standalone HTML dashboard.")
    analyze_p.add_argument(
        "--open",
        action="store_true",
        help="Open generated HTML dashboard in browser (writes temp file unless --html is set).",
    )
    analyze_p.add_argument("--md", type=Path, help="Output path for Agent Markdown brief.")
    analyze_p.add_argument("--json", type=Path, help="Output path for AnalysisReport JSON.")
    analyze_p.add_argument(
        "--bundle-dir",
        type=Path,
        help="Output directory for progressive Agent JSON bundle (index.json + concepts/*.json).",
    )
    analyze_p.add_argument("--facts-json", type=Path, help="Optional CodeFacts (IR 1) JSON dump.")
    analyze_p.add_argument(
        "--top", type=int, default=20, help="Max top items highlighted (default: 20)."
    )
    _add_common_scan_args(
        analyze_p,
        default_min_modules=2,
        min_modules_help="Minimum module reach for non-zombie concepts (default: 2).",
    )
    analyze_p.add_argument(
        "--md-token-budget",
        type=int,
        default=None,
        help="Approximate token budget for Markdown output (default: 4000 analyze, 1500 diff).",
    )
    analyze_p.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Compare head results against saved baseline AnalysisReport JSON.",
    )
    analyze_p.add_argument(
        "--git-base",
        type=str,
        default=None,
        help="Compare head results against a read-only git archive snapshot of GIT_REF.",
    )
    analyze_p.add_argument("--fail-on", type=str, default=None, help=_FAIL_ON_HELP)
    analyze_p.add_argument(
        "--diff-md",
        type=Path,
        default=None,
        help="Output path for concise diff Markdown report (with --baseline or --git-base).",
    )
    analyze_p.add_argument(
        "--diff-json",
        type=Path,
        default=None,
        help="Output path for DiffReport (`codespine-diff/v2`) JSON (with --baseline/--git-base).",
    )

    show_p = subparsers.add_parser(
        "show",
        help="Print cold-start architecture overview or inspect concepts matching QUERY.",
    )
    show_p.add_argument(
        "query",
        nargs="?",
        default=None,
        metavar="QUERY",
        help="Optional concept name, shell identifier, or config key to inspect.",
    )
    show_p.add_argument(
        "-t",
        "--target",
        action="append",
        type=Path,
        default=None,
        dest="targets",
        metavar="PATH",
        help="Target directory or .py file to scan (repeatable; default: .).",
    )
    show_p.add_argument(
        "--top",
        type=int,
        default=None,
        help="Max concepts/contracts displayed (default: 10 overview, 5 query).",
    )
    _add_common_scan_args(
        show_p,
        default_min_modules=None,
        min_modules_help="Minimum module reach (default: 2 overview, 1 query).",
    )
    show_p.add_argument(
        "--json",
        action="store_true",
        help="Output deterministic JSON to stdout instead of Markdown.",
    )

    check_p = subparsers.add_parser(
        "check",
        help="Compare working tree against a git preset ('latest', 'remote', 'main') or ref.",
    )
    check_p.add_argument(
        "targets",
        nargs="*",
        default=[Path(".")],
        type=Path,
        metavar="target_path",
        help="Target root directory or .py file(s) to scan (default: .).",
    )
    check_p.add_argument(
        "--base",
        type=str,
        default="latest",
        help="Git baseline preset ('latest', 'remote', 'main') or git ref (default: latest).",
    )
    check_p.add_argument("--fail-on", type=str, default="recommended", help=_FAIL_ON_HELP)
    check_p.add_argument(
        "--md-token-budget",
        type=int,
        default=1500,
        help="Approximate token budget for diff Markdown output (default: 1500).",
    )
    check_p.add_argument(
        "--diff-md",
        type=Path,
        default=None,
        help="Output path for concise diff Markdown report.",
    )
    check_p.add_argument(
        "--diff-json",
        type=Path,
        default=None,
        help="Output path for DiffReport (`codespine-diff/v2`) JSON.",
    )
    _add_common_scan_args(
        check_p,
        default_min_modules=2,
        min_modules_help="Minimum module reach for non-zombie concepts (default: 2).",
    )

    init_p = subparsers.add_parser(
        "init",
        help="Write a starter .codespine.toml configuration file.",
    )
    init_p.add_argument(
        "target_dir",
        nargs="?",
        type=Path,
        default=Path("."),
        help="Directory in which to create .codespine.toml (default: current directory).",
    )
    init_p.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write template to an explicit file path instead of TARGET_DIR/.codespine.toml.",
    )
    init_p.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing configuration file.",
    )
    init_p.add_argument(
        "--print-agent-guide",
        action="store_true",
        help="Print the Coding Agent onboarding prompt and guardrails without writing any file.",
    )

    diff_p = subparsers.add_parser(
        "diff",
        help="Compare two saved AnalysisReport JSON files and evaluate optional gate rules.",
    )
    diff_p.add_argument("base_json", type=Path, help="Path to baseline AnalysisReport JSON.")
    diff_p.add_argument("head_json", type=Path, help="Path to head AnalysisReport JSON.")
    diff_p.add_argument("--md", type=Path, default=None, help="Output path for diff Markdown.")
    diff_p.add_argument("--json", type=Path, default=None, help="Output path for DiffReport JSON.")
    diff_p.add_argument("--fail-on", type=str, default=None, help=_FAIL_ON_HELP)
    diff_p.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Explicit path to .codespine.toml or pyproject.toml configuration.",
    )
    diff_p.add_argument(
        "--no-config",
        action="store_true",
        help="Ignore config files on disk and run with built-in default preset.",
    )
    diff_p.add_argument(
        "--md-token-budget",
        type=int,
        default=1500,
        help="Approximate token budget for diff Markdown output (default: 1500).",
    )
    return parser


def _format_concept_rows(concepts: list[DataConcept], title: str, limit: int) -> list[str]:
    lines = [f"\n{title} ({len(concepts)}):"]
    if not concepts:
        lines.append("  (none)")
        return lines
    lines.append(f"  {'Concept':<28} {'Spine':>6} {'Friction':>8} {'Mods':>5}  Tags")
    lines.append(f"  {'-' * 28} {'-' * 6} {'-' * 8} {'-' * 5}  {'-' * 28}")
    for c in concepts[:limit]:
        tags = ",".join(c.pattern_tags) or "-"
        name = c.canonical_name[:28]
        lines.append(
            f"  {name:<28} {c.spine_score:>6.1f} {c.friction_score:>8.1f} "
            f"{c.spine_metrics.module_reach:>5}  {tags}"
        )
    if len(concepts) > limit:
        lines.append(f"  ... and {len(concepts) - limit} more")
    return lines


def format_terminal_summary(report: AnalysisReport, *, top: int) -> str:
    """Format concise stdout summary table when no artifact flags are passed."""

    s = report.stats
    zc = report.summary.zone_counts
    health = report.health
    debt_suffix = (
        f", total_debt={health.total_debt:.2f} "
        f"(representation_debt={health.representation_debt:.2f}, "
        f"hygiene_debt={health.hygiene_debt:.2f}), "
        f"weighted_mean_friction={health.weighted_mean_friction:.2f}, "
        f"suppressed={health.suppressed_count}, "
        f"exact_clones={health.exact_clone_count}, "
        f"structural_clones={health.structural_clone_count}, "
        f"oversized_funcs={health.oversized_function_count}"
        if health is not None
        else ""
    )
    lines = [
        (
            f"codespine summary: {s.module_count} modules, {s.type_count} types "
            f"(excluded_non_data={s.excluded_non_data_types}), "
            f"{s.function_count} functions, {s.concept_count} concepts, "
            f"entrypoints={s.entrypoint_count}, config_inputs={s.config_input_count}, "
            f"{s.parse_error_count} parse_errors"
        ),
        (
            f"zones: refactor_hotspot={zc.get('refactor_hotspot', 0)}, "
            f"healthy_spine={zc.get('healthy_spine', 0)}, "
            f"local_friction={zc.get('local_friction', 0)}, "
            f"normal={zc.get('normal', 0)}, "
            f"zombie={zc.get('zombie', 0)}{debt_suffix}"
        ),
    ]
    if report.entrypoints:
        lines.append(f"\nEntrypoints ({len(report.entrypoints)}):")
        for ep in report.entrypoints[: min(top, 8)]:
            lines.append(
                f"  {ep.entrypoint_id:<32} [{ep.kind}] "
                f"{ep.module_id}:{ep.symbol} (reach={ep.reachable_module_count} mods)"
            )
        if len(report.entrypoints) > min(top, 8):
            lines.append(f"  ... and {len(report.entrypoints) - min(top, 8)} more")
    if report.config_ingress:
        lines.append(f"\nConfig Ingress ({len(report.config_ingress)}):")
        for ci in report.config_ingress[: min(top, 8)]:
            lines.append(
                f"  {ci.key:<28} [{ci.source_kind}] status={ci.status} ({len(ci.sites)} site(s))"
            )
        if len(report.config_ingress) > min(top, 8):
            lines.append(f"  ... and {len(report.config_ingress) - min(top, 8)} more")
    hotspots = [c for c in report.concepts if c.zone == "refactor_hotspot"]
    local_frictions = [c for c in report.concepts if c.zone == "local_friction"]
    healthy = [c for c in report.concepts if c.zone == "healthy_spine"]
    zombies = [c for c in report.concepts if c.zone == "zombie"]
    lines.extend(_format_concept_rows(hotspots, "Top Refactor Hotspots", top))
    lines.extend(_format_concept_rows(local_frictions, "Local Friction", top))
    lines.extend(_format_concept_rows(healthy, "Healthy Spines (Protected)", top))
    lines.extend(_format_concept_rows(zombies, "Zombie Model Candidates", top))
    hyg = report.hygiene
    if hyg.clones or hyg.oversized_functions:
        lines.append(
            f"\nImplementation Hygiene (debt={hyg.summary.hygiene_debt:.2f}, "
            f"clones={len(hyg.clones)}, oversized={len(hyg.oversized_functions)}):"
        )
        for grp in hyg.clones[:top]:
            sites_str = ", ".join(f"{s.file_path}:{s.line}" for s in grp.sites[:3])
            lines.append(
                f"  [{grp.severity}] {grp.kind} ({grp.exec_lines}L, sim={grp.similarity:.2f}): "
                f"{sites_str}"
            )
        for fn in hyg.oversized_functions[:top]:
            lines.append(
                f"  [{fn.severity}] {fn.qualname} ({fn.file_path}:{fn.line}): "
                f"{fn.non_data_lines}L, {fn.branches}br, depth={fn.max_depth}"
            )
    return "\n".join(lines) + "\n"


def _run_init(args: argparse.Namespace) -> int:
    if args.print_agent_guide:
        sys.stdout.write(AGENT_ONBOARDING_GUIDE)
        return 0
    try:
        dest = write_init_config(
            args.target_dir,
            output=args.output,
            force=bool(args.force),
        )
    except (ConfigError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(format_init_output(dest))
    return 0


def _load_report_json(path: Path) -> AnalysisReport:
    if not path.is_file():
        raise ValueError(f"Report JSON file does not exist: {path}")
    return AnalysisReport.from_json(path.read_text(encoding="utf-8"))


def _run_diff(args: argparse.Namespace) -> int:
    if args.md_token_budget < 100:
        print(f"error: md_token_budget must be >= 100, got {args.md_token_budget}", file=sys.stderr)
        return 2
    try:
        fail_on_rules = parse_fail_on_rules(args.fail_on)
        active_cfg = load_config(
            [Path(".")],
            config_path=args.config,
            no_config=bool(args.no_config),
        )
        if args.config is None and not args.no_config and active_cfg.config_path is None:
            active_cfg = load_config([args.head_json])
        base_report = _load_report_json(args.base_json)
        head_report = _load_report_json(args.head_json)
        diff_report = compare_reports(
            base_report,
            head_report,
            fail_on=fail_on_rules,
            growth_delta_lines=active_cfg.hygiene.growth_delta_lines,
        )
    except (GateRuleError, ConfigError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    md_text = DiffMarkdownRenderer(token_budget=args.md_token_budget).render(diff_report)
    try:
        if args.json is not None:
            write_text_output(args.json, JsonRenderer().render_diff(diff_report) + "\n")
        if args.md is not None:
            write_text_output(args.md, md_text)
    except OSError as exc:
        print(f"error: failed writing diff artifact: {exc}", file=sys.stderr)
        return 2

    sys.stdout.write(md_text)
    return 0 if diff_report.gate_passed else 1


def _run_analyze(args: argparse.Namespace) -> int:
    has_compare = args.baseline is not None or args.git_base is not None
    if args.baseline is not None and args.git_base is not None:
        print("error: --baseline and --git-base cannot be used together", file=sys.stderr)
        return 2
    if not has_compare and (
        args.fail_on is not None or args.diff_md is not None or args.diff_json is not None
    ):
        print(
            "error: --fail-on, --diff-md, and --diff-json require --baseline or --git-base",
            file=sys.stderr,
        )
        return 2

    targets = list(args.targets) if args.targets else [Path(".")]
    analyze_budget = args.md_token_budget if args.md_token_budget is not None else 4000
    diff_budget = args.md_token_budget if args.md_token_budget is not None else 1500

    try:
        fail_on_rules = parse_fail_on_rules(args.fail_on)
        options = AnalyzeOptions(
            top=args.top,
            min_modules=args.min_modules,
            exclude=tuple(args.exclude),
            include_tests=bool(args.include_tests),
            include_generated=bool(args.include_generated),
            md_token_budget=analyze_budget,
            config_path=args.config,
            no_config=bool(args.no_config),
            ignore_components=bool(args.ignore_components),
        )
        active_cfg = load_config(
            targets, config_path=options.config_path, no_config=options.no_config
        )
        facts, report = analyze_paths(targets, options)
    except (GateRuleError, ConfigError, TargetPathError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for warning in report.scope_warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if report.stats.file_count == 0:
        print("error: no Python files discovered in any target", file=sys.stderr)
        return 2

    diff_report = None
    if has_compare:
        try:
            if args.baseline is not None:
                base_report = _load_report_json(args.baseline)
            else:
                assert args.git_base is not None
                base_report = resolve_git_base_report(targets, args.git_base, options)
            diff_report = compare_reports(
                base_report,
                report,
                fail_on=fail_on_rules,
                growth_delta_lines=active_cfg.hygiene.growth_delta_lines,
            )
        except (
            GitSnapshotError,
            ConfigError,
            TargetPathError,
            json.JSONDecodeError,
            ValueError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    written: list[str] = []
    html_to_open: Path | None = None
    try:
        if args.facts_json is not None:
            write_text_output(args.facts_json, facts.to_json() + "\n")
            written.append(f"facts-json={args.facts_json}")
        if args.json is not None:
            write_text_output(args.json, JsonRenderer().render(report) + "\n")
            written.append(f"json={args.json}")
        if args.bundle_dir is not None:
            manifest = BundleRenderer().write_bundle(report, args.bundle_dir)
            written.append(f"bundle-dir={manifest.bundle_dir}")
        if args.md is not None:
            md_text = MarkdownRenderer(token_budget=analyze_budget).render(report)
            write_text_output(args.md, md_text.rstrip() + "\n")
            written.append(f"md={args.md}")
        if args.open:
            html_to_open = write_html_for_open(report, args.html)
            written.append(f"html={html_to_open}")
        elif args.html is not None:
            write_text_output(args.html, HtmlRenderer().render(report))
            written.append(f"html={args.html}")
        if diff_report is not None:
            diff_md_text = DiffMarkdownRenderer(token_budget=diff_budget).render(diff_report)
            if args.diff_json is not None:
                write_text_output(args.diff_json, JsonRenderer().render_diff(diff_report) + "\n")
                written.append(f"diff-json={args.diff_json}")
            if args.diff_md is not None:
                write_text_output(args.diff_md, diff_md_text)
                written.append(f"diff-md={args.diff_md}")
    except OSError as exc:
        print(f"error: failed writing output artifact: {exc}", file=sys.stderr)
        return 2

    if html_to_open is not None:
        open_html_in_browser(html_to_open)

    if diff_report is not None:
        sys.stdout.write(DiffMarkdownRenderer(token_budget=diff_budget).render(diff_report))
        return 0 if diff_report.gate_passed else 1

    if (
        args.html is None
        and not args.open
        and args.md is None
        and args.json is None
        and args.bundle_dir is None
    ):
        sys.stdout.write(format_terminal_summary(report, top=options.top))
    else:
        s = report.stats
        zc = report.summary.zone_counts
        hs = report.hygiene.summary
        sys.stdout.write(
            f"codespine analyzed {s.module_count} modules ({s.concept_count} concepts, "
            f"entrypoints={s.entrypoint_count}, config_inputs={s.config_input_count}, "
            f"excluded_non_data={s.excluded_non_data_types}, "
            f"hotspots={zc.get('refactor_hotspot', 0)}, healthy={zc.get('healthy_spine', 0)}, "
            f"local_friction={zc.get('local_friction', 0)}, normal={zc.get('normal', 0)}, "
            f"zombies={zc.get('zombie', 0)}, exact_clones={hs.exact_clone_count}, "
            f"oversized_funcs={hs.oversized_function_count}, "
            f"parse_errors={s.parse_error_count}) -> {', '.join(written)}\n"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code (0 on success, 1 on gate failure, 2 on error)."""

    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    if args.command == "init":
        return _run_init(args)
    if args.command == "diff":
        return _run_diff(args)
    if args.command == "analyze":
        return _run_analyze(args)
    if args.command == "show":
        return run_show(args)
    if args.command == "check":
        return run_check(args)
    print(f"error: unsupported command {args.command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
