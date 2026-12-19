"""Absolute saturated Spine Score x 4-axis orthogonal Friction Score evaluation."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence

from codespine.analysis._aliases import build_alias_to_field, canonicalize_keys
from codespine.analysis._config_apply import expand_and_apply_config
from codespine.analysis._models import (
    CARRIER_MIN_KEYS,
    EXCLUDED_ROLES,
    ConceptCluster,
    build_reexport_index,
    is_test_module,
)
from codespine.analysis._scope import has_explicit_data_marker, is_library_public_type
from codespine.analysis._suppression import (
    FrictionComponents,
    apply_score_deductions,
    collect_inline_directives,
    resolve_concept_suppressions,
)
from codespine.analysis.entrypoints import (
    BoundaryAnalysis,
    ConceptSprawlInfo,
    analyze_entrypoints_and_config,
)
from codespine.config import CodeSpineConfig
from codespine.ir.facts import CodeFacts, match_component_boundary
from codespine.ir.health import compute_health_summary
from codespine.ir.report import (
    REPORT_SCHEMA_VERSION,
    AnalysisReport,
    AppliedSuppression,
    ComponentMode,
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

SPINE_HIGH_THRESHOLD = 45.0
FRICTION_HIGH_THRESHOLD = 20.0
HEALTHY_SPINE_MIN_SPINE = 60.0
HEALTHY_SPINE_MAX_FRICTION = 10.0


def _shannon_entropy(counts: dict[str, int]) -> float:
    total = sum(counts.values())
    if total <= 0 or len(counts) <= 1:
        return 0.0
    entropy = 0.0
    for val in counts.values():
        if val > 0:
            p = val / total
            entropy -= p * math.log2(p)
    return entropy


def _compute_field_diff(cluster: ConceptCluster) -> FieldDiff:
    alias_to_field = build_alias_to_field(cluster.shells)
    field_sets: dict[str, set[str]] = {}
    for sh in cluster.shells:
        if sh.shell_kind in {"typed", "carrier"} and sh.fields:
            raw_fields = set(sh.fields)
            field_sets[sh.identifier] = (
                canonicalize_keys(raw_fields, alias_to_field) if alias_to_field else raw_fields
            )
    if not field_sets:
        for mod_id, keys in cluster.key_sets_by_module.items():
            if keys:
                field_sets[mod_id] = set(keys)

    if not field_sets:
        return FieldDiff(shared_fields=(), shell_only_fields={}, rename_pairs=cluster.rename_pairs)

    all_sets = list(field_sets.values())
    shared = set.intersection(*all_sets) if len(all_sets) >= 2 else set(all_sets[0])
    shell_only: dict[str, tuple[str, ...]] = {}
    if len(all_sets) >= 2:
        for label, fset in sorted(field_sets.items()):
            diff = sorted(fset - shared)
            if diff:
                shell_only[label] = tuple(diff)

    return FieldDiff(
        shared_fields=tuple(sorted(shared)),
        shell_only_fields=shell_only,
        rename_pairs=cluster.rename_pairs,
    )


def _compute_carrier_module_drift(cluster: ConceptCluster) -> dict[str, tuple[str, ...]]:
    carrier_shells = [sh for sh in cluster.shells if sh.shell_kind == "carrier"]
    if carrier_shells and all(sh.detail_kind == "table" for sh in carrier_shells):
        return {}
    mod_sets = {m: set(ks) for m, ks in cluster.key_sets_by_module.items() if ks}
    if len(mod_sets) < 2:
        return {}
    shared = set.intersection(*mod_sets.values())
    mod_only: dict[str, tuple[str, ...]] = {}
    for m, ks in sorted(mod_sets.items()):
        diff = sorted(ks - shared)
        if diff:
            mod_only[m] = tuple(diff)
    return mod_only


def _is_zombie_cluster(cluster: ConceptCluster) -> bool:
    if cluster.primary_kind != "typed" or not cluster.shells:
        return False
    typed_shells = [sh for sh in cluster.shells if sh.shell_kind == "typed" and sh.type_fact]
    if not any(sh.type_fact is not None and sh.type_fact.role == "data" for sh in typed_shells):
        return False
    if all(sh.type_fact is not None and sh.type_fact.is_private for sh in typed_shells):
        return False
    if not has_explicit_data_marker(cluster):
        # ZOMBIE_MODEL only targets explicitly marked records / mapping schemas (A3b).
        return False
    return (
        cluster.cross_file_ref_count == 0
        and cluster.intra_file_ref_count == 0
        and not cluster.parallel_shell_evidence
    )


def _is_dead_carrier(cluster: ConceptCluster) -> bool:
    return (
        cluster.primary_kind == "carrier"
        and not cluster.carrier_has_dynamic_key
        and not cluster.carrier_is_serialized_sink
        and not cluster.carrier_escaped_external
        and not cluster.carrier_read_unknown
        and len(cluster.carrier_written_keys) >= CARRIER_MIN_KEYS
        and cluster.carrier_has_boundary_export
        and len(cluster.carrier_read_keys) == 0
    )


def _is_single_mod_trivial_carrier(
    cluster: ConceptCluster, mod_is_test: Mapping[str, bool]
) -> bool:
    if not cluster.is_trivial_carrier:
        return False
    non_test_funcs = {
        sh.identifier.rpartition("::")[0]
        for sh in cluster.shells
        if sh.shell_kind == "carrier" and not mod_is_test.get(sh.module_id, False)
    }
    return len(non_test_funcs) >= 3


def _explicit_component_reach(
    cluster: ConceptCluster,
    explicit_components: Sequence[str],
    mod_is_test: Mapping[str, bool],
) -> int:
    if not explicit_components:
        return 0
    matched = {
        comp
        for mod_id in cluster.touched_modules
        if not mod_is_test.get(mod_id, False)
        and (comp := match_component_boundary(mod_id, explicit_components)) is not None
    }
    return len(matched)


def _raw_spine_value(
    metrics: SpineMetrics,
    *,
    ep_module_reach: int | None = None,
    explicit_component_reach: int = 0,
) -> float:
    total_pc = metrics.producer_count + metrics.consumer_count
    balance = (
        (2.0 * min(metrics.producer_count, metrics.consumer_count) / total_pc) if total_pc else 0.0
    )
    ep_reach = metrics.entrypoint_reach if ep_module_reach is None else ep_module_reach
    explicit_comp_bonus = (
        min(0.28, 0.14 * math.log(explicit_component_reach))
        if explicit_component_reach >= 2
        else 0.0
    )
    return (
        0.20 * math.log(max(1, metrics.root_scope_reach))
        + 0.72 * math.log1p(max(0, metrics.module_reach - 1))
        + 0.18 * math.log1p(metrics.boundary_edge_count)
        + 0.10 * math.log1p(metrics.function_touch_count)
        + 0.14 * math.log1p(ep_reach)
        + 0.08 * balance * math.log1p(total_pc)
        + explicit_comp_bonus
    )


def _score_friction_components(
    cluster: ConceptCluster,
    *,
    sprawl_info: ConceptSprawlInfo | None = None,
    is_zombie: bool = False,
) -> tuple[FrictionComponents, tuple[PatternTag, ...], tuple[FrictionSite, ...]]:
    sites: list[FrictionSite] = []
    alias_h = round(_shannon_entropy(cluster.aliases), 2)

    # Axis 1: Split Identity (0-35): parallel typed/mixed shells + roundtrips + bound/shared reparse
    typed_or_carrier = [sh for sh in cluster.shells if sh.shell_kind in {"typed", "carrier"}]
    has_typed = any(sh.shell_kind == "typed" for sh in typed_or_carrier)
    has_carrier = any(sh.shell_kind == "carrier" for sh in typed_or_carrier)
    distinct_typed_mods = {sh.module_id for sh in typed_or_carrier if sh.shell_kind == "typed"}
    has_parallel = (
        cluster.parallel_shell_evidence
        or len(distinct_typed_mods) >= 2
        or (has_typed and has_carrier)
        or bool(cluster.unmerged_parallel_peers)
    )
    reparse_mods = {s.file_path for s in cluster.reparse_sites}
    has_reparse = len(reparse_mods) >= 2

    parallel_pts = 0.0
    if has_parallel:
        is_clean_unidir_typed = (
            has_typed
            and not has_carrier
            and cluster.shell_flow_pattern in {"unidirectional", "multi_hop"}
            and not cluster.rename_pairs
            and not cluster.roundtrip_sites
        )
        base_parallel = 12.0 if is_clean_unidir_typed else 24.0
        extra_shells = max(0, len(typed_or_carrier) - 2)
        parallel_pts = min(32.0, base_parallel + 3.5 * extra_shells)
        if len(typed_or_carrier) == 1 and cluster.unmerged_parallel_peers:
            sh = typed_or_carrier[0]
            for peer in cluster.unmerged_parallel_peers:
                sites.append(
                    FrictionSite(
                        file_path=sh.file_path,
                        line=sh.line,
                        symbol=sh.name,
                        kind="parallel_shadow",
                        detail=f"Parallel shadow overlapping `{peer}`",
                    )
                )
        else:
            for sh in typed_or_carrier:
                sites.append(
                    FrictionSite(
                        file_path=sh.file_path,
                        line=sh.line,
                        symbol=sh.name,
                        kind="parallel_shadow",
                        detail=(
                            f"Parallel shell `{sh.identifier}` ({sh.shell_kind}/{sh.detail_kind})"
                        ),
                    )
                )
    roundtrip_pts = (
        min(10.0, 5.0 * len(cluster.roundtrip_sites)) if cluster.roundtrip_sites else 0.0
    )
    if cluster.roundtrip_sites:
        sites.extend(cluster.roundtrip_sites)
    reparse_pts = min(28.0, 20.0 + 4.0 * max(0, len(reparse_mods) - 2)) if has_reparse else 0.0
    if has_reparse:
        sites.extend(cluster.reparse_sites)

    # Axis 2: Contract Leak (0-30): cross-component private bypass + real constructor bypass
    n_priv = len(cluster.private_bypass_sites)
    if n_priv == 0:
        private_pts = 0.0
    elif n_priv == 1:
        private_pts = 14.0
    else:
        private_pts = min(28.0, 20.0 + 4.0 * (n_priv - 2))
    sites.extend(cluster.private_bypass_sites)

    ctor_bypass = bool(cluster.manual_assembly_sites)
    ctor_pts = (
        min(28.0, 20.0 + 4.0 * max(0, len(cluster.manual_assembly_sites) - 1))
        if ctor_bypass
        else 0.0
    )
    if ctor_bypass:
        sites.extend(cluster.manual_assembly_sites)

    sprawl_sites = sprawl_info.sites if sprawl_info is not None else ()
    n_sprawl = len(sprawl_sites)
    if n_sprawl == 0:
        sprawl_pts = 0.0
    elif sprawl_info is not None and (sprawl_info.severe or n_sprawl >= 2):
        sprawl_pts = min(28.0, 20.0 + 4.0 * max(0, n_sprawl - 2))
        sites.extend(sprawl_sites)
    else:
        sprawl_pts = 14.0
        sites.extend(sprawl_sites)

    # Axis 3: Schema Churn (0-20): explicit .rename + cross-shell field_mappings + carrier drift
    rename_pts = min(20.0, 6.0 * len(cluster.rename_pairs)) if cluster.rename_pairs else 0.0
    if cluster.rename_sites:
        sites.extend(cluster.rename_sites)

    carrier_mod_only = (
        _compute_carrier_module_drift(cluster) if cluster.primary_kind == "carrier" else {}
    )
    carrier_drift = cluster.primary_kind == "carrier" and len(carrier_mod_only) >= 2
    drift_pts = 0.0
    if carrier_drift:
        total_div = sum(len(v) for v in carrier_mod_only.values())
        drift_pts = min(15.0, 2.5 * total_div)
        if not cluster.rename_sites:
            shell_loc_by_mod = {sh.module_id: (sh.file_path, sh.line) for sh in cluster.shells}
            for label, only in sorted(carrier_mod_only.items()):
                file_path, line = shell_loc_by_mod.get(label, (label, 1))
                sites.append(
                    FrictionSite(
                        file_path=file_path,
                        line=line,
                        symbol=cluster.canonical_name,
                        kind="schema_churn",
                        detail=f"Module-only carrier keys: {', '.join(only[:5])}",
                    )
                )
    schema_churn = round(min(20.0, rename_pts + drift_pts), 2)

    # Axis 4: Cohesion Bloat (0-15): sparse slices, dead fields/keys & trivial wrappers
    cohesion_bloat = 0.0 if is_zombie else round(min(15.0, cluster.cohesion_bloat_score), 2)
    if cohesion_bloat > 0.0:
        sites.extend(cluster.cohesion_bloat_sites)

    is_cohesion_tag = cohesion_bloat > 0.0 and any(
        site.kind == "cohesion_bloat" for site in cluster.cohesion_bloat_sites
    )
    is_trivial_tag = not is_zombie and cluster.is_trivial_carrier
    cohesion_pts = cohesion_bloat if is_cohesion_tag else 0.0
    trivial_pts = cohesion_bloat if (is_trivial_tag and not is_cohesion_tag) else 0.0

    tags: list[PatternTag] = []
    if ctor_bypass:
        tags.append("CONSTRUCTOR_BYPASS")
    if has_parallel:
        tags.append("PARALLEL_SHADOWS")
    if cluster.rename_pairs or carrier_drift:
        tags.append("SCHEMA_CHURN")
    if has_reparse:
        tags.append("CROSS_BOUNDARY_REPARSE")
    if cluster.private_bypass_sites:
        tags.append("PRIVATE_BYPASS")
    if sprawl_sites:
        tags.append("CONFIG_SPRAWL")
    if is_cohesion_tag:
        tags.append("COHESION_BLOAT")
    if is_trivial_tag:
        tags.append("TRIVIAL_CARRIER")

    dedup_sites = tuple(dict.fromkeys(sites))
    comp = FrictionComponents(
        parallel_pts=parallel_pts,
        roundtrip_pts=roundtrip_pts,
        reparse_pts=reparse_pts,
        private_pts=private_pts,
        ctor_pts=ctor_pts,
        sprawl_pts=sprawl_pts,
        schema_churn=schema_churn,
        cohesion_pts=cohesion_pts,
        trivial_pts=trivial_pts,
        alias_entropy=alias_h,
    )
    return comp, tuple(tags), dedup_sites


def _score_friction(
    cluster: ConceptCluster,
    *,
    sprawl_info: ConceptSprawlInfo | None = None,
    is_zombie: bool = False,
) -> tuple[float, FrictionBreakdown, tuple[PatternTag, ...], tuple[FrictionSite, ...]]:
    comp, tags, sites = _score_friction_components(
        cluster, sprawl_info=sprawl_info, is_zombie=is_zombie
    )
    return apply_score_deductions(comp, tags=tags, sites=sites, suppressions=())


def _build_zombie_info(
    cluster: ConceptCluster,
    *,
    is_ref_zombie: bool,
    is_island_zombie: bool,
    is_dead_carrier: bool,
    island_note: str,
) -> tuple[PatternTag | None, FrictionSite | None]:
    if is_ref_zombie:
        site = None
        if cluster.shells:
            sh = cluster.shells[0]
            site = FrictionSite(
                file_path=sh.file_path,
                line=sh.line,
                symbol=sh.name,
                kind="zombie_model",
                detail=(
                    f"Non-private data model `{sh.identifier}` "
                    "has 0 cross-file and 0 intra-file references"
                ),
            )
        return "ZOMBIE_MODEL", site
    if is_island_zombie:
        site = None
        if cluster.shells:
            sh = cluster.shells[0]
            site = FrictionSite(
                file_path=sh.file_path,
                line=sh.line,
                symbol=sh.name,
                kind="unreachable_island",
                detail=(
                    f"Non-private data model `{sh.identifier}` is referenced internally "
                    f"({len(cluster.touched_modules)} module(s)) "
                    "but unreachable from all discovered entrypoints"
                    + (f"; {island_note}" if island_note else "")
                ),
            )
        return "UNREACHABLE_ISLAND", site
    if is_dead_carrier:
        site = None
        if cluster.shells:
            sh = cluster.shells[0]
            written_preview = ", ".join(cluster.carrier_written_keys[:6])
            if len(cluster.carrier_written_keys) > 6:
                written_preview += f" (+{len(cluster.carrier_written_keys) - 6} more)"
            site = FrictionSite(
                file_path=sh.file_path,
                line=sh.line,
                symbol=sh.name,
                kind="dead_carrier",
                detail=(
                    f"Write-only boundary carrier `{cluster.canonical_name}` has 0 reads "
                    f"(written keys: {written_preview})"
                ),
            )
        return "DEAD_CARRIER", site
    return None, None


def score_concepts(
    clusters: tuple[ConceptCluster, ...],
    facts: CodeFacts,
    *,
    min_modules: int = 2,
    top: int = 20,
    targets: tuple[str, ...] = (),
    boundary: BoundaryAnalysis | None = None,
    config: CodeSpineConfig | None = None,
    component_mode: ComponentMode = "none",
    warnings_sink: list[str] | None = None,
) -> AnalysisReport:
    """Score clustered concepts along Spine Score x 4-axis Friction Score with suppressions."""

    explicit_components = (
        config.components if (component_mode == "explicit" and config is not None) else ()
    )

    active_boundary = (
        boundary
        if boundary is not None
        else analyze_entrypoints_and_config(clusters, facts, config=config)
    )
    all_clusters = (*clusters, *active_boundary.extra_clusters)
    inline_directives = collect_inline_directives(facts, warnings_sink=warnings_sink)

    mod_is_test = {m.module_id: is_test_module(m.file_path, m.module_id) for m in facts.modules}
    ep_mod_by_id = {ep.entrypoint_id: ep.module_id for ep in active_boundary.entrypoints}
    kept: list[tuple[ConceptCluster, bool, bool, bool, tuple[str, ...], SpineMetrics]] = []
    for cluster in all_clusters:
        is_ref_zombie = _is_zombie_cluster(cluster) and not is_library_public_type(
            cluster, active_boundary.entrypoints
        )
        is_island_zombie = cluster.concept_id in active_boundary.unreachable_island_ids
        is_dead_carrier = _is_dead_carrier(cluster)
        is_zombie = is_ref_zombie or is_island_zombie or is_dead_carrier
        sprawl_info = active_boundary.sprawl_by_concept.get(cluster.concept_id)
        has_sprawl = sprawl_info is not None and bool(sprawl_info.sites)
        is_single_mod_trivial = _is_single_mod_trivial_carrier(cluster, mod_is_test)
        mod_reach = len(cluster.touched_modules)
        if (
            not is_zombie
            and not has_sprawl
            and not is_single_mod_trivial
            and mod_reach < min_modules
        ):
            continue
        reachable_eps = active_boundary.reachable_entrypoints_by_concept.get(cluster.concept_id, ())
        has_typed_shell = any(sh.shell_kind == "typed" for sh in cluster.shells)
        p_count = max(len(cluster.producers), 1 if has_typed_shell else 0)
        c_count = len(cluster.consumers)
        metrics = SpineMetrics(
            root_scope_reach=max(1, len(cluster.touched_root_scopes)),
            component_reach=max(1, len(cluster.touched_components)),
            package_reach=len(cluster.touched_packages),
            module_reach=mod_reach,
            function_touch_count=len(cluster.touched_functions),
            boundary_edge_count=cluster.boundary_edges,
            producer_count=p_count,
            consumer_count=c_count,
            entrypoint_reach=len(reachable_eps),
        )
        kept.append(
            (
                cluster,
                is_ref_zombie,
                is_island_zombie,
                is_dead_carrier,
                reachable_eps,
                metrics,
            )
        )

    scored: list[DataConcept] = []
    for (
        cluster,
        is_ref_zombie,
        is_island_zombie,
        is_dead_carrier,
        reachable_eps,
        metrics,
    ) in kept:
        field_diff = _compute_field_diff(cluster)
        sprawl_info = active_boundary.sprawl_by_concept.get(cluster.concept_id)
        zombie_tag, zombie_site = _build_zombie_info(
            cluster,
            is_ref_zombie=is_ref_zombie,
            is_island_zombie=is_island_zombie,
            is_dead_carrier=is_dead_carrier,
            island_note=active_boundary.island_note,
        )
        raw_zombie = zombie_tag is not None
        zombie_suppressions: tuple[AppliedSuppression, ...] = ()
        if zombie_tag is not None:
            z_sites = (zombie_site,) if zombie_site is not None else ()
            zombie_suppressions = resolve_concept_suppressions(
                concept_id=cluster.concept_id,
                canonical_name=cluster.canonical_name,
                shells=cluster.shells,
                sites=z_sites,
                active_tags=(zombie_tag,),
                inline_directives=inline_directives,
                config=config,
            )
        eff_zombie = raw_zombie and not bool(zombie_suppressions)

        comp, base_tags, base_sites = _score_friction_components(
            cluster, sprawl_info=sprawl_info, is_zombie=eff_zombie
        )
        raw_tags: list[PatternTag] = list(base_tags)
        raw_sites: list[FrictionSite] = list(base_sites)
        if eff_zombie and zombie_tag is not None:
            if zombie_tag not in raw_tags:
                raw_tags.append(zombie_tag)
            if zombie_site is not None:
                raw_sites.append(zombie_site)

        non_zombie_suppressions = resolve_concept_suppressions(
            concept_id=cluster.concept_id,
            canonical_name=cluster.canonical_name,
            shells=cluster.shells,
            sites=raw_sites,
            active_tags=raw_tags,
            inline_directives=inline_directives,
            config=config,
        )
        sup_by_tag: dict[PatternTag, AppliedSuppression] = {}
        for sup in (*zombie_suppressions, *non_zombie_suppressions):
            sup_by_tag.setdefault(sup.tag, sup)
        suppressions = tuple(sup_by_tag.values())

        friction_score, breakdown, remaining_tags, sites = apply_score_deductions(
            comp,
            tags=raw_tags,
            sites=raw_sites,
            suppressions=suppressions,
        )
        ep_mod_reach = len({ep_mod_by_id.get(ep_id, ep_id) for ep_id in reachable_eps})
        explicit_comp_reach = (
            _explicit_component_reach(cluster, explicit_components, mod_is_test)
            if not eff_zombie and explicit_components
            else 0
        )
        raw_spine = (
            0.0
            if eff_zombie
            else _raw_spine_value(
                metrics,
                ep_module_reach=ep_mod_reach,
                explicit_component_reach=explicit_comp_reach,
            )
        )
        spine_score = 0.0 if eff_zombie else round(100.0 * (1.0 - math.exp(-raw_spine / 2.2)), 2)

        tags = list(remaining_tags)
        if eff_zombie:
            zone: ConceptZone = "zombie"
        elif spine_score >= SPINE_HIGH_THRESHOLD and friction_score >= FRICTION_HIGH_THRESHOLD:
            zone = "refactor_hotspot"
        elif (
            spine_score >= HEALTHY_SPINE_MIN_SPINE
            and friction_score < HEALTHY_SPINE_MAX_FRICTION
            and cluster.primary_kind == "typed"
        ):
            zone = "healthy_spine"
            tags.append("HEALTHY_SPINE")
        elif friction_score >= FRICTION_HIGH_THRESHOLD:
            zone = "local_friction"
        else:
            zone = "normal"

        shells = tuple(
            ConceptShell(
                shell_kind=sh.shell_kind,
                identifier=sh.identifier,
                name=sh.name,
                detail_kind=sh.detail_kind,
                module_id=sh.module_id,
                file_path=sh.file_path,
                line=sh.line,
                fields=sh.fields,
                module_reach=len(
                    sh_mods := (
                        sh.shell_reach_modules
                        or (
                            cluster.touched_modules
                            if sh.shell_kind == "anchor"
                            else (sh.module_id,)
                        )
                    )
                ),
                ref_count=(
                    sh.shell_ref_count
                    if sh.shell_reach_modules
                    else (
                        cluster.boundary_edges
                        if sh.shell_kind == "anchor"
                        else (0 if mod_is_test.get(sh.module_id, False) else 1)
                    )
                ),
                modules=sh_mods,
            )
            for sh in cluster.shells
        )
        scored.append(
            DataConcept(
                concept_id=cluster.concept_id,
                canonical_name=cluster.canonical_name,
                primary_kind=cluster.primary_kind,
                spine_score=spine_score,
                spine_metrics=metrics,
                friction_score=friction_score,
                friction_breakdown=breakdown,
                zone=zone,
                pattern_tags=tuple(tags),
                aliases=cluster.aliases,
                shells=shells,
                relations=cluster.relations,
                field_diff=field_diff,
                producers=cluster.producers,
                consumers=cluster.consumers,
                friction_sites=tuple(dict.fromkeys(sites)),
                reachable_entrypoints=reachable_eps,
                field_usage=cluster.field_usage,
                shell_flow_pattern=cluster.shell_flow_pattern,
                shell_flows=cluster.shell_flows,
                suppressions=suppressions,
            )
        )

    zone_rank = {
        "refactor_hotspot": 0,
        "local_friction": 1,
        "healthy_spine": 2,
        "normal": 3,
        "zombie": 4,
    }
    scored.sort(
        key=lambda c: (
            zone_rank[c.zone],
            -(c.spine_score * (1.0 + c.friction_score / 100.0)),
            -c.spine_score,
            c.canonical_name,
            c.concept_id,
        )
    )

    z_counts = Counter(c.zone for c in scored)
    zone_counts = {
        z: z_counts.get(z, 0)
        for z in (
            "refactor_hotspot",
            "healthy_spine",
            "local_friction",
            "normal",
            "zombie",
        )
    }
    hotspots = tuple(c.concept_id for c in scored if c.zone == "refactor_hotspot")[:top]
    healthy = tuple(
        c.concept_id
        for c in sorted(
            (x for x in scored if x.zone == "healthy_spine"),
            key=lambda x: (-x.spine_score, x.canonical_name),
        )
    )[:top]
    local_frictions = tuple(c.concept_id for c in scored if c.zone == "local_friction")[:top]
    zombies = tuple(c.concept_id for c in scored if c.zone == "zombie")

    exp_facts, _ = expand_and_apply_config(
        facts, reexports=build_reexport_index(facts), config=config
    )
    entrypoint_summaries = active_boundary.build_entrypoint_summaries(scored)
    type_count = sum(len(m.types) for m in exp_facts.modules)
    fn_count = sum(len(m.functions) for m in exp_facts.modules)
    excluded_non_data = sum(
        1 for m in exp_facts.modules for tf in m.types if tf.role in EXCLUDED_ROLES
    )
    stats = ScanStats(
        file_count=len(facts.modules) + len(facts.parse_errors),
        module_count=len(facts.modules),
        type_count=type_count,
        function_count=fn_count,
        concept_count=len(scored),
        parse_error_count=len(facts.parse_errors),
        excluded_non_data_types=excluded_non_data,
        entrypoint_count=len(entrypoint_summaries),
        config_input_count=len(active_boundary.config_ingress),
    )
    summary = ReportSummary(
        zone_counts=zone_counts,
        top_hotspot_ids=hotspots,
        healthy_spine_ids=healthy,
        local_friction_ids=local_frictions,
        zombie_ids=zombies,
    )
    return AnalysisReport(
        schema_version=REPORT_SCHEMA_VERSION,
        targets=targets if targets else facts.roots,
        stats=stats,
        parse_errors=facts.parse_errors,
        concepts=tuple(scored),
        summary=summary,
        entrypoints=entrypoint_summaries,
        config_ingress=active_boundary.config_ingress,
        health=compute_health_summary(scored),
        component_mode=component_mode,
    )
