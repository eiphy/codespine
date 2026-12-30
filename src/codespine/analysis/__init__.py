"""Language-agnostic concept clustering and friction scoring middle-end."""

from __future__ import annotations

from dataclasses import replace

from codespine.analysis.clustering import ConceptCluster, cluster_concepts
from codespine.analysis.entrypoints import BoundaryAnalysis, analyze_entrypoints_and_config
from codespine.analysis.hygiene import analyze_hygiene
from codespine.analysis.scoring import score_concepts
from codespine.ir.facts import CodeFacts, assign_component_hierarchy
from codespine.ir.report import AnalysisReport


def analyze_facts(
    facts: CodeFacts,
    *,
    min_modules: int = 2,
    top: int = 20,
    targets: tuple[str, ...] = (),
) -> AnalysisReport:
    """Run clustering, entrypoint/config boundary analysis, and scoring into AnalysisReport."""

    normalized = replace(facts, modules=assign_component_hierarchy(facts.modules))
    clusters = cluster_concepts(normalized)
    boundary = analyze_entrypoints_and_config(clusters, normalized)
    return score_concepts(
        clusters,
        normalized,
        min_modules=min_modules,
        top=top,
        targets=targets,
        boundary=boundary,
    )


__all__ = [
    "BoundaryAnalysis",
    "ConceptCluster",
    "analyze_entrypoints_and_config",
    "analyze_facts",
    "analyze_hygiene",
    "cluster_concepts",
    "score_concepts",
]
