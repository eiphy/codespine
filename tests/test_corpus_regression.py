"""Regression gate, schema tests, baseline drift check, and purity guard for tests/corpus."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

from codespine.ir._report_items import _PATTERN_TAGS
from tests.corpus import eval as corpus_eval
from tests.corpus.schema import (
    AssertionOutcome,
    CaseEvaluation,
    EvalReport,
    TopologyPairOutcome,
    compare_reports,
    evaluate_corpus,
    load_corpus,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_ROOT = REPO_ROOT / "tests" / "corpus"
BASELINE_PATH = CORPUS_ROOT / "baseline.json"


def _write_case(
    root: Path,
    case_id: str,
    manifest: str,
    files: dict[str, str] | None = None,
) -> Path:
    case_dir = root / "cases" / case_id
    src_dir = case_dir / "src"
    if files is not None:
        src_dir.mkdir(parents=True, exist_ok=True)
        for rel, body in files.items():
            target = src_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body.lstrip("\n"), encoding="utf-8")
    else:
        case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / "case.toml").write_text(manifest.lstrip("\n"), encoding="utf-8")
    return case_dir


def test_load_corpus_schema_validation(tmp_path: Path) -> None:
    sample_files = {"pkg/mod.py": "x = 1\n"}

    bad_tag_root = tmp_path / "bad_tag"
    _write_case(
        bad_tag_root,
        "c_tag",
        """
id = "c_tag"
title = "Bad tag"
category = "rule_pair"
description = "Invalid PatternTag enum."

[[tag_assertions]]
concept = "Item"
match_by = "shell_name"
tag = "NOT_A_REAL_TAG"
expect = "present"
rationale = "Should fail schema validation."
""",
        sample_files,
    )
    with pytest.raises(ValueError, match="invalid PatternTag"):
        load_corpus(bad_tag_root)

    bad_zone_root = tmp_path / "bad_zone"
    _write_case(
        bad_zone_root,
        "c_zone",
        """
id = "c_zone"
title = "Bad zone"
category = "zone"
description = "Invalid ConceptZone enum."

[[zone_assertions]]
concept = "Item"
match_by = "shell_name"
expected_zone = "unknown_zone"
rationale = "Should fail schema validation."
""",
        sample_files,
    )
    with pytest.raises(ValueError, match="invalid ConceptZone"):
        load_corpus(bad_zone_root)

    bad_match_root = tmp_path / "bad_match"
    _write_case(
        bad_match_root,
        "c_match",
        """
id = "c_match"
title = "Bad match_by"
category = "rule_pair"
description = "Invalid match_by mode."

[[tag_assertions]]
concept = "Item"
match_by = "fuzzy_substring"
tag = "PRIVATE_BYPASS"
expect = "present"
rationale = "Should fail schema validation."
""",
        sample_files,
    )
    with pytest.raises(ValueError, match="match_by invalid"):
        load_corpus(bad_match_root)

    missing_src_root = tmp_path / "missing_src"
    _write_case(
        missing_src_root,
        "c_nosrc",
        """
id = "c_nosrc"
title = "Missing src dir"
category = "rule_pair"
description = "Case lacks src directory."
""",
        files=None,
    )
    with pytest.raises(ValueError, match="missing source directory"):
        load_corpus(missing_src_root)

    mismatch_id_root = tmp_path / "mismatch_id"
    _write_case(
        mismatch_id_root,
        "dir_name",
        """
id = "other_name"
title = "Mismatched id"
category = "rule_pair"
description = "ID differs from directory name."
""",
        sample_files,
    )
    with pytest.raises(ValueError, match="does not match directory name"):
        load_corpus(mismatch_id_root)

    missing_flat_root = tmp_path / "missing_flat"
    pair_dir = missing_flat_root / "topology_pairs" / "p_one"
    (pair_dir / "multi").mkdir(parents=True)
    (pair_dir / "pair.toml").write_text(
        """
id = "p_one"
title = "Missing flat"
description = "Topology pair lacks flat directory."
""".lstrip("\n"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="missing flat directory"):
        load_corpus(missing_flat_root)


def test_corpus_full_regression_and_no_stale_known_gaps() -> None:
    cases, pairs = load_corpus(CORPUS_ROOT)
    assert len(cases) >= 22
    assert len(pairs) >= 2

    covered_tp: set[str] = set()
    covered_fp_guard: set[str] = set()
    for case in cases:
        for assertion in case.tag_assertions:
            if assertion.status == "active" and assertion.expect == "present":
                covered_tp.add(assertion.tag)
            if assertion.status == "active" and assertion.expect == "absent":
                covered_fp_guard.add(assertion.tag)
    assert covered_tp == set(_PATTERN_TAGS)
    assert covered_fp_guard == set(_PATTERN_TAGS)

    report = evaluate_corpus(CORPUS_ROOT)
    assert report.totals["unexpected_parse_error_cases"] == 0
    assert report.totals["parse_error_count"] == 0
    assert report.active_failures() == ()
    assert report.totals["fp"] == 0
    assert report.totals["fn_active"] == 0
    assert report.totals["fn_known_gap"] == 0

    stale = report.stale_known_gaps()
    assert not stale, (
        "One or more known_gap assertions now pass; promote status to 'active' "
        f"and refresh baseline.json: {stale}"
    )


def test_known_gap_promotion_guard_detects_newly_passing_gap(tmp_path: Path) -> None:
    _write_case(
        tmp_path,
        "promoted_case",
        """
id = "promoted_case"
title = "Already-passing known gap"
category = "known_gap"
description = "Verifies stale_known_gaps flags passing known_gap assertions."

[[tag_assertions]]
concept = "LedgerToken"
match_by = "shell_name"
tag = "PRIVATE_BYPASS"
expect = "present"
status = "known_gap"
rationale = "Already fixed in multi-component layout."
""",
        {
            "auth/_internal.py": (
                "from dataclasses import dataclass\n\n"
                "@dataclass\nclass LedgerToken:\n    token_id: str\n    issuer: str\n"
            ),
            "api/handler.py": (
                "from auth._internal import LedgerToken\n\n"
                "def read(tok: LedgerToken) -> str:\n    return tok.issuer\n"
            ),
        },
    )
    pair_dir = tmp_path / "topology_pairs" / "promoted_pair"
    for side in ("multi", "flat"):
        target = pair_dir / side
        (target / "auth").mkdir(parents=True)
        (target / "api").mkdir(parents=True)
        (target / "auth" / "_internal.py").write_text(
            "from dataclasses import dataclass\n\n"
            "@dataclass\nclass SecretItem:\n    item_id: str\n    owner: str\n",
            encoding="utf-8",
        )
        (target / "api" / "use.py").write_text(
            "from auth._internal import SecretItem\n\n"
            "def read(x: SecretItem) -> str:\n    return x.owner\n",
            encoding="utf-8",
        )
    (pair_dir / "pair.toml").write_text(
        """
id = "promoted_pair"
title = "Already-matching flat topology"
description = "Both sides match, so flat_status = known_gap must be promoted."

[[pair_checks]]
concept = "SecretItem"
match_by = "shell_name"
expected_multi_tags = ["PRIVATE_BYPASS"]
expected_multi_zone = "normal"
expected_flat_tags = ["PRIVATE_BYPASS"]
expected_flat_zone = "normal"
max_spine_delta = 5.0
flat_status = "known_gap"
rationale = "Should trigger promotion guard."
""".lstrip("\n"),
        encoding="utf-8",
    )

    report = evaluate_corpus(tmp_path)
    stale = report.stale_known_gaps()
    assert len(stale) == 2
    assert any("promote status from known_gap to active" in item for item in stale)
    assert any("promote flat_status from known_gap to active" in item for item in stale)


def test_eval_report_json_roundtrip_and_compare_reports() -> None:
    baseline = EvalReport.from_json(BASELINE_PATH.read_text(encoding="utf-8"))
    roundtripped = EvalReport.from_json(baseline.to_json())
    assert roundtripped == baseline

    mutated_cases = []
    injected_fp = False
    dropped_tp = False
    for case in baseline.cases:
        new_tags = []
        for out in case.tag_outcomes:
            if not injected_fp and out.status == "active" and out.expect == "absent" and out.passed:
                new_tags.append(replace(out, passed=False, actual="present"))
                injected_fp = True
            elif (
                not dropped_tp and out.status == "active" and out.expect == "present" and out.passed
            ):
                new_tags.append(replace(out, passed=False, actual="absent"))
                dropped_tp = True
            else:
                new_tags.append(out)
        mutated_cases.append(replace(case, tag_outcomes=tuple(new_tags)))

    assert injected_fp and dropped_tp
    mutated_rules = tuple(
        replace(r, recall_total=0.0) if r.tag == "CONFIG_SPRAWL" else r
        for r in baseline.rule_metrics
    )
    synthetic_gap_out = AssertionOutcome(
        case_id="synthetic_gap_case",
        assertion_kind="tag",
        concept="SynthGapItem",
        match_by="shell_name",
        target="PARALLEL_SHADOWS",
        expect="present",
        status="known_gap",
        passed=False,
        actual="absent",
        rationale="Synthetic failing known_gap assertion for promotion guard test.",
    )
    synthetic_gap_case = CaseEvaluation(
        case_id="synthetic_gap_case",
        category="known_gap",
        parse_error_count=0,
        allow_parse_errors=False,
        concept_count=1,
        zone_counts={"normal": 1},
        tag_outcomes=(synthetic_gap_out,),
        zone_outcomes=(),
        bound_outcomes=(),
    )
    synthetic_gap_pair = TopologyPairOutcome(
        pair_id="synthetic_gap_pair",
        concept="SynthItem",
        match_by="shell_name",
        multi_present=True,
        multi_spine=60.0,
        multi_zone="healthy_spine",
        multi_tags=("HEALTHY_SPINE",),
        multi_passed=True,
        multi_parse_errors=0,
        flat_present=True,
        flat_spine=45.0,
        flat_zone="normal",
        flat_tags=(),
        flat_passed=False,
        flat_parse_errors=0,
        spine_delta=15.0,
        max_spine_delta=1.0,
        flat_status="known_gap",
        rationale="Synthetic failing known_gap pair for promotion guard test.",
    )
    base_with_gap = replace(
        baseline,
        cases=(*baseline.cases, synthetic_gap_case),
        topology_pairs=(*baseline.topology_pairs, synthetic_gap_pair),
    )
    mutated_cases.append(
        replace(
            synthetic_gap_case,
            tag_outcomes=(replace(synthetic_gap_out, passed=True, actual="present"),),
        )
    )
    mutated_pairs = (
        *baseline.topology_pairs,
        replace(synthetic_gap_pair, spine_delta=0.0, flat_passed=True),
    )
    current = replace(
        base_with_gap,
        cases=tuple(mutated_cases),
        rule_metrics=mutated_rules,
        topology_pairs=mutated_pairs,
    )
    diff = compare_reports(current, base_with_gap)
    assert any("assertion_regressed:" in item for item in diff.regressions)
    assert any("recall_total_dropped: CONFIG_SPRAWL" in item for item in diff.regressions)
    assert any("assertion_now_passing:" in item for item in diff.improvements)
    assert any("topology_flat_fixed:" in item for item in diff.improvements)
    assert len(diff.stale_known_gaps) == 2

    # Demoting a passing active assertion to a failing known_gap must still regress.
    demoted_cases = []
    demoted = False
    for case in baseline.cases:
        new_tags = []
        for out in case.tag_outcomes:
            if not demoted and out.status == "active" and out.passed:
                new_tags.append(replace(out, status="known_gap", passed=False, actual="absent"))
                demoted = True
            else:
                new_tags.append(out)
        demoted_cases.append(replace(case, tag_outcomes=tuple(new_tags)))
    assert demoted
    demote_diff = compare_reports(replace(baseline, cases=tuple(demoted_cases)), baseline)
    assert any("assertion_regressed:" in item for item in demote_diff.regressions)

    # Adding a new known_gap miss lowers recall_total without triggering a false regression.
    diluted_rules = tuple(
        replace(r, fn_known_gap=r.fn_known_gap + 1, recall_total=0.5)
        if r.tag == "CONFIG_SPRAWL"
        else r
        for r in baseline.rule_metrics
    )
    diluted_diff = compare_reports(replace(baseline, rule_metrics=diluted_rules), baseline)
    assert diluted_diff.regressions == ()


def test_topology_parse_errors_and_cli_error_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pair_dir = tmp_path / "topology_pairs" / "broken_pair"
    (pair_dir / "multi").mkdir(parents=True)
    (pair_dir / "flat").mkdir(parents=True)
    (pair_dir / "multi" / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    (pair_dir / "flat" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (pair_dir / "pair.toml").write_text(
        """
id = "broken_pair"
title = "Broken syntax pair"
description = "Verifies topology parse errors are counted and fail evaluation."

[[pair_checks]]
concept = "Missing"
match_by = "shell_name"
expected_multi_tags = []
expected_multi_zone = "normal"
expected_flat_tags = []
expected_flat_zone = "normal"
max_spine_delta = 5.0
flat_status = "known_gap"
rationale = "Parse error must still be surfaced on the pair outcome."
""".lstrip("\n"),
        encoding="utf-8",
    )
    bad_report = evaluate_corpus(tmp_path)
    assert bad_report.totals["parse_error_count"] == 1
    assert bad_report.totals["unexpected_parse_error_cases"] == 1
    assert any("unexpected topology parse errors" in msg for msg in bad_report.active_failures())

    out_baseline = tmp_path / "refused_baseline.json"
    rc_refuse = corpus_eval.main(
        ["--corpus-dir", str(tmp_path), "--write-baseline", str(out_baseline)]
    )
    captured = capsys.readouterr()
    assert rc_refuse == 1
    assert not out_baseline.exists()
    assert "refusing to overwrite baseline" in captured.err

    corrupt_json = tmp_path / "corrupt.json"
    corrupt_json.write_text("{not valid json", encoding="utf-8")
    rc_err = corpus_eval.main(["--compare", str(corrupt_json)])
    captured_err = capsys.readouterr()
    assert rc_err == 2
    assert "error:" in captured_err.err


def test_baseline_snapshot_matches_live_evaluation() -> None:
    baseline_text = BASELINE_PATH.read_text(encoding="utf-8")
    baseline = EvalReport.from_json(baseline_text)
    live = evaluate_corpus(CORPUS_ROOT)
    assert live.to_dict() == baseline.to_dict()
    assert live.to_json() == baseline_text
    diff = compare_reports(live, baseline)
    assert diff.regressions == ()
    assert diff.improvements == ()
    assert diff.stale_known_gaps == ()


def test_eval_cli_tables_and_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc_ok = corpus_eval.main(["--compare", str(BASELINE_PATH)])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "1. Per-Rule Metrics" in out_ok
    assert "2. Zone & HEALTHY_SPINE Summary" in out_ok
    assert "3. Topology Pair Consistency" in out_ok
    assert "Baseline Comparison:" in out_ok
    assert "Promotable known_gaps (0):" in out_ok

    gap_corpus = tmp_path / "gap_corpus"
    _write_case(
        gap_corpus,
        "gap_sample",
        """
id = "gap_sample"
title = "Sample failing known gap"
category = "known_gap"
description = "Triggers recall_total < 1.0 for CLI exit-code test."

[[tag_assertions]]
concept = "MissingRow"
match_by = "shell_name"
tag = "PARALLEL_SHADOWS"
expect = "present"
status = "known_gap"
rationale = "Synthetic miss to verify recall_total_dropped exit code."
""",
        {"pkg/mod.py": "x = 1\n"},
    )
    gap_report = evaluate_corpus(gap_corpus)
    fake_baseline = tmp_path / "strict_baseline.json"
    strict_rules = tuple(
        replace(r, recall_total=1.0) if r.tag == "PARALLEL_SHADOWS" else r
        for r in gap_report.rule_metrics
    )
    fake_baseline.write_text(
        replace(gap_report, rule_metrics=strict_rules).to_json(), encoding="utf-8"
    )

    rc_fail = corpus_eval.main(["--corpus-dir", str(gap_corpus), "--compare", str(fake_baseline)])
    out_fail = capsys.readouterr().out
    assert rc_fail == 1
    assert "recall_total_dropped: PARALLEL_SHADOWS" in out_fail


def test_corpus_open_source_purity() -> None:
    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    forbidden_home = "/" + "home/"
    forbidden_tmp = "/" + "tmp/"
    forbidden_core = "-".join(("rh", "core"))
    forbidden_owner = "Rust" + "Hammer"
    forbidden_inv_re = re.compile(r"(?<![A-Za-z0-9_])" + "in" + "vest" + r"(?![A-Za-z0-9_])")

    paths = [
        REPO_ROOT / "tests" / "test_corpus_regression.py",
        *sorted(CORPUS_ROOT.rglob("*.py")),
        *sorted(CORPUS_ROOT.rglob("*.toml")),
        *sorted(CORPUS_ROOT.rglob("*.json")),
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert cjk_re.search(text) is None, f"Non-English CJK text in {path}"
        assert forbidden_home not in text, f"Local absolute path in {path}"
        assert forbidden_core not in text, f"Internal repo reference in {path}"
        assert forbidden_owner not in text, f"Internal owner reference in {path}"
        assert not forbidden_inv_re.search(text), f"Internal repo name in {path}"
        if path == BASELINE_PATH:
            assert "codespine_corpus_" not in text, "Temp staging prefix leaked into baseline.json"
            assert forbidden_tmp not in text, "Temp path leaked into baseline.json"
        if path.suffix == ".py":
            compile(text, filename=str(path), mode="exec")
