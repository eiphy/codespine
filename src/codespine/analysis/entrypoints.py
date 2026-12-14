"""Static entrypoint reachability, blast radius, unreachable islands, and config sprawl."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from codespine.analysis._anchors import (
    collect_written_config_keys,
    make_sprawl_anchor_cluster,
    normalize_config_key,
)
from codespine.analysis._carrier_flow import detect_all_hub_barriers
from codespine.analysis._config_apply import expand_and_apply_config
from codespine.analysis._models import (
    ConceptCluster,
    build_function_index,
    build_reexport_index,
    is_test_module,
    match_target_param,
    module_component_id,
    resolve_callee_fn,
)
from codespine.analysis._scope import compute_unreachable_islands, dynamic_load_note
from codespine.config import DEFAULT_CONFIG_MODULES, CodeSpineConfig, matches_config_module
from codespine.ir.boundary import (
    ConfigIngressStatus,
    ConfigIngressSummary,
    ConfigReadFact,
    EntrypointFact,
    EntrypointSummary,
    is_generic_bare_config_name,
)
from codespine.ir.facts import CodeFacts, FunctionFact, ModuleFacts
from codespine.ir.report import DataConcept, FrictionSite

_CONFIG_CLASS_SUFFIXES: tuple[str, ...] = tuple(
    "Config Options Settings Environment Args Params".split()
)
_STATUS_RANK: dict[ConfigIngressStatus, int] = {
    "default_conflict": 0,
    "scattered": 1,
    "crystallized": 2,
    "centralized_raw": 3,
}


@dataclass(frozen=True, slots=True)
class _GraphEnv:
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]]
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]]
    reexports: Mapping[str, str]
    mod_by_id: Mapping[str, ModuleFacts]
    known_mods: set[str]

    def resolve(self, callee: str, mod: ModuleFacts) -> tuple[ModuleFacts, FunctionFact] | None:
        return resolve_callee_fn(
            callee,
            caller_mod=mod,
            fn_by_qname=self.fn_by_qname,
            fn_by_name=self.fn_by_name,
            reexports=self.reexports,
        )


@dataclass(frozen=True, slots=True)
class ConceptSprawlInfo:
    """Attributed CONFIG_SPRAWL sites and severity for one DataConcept."""

    sites: tuple[FrictionSite, ...]
    severe: bool


@dataclass(slots=True)
class _CrystallizationIndex:
    fn_to_typed: dict[str, set[str]]
    class_to_typed: dict[str, str]
    existing_clusters: dict[str, ConceptCluster]
    config_named_cids: set[str]
    var_to_call_cids: dict[tuple[str, str], set[str]]
    config_modules: tuple[str, ...] = DEFAULT_CONFIG_MODULES

    def find_cids(
        self,
        cr: ConfigReadFact,
        fn_by_qname: Mapping[str, tuple[ModuleFacts, FunctionFact]],
    ) -> set[str]:
        hits: set[str] = set()
        sym = cr.enclosing_symbol
        cur = sym
        for _ in range(cur.count(".") + 1):
            if cur in self.class_to_typed:
                hits.add(self.class_to_typed[cur])
            cur = cur.rpartition(".")[0]
        if hits:
            return hits
        if cr.target_var and (call_hits := self.var_to_call_cids.get((sym, cr.target_var))):
            return set(call_hits)
        fn_cids = self.fn_to_typed.get(sym, set())
        if not fn_cids:
            return set()
        cfg_hits = fn_cids & self.config_named_cids
        if cfg_hits:
            return cfg_hits
        if (fn_entry := fn_by_qname.get(sym)) is not None:
            mod, fn = fn_entry
            if matches_config_module(mod.module_id, self.config_modules) or (
                len(fn_cids) == 1 and fn.is_constructor_for
            ):
                return set(fn_cids)
        return set()


@dataclass(frozen=True, slots=True)
class BoundaryAnalysis:
    """Middle-end result of entrypoint reachability and config ingress evaluation."""

    entrypoints: tuple[EntrypointFact, ...]
    reachable_mods_by_ep: dict[str, set[str]]
    boot_mods_by_ep: dict[str, set[str]]
    reachable_entrypoints_by_concept: dict[str, tuple[str, ...]]
    unreachable_island_ids: frozenset[str]
    config_ingress: tuple[ConfigIngressSummary, ...]
    crystallized_concept_ids: frozenset[str]
    sprawl_by_concept: dict[str, ConceptSprawlInfo]
    touched_modules_by_concept: dict[str, tuple[str, ...]]
    extra_clusters: tuple[ConceptCluster, ...]
    island_note: str = ""

    def build_entrypoint_summaries(
        self,
        concepts: Sequence[DataConcept],
    ) -> tuple[EntrypointSummary, ...]:
        """Link each entrypoint to kept Config concepts and top Core Spine concepts."""

        active = [c for c in concepts if c.zone != "zombie"]
        active_by_id = {c.concept_id: c for c in active}
        config_ids_all: set[str] = {
            c.concept_id
            for c in active
            if c.primary_kind == "typed"
            and (
                c.concept_id in self.crystallized_concept_ids
                or any(
                    sh.shell_kind == "typed" and sh.name.endswith(_CONFIG_CLASS_SUFFIXES)
                    for sh in c.shells
                )
            )
        }

        summaries: list[EntrypointSummary] = []
        for ep in self.entrypoints:
            r_mods = self.reachable_mods_by_ep.get(ep.entrypoint_id, {ep.module_id})
            boot_mods = self.boot_mods_by_ep.get(ep.entrypoint_id, {ep.module_id})

            cfg_matches = sorted(
                (
                    c
                    for cid in sorted(config_ids_all)
                    for c in (active_by_id[cid],)
                    if (
                        any(_fn_module_prefix(p, r_mods) in boot_mods for p in c.producers)
                        or any(
                            sh.shell_kind == "typed" and sh.module_id in boot_mods
                            for sh in c.shells
                        )
                        or (
                            ep.kind == "public_export"
                            and ep.module_id in self.touched_modules_by_concept.get(cid, ())
                        )
                    )
                ),
                key=lambda c: (-c.spine_score, c.canonical_name, c.concept_id),
            )
            cfg_ids = tuple(c.concept_id for c in cfg_matches)
            cfg_set = set(cfg_ids)

            core_matches = sorted(
                (
                    c
                    for c in active
                    if c.primary_kind == "typed"
                    and c.concept_id not in cfg_set
                    and (set(self.touched_modules_by_concept.get(c.concept_id, ())) & r_mods)
                ),
                key=lambda c: (-c.spine_score, c.canonical_name, c.concept_id),
            )
            summaries.append(
                EntrypointSummary(
                    ep.entrypoint_id,
                    ep.name,
                    ep.kind,
                    ep.module_id,
                    ep.symbol,
                    ep.file_path,
                    ep.line,
                    len(r_mods),
                    cfg_ids,
                    tuple(c.concept_id for c in core_matches[:8]),
                )
            )
        return tuple(summaries)


def _fn_module_prefix(fn_qname: str, known_modules: set[str]) -> str:
    cur = fn_qname
    for _ in range(fn_qname.count(".")):
        cur = cur.rpartition(".")[0]
        if cur in known_modules:
            return cur
    return fn_qname.rpartition(".")[0]


def _collect_merged_entrypoints(facts: CodeFacts) -> tuple[EntrypointFact, ...]:
    mod_is_test = {m.module_id: is_test_module(m.file_path, m.module_id) for m in facts.modules}
    merged: dict[str, EntrypointFact] = {}
    for ep in [*facts.entrypoints, *(ep for m in facts.modules for ep in m.entrypoints)]:
        if not mod_is_test.get(ep.module_id, False) and ep.entrypoint_id not in merged:
            merged[ep.entrypoint_id] = ep
    return tuple(
        sorted(merged.values(), key=lambda ep: (ep.entrypoint_id, ep.module_id, ep.line, ep.symbol))
    )


def _build_module_reach_graph(
    facts: CodeFacts,
    env: _GraphEnv,
) -> tuple[dict[str, set[str]], dict[str, str]]:
    symbol_owner: dict[str, str] = {}
    for mod in facts.modules:
        for tf in mod.types:
            symbol_owner[tf.qualified_name] = mod.module_id
        for fn in mod.functions:
            symbol_owner[fn.qualified_name] = mod.module_id

    adj: dict[str, set[str]] = defaultdict(set)
    for mod in facts.modules:
        for imp in mod.imports:
            if imp.source_module in env.mod_by_id:
                adj[mod.module_id].add(imp.source_module)
            if imp.symbol != "*":
                sub_mod = f"{imp.source_module}.{imp.symbol}" if imp.source_module else imp.symbol
                if sub_mod in env.mod_by_id:
                    adj[mod.module_id].add(sub_mod)
                if (resolved := env.reexports.get(sub_mod)) is not None and (
                    owner := symbol_owner.get(resolved)
                ) is not None:
                    adj[mod.module_id].add(owner)

        for fn in mod.functions:
            for call in fn.calls:
                target = env.resolve(call.callee, mod)
                if target is not None and target[0].module_id != mod.module_id:
                    adj[mod.module_id].add(target[0].module_id)

    return adj, symbol_owner


def _bfs_reachable(start_mod: str, adj: Mapping[str, set[str]], known: set[str]) -> set[str]:
    if start_mod not in known:
        return set()
    visited: set[str] = {start_mod}
    queue: deque[str] = deque([start_mod])
    while queue:
        cur = queue.popleft()
        for nxt in sorted(adj.get(cur, ())):
            if nxt in known and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def _compute_boot_modules(
    ep: EntrypointFact,
    env: _GraphEnv,
    symbol_owner: Mapping[str, str],
) -> set[str]:
    boot = {ep.module_id}
    ep_mod = env.mod_by_id.get(ep.module_id)
    if ep_mod is None:
        return boot

    seed_fns: list[FunctionFact] = []
    if ep.symbol not in {"<module>", "__all__"}:
        target_q = f"{ep.module_id}.{ep.symbol}"
        for fn in ep_mod.functions:
            if fn.qualified_name == target_q or fn.name == ep.symbol:
                seed_fns.append(fn)
            elif ep.kind == "main_guard" and fn.name == "__main_guard__":
                seed_fns.append(fn)
    else:
        seed_fns.extend(ep_mod.functions)

    for fn in seed_fns:
        for call in fn.calls:
            if (target := env.resolve(call.callee, ep_mod)) is not None:
                boot.add(target[0].module_id)

    if ep.kind == "public_export":
        for imp in ep_mod.imports:
            if imp.source_module in env.mod_by_id:
                boot.add(imp.source_module)
            if imp.symbol != "*":
                target_ref = (
                    f"{imp.source_module}.{imp.symbol}" if imp.source_module else imp.symbol
                )
                if (resolved := env.reexports.get(target_ref)) is not None and (
                    owner := symbol_owner.get(resolved)
                ) is not None:
                    boot.add(owner)
    return boot


def _build_crystallization_index(
    clusters: Sequence[ConceptCluster],
    facts: CodeFacts,
    *,
    config_modules: tuple[str, ...] = DEFAULT_CONFIG_MODULES,
) -> _CrystallizationIndex:
    by_cid = {c.concept_id: c for c in clusters}
    fn_to_typed: dict[str, set[str]] = defaultdict(set)
    class_to_typed: dict[str, str] = {}
    config_named_cids: set[str] = set()
    var_to_call_cids: dict[tuple[str, str], set[str]] = defaultdict(set)

    cids_by_callee: dict[str, set[str]] = defaultdict(set)
    for c in clusters:
        if c.primary_kind != "typed":
            continue
        for p in c.producers:
            fn_to_typed[p].add(c.concept_id)
        for sh in c.shells:
            if sh.shell_kind == "typed":
                class_to_typed[sh.identifier] = c.concept_id
                cids_by_callee[sh.identifier].add(c.concept_id)
                cids_by_callee[sh.identifier.rsplit(".", 1)[-1]].add(c.concept_id)
                if sh.name.endswith(_CONFIG_CLASS_SUFFIXES) or matches_config_module(
                    sh.module_id, config_modules
                ):
                    config_named_cids.add(c.concept_id)

    for mod in facts.modules:
        for fn in mod.functions:
            if fn.is_constructor_for:
                direct = cids_by_callee.get(fn.is_constructor_for)
                if direct:
                    fn_to_typed[fn.qualified_name].update(direct)
                else:
                    suffix = f".{fn.is_constructor_for}"
                    for qn, cid in class_to_typed.items():
                        if qn.endswith(suffix):
                            fn_to_typed[fn.qualified_name].add(cid)
            for call in fn.calls:
                if call.arg_var and (matched := cids_by_callee.get(call.callee)):
                    var_to_call_cids[(fn.qualified_name, call.arg_var)].update(matched)

    return _CrystallizationIndex(
        fn_to_typed=fn_to_typed,
        class_to_typed=class_to_typed,
        existing_clusters=by_cid,
        config_named_cids=config_named_cids,
        var_to_call_cids=var_to_call_cids,
        config_modules=config_modules,
    )


def _trace_uncrystallized_carrier_sprawl(
    clusters: Sequence[ConceptCluster],
    facts: CodeFacts,
    *,
    cryst: _CrystallizationIndex,
    env: _GraphEnv,
    hub_barriers: frozenset[str] = frozenset(),
    written_config_keys: frozenset[str] = frozenset(),
) -> dict[str, list[FrictionSite]]:
    """Trace raw ConfigReadFact dict/var flows into cross-module carrier[...] concepts."""

    tainted_vars: dict[tuple[str, str], tuple[ModuleFacts, ConfigReadFact]] = {}
    tainted_returns: dict[str, tuple[ModuleFacts, ConfigReadFact]] = {}
    raw_config_fns: dict[str, tuple[ModuleFacts, ConfigReadFact]] = {}

    for mod in facts.modules:
        if is_test_module(mod.file_path, mod.module_id):
            continue
        for cr in mod.config_reads:
            if cr.source_kind not in {"config_file", "env_var", "cli_args"}:
                continue
            if cr.source_kind == "config_file" and (
                is_generic_bare_config_name(cr.key)
                or normalize_config_key(cr.key) in written_config_keys
            ):
                continue
            if cr.enclosing_symbol in hub_barriers:
                continue
            if cryst.find_cids(cr, env.fn_by_qname):
                continue
            if cr.enclosing_symbol in env.fn_by_qname:
                if cr.enclosing_symbol not in raw_config_fns:
                    raw_config_fns[cr.enclosing_symbol] = (mod, cr)
                if cr.target_var and (cr.enclosing_symbol, cr.target_var) not in tainted_vars:
                    tainted_vars[(cr.enclosing_symbol, cr.target_var)] = (mod, cr)

    def _taint(key: tuple[str, str], prov: tuple[ModuleFacts, ConfigReadFact]) -> bool:
        if key not in tainted_vars:
            tainted_vars[key] = prov
            return True
        return False

    for _ in range(4):
        changed = False
        for mod in facts.modules:
            if is_test_module(mod.file_path, mod.module_id):
                continue
            for fn in mod.functions:
                if fn.qualified_name in cryst.fn_to_typed or fn.qualified_name in hub_barriers:
                    continue
                for edge in fn.assignments:
                    if (prov := tainted_vars.get((fn.qualified_name, edge.source))) is None:
                        continue
                    if edge.target == "<return>":
                        if fn.qualified_name not in tainted_returns:
                            tainted_returns[fn.qualified_name] = prov
                            changed = True
                    else:
                        changed = _taint((fn.qualified_name, edge.target), prov) or changed
                for call in fn.calls:
                    target = env.resolve(call.callee, mod)
                    if target is None or target[1].qualified_name in hub_barriers:
                        continue
                    t_fn = target[1]
                    if call.return_var:
                        ret_prov = tainted_returns.get(t_fn.qualified_name) or (
                            raw_config_fns.get(t_fn.qualified_name)
                            if not t_fn.return_type_refs and not t_fn.is_constructor_for
                            else None
                        )
                        if ret_prov is not None:
                            changed = (
                                _taint((fn.qualified_name, call.return_var), ret_prov) or changed
                            )
                    if (
                        call.arg_var
                        and (arg_prov := tainted_vars.get((fn.qualified_name, call.arg_var)))
                        is not None
                    ):
                        pname = match_target_param(call.param_name, call.param_index, t_fn)
                        if pname:
                            changed = _taint((t_fn.qualified_name, pname), arg_prov) or changed
                        elif call.param_index == -1:
                            for p in t_fn.params:
                                changed = _taint((t_fn.qualified_name, p.name), arg_prov) or changed
        if not changed:
            break

    # Align variable taint with WeakCarrierNode's intra-function `assign` alias representatives.
    for mod in facts.modules:
        if is_test_module(mod.file_path, mod.module_id):
            continue
        for fn in mod.functions:
            fq = fn.qualified_name
            for edge in fn.assignments:
                if edge.kind != "assign" or "<return>" in {edge.source, edge.target}:
                    continue
                if (prov := tainted_vars.get((fq, edge.source))) is not None:
                    _taint((fq, edge.target), prov)
                elif (prov := tainted_vars.get((fq, edge.target))) is not None:
                    _taint((fq, edge.source), prov)

    carrier_hits: dict[str, list[FrictionSite]] = defaultdict(list)
    mod_is_test = {m.module_id: is_test_module(m.file_path, m.module_id) for m in facts.modules}
    for c in clusters:
        non_test_mods = [m for m in c.touched_modules if not mod_is_test.get(m, False)]
        if c.primary_kind != "carrier" or len(non_test_mods) < 2:
            continue
        mapping_shells = [
            sh for sh in c.shells if sh.shell_kind == "carrier" and sh.detail_kind == "mapping"
        ]
        matched_provs: list[tuple[ModuleFacts, ConfigReadFact]] = []
        for sh in mapping_shells:
            fn_q, sep, var_name = sh.identifier.removeprefix("carrier:").rpartition("::")
            if not sep:
                continue
            prov = tainted_vars.get((fn_q, var_name)) or (
                tainted_returns.get(fn_q) if var_name == "<return>" else None
            )
            if prov is not None:
                matched_provs.append(prov)
        if not matched_provs:
            continue

        seen_loc: set[tuple[str, int, str]] = set()
        for src_mod, cr in matched_provs:
            loc_key = (src_mod.file_path, cr.line, cr.key)
            if loc_key not in seen_loc:
                seen_loc.add(loc_key)
                detail = (
                    f"Uncrystallized config `{cr.key}` flows across "
                    f"{len(non_test_mods)} modules via `{c.canonical_name}`"
                )
                carrier_hits[c.concept_id].append(
                    FrictionSite(src_mod.file_path, cr.line, cr.key, "config_sprawl", detail)
                )
        for sh in mapping_shells:
            if mod_is_test.get(sh.module_id, False):
                continue
            detail = f"Module `{sh.module_id}` consumes raw config carrier `{c.canonical_name}`"
            carrier_hits[c.concept_id].append(
                FrictionSite(sh.file_path, sh.line, sh.name, "config_sprawl", detail)
            )
    return carrier_hits


def _evaluate_config_ingress(
    clusters: tuple[ConceptCluster, ...],
    facts: CodeFacts,
    *,
    entrypoints: tuple[EntrypointFact, ...],
    reachable_mods_by_ep: Mapping[str, set[str]],
    reachable_eps_by_concept: dict[str, tuple[str, ...]],
    env: _GraphEnv,
    hub_barriers: frozenset[str] = frozenset(),
    config_modules: tuple[str, ...] = DEFAULT_CONFIG_MODULES,
) -> tuple[
    tuple[ConfigIngressSummary, ...],
    frozenset[str],
    dict[str, ConceptSprawlInfo],
    tuple[ConceptCluster, ...],
]:
    ep_mod_ids = {ep.module_id for ep in entrypoints if ep.kind != "public_export"}
    dedicated_mods: dict[str, bool] = {}
    multi_env_scatter_mods: set[str] = set()
    grouped_reads: dict[tuple[str, str, str], list[tuple[ModuleFacts, ConfigReadFact]]] = (
        defaultdict(list)
    )

    for mod in facts.modules:
        has_exec = mod.module_id in ep_mod_ids or any(
            ep.kind != "public_export" for ep in mod.entrypoints
        )
        is_ded = (
            has_exec
            or matches_config_module(mod.module_id, config_modules)
            or any(cr.source_kind == "settings_class" for cr in mod.config_reads)
        )
        dedicated_mods[mod.module_id] = is_ded
        if is_test_module(mod.file_path, mod.module_id):
            continue
        env_keys = {
            cr.key
            for cr in mod.config_reads
            if cr.source_kind == "env_var" and cr.key != "<dynamic_env>"
        }
        if not is_ded and len(env_keys) >= 3:
            multi_env_scatter_mods.add(mod.module_id)
        for cr in mod.config_reads:
            # Generic bare file names (`manifest.json`) never merge across components (A1d).
            comp_scope = (
                module_component_id(mod)
                if cr.source_kind == "config_file" and is_generic_bare_config_name(cr.key)
                else ""
            )
            grouped_reads[(cr.source_kind, cr.key, comp_scope)].append((mod, cr))

    written_config_keys = collect_written_config_keys(facts)
    cryst = _build_crystallization_index(clusters, facts, config_modules=config_modules)
    sprawl_sites_map: dict[str, list[FrictionSite]] = defaultdict(list)
    sprawl_severe_map: dict[str, bool] = defaultdict(bool)
    for cid, c_sites in _trace_uncrystallized_carrier_sprawl(
        clusters,
        facts,
        cryst=cryst,
        env=env,
        hub_barriers=hub_barriers,
        written_config_keys=written_config_keys,
    ).items():
        sprawl_sites_map[cid].extend(c_sites)
        sprawl_severe_map[cid] = True

    all_crystallized: set[str] = set()
    config_summaries: list[ConfigIngressSummary] = []
    extra_clusters: list[ConceptCluster] = []

    for (source_kind, key, comp_scope), obs in sorted(grouped_reads.items()):
        sorted_obs = sorted(obs, key=lambda item: (item[0].file_path, item[1].line))
        non_ded_mods = {m.module_id for m, _ in sorted_obs if not dedicated_mods.get(m.module_id)}
        default_reps = [
            cr.default_repr
            for _, cr in sorted_obs
            if cr.has_default and cr.default_repr is not None
        ]
        all_defaults = tuple(sorted(set(default_reps)))
        non_none_defaults = {d for d in default_reps if d != "None"}
        cryst_cids = sorted(
            {cid for _, cr in sorted_obs for cid in cryst.find_cids(cr, env.fn_by_qname)}
        )
        all_crystallized.update(cryst_cids)

        is_named_env = source_kind == "env_var" and key != "<dynamic_env>"
        is_written = (
            source_kind == "config_file" and normalize_config_key(key) in written_config_keys
        )
        is_conflict = is_named_env and len(non_none_defaults) >= 2
        is_cross = (is_named_env or (source_kind == "config_file" and not is_written)) and len(
            non_ded_mods
        ) >= 2
        is_single_mod = is_named_env and any(
            m.module_id in multi_env_scatter_mods for m, _ in sorted_obs
        )
        status: ConfigIngressStatus = (
            "default_conflict"
            if is_conflict
            else (
                "scattered"
                if (is_cross or is_single_mod)
                else ("crystallized" if cryst_cids else "centralized_raw")
            )
        )
        config_summaries.append(
            ConfigIngressSummary(
                f"{source_kind}:{key}" + (f"@{comp_scope}" if comp_scope else ""),
                sorted_obs[0][1].source_kind,
                key,
                status,
                tuple(sorted({m.module_id for m, _ in sorted_obs})),
                all_defaults,
                tuple(cryst_cids),
                tuple(dict.fromkeys(f"{m.file_path}:{cr.line}" for m, cr in sorted_obs)),
            )
        )
        if status not in {"scattered", "default_conflict"}:
            continue

        target_cid: str
        if len(cryst_cids) == 1:
            target_cid = cryst_cids[0]
        elif f"anchor:{key}" in cryst.existing_clusters:
            target_cid = f"anchor:{key}"
        else:
            anchor_cid = f"anchor:env:{key}" if source_kind == "env_var" else f"anchor:{key}"
            if anchor_cid not in cryst.existing_clusters:
                new_cluster = make_sprawl_anchor_cluster(anchor_cid, key, source_kind, sorted_obs)
                extra_clusters.append(new_cluster)
                cryst.existing_clusters[anchor_cid] = new_cluster
                reachable_eps_by_concept[anchor_cid] = tuple(
                    ep.entrypoint_id
                    for ep in entrypoints
                    if set(new_cluster.touched_modules)
                    & reachable_mods_by_ep.get(ep.entrypoint_id, set())
                )
            target_cid = anchor_cid

        if status == "default_conflict" or len(non_ded_mods) >= 2:
            sprawl_severe_map[target_cid] = True
        for src_mod, cr in sorted_obs:
            if status == "default_conflict":
                detail = (
                    f"Conflicting defaults for env var `{key}`: "
                    f"{', '.join(sorted(non_none_defaults))}"
                )
            elif len(non_ded_mods) >= 2:
                detail = (
                    f"Config `{key}` read directly in {len({m.module_id for m, _ in sorted_obs})} "
                    f"module(s) ({len(non_ded_mods)} outside dedicated config modules)"
                )
            else:
                detail = (
                    f"Business module `{src_mod.module_id}` directly reads env var `{key}` "
                    "alongside >= 3 scattered env keys"
                )
            sprawl_sites_map[target_cid].append(
                FrictionSite(src_mod.file_path, cr.line, key, "config_sprawl", detail)
            )

    config_summaries.sort(
        key=lambda ci: (_STATUS_RANK[ci.status], ci.source_kind, ci.key, ci.ingress_id)
    )
    sprawl_by_concept = {
        cid: ConceptSprawlInfo(
            sites=tuple(dict.fromkeys(sites)), severe=sprawl_severe_map.get(cid, False)
        )
        for cid, sites in sprawl_sites_map.items()
    }
    return (
        tuple(config_summaries),
        frozenset(all_crystallized),
        sprawl_by_concept,
        tuple(sorted(extra_clusters, key=lambda c: c.concept_id)),
    )


def analyze_entrypoints_and_config(
    clusters: tuple[ConceptCluster, ...],
    facts: CodeFacts,
    *,
    hub_barriers: frozenset[str] | None = None,
    config: CodeSpineConfig | None = None,
) -> BoundaryAnalysis:
    """Evaluate entrypoint reachability, unreachable islands, config ingress & CONFIG_SPRAWL."""

    reexports = build_reexport_index(facts)
    facts, _ = expand_and_apply_config(facts, reexports=reexports, config=config)
    config_modules = config.config_modules if config is not None else DEFAULT_CONFIG_MODULES
    fn_by_qname, fn_by_name = build_function_index(facts)
    active_barriers = (
        hub_barriers
        if hub_barriers is not None
        else detect_all_hub_barriers(facts, reexports=reexports)
    )
    mod_by_id = {m.module_id: m for m in facts.modules}
    env = _GraphEnv(
        fn_by_qname=fn_by_qname,
        fn_by_name=fn_by_name,
        reexports=reexports,
        mod_by_id=mod_by_id,
        known_mods=set(mod_by_id),
    )
    entrypoints = _collect_merged_entrypoints(facts)
    adj, symbol_owner = _build_module_reach_graph(facts, env)

    reachable_mods_by_ep = {
        ep.entrypoint_id: _bfs_reachable(ep.module_id, adj, env.known_mods) for ep in entrypoints
    }
    boot_mods_by_ep = {
        ep.entrypoint_id: _compute_boot_modules(ep, env, symbol_owner) for ep in entrypoints
    }

    reachable_eps_by_concept, unreachable_islands = compute_unreachable_islands(
        clusters,
        facts,
        entrypoints=entrypoints,
        reachable_mods_by_ep=reachable_mods_by_ep,
        adj=adj,
        known_mods=env.known_mods,
    )

    config_summaries, all_crystallized, sprawl_by_concept, extra_clusters = (
        _evaluate_config_ingress(
            clusters,
            facts,
            entrypoints=entrypoints,
            reachable_mods_by_ep=reachable_mods_by_ep,
            reachable_eps_by_concept=reachable_eps_by_concept,
            env=env,
            hub_barriers=active_barriers,
            config_modules=config_modules,
        )
    )

    touched_modules_by_concept = {
        c.concept_id: c.touched_modules for c in (*clusters, *extra_clusters)
    }
    return BoundaryAnalysis(
        entrypoints,
        reachable_mods_by_ep,
        boot_mods_by_ep,
        reachable_eps_by_concept,
        frozenset(unreachable_islands),
        config_summaries,
        all_crystallized,
        sprawl_by_concept,
        touched_modules_by_concept,
        extra_clusters,
        dynamic_load_note(facts) if unreachable_islands else "",
    )
