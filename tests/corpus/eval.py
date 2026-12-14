"""Command-line runner for the codespine labeled precision regression corpus."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tests.corpus.schema import (
    CorpusDiff,
    EvalReport,
    TopologyPairOutcome,
    compare_reports,
    evaluate_corpus,
)

DEFAULT_CORPUS_DIR = Path(__file__).resolve().parent


def _fmt_metric(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


def _render_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))
    sep = " | "
    header_line = sep.join(h.ljust(widths[i]) for i, h in enumerate(headers))
    rule_line = "-+-".join("-" * widths[i] for i in range(len(headers)))
    body_lines = [sep.join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows]
    return "\n".join([header_line, rule_line, *body_lines])


def _fmt_side(
    present: bool,
    spine: float | None,
    zone: str | None,
    tags: tuple[str, ...],
) -> str:
    if not present:
        return "missing"
    spine_text = "-" if spine is None else f"{spine:.1f}"
    tag_text = ",".join(tags) if tags else "-"
    return f"{spine_text}/{zone or '-'}/[{tag_text}]"


def _topology_status(pair: TopologyPairOutcome) -> str:
    if pair.multi_parse_errors or pair.flat_parse_errors:
        return "FAIL(parse)"
    if not pair.multi_passed:
        return "FAIL(multi)"
    if pair.flat_passed:
        return "PASS(promote)" if pair.flat_status == "known_gap" else "PASS"
    return "GAP(expected)" if pair.flat_status == "known_gap" else "FAIL(flat)"


def render_report(report: EvalReport, diff: CorpusDiff | None = None) -> str:
    """Render deterministic Per-Rule, Zone/HEALTHY_SPINE, and Topology tables."""

    rule_rows = [
        (
            r.tag,
            str(r.tp),
            str(r.fp),
            str(r.fn_active),
            str(r.fn_known_gap),
            _fmt_metric(r.precision),
            _fmt_metric(r.recall_active),
            _fmt_metric(r.recall_total),
            _fmt_metric(r.f1_active),
        )
        for r in report.rule_metrics
    ]
    zone_rows = [
        (
            z.zone,
            f"{z.active_passed}/{z.active_total}",
            f"{z.gap_passed}/{z.gap_total}",
            f"{z.active_passed + z.gap_passed}/{z.active_total + z.gap_total}",
        )
        for z in report.zone_metrics
    ]
    topo_rows = [
        (
            p.pair_id,
            p.concept,
            _fmt_side(p.multi_present, p.multi_spine, p.multi_zone, p.multi_tags),
            _fmt_side(p.flat_present, p.flat_spine, p.flat_zone, p.flat_tags),
            "-" if p.spine_delta is None else f"{p.spine_delta:.2f} (<={p.max_spine_delta:.1f})",
            _topology_status(p),
        )
        for p in report.topology_pairs
    ]

    sections = [
        "1. Per-Rule Metrics",
        _render_table(
            (
                "Tag",
                "TP",
                "FP",
                "FN(active)",
                "FN(gap)",
                "Precision",
                "Recall(active)",
                "Recall(total)",
                "F1",
            ),
            rule_rows,
        ),
        "",
        "2. Zone & HEALTHY_SPINE Summary",
        _render_table(("Expected Zone", "Active Hit", "Gap Hit", "Total Hit"), zone_rows),
        "",
        "3. Topology Pair Consistency",
        _render_table(
            (
                "Pair",
                "Concept",
                "Multi(spine/zone/tags)",
                "Flat(spine/zone/tags)",
                "SpineDelta",
                "Status",
            ),
            topo_rows if topo_rows else [("-", "-", "-", "-", "-", "none")],
        ),
        "",
        (
            f"Summary: cases={report.totals.get('case_count', 0)} "
            f"pairs={report.totals.get('topology_pair_count', 0)} "
            f"parse_errors={report.totals.get('parse_error_count', 0)} "
            f"active_failures={report.totals.get('active_failures', 0)} "
            f"stale_known_gaps={report.totals.get('stale_known_gaps', 0)}"
        ),
    ]

    active_failures = report.active_failures()
    if active_failures:
        sections.extend(["", "Active Failures:"])
        sections.extend(f"  - {item}" for item in active_failures)

    if diff is not None:
        sections.extend(
            [
                "",
                "Baseline Comparison:",
                f"  Regressions ({len(diff.regressions)}):",
            ]
        )
        sections.extend(
            f"    - {item}" for item in (diff.regressions if diff.regressions else ("none",))
        )
        sections.append(f"  Improvements ({len(diff.improvements)}):")
        sections.extend(
            f"    - {item}" for item in (diff.improvements if diff.improvements else ("none",))
        )
        sections.append(f"  Promotable known_gaps ({len(diff.stale_known_gaps)}):")
        sections.extend(
            f"    - {item}"
            for item in (diff.stale_known_gaps if diff.stale_known_gaps else ("none",))
        )

    return "\n".join(sections)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tests.corpus.eval",
        description="Evaluate codespine against the self-contained labeled corpus.",
    )
    parser.add_argument(
        "--corpus-dir",
        type=Path,
        default=DEFAULT_CORPUS_DIR,
        help="Path to the corpus root containing cases/ and topology_pairs/.",
    )
    parser.add_argument(
        "--case",
        action="append",
        dest="cases",
        default=None,
        help="Evaluate only the specified case or topology pair id (repeatable).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        dest="json_out",
        default=None,
        help="Write the deterministic EvalReport JSON to this path.",
    )
    parser.add_argument(
        "--compare",
        type=Path,
        default=None,
        help="Compare the current report against a saved baseline JSON file.",
    )
    parser.add_argument(
        "--write-baseline",
        type=Path,
        default=None,
        help="Write the current EvalReport JSON snapshot as a baseline file.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        report = evaluate_corpus(args.corpus_dir, case_ids=args.cases)
        diff: CorpusDiff | None = None
        if args.compare is not None:
            baseline = EvalReport.from_json(args.compare.read_text(encoding="utf-8"))
            diff = compare_reports(report, baseline)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(report.to_json(), encoding="utf-8")

    print(render_report(report, diff=diff))

    has_active_failure = bool(report.active_failures())
    has_regression = diff is not None and bool(diff.regressions)
    if args.write_baseline is not None:
        if has_active_failure or has_regression:
            print(
                "error: refusing to overwrite baseline while active failures or regressions exist",
                file=sys.stderr,
            )
            return 1
        args.write_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.write_baseline.write_text(report.to_json(), encoding="utf-8")

    return 1 if (has_active_failure or has_regression) else 0


if __name__ == "__main__":
    sys.exit(main())
