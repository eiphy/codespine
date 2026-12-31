"""Command handlers and browser/onboarding helpers for codespine CLI subcommands."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import webbrowser
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from codespine._git_snapshot import (
    GitSnapshotError,
    checkout_git_snapshot,
    resolve_git_base_ref,
)
from codespine.compare import GateRuleError, compare_reports, parse_fail_on_rules
from codespine.config import CodeSpineConfig, ConfigError, load_config
from codespine.discovery import TargetPathError
from codespine.ir.report import AnalysisReport
from codespine.pipeline import AnalyzeOptions, analyze_paths
from codespine.renderers import (
    DiffMarkdownRenderer,
    HtmlRenderer,
    JsonRenderer,
    ShowMarkdownRenderer,
)

AGENT_ONBOARDING_GUIDE = (
    "1. Prompt your Coding Agent to tune `.codespine.toml`:\n\n"
    "   Inspect this repository layout, entrypoints, and modules, then refine `.codespine.toml`\n"
    "   (`components`, `exclude`, `config_modules`, `ignore_types`) so boundaries match the\n"
    "   codebase. Run `codespine show` to verify core contracts and add the guardrail rules\n"
    "   below to `CLAUDE.md` or `AGENTS.md`.\n\n"
    "2. Add these guardrail rules to `CLAUDE.md` / `AGENTS.md`:\n\n"
    "   - Before creating or modifying data models, run `codespine show` (or\n"
    "     `codespine show <Concept>`) to inspect protected `HEALTHY_SPINE` contracts and\n"
    "     reuse existing structures.\n"
    "   - Before finishing your work, run `codespine check` (or `codespine check --base main`)\n"
    "     to verify no new representation drift was introduced.\n"
    "   - Whenever `codespine` flags a concept or drift site, read the flagged `file:line`\n"
    "     source code first to distinguish intentional boundary semantics from accidental\n"
    "     duplication before refactoring (never add `# codespine: ignore` without human\n"
    "     approval).\n"
)


def format_init_output(dest: Path) -> str:
    """Format stdout message after writing `.codespine.toml`, keeping line 1 `wrote <dest>`."""

    return f"wrote {dest}\n\nNext steps:\n{AGENT_ONBOARDING_GUIDE}"


def write_text_output(path: Path, content: str) -> None:
    """Create parent directories if needed and write UTF-8 text output."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def write_html_for_open(report: AnalysisReport, html_path: Path | None) -> Path:
    """Write HTML dashboard to *html_path* or a system temporary file for `--open`."""

    rendered = HtmlRenderer().render(report)
    if html_path is not None:
        write_text_output(html_path, rendered)
        return html_path

    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="codespine-report-",
        suffix=".html",
        delete=False,
    ) as tmp:
        tmp.write(rendered)
        return Path(tmp.name)


def open_html_in_browser(html_path: Path) -> None:
    """Attempt to open *html_path* in the default browser without failing headless runs."""

    resolved = html_path.resolve()
    try:
        opened = webbrowser.open(resolved.as_uri())
    except (webbrowser.Error, OSError) as exc:
        print(
            f"note: could not open browser automatically ({exc}); open {resolved} manually",
            file=sys.stderr,
        )
        return
    if not opened:
        print(
            f"note: could not open browser automatically; open {resolved} manually",
            file=sys.stderr,
        )


def _remap_base_dir(cfg: CodeSpineConfig, snap_repo_root: Path, snap_root: Path) -> CodeSpineConfig:
    if cfg.base_dir is None:
        return cfg
    try:
        rel_base = cfg.base_dir.resolve().relative_to(snap_repo_root.resolve())
    except ValueError:
        return cfg
    return replace(cfg, base_dir=(snap_root / rel_base).resolve())


def _resolve_ws_import_root(target: Path, repo_root: Path) -> Path:
    cur = target.parent if target.is_file() else target
    while cur != repo_root and cur.parent != cur and (cur / "__init__.py").is_file():
        cur = cur.parent
    return cur


def _mapped_target_roots(
    targets: Sequence[Path],
    repo_root: Path,
    snapshot_root: Path,
    mapped_targets: Sequence[Path],
) -> tuple[str, ...]:
    resolved_repo = repo_root.resolve()
    roots: list[str] = []
    for idx, target in enumerate(targets):
        resolved = target.resolve()
        mapped: Path | None = None
        if resolved.exists():
            ws_root = _resolve_ws_import_root(resolved, resolved_repo)
            try:
                rel = ws_root.relative_to(resolved_repo)
            except ValueError:
                mapped = None
            else:
                mapped = (snapshot_root / rel).resolve()
        if mapped is None:
            mapped = mapped_targets[idx] if idx < len(mapped_targets) else snapshot_root
        roots.append(str(mapped))
    return tuple(dict.fromkeys(roots))


def resolve_git_base_report(
    targets: Sequence[Path],
    git_ref: str,
    options: AnalyzeOptions,
) -> AnalysisReport:
    """Analyze a read-only git archive snapshot of *targets* at *git_ref*."""

    with checkout_git_snapshot(tuple(targets), git_ref) as snap:
        mapped_roots = _mapped_target_roots(
            targets, snap.repo_root, snap.snapshot_root, snap.mapped_targets
        )
        existing_mapped = [p for p in snap.mapped_targets if p.exists()]
        if not existing_mapped:
            return AnalysisReport(targets=mapped_roots)

        base_config: CodeSpineConfig | None = None
        if not options.no_config:
            head_cfg = (
                options.config
                if options.config is not None
                else load_config(targets, config_path=options.config_path, no_config=False)
            )
            remapped_cfg = _remap_base_dir(head_cfg, snap.repo_root, snap.snapshot_root)
            if options.config_path is None:
                snap_cfg = load_config(existing_mapped, config_path=None, no_config=False)
                base_config = replace(
                    remapped_cfg,
                    suppress=snap_cfg.suppress,
                    config_path=snap_cfg.config_path,
                )
            else:
                base_config = remapped_cfg

        base_options = AnalyzeOptions(
            top=options.top,
            min_modules=options.min_modules,
            exclude=options.exclude,
            include_tests=options.include_tests,
            include_generated=options.include_generated,
            md_token_budget=options.md_token_budget,
            config_path=None,
            no_config=options.no_config,
            ignore_components=options.ignore_components,
            config=base_config,
        )
        _facts, base_report = analyze_paths(existing_mapped, base_options)
        if base_report.stats.file_count == 0:
            return AnalysisReport(targets=mapped_roots)
        return replace(base_report, targets=mapped_roots)


def run_show(args: argparse.Namespace) -> int:
    """Execute `codespine show [query]` and write Markdown or JSON to stdout."""

    raw_query: str | None = args.query
    cleaned_query = raw_query.strip() if raw_query is not None else ""
    has_query = bool(cleaned_query)
    effective_top = args.top if args.top is not None else (5 if has_query else 10)
    effective_min_modules = (
        args.min_modules if args.min_modules is not None else (1 if has_query else 2)
    )
    targets = list(args.targets) if args.targets else [Path(".")]

    try:
        options = AnalyzeOptions(
            top=effective_top,
            min_modules=effective_min_modules,
            exclude=tuple(args.exclude),
            include_tests=bool(args.include_tests),
            include_generated=bool(args.include_generated),
            config_path=args.config,
            no_config=bool(args.no_config),
            ignore_components=bool(args.ignore_components),
        )
        _facts, report = analyze_paths(targets, options)
    except (ConfigError, TargetPathError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for warning in report.scope_warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if report.stats.file_count == 0:
        print("error: no Python files discovered in any target", file=sys.stderr)
        return 2

    renderer = ShowMarkdownRenderer(
        query=cleaned_query if has_query else None,
        top=effective_top,
    )
    if args.json:
        sys.stdout.write(renderer.render_json(report))
    else:
        sys.stdout.write(renderer.render(report))
    return 0


def run_check(args: argparse.Namespace) -> int:
    """Execute `codespine check [targets ...]` against a git baseline preset or ref."""

    if args.md_token_budget < 100:
        print(
            f"error: md_token_budget must be >= 100, got {args.md_token_budget}",
            file=sys.stderr,
        )
        return 2

    targets = list(args.targets) if args.targets else [Path(".")]
    try:
        fail_on_rules = parse_fail_on_rules(args.fail_on)
        options = AnalyzeOptions(
            min_modules=args.min_modules,
            exclude=tuple(args.exclude),
            include_tests=bool(args.include_tests),
            include_generated=bool(args.include_generated),
            md_token_budget=args.md_token_budget,
            config_path=args.config,
            no_config=bool(args.no_config),
            ignore_components=bool(args.ignore_components),
        )
        active_cfg = load_config(
            targets, config_path=options.config_path, no_config=options.no_config
        )
        _facts, report = analyze_paths(targets, options)
    except (GateRuleError, ConfigError, TargetPathError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for warning in report.scope_warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if report.stats.file_count == 0:
        print("error: no Python files discovered in any target", file=sys.stderr)
        return 2

    try:
        base_ref, display_label = resolve_git_base_ref(tuple(targets), args.base)
        base_report = resolve_git_base_report(targets, base_ref, options)
        diff_report = compare_reports(
            base_report,
            report,
            fail_on=fail_on_rules,
            growth_delta_lines=active_cfg.hygiene.growth_delta_lines,
        )
    except (
        GitSnapshotError,
        GateRuleError,
        ConfigError,
        TargetPathError,
        json.JSONDecodeError,
        ValueError,
        OSError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    diff_md_text = DiffMarkdownRenderer(
        token_budget=args.md_token_budget,
        headline_prefix=f"codespine check (vs {display_label})",
    ).render(diff_report)
    try:
        if args.diff_json is not None:
            write_text_output(args.diff_json, JsonRenderer().render_diff(diff_report) + "\n")
        if args.diff_md is not None:
            write_text_output(args.diff_md, diff_md_text)
    except OSError as exc:
        print(f"error: failed writing output artifact: {exc}", file=sys.stderr)
        return 2

    sys.stdout.write(diff_md_text)
    return 0 if diff_report.gate_passed else 1
