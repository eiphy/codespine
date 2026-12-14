"""Internal data structures, IDF similarity, and graph utilities shared inside analysis/."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from codespine.ir.facts import (
    SERIALIZATION_DESERIALIZE_METHODS,
    SERIALIZATION_METHOD_NAMES,
    CodeFacts,
    FunctionFact,
    ModuleFacts,
    TypeFact,
    is_single_private,
    match_component_boundary,
)
from codespine.ir.report import (
    ConceptRelation,
    FieldUsageSummary,
    FrictionSite,
    ShellFlow,
    ShellFlowPattern,
    ShellKind,
)

PARALLEL_JACCARD_THRESHOLD = 0.60
PARALLEL_MIN_SHARED_FIELDS = 3
PARALLEL_MIN_NON_GENERIC_FIELDS = 3
CROSS_COMP_CONV_MIN_SHARED = 6
CROSS_COMP_CONV_MIN_NON_GENERIC = 4
CROSS_COMP_CONV_SHORT_COVERAGE = 0.60
CARRIER_TYPED_JACCARD_THRESHOLD = 0.55
GENERIC_FIELD_DF_RATIO = 0.15
GENERIC_FIELD_MIN_N_FOR_DF_RATIO = 20
GENERIC_FIELD_MIN_DF = 5
GENERIC_FIELD_WEIGHT_CAP = 0.25

COHESION_MIN_FIELDS = 12
COHESION_CARRIER_MIN_KEYS = 10
COHESION_MIN_COMPONENTS = 3
COHESION_MIN_MODULES = 4
COHESION_MIN_FUNCTIONS = 4
COHESION_MAX_READ_RATIO = 0.20
COHESION_MAX_PAIR_JACCARD = 0.15
COHESION_DEAD_MIN_FIELDS = 4
COHESION_DEAD_MIN_CONSUMERS = 2
COHESION_DEAD_MIN_COUNT = 2
COHESION_DEAD_MIN_RATIO = 0.25

GENERIC_FIELDS_BASELINE: frozenset[str] = frozenset(
    (
        "id name status error summary detail reason message created_at updated_at "
        "timestamp path key enabled kind type url version metadata data"
    ).split()
)

CARRIER_JACCARD_THRESHOLD = 0.60
CARRIER_MIN_KEYS = 3
HUB_BARRIER_MIN_CONCEPTS = 8

IGNORED_ALIASES: frozenset[str] = frozenset({"self", "cls", "_", "<return>"})
EXCLUDED_ROLES: frozenset[str] = frozenset({"exception", "behavior", "interface"})
_TEST_PARTS: frozenset[str] = frozenset({"tests", "test", "testing"})

__all__ = [
    "CARRIER_JACCARD_THRESHOLD",
    "CARRIER_MIN_KEYS",
    "CARRIER_TYPED_JACCARD_THRESHOLD",
    "COHESION_CARRIER_MIN_KEYS",
    "COHESION_DEAD_MIN_CONSUMERS",
    "COHESION_DEAD_MIN_COUNT",
    "COHESION_DEAD_MIN_FIELDS",
    "COHESION_DEAD_MIN_RATIO",
    "COHESION_MAX_PAIR_JACCARD",
    "COHESION_MAX_READ_RATIO",
    "COHESION_MIN_COMPONENTS",
    "COHESION_MIN_MODULES",
    "COHESION_MIN_FIELDS",
    "COHESION_MIN_FUNCTIONS",
    "CROSS_COMP_CONV_MIN_NON_GENERIC",
    "CROSS_COMP_CONV_MIN_SHARED",
    "CROSS_COMP_CONV_SHORT_COVERAGE",
    "EXCLUDED_ROLES",
    "GENERIC_FIELDS_BASELINE",
    "GENERIC_FIELD_DF_RATIO",
    "GENERIC_FIELD_MIN_DF",
    "GENERIC_FIELD_MIN_N_FOR_DF_RATIO",
    "GENERIC_FIELD_WEIGHT_CAP",
    "HUB_BARRIER_MIN_CONCEPTS",
    "IGNORED_ALIASES",
    "PARALLEL_JACCARD_THRESHOLD",
    "PARALLEL_MIN_NON_GENERIC_FIELDS",
    "PARALLEL_MIN_SHARED_FIELDS",
    "SERIALIZATION_DESERIALIZE_METHODS",
    "SERIALIZATION_METHOD_NAMES",
    "ClusterShell",
    "ClusterSite",
    "ConceptCluster",
    "UnionFind",
    "build_function_index",
    "build_reexport_index",
    "build_serialization_qnames",
    "build_type_resolver",
    "compute_field_idf",
    "compute_field_idf_from_sets",
    "detect_hub_barriers",
    "encapsulation_boundary",
    "is_single_private",
    "is_test_module",
    "jaccard",
    "match_target_param",
    "module_component_id",
    "module_root_scope",
    "resolve_callee_fn",
    "resolve_import_target_module",
    "resolve_type_ref",
    "weighted_jaccard",
]


def module_root_scope(mod: ModuleFacts) -> str:
    """Return top-level repository/package scope for a ModuleFacts entry."""

    return mod.root_scope or mod.module_id.split(".")[0]


def module_component_id(mod: ModuleFacts) -> str:
    """Return subsystem component_id for a ModuleFacts entry."""

    return mod.component_id or module_root_scope(mod)


def encapsulation_boundary(mod: ModuleFacts, *, explicit_components: Sequence[str] = ()) -> str:
    """Return explicit configured component boundary or real Python package_id."""

    if explicit_components:
        matched = match_component_boundary(mod.module_id, explicit_components)
        if matched is not None:
            return matched
    return mod.package_id or mod.module_id


def is_test_module(file_path: str, module_id: str) -> bool:
    """Language-agnostic test file detection used when tests are included in facts."""

    posix_parts = PurePosixPath(file_path.replace("\\", "/")).parts
    filename = posix_parts[-1] if posix_parts else ""
    if any(part in _TEST_PARTS for part in posix_parts[:-1]):
        return True
    if filename.startswith("test_") or filename.endswith("_test.py") or filename == "conftest.py":
        return True
    mod_parts = module_id.split(".")
    return any(part in _TEST_PARTS for part in mod_parts[:-1]) or mod_parts[-1].startswith("test_")


@dataclass(frozen=True, slots=True)
class ClusterShell:
    """One polymorphic shell (typed, carrier, or anchor) participating in a ConceptCluster."""

    shell_kind: ShellKind
    identifier: str
    name: str
    detail_kind: str
    module_id: str
    package_id: str
    component_id: str
    root_scope: str
    file_path: str
    line: int
    fields: tuple[str, ...]
    type_fact: TypeFact | None = None
    shell_reach_modules: tuple[str, ...] = ()
    shell_ref_count: int = 0


ClusterSite = FrictionSite


@dataclass(frozen=True, slots=True)
class ConceptCluster:
    """Internal middle-end concept representation passed from clustering to scoring."""

    concept_id: str
    canonical_name: str
    primary_kind: ShellKind
    shells: tuple[ClusterShell, ...]
    relations: tuple[ConceptRelation, ...] = ()
    touched_root_scopes: tuple[str, ...] = ()
    touched_components: tuple[str, ...] = ()
    touched_modules: tuple[str, ...] = ()
    touched_packages: tuple[str, ...] = ()
    touched_functions: tuple[str, ...] = ()
    boundary_edges: int = 0
    producers: tuple[str, ...] = ()
    consumers: tuple[str, ...] = ()
    aliases: dict[str, int] = field(default_factory=dict)
    rename_pairs: tuple[tuple[str, str], ...] = ()
    key_sets_by_module: dict[str, tuple[str, ...]] = field(default_factory=dict)
    roundtrip_sites: tuple[ClusterSite, ...] = ()
    rename_sites: tuple[ClusterSite, ...] = ()
    private_bypass_sites: tuple[ClusterSite, ...] = ()
    constructor_calls: int = 0
    has_domain_factory: bool = False
    has_serializer: bool = False
    manual_assembly_sites: tuple[ClusterSite, ...] = ()
    reparse_sites: tuple[ClusterSite, ...] = ()
    cohesion_bloat_score: float = 0.0
    cohesion_bloat_sites: tuple[ClusterSite, ...] = ()
    cross_file_ref_count: int = 0
    parallel_shell_evidence: bool = False
    unmerged_parallel_peers: tuple[str, ...] = ()
    intra_file_ref_count: int = 0
    excluded_non_data_types: int = 0
    field_usage: FieldUsageSummary = field(default_factory=FieldUsageSummary)
    carrier_written_keys: tuple[str, ...] = ()
    carrier_read_keys: tuple[str, ...] = ()
    carrier_has_dynamic_key: bool = False
    carrier_has_boundary_export: bool = False
    carrier_is_serialized_sink: bool = False
    carrier_escaped_external: bool = False
    carrier_read_unknown: bool = False
    is_trivial_carrier: bool = False
    shell_flow_pattern: ShellFlowPattern = "single_shell"
    shell_flows: tuple[ShellFlow, ...] = ()


class UnionFind:
    """Deterministic disjoint-set union-find preferring lexicographically smaller root."""

    def __init__(self, items: list[str]) -> None:
        self.parent: dict[str, str] = {item: item for item in items}

    def find(self, item: str) -> str:
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        cur = item
        while cur != root:
            nxt = self.parent[cur]
            self.parent[cur] = root
            cur = nxt
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def jaccard(a: set[str], b: set[str]) -> float:
    """Compute Jaccard similarity between two string sets."""

    if not a and not b:
        return 0.0
    union_len = len(a | b)
    return len(a & b) / union_len if union_len else 0.0


def compute_field_idf_from_sets(
    field_sets: Sequence[set[str]],
) -> tuple[dict[str, float], set[str]]:
    """Compute per-field IDF weights and generic boilerplate fields across field/key sets."""

    n_docs = len(field_sets)
    if n_docs == 0:
        return {}, set(GENERIC_FIELDS_BASELINE)

    df_counts: Counter[str] = Counter()
    for fset in field_sets:
        for fname in fset:
            df_counts[fname] += 1

    generic_fields: set[str] = set(GENERIC_FIELDS_BASELINE)
    weights: dict[str, float] = {}
    for fname, df in df_counts.items():
        is_high_df = (
            n_docs >= GENERIC_FIELD_MIN_N_FOR_DF_RATIO
            and df >= GENERIC_FIELD_MIN_DF
            and (df / n_docs) > GENERIC_FIELD_DF_RATIO
        )
        if fname in GENERIC_FIELDS_BASELINE or is_high_df:
            generic_fields.add(fname)
            raw_w = math.log((n_docs + 1) / (df + 1)) + 1.0
            weights[fname] = min(raw_w, GENERIC_FIELD_WEIGHT_CAP)
        else:
            eff_df = max(2, df)
            weights[fname] = math.log((n_docs + 1) / (eff_df + 1)) + 1.0
    return weights, generic_fields


def compute_field_idf(shells: Sequence[ClusterShell]) -> tuple[dict[str, float], set[str]]:
    """Compute per-field IDF weights and identify generic boilerplate fields."""

    return compute_field_idf_from_sets([set(sh.fields) for sh in shells])


def weighted_jaccard(a: set[str], b: set[str], weights: dict[str, float]) -> float:
    """Compute IDF-weighted Jaccard similarity between two field sets."""

    if not a and not b:
        return 0.0
    inter = sum(weights.get(f, 1.0) for f in (a & b))
    union = sum(weights.get(f, 1.0) for f in (a | b))
    return inter / union if union > 0.0 else 0.0


def build_type_resolver(
    facts: CodeFacts,
) -> tuple[dict[str, ClusterShell], dict[str, list[ClusterShell]], int]:
    """Index non-excluded declared types into typed ClusterShell maps."""

    by_qname: dict[str, ClusterShell] = {}
    by_name: dict[str, list[ClusterShell]] = defaultdict(list)
    excluded_non_data = 0
    for mod in facts.modules:
        comp_id = module_component_id(mod)
        root_scope = module_root_scope(mod)
        for tf in mod.types:
            if tf.role in EXCLUDED_ROLES:
                excluded_non_data += 1
                continue
            shell = ClusterShell(
                shell_kind="typed",
                identifier=tf.qualified_name,
                name=tf.name,
                detail_kind=tf.kind,
                module_id=mod.module_id,
                package_id=mod.package_id,
                component_id=comp_id,
                root_scope=root_scope,
                file_path=mod.file_path,
                line=tf.line,
                fields=tf.fields,
                type_fact=tf,
            )
            by_qname[tf.qualified_name] = shell
            by_name[tf.name].append(shell)
    return by_qname, by_name, excluded_non_data


def build_serialization_qnames(facts: CodeFacts) -> set[str]:
    """Return qualified names of declared standard serialization methods."""

    return {
        f"{tf.qualified_name}.{method}"
        for mod in facts.modules
        for tf in mod.types
        for method in tf.serialization_methods
    }


def build_reexport_index(facts: CodeFacts) -> dict[str, str]:
    """Resolve facade / `__init__.py` re-exports to canonical `qualified_name` targets."""

    direct_defs: dict[tuple[str, str], str] = {}
    mod_imports: dict[tuple[str, str], tuple[str, str]] = {}

    for mod in facts.modules:
        for tf in mod.types:
            if tf.qualified_name == f"{mod.module_id}.{tf.name}":
                direct_defs[(mod.module_id, tf.name)] = tf.qualified_name
        for fn in mod.functions:
            if fn.qualified_name == f"{mod.module_id}.{fn.name}":
                direct_defs[(mod.module_id, fn.name)] = fn.qualified_name
        for imp in mod.imports:
            if imp.symbol != "*" and imp.source_module:
                local = imp.alias or imp.symbol
                mod_imports.setdefault((mod.module_id, local), (imp.source_module, imp.symbol))

    reexports: dict[str, str] = {}
    for (mod_id, local_sym), target in mod_imports.items():
        curr: tuple[str, str] = target
        seen: set[tuple[str, str]] = {(mod_id, local_sym)}
        for _ in range(5):
            if curr in seen:
                break
            seen.add(curr)
            if (resolved := direct_defs.get(curr)) is not None:
                reexports[f"{mod_id}.{local_sym}"] = resolved
                break
            nxt = mod_imports.get(curr)
            if nxt is None:
                break
            curr = nxt
    return reexports


_TYPE_REF_CACHE_RING: list[
    tuple[
        dict[str, ClusterShell],
        dict[str, list[ClusterShell]],
        Mapping[str, str] | None,
        dict[tuple[int, str, str], str | None],
        dict[int, tuple[ModuleFacts, dict[str, str], set[str]]],
    ]
] = []


def _get_type_ref_memo(
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    reexports: Mapping[str, str] | None,
) -> tuple[
    dict[tuple[int, str, str], str | None],
    dict[int, tuple[ModuleFacts, dict[str, str], set[str]]],
]:
    for entry_q, entry_n, entry_re, memo, mod_imp in _TYPE_REF_CACHE_RING:
        if entry_q is by_qname and entry_n is by_name and entry_re is reexports:
            return memo, mod_imp
    memo_new: dict[tuple[int, str, str], str | None] = {}
    mod_imp_new: dict[int, tuple[ModuleFacts, dict[str, str], set[str]]] = {}
    if len(_TYPE_REF_CACHE_RING) >= 2:
        _TYPE_REF_CACHE_RING.pop(0)
    _TYPE_REF_CACHE_RING.append((by_qname, by_name, reexports, memo_new, mod_imp_new))
    return memo_new, mod_imp_new


def resolve_type_ref(
    ref: str,
    *,
    mod: ModuleFacts,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    reexports: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve a type reference inside `mod` to a declared typed shell identifier."""

    memo, mod_imp_cache = _get_type_ref_memo(by_qname, by_name, reexports)
    mod_id_key = id(mod)
    cache_key = (mod_id_key, mod.module_id, ref)
    if cache_key in memo:
        return memo[cache_key]

    def _lookup(q: str) -> str | None:
        if q in by_qname:
            return q
        if reexports and (mapped := reexports.get(q)) is not None and mapped in by_qname:
            return mapped
        return None

    if (hit := _lookup(ref)) is not None:
        memo[cache_key] = hit
        return hit

    imp_entry = mod_imp_cache.get(mod_id_key)
    if imp_entry is None:
        imported_matches: dict[str, str] = {}
        imported_sources: set[str] = set()
        for imp in mod.imports:
            if imp.source_module:
                imported_sources.add(imp.source_module)
            local = imp.alias or imp.symbol
            if imp.symbol != "*":
                imported_matches[local] = f"{imp.source_module}.{imp.symbol}"
        mod_imp_cache[mod_id_key] = (mod, imported_matches, imported_sources)
    else:
        _, imported_matches, imported_sources = imp_entry

    if ref in imported_matches and (hit := _lookup(imported_matches[ref])) is not None:
        memo[cache_key] = hit
        return hit

    tail = ref.split(".")[-1]
    candidates = by_name.get(tail, [])
    if not candidates:
        memo[cache_key] = None
        return None

    result: str | None = None
    if "." in ref:
        for cand in candidates:
            if cand.identifier.endswith(f".{ref}"):
                result = cand.identifier
                break
        if result is None:
            pkg_prefix = ref.rpartition(".")[0]
            pkg_matches = [
                cand
                for cand in candidates
                if cand.module_id == pkg_prefix or cand.module_id.startswith(f"{pkg_prefix}.")
            ]
            if len(pkg_matches) == 1:
                result = pkg_matches[0].identifier
        memo[cache_key] = result
        return result

    for cand in candidates:
        if cand.module_id == mod.module_id:
            memo[cache_key] = cand.identifier
            return cand.identifier

    reachable = [
        cand
        for cand in candidates
        if any(
            src == cand.module_id
            or cand.module_id.startswith(f"{src}.")
            or src.startswith(f"{cand.module_id}.")
            for src in imported_sources
        )
    ]
    if len(reachable) == 1:
        result = reachable[0].identifier
    memo[cache_key] = result
    return result


def build_function_index(
    facts: CodeFacts,
) -> tuple[
    dict[str, tuple[ModuleFacts, FunctionFact]],
    dict[str, list[tuple[ModuleFacts, FunctionFact]]],
]:
    """Index functions by qualified_name and short name."""

    by_qname: dict[str, tuple[ModuleFacts, FunctionFact]] = {}
    by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]] = defaultdict(list)
    for mod in facts.modules:
        for fn in mod.functions:
            by_qname[fn.qualified_name] = (mod, fn)
            by_name[fn.name].append((mod, fn))
    return by_qname, by_name


def _is_module_imported(caller_mod: ModuleFacts, target_mod: ModuleFacts) -> bool:
    if target_mod.module_id == caller_mod.module_id:
        return True
    for imp in caller_mod.imports:
        src = imp.source_module
        if not src:
            continue
        if (
            src == target_mod.module_id
            or target_mod.module_id.startswith(f"{src}.")
            or src.startswith(f"{target_mod.module_id}.")
        ):
            return True
    return False


_CALLEE_CACHE_RING: list[
    tuple[
        Mapping[str, tuple[ModuleFacts, FunctionFact]],
        Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
        Mapping[str, str] | None,
        dict[tuple[int, str, str], tuple[ModuleFacts, FunctionFact] | None],
        dict[int, tuple[ModuleFacts, set[str]]],
    ]
] = []


def _get_callee_memo(
    fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
    reexports: Mapping[str, str] | None,
) -> tuple[
    dict[tuple[int, str, str], tuple[ModuleFacts, FunctionFact] | None],
    dict[int, tuple[ModuleFacts, set[str]]],
]:
    for entry_q, entry_n, entry_re, memo, imp_syms in _CALLEE_CACHE_RING:
        if entry_q is fn_by_qname and entry_n is fn_by_name and entry_re is reexports:
            return memo, imp_syms
    memo_new: dict[tuple[int, str, str], tuple[ModuleFacts, FunctionFact] | None] = {}
    imp_syms_new: dict[int, tuple[ModuleFacts, set[str]]] = {}
    if len(_CALLEE_CACHE_RING) >= 2:
        _CALLEE_CACHE_RING.pop(0)
    _CALLEE_CACHE_RING.append((fn_by_qname, fn_by_name, reexports, memo_new, imp_syms_new))
    return memo_new, imp_syms_new


def resolve_callee_fn(
    callee: str,
    *,
    caller_mod: ModuleFacts,
    fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: Mapping[str, list[tuple[ModuleFacts, FunctionFact]]],
    reexports: Mapping[str, str] | None = None,
) -> tuple[ModuleFacts, FunctionFact] | None:
    """Resolve a call target string to a statically reachable `(ModuleFacts, FunctionFact)`."""

    if callee in fn_by_qname:
        return fn_by_qname[callee]
    memo, imp_syms_cache = _get_callee_memo(fn_by_qname, fn_by_name, reexports)
    caller_id_key = id(caller_mod)
    cache_key = (caller_id_key, caller_mod.module_id, callee)
    if cache_key in memo:
        return memo[cache_key]
    if reexports and (mapped := reexports.get(callee)) is not None and mapped in fn_by_qname:
        res = fn_by_qname[mapped]
        memo[cache_key] = res
        return res

    imp_syms_entry = imp_syms_cache.get(caller_id_key)
    if imp_syms_entry is None:
        imported_symbols = {
            imp.alias or imp.symbol for imp in caller_mod.imports if imp.symbol != "*"
        }
        imp_syms_cache[caller_id_key] = (caller_mod, imported_symbols)
    else:
        _, imported_symbols = imp_syms_entry

    tail = callee.split(".")[-1]
    cands = fn_by_name.get(tail, [])
    if not cands:
        memo[cache_key] = None
        return None

    result: tuple[ModuleFacts, FunctionFact] | None = None
    if "." not in callee:
        for mod, fn in cands:
            if mod.module_id == caller_mod.module_id:
                result = (mod, fn)
                break
        if result is None and callee in imported_symbols:
            for mod, fn in cands:
                if _is_module_imported(caller_mod, mod):
                    result = (mod, fn)
                    break
        memo[cache_key] = result
        return result

    reachable = [
        (mod, fn)
        for mod, fn in cands
        if fn.qualified_name.endswith(f".{callee}") and _is_module_imported(caller_mod, mod)
    ]
    if len(reachable) == 1:
        result = reachable[0]
    else:
        pkg_prefix = callee.rpartition(".")[0]
        pkg_matches = [
            (mod, fn)
            for mod, fn in cands
            if mod.module_id == pkg_prefix or mod.module_id.startswith(f"{pkg_prefix}.")
        ]
        if len(pkg_matches) == 1:
            result = pkg_matches[0]
        else:
            head = callee.split(".")[0]
            if head in imported_symbols:
                mod_matches = [
                    (mod, fn) for mod, fn in cands if _is_module_imported(caller_mod, mod)
                ]
                if len(mod_matches) == 1:
                    result = mod_matches[0]
    memo[cache_key] = result
    return result


def match_target_param(
    call_param_name: str | None,
    call_param_index: int,
    target_fn: FunctionFact,
) -> str | None:
    """Map an argument binding back to a callee parameter name."""

    if call_param_name is not None:
        for p in target_fn.params:
            if p.name == call_param_name:
                return p.name
    if call_param_index < 0 or not target_fn.params:
        return None
    offset = 1 if target_fn.params[0].name in IGNORED_ALIASES else 0
    idx = call_param_index + offset
    if 0 <= idx < len(target_fn.params):
        return target_fn.params[idx].name
    if (
        0 <= call_param_index < len(target_fn.params)
        and target_fn.params[0].name not in IGNORED_ALIASES
    ):
        return target_fn.params[call_param_index].name
    return None


def resolve_import_target_module(
    source_module: str, mod_by_id: Mapping[str, ModuleFacts]
) -> ModuleFacts | None:
    """Resolve an imported module path (or symbol parent module) to a parsed ModuleFacts."""

    if not source_module:
        return None
    if source_module in mod_by_id:
        return mod_by_id[source_module]
    parent, sep, _ = source_module.rpartition(".")
    if sep and parent in mod_by_id:
        return mod_by_id[parent]
    return None


def detect_hub_barriers(
    facts: CodeFacts,
    by_qname: dict[str, ClusterShell],
    by_name: dict[str, list[ClusterShell]],
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]],
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]],
    *,
    reexports: Mapping[str, str] | None = None,
) -> set[str]:
    """Identify polymorphic utility hubs (`len >= HUB_BARRIER_MIN_CONCEPTS` distinct inputs)."""

    fn_generic_positions: dict[str, set[int | str]] = {}
    for mod in facts.modules:
        for fn in mod.functions:
            positions: set[int | str] = set()
            non_recv_idx = 0
            for idx, param in enumerate(fn.params):
                if param.name in IGNORED_ALIASES and idx == 0:
                    continue
                if param.is_generic_or_untyped:
                    positions.add(idx)
                    positions.add(non_recv_idx)
                    positions.add(param.name)
                non_recv_idx += 1
            if positions:
                fn_generic_positions[fn.qualified_name] = positions

    upstream_sources: dict[str, set[str]] = defaultdict(set)
    for mod in facts.modules:
        for fn in mod.functions:
            local_var_tags: dict[str, str] = {}
            for p in fn.params:
                resolved = next(
                    (
                        r
                        for ref in p.type_refs
                        if (
                            r := resolve_type_ref(
                                ref,
                                mod=mod,
                                by_qname=by_qname,
                                by_name=by_name,
                                reexports=reexports,
                            )
                        )
                        is not None
                    ),
                    None,
                )
                if resolved:
                    local_var_tags[p.name] = f"type:{resolved}"
            for edge in fn.assignments:
                if edge.kind != "assign":
                    continue
                if edge.source in by_qname:
                    local_var_tags[edge.target] = f"type:{edge.source}"
                elif edge.source in local_var_tags:
                    local_var_tags[edge.target] = local_var_tags[edge.source]

            for call in fn.calls:
                target = resolve_callee_fn(
                    call.callee,
                    caller_mod=mod,
                    fn_by_qname=fn_by_qname,
                    fn_by_name=fn_by_name,
                    reexports=reexports,
                )
                if target is None:
                    continue
                _, target_fn = target
                gen_pos = fn_generic_positions.get(target_fn.qualified_name)
                if not gen_pos:
                    continue
                matches_param = (
                    (call.param_name is not None and call.param_name in gen_pos)
                    or (call.param_index in gen_pos)
                    or (call.param_index == -1 and bool(gen_pos))
                )
                if not matches_param:
                    continue
                tag = local_var_tags.get(call.arg_var) or (
                    f"var:{fn.qualified_name}:{call.arg_var}"
                    if call.arg_var
                    else f"site:{fn.qualified_name}:{call.line}"
                )
                upstream_sources[target_fn.qualified_name].add(tag)

    return {
        fn_qname
        for fn_qname, sources in upstream_sources.items()
        if len(sources) >= HUB_BARRIER_MIN_CONCEPTS
    }
