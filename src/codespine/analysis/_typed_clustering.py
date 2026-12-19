"""Typed data-concept parallel clustering with edge-strength ordering and star monotonicity."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from codespine.analysis._aliases import canonicalize_typed_pair
from codespine.analysis._inheritance import (
    filter_lineage_merge_adj,
    is_exempt_dto_projection,
    shares_in_repo_lineage,
)
from codespine.analysis._models import (
    CROSS_COMP_CONV_MIN_NON_GENERIC,
    CROSS_COMP_CONV_MIN_SHARED,
    CROSS_COMP_CONV_SHORT_COVERAGE,
    PARALLEL_JACCARD_THRESHOLD,
    PARALLEL_MIN_NON_GENERIC_FIELDS,
    PARALLEL_MIN_SHARED_FIELDS,
    ClusterShell,
    UnionFind,
    compute_field_idf,
    weighted_jaccard,
)
from codespine.analysis.relations import ConversionGraph


@dataclass(frozen=True, slots=True)
class _ParallelEdgeMeta:
    """Symmetric metadata for a confirmed parallel edge between two typed data shells."""

    w_jac: float
    non_gen_shared: frozenset[str]
    has_flow_or_rename: bool


def _collect_parallel_edges(
    public_data_shells: list[ClusterShell],
    graph: ConversionGraph,
    idf_weights: dict[str, float],
    generic_fields: set[str],
    ancestors_by_qname: Mapping[str, frozenset[str]] | None,
) -> tuple[list[tuple[str, str, float, int]], dict[tuple[str, str], _ParallelEdgeMeta]]:
    raw_edges: list[tuple[str, str, float, int]] = []
    raw_meta: dict[tuple[str, str], _ParallelEdgeMeta] = {}

    for idx, shell_a in enumerate(public_data_shells):
        if len(shell_a.fields) < PARALLEL_MIN_SHARED_FIELDS:
            continue
        qa = shell_a.identifier
        for shell_b in public_data_shells[idx + 1 :]:
            if shell_a.module_id == shell_b.module_id:
                continue
            if len(shell_b.fields) < PARALLEL_MIN_SHARED_FIELDS:
                continue
            qb = shell_b.identifier
            if ancestors_by_qname and shares_in_repo_lineage(qa, qb, ancestors_by_qname):
                continue
            fields_a, fields_b = canonicalize_typed_pair(shell_a, shell_b)
            shared = fields_a & fields_b
            if len(shared) < PARALLEL_MIN_SHARED_FIELDS:
                continue
            non_gen_shared = shared - generic_fields
            if len(non_gen_shared) < PARALLEL_MIN_NON_GENERIC_FIELDS:
                continue
            if is_exempt_dto_projection(
                shell_a,
                shell_b,
                fields_a=fields_a,
                fields_b=fields_b,
                fwd_param=bool(graph.param_edges.get((qa, qb))),
                rev_param=bool(graph.param_edges.get((qb, qa))),
                fwd_flow=bool(graph.flow_fns.get((qa, qb))),
                rev_flow=bool(graph.flow_fns.get((qb, qa))),
                has_rename=(qa, qb) in graph.renamed_pairs or (qb, qa) in graph.renamed_pairs,
            ):
                continue

            short_cov = len(shared) / min(len(fields_a), len(fields_b))
            w_jac = weighted_jaccard(fields_a, fields_b, idf_weights)
            high_idf_overlap = w_jac >= PARALLEL_JACCARD_THRESHOLD
            cross_comp_conv = (
                shell_a.component_id != shell_b.component_id
                and graph.has_explicit_pair(qa, qb)
                and len(shared) >= CROSS_COMP_CONV_MIN_SHARED
                and len(non_gen_shared) >= CROSS_COMP_CONV_MIN_NON_GENERIC
                and short_cov >= CROSS_COMP_CONV_SHORT_COVERAGE
            )
            bidir_core = graph.has_distinct_reverse(qa, qb) and short_cov >= 0.4 and w_jac >= 0.30

            if high_idf_overlap or cross_comp_conv or bidir_core:
                raw_edges.append((qa, qb, w_jac, len(shared)))
                meta = _ParallelEdgeMeta(
                    w_jac=w_jac,
                    non_gen_shared=frozenset(non_gen_shared),
                    has_flow_or_rename=(
                        graph.has_distinct_reverse(qa, qb)
                        or graph.has_explicit_pair(qa, qb)
                        or (qa, qb) in graph.renamed_pairs
                        or (qb, qa) in graph.renamed_pairs
                    ),
                )
                raw_meta[(qa, qb)] = meta
                raw_meta[(qb, qa)] = meta

    return raw_edges, raw_meta


def merge_typed_concepts(
    by_qname: dict[str, ClusterShell],
    graph: ConversionGraph,
    ancestors_by_qname: Mapping[str, frozenset[str]] | None = None,
) -> tuple[UnionFind, set[str], set[str], dict[str, tuple[str, ...]]]:
    """Cluster parallel typed data shells with edge-strength priority and star monotonicity."""

    qnames = sorted(by_qname)
    uf = UnionFind(qnames)
    data_shells = [
        by_qname[q]
        for q in qnames
        if (tf := by_qname[q].type_fact) is not None and tf.role == "data"
    ]
    idf_weights, generic_fields = compute_field_idf(data_shells)

    public_data_shells = [
        sh for sh in data_shells if sh.type_fact is not None and not sh.type_fact.is_private
    ]
    raw_edges, raw_meta = _collect_parallel_edges(
        public_data_shells, graph, idf_weights, generic_fields, ancestors_by_qname
    )

    adj = filter_lineage_merge_adj(raw_edges, ancestors_by_qname)
    edge_meta = {(u, v): raw_meta[(u, v)] for u, nbrs in adj.items() for v in nbrs}

    parallel_roots: set[str] = set()
    active_nodes = sorted(
        (q for q, nbrs in adj.items() if nbrs),
        key=lambda q: (
            -len(adj[q]),
            -max(len(edge_meta[(q, n)].non_gen_shared) for n in adj[q]),
            -round(max(edge_meta[(q, n)].w_jac for n in adj[q]), 6),
            q,
        ),
    )
    assigned: set[str] = set()
    for seed in active_nodes:
        if seed in assigned:
            continue
        group = [seed]
        assigned.add(seed)
        candidates = sorted(
            (n for n in adj[seed] if n not in assigned),
            key=lambda n: (
                -len(adj[n] & adj[seed]),
                -len(edge_meta[(seed, n)].non_gen_shared),
                -round(edge_meta[(seed, n)].w_jac, 6),
                -int(edge_meta[(seed, n)].has_flow_or_rename),
                -len(adj[n]),
                n,
            ),
        )
        primary_core_non_gen: frozenset[str] | None = None
        for cand in candidates:
            if ancestors_by_qname and any(
                shares_in_repo_lineage(cand, member, ancestors_by_qname) for member in group
            ):
                continue
            links = sum(1 for member in group if cand in adj[member])
            dense_link = (links == len(group)) if len(group) <= 2 else (links * 2 > len(group))
            same_core_star = (
                primary_core_non_gen is not None
                and cand in adj[seed]
                and len(edge_meta[(seed, cand)].non_gen_shared & primary_core_non_gen)
                >= PARALLEL_MIN_NON_GENERIC_FIELDS
            )
            if dense_link or same_core_star:
                if primary_core_non_gen is None:
                    primary_core_non_gen = edge_meta[(seed, cand)].non_gen_shared
                group.append(cand)
                assigned.add(cand)
        if len(group) >= 2:
            for member in group[1:]:
                uf.union(group[0], member)
            parallel_roots.add(uf.find(group[0]))

    unmerged_parallel_peers: dict[str, tuple[str, ...]] = {}
    for q, nbrs in sorted(adj.items()):
        if not nbrs:
            continue
        q_root = uf.find(q)
        if all(uf.find(nbr) != q_root for nbr in nbrs):
            unmerged_parallel_peers[q] = tuple(sorted(nbrs))

    return uf, {uf.find(q) for q in parallel_roots}, generic_fields, unmerged_parallel_peers
