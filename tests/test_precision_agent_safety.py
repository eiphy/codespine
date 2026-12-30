"""Focused tests for Agent-safety wording, verification focus, protection list, and IR compat."""

from __future__ import annotations

import json
from pathlib import Path

from codespine.ir.facts import CodeFacts
from codespine.ir.report import AnalysisReport, DataConcept
from codespine.pipeline import AnalyzeOptions, analyze_paths
from codespine.renderers import BundleRenderer, MarkdownRenderer

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _analyze(root: Path) -> tuple[CodeFacts, AnalysisReport]:
    return analyze_paths([root], AnalyzeOptions(min_modules=1))


def _by_shell(report: AnalysisReport, name: str) -> DataConcept:
    return next(c for c in report.concepts if any(sh.name == name for sh in c.shells))


def _card_focus(report: AnalysisReport, concept: DataConcept) -> list[str]:
    files = BundleRenderer().render_files(report)
    card_path = next(
        rel
        for rel, text in files.items()
        if rel.startswith("concepts/") and json.loads(text)["concept_id"] == concept.concept_id
    )
    focus: list[str] = json.loads(files[card_path])["verification_focus"]
    return focus


_RECORD = """
from dataclasses import dataclass

@dataclass
class {name}:
    {fields}
"""


def _record(name: str, fields: list[str]) -> str:
    return _RECORD.format(name=name, fields="\n    ".join(f"{f}: str" for f in fields))


def test_b1_dead_code_wording_is_conservative_with_basis(tmp_path: Path) -> None:
    root = _write_tree(
        tmp_path / "repo",
        {
            "pkg/_legacy.py": _record("LegacyOrder", ["legacy_ref", "legacy_size"]),
            "pkg/live.py": "def run() -> int:\n    return 1\n",
        },
    )
    _, report = _analyze(root)
    zombie = _by_shell(report, "LegacyOrder")
    assert "ZOMBIE_MODEL" in zombie.pattern_tags
    md = MarkdownRenderer(token_budget=20000).render(report)
    # Unsafe deletion advice is gone; the candidate stays listed with its judgement basis.
    assert "deprecating or deleting" not in md
    assert "safe deprecation" not in md
    assert "Candidate only; before deleting, verify dynamic loading" in md
    assert "| Model | Kind | Location | Note | Basis |" in md
    assert "has 0 cross-file and 0 intra-file references" in md
    index = json.loads(BundleRenderer().render_files(report)["index.json"])
    assert index["zombies_guardrail"].startswith("Candidate only;")
    assert "0 cross-file" in index["zombies"][0]["basis"]
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "safe deprecation or removal" not in readme


def test_b2_verification_focus_is_case_specific(tmp_path: Path) -> None:
    fields = ["status", "duration_ms", "session_ref", "exit_signal", "attempts"]
    root = _write_tree(
        tmp_path / "repo",
        {
            "backend/turn.py": _record("TurnOutcome", [*fields, "transcript"]),
            "dispatch/launch.py": _record("LaunchOutcome", [*fields, "output_path"])
            + """
from backend.turn import TurnOutcome

def to_turn(outcome: LaunchOutcome) -> TurnOutcome:
    return TurnOutcome(
        status=outcome.status, duration_ms=outcome.duration_ms,
        session_ref=outcome.session_ref, exit_signal=outcome.exit_signal,
        attempts=outcome.attempts, transcript="",
    )
""",
            "ledger/a.py": _record("LedgerLine", ["entry_ref", "amount_q", "booked_on", "memo"]),
            "audit/b.py": _record("AuditLine", ["entry_ref", "amount_q", "booked_on", "note"]),
            "core/_models.py": _record("CoreRecord", ["rec_ref", "rec_size"]),
            "app/use.py": """
from core._models import CoreRecord

def run() -> str:
    return CoreRecord(rec_ref="r", rec_size="1").rec_ref
""",
        },
    )
    _, report = _analyze(root)
    boundary = _card_focus(report, _by_shell(report, "TurnOutcome"))
    plain = _card_focus(report, _by_shell(report, "LedgerLine"))
    private = _card_focus(report, _by_shell(report, "CoreRecord"))
    # An explicit converter asks to confirm an intentional boundary before unifying.
    assert any("intentional boundary (facade, storage row, DTO)" in f for f in boundary)
    assert any("explicit conversion `to_turn`" in f for f in boundary)
    # Without conversion evidence the generic unify item stays (true positive kept).
    assert not any("intentional boundary" in f for f in plain)
    assert any(f.startswith("Compare `") and "unify" in f for f in plain)
    assert any("Export `CoreRecord` from a public API" in f for f in private)


def test_b2_reparse_focus_points_to_existing_loader(tmp_path: Path) -> None:
    loader = """
import yaml
from pathlib import Path

def load_settings(path: Path) -> dict:
    return yaml.safe_load(path.read_text())
"""
    files = {
        "common_io/loader.py": loader,
        "svc_a/run.py": """
from pathlib import Path
from common_io.loader import load_settings

def run_a(root: Path) -> dict:
    return load_settings(root / "svc_cfg.yaml")
""",
        "svc_b/raw.py": """
import yaml
from pathlib import Path

def read_b(root: Path) -> dict:
    return yaml.safe_load((root / "svc_cfg.yaml").read_text())
""",
        "svc_c/raw.py": """
import yaml
from pathlib import Path

def read_c(root: Path) -> dict:
    return yaml.safe_load((root / "plain_cfg.yaml").read_text())
""",
        "svc_d/raw.py": """
import yaml
from pathlib import Path

def read_d(root: Path) -> dict:
    return yaml.safe_load((root / "plain_cfg.yaml").read_text())
""",
    }
    _, report = _analyze(_write_tree(tmp_path / "repo", files))
    with_loader = next(c for c in report.concepts if c.canonical_name == "svc_cfg.yaml")
    without_loader = next(c for c in report.concepts if c.canonical_name == "plain_cfg.yaml")
    assert _card_focus(report, with_loader) == [
        "Route every read of `svc_cfg.yaml` through the existing loader "
        "`common_io.loader.load_settings`."
    ]
    assert any("Pick one canonical loader" in f for f in _card_focus(report, without_loader))


def test_b6_healthy_spine_requires_high_spine_and_low_friction(tmp_path: Path) -> None:
    files = {"spine/models.py": _record("Balance", ["account", "currency", "amount"])}
    files["spine/tickets.py"] = _record("Ticket", ["ticket_ref", "lane", "priority"])
    files["spine/_factory.py"] = """
from spine.tickets import Ticket

def _make_ticket() -> Ticket:
    return Ticket(ticket_ref="t", lane="l", priority="p")
"""
    files["mid/models.py"] = _record("MidRecord", ["mid_ref", "mid_size"])
    for idx in range(8):
        files[f"use_{idx}/mod.py"] = f"""
from spine.models import Balance
from spine.tickets import Ticket

def read_{idx}(b: Balance, t: Ticket) -> Balance:
    return Balance(account=b.account + t.lane, currency=b.currency, amount=b.amount)
"""
    files["use_0/extra.py"] = """
from spine._factory import _make_ticket

def fresh_ticket() -> str:
    return _make_ticket().lane
"""
    files["mid_use/mod.py"] = """
from mid.models import MidRecord

def use_mid(m: MidRecord) -> MidRecord:
    return MidRecord(mid_ref=m.mid_ref, mid_size=m.mid_size)
"""
    _, report = _analyze(_write_tree(tmp_path / "repo", files))
    for c in report.concepts:
        expected_healthy = (
            c.primary_kind == "typed"
            and c.zone != "zombie"
            and c.spine_score >= 60.0
            and c.friction_score < 10.0
        )
        assert (c.zone == "healthy_spine") == expected_healthy, c.canonical_name
    balance = _by_shell(report, "Balance")
    ticket = _by_shell(report, "Ticket")
    mid = _by_shell(report, "MidRecord")
    # True positive kept: a clean high-centrality spine stays protected.
    assert balance.zone == "healthy_spine" and balance.spine_score >= 60.0
    # Narrowed list: friction between 10 and 20 or spine between 45 and 60 is now normal.
    assert ticket.zone == "normal" and 10.0 <= ticket.friction_score < 20.0
    assert mid.zone == "normal" and mid.spine_score < 60.0


def test_ir_old_v4_json_without_new_optional_fields_still_loads(tmp_path: Path) -> None:
    root = _write_tree(
        tmp_path / "repo",
        {
            "pkg/a.py": """
import importlib
from pathlib import Path

def load(root: Path) -> str:
    importlib.import_module("pkg.b")
    return (root / "cfg_a.yaml").read_text()
""",
            "pkg/b.py": "def f() -> int:\n    return 1\n",
        },
    )
    facts, report = analyze_paths([root / "pkg"], AnalyzeOptions(min_modules=1))
    assert any(m.dynamic_imports for m in facts.modules)
    facts_dict = json.loads(facts.to_json())
    for mod in facts_dict["modules"]:
        mod.pop("dynamic_imports")
        for anchor in mod["schema_anchors"]:
            anchor.pop("reader")
        for fn in mod["functions"]:
            for anchor in fn["anchor_refs"]:
                anchor.pop("reader")
    old_facts = CodeFacts.from_dict(facts_dict)
    assert old_facts.schema_version == "codespine-facts/v4"
    assert all(m.dynamic_imports == () for m in old_facts.modules)
    assert all(a.reader is None for m in old_facts.modules for a in m.schema_anchors)

    report_dict = json.loads(report.to_json())
    report_dict.pop("scope_warnings")
    report_dict.pop("hygiene")
    old_report = AnalysisReport.from_dict(report_dict)
    assert old_report.schema_version == "codespine-report/v5"
    assert old_report.scope_warnings == ()
    assert CodeFacts.from_json(facts.to_json()) == facts
    assert AnalysisReport.from_json(report.to_json()) == report
