"""Language-agnostic concept clustering and friction scoring middle-end."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from codespine.analysis._config_apply import expand_and_apply_config
from codespine.analysis._inheritance import InheritanceLineage
from codespine.analysis._models import build_reexport_index
from codespine.analysis.clustering import ConceptCluster, cluster_concepts
from codespine.analysis.entrypoints import BoundaryAnalysis, analyze_entrypoints_and_config
from codespine.analysis.hygiene import analyze_hygiene
from codespine.analysis.scoring import score_concepts
from codespine.config import CodeSpineConfig
from codespine.ir.facts import CodeFacts, assign_component_hierarchy
from codespine.ir.report import AnalysisReport


def prepare_analysis_facts(
    facts: CodeFacts,
    *,
    config: CodeSpineConfig | None = None,
) -> tuple[Mapping[str, str], CodeFacts, InheritanceLineage]:
    """Precompute reexports, expanded config facts, and inheritance lineage once."""

    reexports = build_reexport_index(facts)
    expanded_facts, lineage = expand_and_apply_config(facts, reexports=reexports, config=config)
    return reexports, expanded_facts, lineage


def analyze_facts(
    facts: CodeFacts,
    *,
    min_modules: int = 2,
    top: int = 20,
    targets: tuple[str, ...] = (),
) -> AnalysisReport:
    """Run clustering, entrypoint/config boundary analysis, and scoring into AnalysisReport."""

    normalized = replace(facts, modules=assign_component_hierarchy(facts.modules))
    reexports, expanded_facts, lineage = prepare_analysis_facts(normalized)
    clusters = cluster_concepts(
        normalized,
        reexports=reexports,
        expanded_facts=expanded_facts,
        lineage=lineage,
    )
    boundary = analyze_entrypoints_and_config(
        clusters,
        normalized,
        reexports=reexports,
        expanded_facts=expanded_facts,
    )
    return score_concepts(
        clusters,
        normalized,
        min_modules=min_modules,
        top=top,
        targets=targets,
        boundary=boundary,
        reexports=reexports,
        expanded_facts=expanded_facts,
    )


__all__ = [
    "BoundaryAnalysis",
    "ConceptCluster",
    "analyze_entrypoints_and_config",
    "analyze_facts",
    "analyze_hygiene",
    "cluster_concepts",
    "prepare_analysis_facts",
    "score_concepts",
]
