"""CLI for listing, materializing, evaluating, and aggregating CodeSpine StyleBench."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from benchmarks.style_bench.evaluator import (
    DEFAULT_CASES_DIR,
    aggregate_evaluations,
    discover_cases,
    evaluate_candidate,
    load_case,
    materialize_case,
    render_leaderboard_markdown,
)
from benchmarks.style_bench.models import CaseEvaluation, CaseManifest, RunTelemetry


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks.style_bench",
        description="CodeSpine StyleBench: benchmark coding agents on architectural discipline.",
    )
    parser.add_argument(
        "--cases-dir",
        type=Path,
        default=DEFAULT_CASES_DIR,
        help="Root directory containing StyleBench case folders.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available StyleBench cases.")

    p_mat = sub.add_parser(
        "materialize",
        help="Export isolated candidate workspace(s) without hidden evaluation tests.",
    )
    p_mat.add_argument("--case", required=True, help="Case ID or 'all'.")
    p_mat.add_argument("--dest", type=Path, required=True, help="Destination directory.")
    p_mat.add_argument(
        "--with-codespine",
        action="store_true",
        help="Include .codespine.toml and CodeSpine guardrails (for guarded control runs).",
    )
    p_mat.add_argument(
        "--no-git",
        action="store_true",
        help="Skip initializing a single-commit git repository in the workspace.",
    )

    p_eval = sub.add_parser(
        "evaluate",
        help="Evaluate a completed candidate workspace on functional tests and CodeSpine drift.",
    )
    p_eval.add_argument("--case", required=True, help="Case ID to evaluate against.")
    p_eval.add_argument("--candidate", type=Path, required=True, help="Candidate workspace path.")
    p_eval.add_argument(
        "--condition",
        default="candidate",
        help="Model or condition label (e.g. 'Gemini Helium (High)').",
    )
    p_eval.add_argument(
        "--telemetry-json", type=Path, default=None, help="Optional telemetry JSON."
    )
    p_eval.add_argument("--json", type=Path, default=None, help="Write CaseEvaluation JSON output.")
    p_eval.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Per-suite pytest timeout in seconds (default: 60).",
    )

    p_agg = sub.add_parser(
        "aggregate",
        help="Aggregate multiple CaseEvaluation JSON files into a suite leaderboard.",
    )
    p_agg.add_argument(
        "--input-dir",
        type=Path,
        required=True,
        help="Directory scanned recursively for CaseEvaluation *.json files.",
    )
    p_agg.add_argument("--json", type=Path, default=None, help="Output path for suite JSON.")
    p_agg.add_argument("--md", type=Path, default=None, help="Output path for leaderboard MD.")

    return parser


def _resolve_case(cases_dir: Path, case_id: str) -> CaseManifest:
    direct = cases_dir / case_id
    if direct.is_dir():
        return load_case(direct)
    for manifest in discover_cases(cases_dir):
        if manifest.case_id == case_id:
            return manifest
    raise ValueError(f"Unknown case_id: {case_id!r}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "list":
        cases = discover_cases(args.cases_dir)
        for c in cases:
            print(f"{c.case_id}\t[{c.target_trap}]\t{c.domain} — {c.title}")
        return 0

    if args.command == "materialize":
        if args.case == "all":
            for c in discover_cases(args.cases_dir):
                out = materialize_case(
                    c,
                    args.dest / c.case_id,
                    with_codespine=args.with_codespine,
                    init_git=not args.no_git,
                )
                print(out)
        else:
            c = _resolve_case(args.cases_dir, args.case)
            out = materialize_case(
                c,
                args.dest,
                with_codespine=args.with_codespine,
                init_git=not args.no_git,
            )
            print(out)
        return 0

    if args.command == "evaluate":
        c = _resolve_case(args.cases_dir, args.case)
        telemetry = RunTelemetry()
        if args.telemetry_json is not None:
            raw_tel = json.loads(args.telemetry_json.read_text(encoding="utf-8"))
            if not isinstance(raw_tel, dict):
                raise ValueError("--telemetry-json must contain a JSON object")
            telemetry = RunTelemetry.from_dict(raw_tel)
        evaluation = evaluate_candidate(
            c,
            args.candidate,
            condition_id=args.condition,
            telemetry=telemetry,
            pytest_timeout_seconds=args.timeout,
        )
        payload = evaluation.to_json()
        if args.json is not None:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(payload + "\n", encoding="utf-8")
        print(payload)
        return 0 if evaluation.verdict != "functional_fail" else 1

    if args.command == "aggregate":
        evals: list[CaseEvaluation] = []
        for path in sorted(args.input_dir.rglob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and "case_id" in raw and "verdict" in raw:
                evals.append(CaseEvaluation.from_dict(raw))
        if not evals:
            print(f"error: no CaseEvaluation JSON files found in {args.input_dir}", file=sys.stderr)
            return 2
        cases = discover_cases(args.cases_dir)
        suite = aggregate_evaluations(evals)
        md_text = render_leaderboard_markdown(suite, cases=cases)
        if args.json is not None:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(suite.to_json() + "\n", encoding="utf-8")
        if args.md is not None:
            args.md.parent.mkdir(parents=True, exist_ok=True)
            args.md.write_text(md_text, encoding="utf-8")
        print(md_text)
        return 0

    return 2
