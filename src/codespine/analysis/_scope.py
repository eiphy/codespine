"""Scan-scope heuristics: dynamic-import reachability roots, island notes, and library mode."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence

from codespine.analysis._models import ConceptCluster, is_test_module
from codespine.ir.boundary import EntrypointFact
from codespine.ir.facts import CodeFacts, is_single_private

EXEC_ENTRYPOINT_KINDS: frozenset[str] = frozenset(
    {"cli_script", "module_main", "main_guard", "handler_decorator"}
)
_LAUNCH_ENTRYPOINT_KINDS: frozenset[str] = frozenset({"cli_script", "module_main", "main_guard"})


def is_non_private_typed_data(cluster: ConceptCluster) -> bool:
    """Return True for typed concepts holding a data shell that is not entirely private."""

    if cluster.primary_kind != "typed" or not cluster.shells:
        return False
    typed_shells = [sh for sh in cluster.shells if sh.shell_kind == "typed" and sh.type_fact]
    if not any(sh.type_fact is not None and sh.type_fact.role == "data" for sh in typed_shells):
        return False
    return not all(sh.type_fact is not None and sh.type_fact.is_private for sh in typed_shells)


def is_zero_ref_zombie(cluster: ConceptCluster) -> bool:
    """Return True when a non-private typed data concept has no references or parallel shells."""

    return (
        is_non_private_typed_data(cluster)
        and cluster.cross_file_ref_count == 0
        and cluster.intra_file_ref_count == 0
        and not cluster.parallel_shell_evidence
    )


def has_explicit_data_marker(cluster: ConceptCluster) -> bool:
    """Return True when a typed data shell is an explicitly marked record or mapping schema."""

    return any(
        sh.shell_kind == "typed"
        and sh.type_fact is not None
        and sh.type_fact.role == "data"
        and sh.type_fact.kind in {"record", "mapping_schema"}
        for sh in cluster.shells
    )


def is_public_module(module_id: str) -> bool:
    """Return True when no segment of the dotted module path is underscore-prefixed."""

    return not any(seg.startswith("_") for seg in module_id.split(".") if seg)


def is_library_mode(entrypoints: Sequence[EntrypointFact]) -> bool:
    """Return True when the scan has no executable `cli_script` / `module_main` / `main_guard`."""

    return not any(ep.kind in _LAUNCH_ENTRYPOINT_KINDS for ep in entrypoints)


def is_library_public_type(cluster: ConceptCluster, entrypoints: Sequence[EntrypointFact]) -> bool:
    """Return True for public types in public modules while scanning a library (A7d)."""

    return is_library_mode(entrypoints) and any(
        sh.shell_kind == "typed"
        and sh.type_fact is not None
        and not is_single_private(sh.name)
        and is_public_module(sh.module_id)
        for sh in cluster.shells
    )


def _bfs(starts: set[str], adj: Mapping[str, set[str]], known: set[str]) -> set[str]:
    visited = {s for s in starts if s in known}
    queue = deque(sorted(visited))
    while queue:
        cur = queue.popleft()
        for nxt in sorted(adj.get(cur, ())):
            if nxt in known and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def dynamic_import_reachable_modules(
    facts: CodeFacts, adj: Mapping[str, set[str]], known: set[str]
) -> set[str]:
    """Modules reachable from literal `import_module` / `__import__` targets treated as roots."""

    roots = {
        di.target
        for mod in facts.modules
        if not is_test_module(mod.file_path, mod.module_id)
        for di in mod.dynamic_imports
        if di.target is not None and di.target in known
    }
    return _bfs(roots, adj, known) if roots else set()


def dynamic_load_note(facts: CodeFacts) -> str:
    """Describe computed (non-literal) dynamic loading sites that make reachability uncertain."""

    sites = sorted(
        {
            f"{mod.file_path}:{di.line}"
            for mod in facts.modules
            if not is_test_module(mod.file_path, mod.module_id)
            for di in mod.dynamic_imports
            if di.target is None
        }
    )
    if not sites:
        return ""
    extra = f", +{len(sites) - 1} more" if len(sites) > 1 else ""
    return f"dynamic loading detected ({sites[0]}{extra}); reachability is uncertain"


def compute_unreachable_islands(
    clusters: Sequence[ConceptCluster],
    facts: CodeFacts,
    *,
    entrypoints: Sequence[EntrypointFact],
    reachable_mods_by_ep: Mapping[str, set[str]],
    adj: Mapping[str, set[str]],
    known_mods: set[str],
) -> tuple[dict[str, tuple[str, ...]], set[str]]:
    """Return per-concept reachable entrypoint ids and unreachable typed data island ids."""

    non_test_mod_count = sum(
        1 for m in facts.modules if not is_test_module(m.file_path, m.module_id)
    )
    gate_enabled = non_test_mod_count >= 3 and any(
        ep.kind in EXEC_ENTRYPOINT_KINDS for ep in entrypoints
    )
    dyn_reachable = (
        dynamic_import_reachable_modules(facts, adj, known_mods) if gate_enabled else set()
    )
    reachable_eps: dict[str, tuple[str, ...]] = {}
    islands: set[str] = set()
    for c in clusters:
        touched = set(c.touched_modules)
        ep_ids = tuple(
            ep.entrypoint_id
            for ep in entrypoints
            if touched & reachable_mods_by_ep.get(ep.entrypoint_id, set())
        )
        reachable_eps[c.concept_id] = ep_ids
        if (
            gate_enabled
            and not ep_ids
            and not (touched & dyn_reachable)
            and not is_zero_ref_zombie(c)
            and is_non_private_typed_data(c)
        ):
            islands.add(c.concept_id)
    return reachable_eps, islands
