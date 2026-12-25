"""Focused tests for HealthSummary, v4 backward compat, 3-stage matching, DiffReport, and gates."""

from __future__ import annotations

import json

import pytest

from codespine.analysis import analyze_facts
from codespine.compare import GateRuleError, compare_reports
from codespine.ir.diff import DIFF_SCHEMA_VERSION, DiffReport
from codespine.ir.facts import FACTS_SCHEMA_VERSION, CodeFacts, ModuleFacts, TypeFact
from codespine.ir.health import HealthSummary, compute_health_summary
from codespine.ir.report import (
    AnalysisReport,
    AppliedSuppression,
    ConceptShell,
    ConceptZone,
    DataConcept,
    FieldDiff,
    FrictionBreakdown,
    FrictionSite,
    PatternTag,
    ReportSummary,
    ScanStats,
    SpineMetrics,
)
from codespine.renderers import DiffMarkdownRenderer, MarkdownRenderer, ShowMarkdownRenderer


def _make_concept(
    concept_id: str,
    name: str,
    *,
    zone: ConceptZone = "normal",
    spine: float = 40.0,
    friction: float = 0.0,
    split: float = 0.0,
    leak: float = 0.0,
    churn: float = 0.0,
    bloat: float = 0.0,
    fields: tuple[str, ...] = ("id", "amount"),
    file_path: str = "/repo_a/pkg/models.py",
    line: int = 10,
    shell_id: str | None = None,
    tags: tuple[PatternTag, ...] = (),
    sites: tuple[FrictionSite, ...] = (),
    suppressions: tuple[AppliedSuppression, ...] = (),
) -> DataConcept:
    sh = ConceptShell(
        shell_kind="typed",
        identifier=shell_id or f"pkg.models.{name}",
        name=name,
        detail_kind="dataclass",
        module_id="pkg.models",
        file_path=file_path,
        line=line,
        fields=fields,
    )
    return DataConcept(
        concept_id=concept_id,
        canonical_name=name,
        primary_kind="typed",
        spine_score=spine,
        spine_metrics=SpineMetrics(1, 2, 2, 4, 5, 6, 2, 3, 1),
        friction_score=friction,
        friction_breakdown=FrictionBreakdown(
            split_identity=split,
            contract_leak=leak,
            schema_churn=churn,
            cohesion_bloat=bloat,
        ),
        zone=zone,
        pattern_tags=tags,
        aliases={name: 1},
        shells=(sh,),
        relations=(),
        field_diff=FieldDiff(shared_fields=fields, shell_only_fields={}, rename_pairs=()),
        producers=("pkg.api",),
        consumers=("pkg.worker",),
        friction_sites=sites,
        suppressions=suppressions,
    )


def _make_report(concepts: tuple[DataConcept, ...], *, target: str = "/repo_a") -> AnalysisReport:
    return AnalysisReport(
        targets=(target,),
        stats=ScanStats(3, 3, len(concepts), 5, len(concepts), 0, 0, 1, 0),
        concepts=concepts,
        summary=ReportSummary(
            zone_counts={
                "refactor_hotspot": sum(1 for c in concepts if c.zone == "refactor_hotspot"),
                "healthy_spine": sum(1 for c in concepts if c.zone == "healthy_spine"),
                "local_friction": sum(1 for c in concepts if c.zone == "local_friction"),
                "normal": sum(1 for c in concepts if c.zone == "normal"),
                "zombie": sum(1 for c in concepts if c.zone == "zombie"),
            },
            top_hotspot_ids=tuple(c.concept_id for c in concepts if c.zone == "refactor_hotspot"),
            healthy_spine_ids=tuple(c.concept_id for c in concepts if c.zone == "healthy_spine"),
        ),
    )


def test_health_summary_formula_and_legacy_v4_backwards_compat() -> None:
    empty = compute_health_summary(())
    assert empty.representation_debt == 0.0
    assert empty.debt_per_module == 0.0
    assert empty.weighted_mean_friction == 0.0

    # Active: (spine=80, fric=25 -> debt 20.0), (spine=60, fric=5 -> debt 3.0)
    # Zombie excluded from debt & weighted mean friction!
    c1 = _make_concept(
        "typed:A", "A", zone="refactor_hotspot", spine=80.0, friction=25.0, split=25.0
    )
    c2 = _make_concept(
        "typed:B",
        "B",
        zone="healthy_spine",
        spine=60.0,
        friction=5.0,
        leak=5.0,
        suppressions=(AppliedSuppression("CONFIG_SPRAWL", "Allowed CLI module", "config:B"),),
    )
    z = _make_concept(
        "typed:Z", "Z", zone="zombie", spine=5.0, friction=60.0, tags=("ZOMBIE_MODEL",)
    )

    report = _make_report((c1, c2, z))
    assert report.health is not None
    assert report.health.representation_debt == 23.0
    assert report.health.debt_per_module == 7.67
    # weighted mean: (80*25 + 60*5) / (80+60) = 2300 / 140 = 16.43
    assert report.health.weighted_mean_friction == 16.43
    assert report.health.hotspot_count == 1
    assert report.health.healthy_spine_count == 1
    assert report.health.zombie_count == 1
    assert report.health.suppressed_count == 1

    # Simulate legacy v4 JSON missing `health` and `suppressions` keys.
    legacy_payload = report.to_dict()
    legacy_payload.pop("health", None)
    raw_concepts = legacy_payload["concepts"]
    assert isinstance(raw_concepts, list)
    for c_dict in raw_concepts:
        assert isinstance(c_dict, dict)
        c_dict.pop("suppressions", None)
    loaded = AnalysisReport.from_json(json.dumps(legacy_payload))
    assert loaded.health is not None
    assert loaded.health.representation_debt == 23.0
    assert loaded.health.debt_per_module == 7.67
    assert loaded.health.weighted_mean_friction == 16.43
    assert loaded.health.suppressed_count == 0

    # Simulate legacy v4 JSON whose `health` dict lacks `debt_per_module`.
    legacy_health_payload = report.to_dict()
    raw_health = legacy_health_payload["health"]
    assert isinstance(raw_health, dict)
    raw_health.pop("debt_per_module", None)
    loaded_legacy_health = AnalysisReport.from_json(json.dumps(legacy_health_payload))
    assert loaded_legacy_health.health is not None
    assert loaded_legacy_health.health.debt_per_module == 0.0

    # Positional HealthSummary instantiation without debt_per_module remains valid.
    legacy_pos = HealthSummary(10.0, 5.0, 1, 0, 1, 0, 0, 0)
    assert legacy_pos.debt_per_module == 0.0

    # Simulate non-empty legacy v4 CodeFacts JSON without `suppressions` / `suffix_behavior_only`.
    sample_mod = ModuleFacts(
        module_id="pkg.legacy",
        package_id="pkg",
        file_path="/tmp/demo/pkg/legacy.py",
        language="python",
        types=(
            TypeFact(
                qualified_name="pkg.legacy.Order",
                name="Order",
                kind="record",
                fields=("order_id",),
                is_private=False,
                line=4,
                role="data",
            ),
        ),
    )
    legacy_facts = CodeFacts(roots=("/tmp/demo",), modules=[sample_mod]).to_dict()
    raw_mods = legacy_facts["modules"]
    assert isinstance(raw_mods, list)
    for mod_dict in raw_mods:
        assert isinstance(mod_dict, dict)
        mod_dict.pop("suppressions", None)
        raw_types = mod_dict["types"]
        assert isinstance(raw_types, list)
        for tf_dict in raw_types:
            assert isinstance(tf_dict, dict)
            tf_dict.pop("suffix_behavior_only", None)
    reloaded_facts = CodeFacts.from_json(json.dumps(legacy_facts))
    assert len(reloaded_facts.modules) == 1
    assert reloaded_facts.modules[0].suppressions == ()
    assert reloaded_facts.modules[0].types[0].suffix_behavior_only is False

    # Negative-zero diff values must format as +0.00 rather than +-0.00.
    neg_zero_diff = DiffReport(debt_delta=-0.0, weighted_friction_delta=-0.0)
    assert "+0.00" in DiffMarkdownRenderer().render(neg_zero_diff)
    assert "+-0.00" not in DiffMarkdownRenderer().render(neg_zero_diff)


def test_diff_cross_root_self_compare_rename_matching_and_line_drift() -> None:
    site_base = FrictionSite(
        file_path="/tmp/snap/pkg/use.py",
        line=20,
        symbol="_secret",
        kind="private_bypass",
        detail="Cross-component private read",
    )
    site_head = FrictionSite(
        file_path="/work/repo/pkg/use.py",
        line=45,  # shifted 25 lines
        symbol="_secret",
        kind="private_bypass",
        detail="Cross-component private read",
    )
    sup_base = AppliedSuppression("CONFIG_SPRAWL", "Legacy boot", "/tmp/snap/pkg/use.py:10")
    sup_head = AppliedSuppression("CONFIG_SPRAWL", "Legacy boot", "/work/repo/pkg/use.py:35")

    base_c = _make_concept(
        "typed:OldOrder",
        "OldOrder",
        zone="normal",
        spine=40.0,
        friction=14.0,
        leak=14.0,
        fields=("order_id", "qty", "symbol", "price", "side"),
        file_path="/tmp/snap/pkg/models.py",
        line=5,
        shell_id="pkg.models.OldOrder",
        sites=(site_base,),
        suppressions=(sup_base,),
    )
    # Renamed & relocated in head (field Jaccard 5/5 = 1.0) with line-shifted site & suppression
    head_c = _make_concept(
        "typed:NewOrder",
        "NewOrder",
        zone="normal",
        spine=40.0,
        friction=14.0,
        leak=14.0,
        fields=("order_id", "qty", "symbol", "price", "side"),
        file_path="/work/repo/pkg/domain.py",
        line=25,
        shell_id="pkg.domain.NewOrder",
        sites=(site_head,),
        suppressions=(sup_head,),
    )

    base_rep = _make_report((base_c,), target="/tmp/snap")
    head_rep = _make_report((head_c,), target="/work/repo")

    diff = compare_reports(base_rep, head_rep, fail_on="any")
    assert diff.schema_version == DIFF_SCHEMA_VERSION
    assert diff.added_concepts == ()
    assert diff.removed_concepts == ()
    assert len(diff.moved_concepts) == 1
    assert diff.moved_concepts[0].match_kind == "field_similarity"
    assert diff.new_friction_sites == ()
    assert diff.resolved_friction_sites == ()
    assert diff.new_suppressions == ()
    assert diff.debt_delta == 0.0
    assert diff.gate_passed is True

    # DiffReport JSON roundtrip
    roundtrip = DiffReport.from_json(diff.to_json())
    assert roundtrip == diff

    # Single-line PASS output when no regressions/alerts
    md = DiffMarkdownRenderer().render(diff).strip()
    assert "\n" not in md
    assert md.startswith("codespine diff: PASS |")
    assert "0 new issues" in md

    # Also test shell_overlap matching (2nd stage) when concept_id changes but shell id matches
    sh_head = _make_concept(
        "typed:RenamedPrimary",
        "RenamedPrimary",
        fields=("a",),
        file_path="/work/repo/pkg/models.py",
        shell_id="pkg.models.OldOrder",
        sites=(site_head,),
        suppressions=(sup_head,),
    )
    diff_shell = compare_reports(base_rep, _make_report((sh_head,), target="/work/repo"))
    assert diff_shell.added_concepts == ()
    assert diff_shell.removed_concepts == ()
    assert diff_shell.moved_concepts[0].match_kind == "shell_overlap"


def test_diff_alerts_all_six_gate_rules_and_token_budget() -> None:
    spine_base = _make_concept(
        "typed:Spine",
        "Spine",
        zone="healthy_spine",
        spine=75.0,
        friction=0.0,
        fields=("id", "amount", "currency"),
    )
    hot_base = _make_concept(
        "typed:Hot",
        "Hot",
        zone="refactor_hotspot",
        spine=60.0,
        friction=25.0,
        split=25.0,
        fields=("k1", "k2"),
    )
    cool_base = _make_concept("typed:Cool", "Cool", zone="normal", spine=55.0, friction=10.0)
    alive_base = _make_concept("typed:Alive", "Alive", zone="normal", spine=20.0, friction=0.0)

    # Head mutations:
    # 1) Spine drops `amount` -> ProtectedContractChange (pure field addition stays clean)
    spine_head = _make_concept(
        "typed:Spine",
        "Spine",
        zone="healthy_spine",
        spine=75.0,
        friction=0.0,
        fields=("id", "total_amount", "currency"),
    )
    # 2) Hot worsens by +6.0 (>= 5.0 -> worse-hotspot) + new parallel_shadow + new private_bypass
    hot_head = _make_concept(
        "typed:Hot",
        "Hot",
        zone="refactor_hotspot",
        spine=60.0,
        friction=31.0,
        split=31.0,
        fields=("k1", "k2"),
        sites=(
            FrictionSite("/repo_b/pkg/s.py", 12, "HotDto", "parallel_shadow", "Shadow shell"),
            FrictionSite("/repo_b/pkg/s.py", 22, "_secret", "private_bypass", "Private bypass"),
        ),
        suppressions=(AppliedSuppression("SCHEMA_CHURN", "Temp waiver", "/repo_b/pkg/s.py:30"),),
    )
    # 3) Cool crosses into refactor_hotspot -> new-hotspot
    cool_head = _make_concept(
        "typed:Cool",
        "Cool",
        zone="refactor_hotspot",
        spine=55.0,
        friction=24.0,
        leak=24.0,
    )
    # 4) Alive turns into zombie -> new_zombies
    alive_head = _make_concept(
        "typed:Alive",
        "Alive",
        zone="zombie",
        spine=5.0,
        friction=0.0,
        tags=("ZOMBIE_MODEL",),
    )

    base_rep = _make_report((spine_base, hot_base, cool_base, alive_base), target="/repo_a")
    head_rep = _make_report((spine_head, hot_head, cool_head, alive_head), target="/repo_b")

    # Individual gate rules
    assert compare_reports(base_rep, head_rep, fail_on="new-hotspot").failed_rules == (
        "new-hotspot",
    )
    assert compare_reports(base_rep, head_rep, fail_on="worse-hotspot").failed_rules == (
        "worse-hotspot",
    )
    assert compare_reports(base_rep, head_rep, fail_on="new-shadow").failed_rules == ("new-shadow",)
    assert compare_reports(base_rep, head_rep, fail_on="new-private-bypass").failed_rules == (
        "new-private-bypass",
    )
    assert compare_reports(base_rep, head_rep, fail_on="debt-increase").failed_rules == (
        "debt-increase",
    )

    full = compare_reports(base_rep, head_rep, fail_on="any")
    assert full.gate_passed is False
    assert set(full.failed_rules) == {
        "new-hotspot",
        "worse-hotspot",
        "new-shadow",
        "new-private-bypass",
        "debt-increase",
    }
    assert len(full.protected_contract_changes) == 1
    assert full.protected_contract_changes[0].removed_fields == ("amount",)
    assert full.protected_contract_changes[0].rename_pairs == (("amount", "total_amount"),)
    assert len(full.new_zombies) == 1
    assert len(full.new_suppressions) == 1
    assert full.new_suppressions[0].source == "pkg/s.py:30"

    # Non-breaking field addition on healthy_spine does NOT trigger ProtectedContractChange
    spine_extended = _make_concept(
        "typed:Spine",
        "Spine",
        zone="healthy_spine",
        spine=75.0,
        friction=0.0,
        fields=("id", "amount", "currency", "note"),
    )
    ext_diff = compare_reports(
        _make_report((spine_base,), target="/repo_a"),
        _make_report((spine_extended,), target="/repo_b"),
    )
    assert ext_diff.protected_contract_changes == ()

    # DiffMarkdownRenderer alerts & tight token budget compliance
    md_full = DiffMarkdownRenderer(token_budget=1500).render(full)
    assert "codespine diff: FAIL |" in md_full
    assert "## Gate Failures" in md_full
    assert "Protected Contract Changes" in md_full
    assert "REVIEW REQUIRED" in md_full
    assert "pkg/s.py:12" in md_full

    md_tight = DiffMarkdownRenderer(token_budget=120).render(full)
    assert len(md_tight) <= 120 * 4 + 2

    with pytest.raises(GateRuleError):
        compare_reports(base_rep, head_rep, fail_on="unknown-rule")
    with pytest.raises(GateRuleError):
        compare_reports(base_rep, head_rep, fail_on="")


def test_debt_per_module_propagation_and_markdown_renderers() -> None:
    c_hot = _make_concept(
        "typed:A", "A", zone="refactor_hotspot", spine=80.0, friction=25.0, split=25.0
    )
    assert compute_health_summary((c_hot,), module_count=0).debt_per_module == 0.0
    assert compute_health_summary((c_hot,), module_count=4).debt_per_module == 5.0

    # score_concepts propagates stats.module_count into HealthSummary.
    mod_a = ModuleFacts("pkg.a", "pkg", "/repo/pkg/a.py", "python")
    mod_b = ModuleFacts("pkg.b", "pkg", "/repo/pkg/b.py", "python")
    facts = CodeFacts(
        schema_version=FACTS_SCHEMA_VERSION,
        languages=("python",),
        roots=("/repo",),
        modules=(mod_a, mod_b),
    )
    scored_rep = analyze_facts(facts, min_modules=1)
    assert scored_rep.health is not None
    assert scored_rep.health.debt_per_module == 0.0

    # compare_reports fallback when report.health is manually cleared still uses stats.module_count.
    base_rep = _make_report((c_hot,), target="/repo_a")
    head_rep = AnalysisReport(
        targets=("/repo_b",),
        stats=ScanStats(5, 5, 1, 5, 1, 0, 0, 1, 0),
        concepts=(c_hot,),
        summary=base_rep.summary,
    )
    show_md = ShowMarkdownRenderer().render(head_rep)
    assert "debt_per_module=4.00" in show_md
    show_json = json.loads(ShowMarkdownRenderer().render_json(head_rep))
    assert show_json["health"]["debt_per_module"] == 4.0

    md_overview = MarkdownRenderer().render(head_rep)
    assert "| Debt per Module | 4.00 |" in md_overview

    object.__setattr__(base_rep, "health", None)
    object.__setattr__(head_rep, "health", None)
    diff = compare_reports(base_rep, head_rep)
    assert diff.health_before.debt_per_module == 6.67
    assert diff.health_after.debt_per_module == 4.0

    diff_md = DiffMarkdownRenderer().render(diff)
    assert "debt/mod 6.67 -> 4.00 (-2.67)" in diff_md
