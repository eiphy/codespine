"""Per-module import and function signal collection for typed concept clustering."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from codespine.analysis._aliases import build_alias_to_field
from codespine.analysis._attr_chains import resolve_attr_chain_type
from codespine.analysis._carriers import (
    WeakCarrierNode,
    has_non_generic_carrier_overlap,
    match_carrier_to_typed_root,
)
from codespine.analysis._models import (
    CARRIER_MIN_KEYS,
    IGNORED_ALIASES,
    ClusterShell,
    ClusterSite,
    UnionFind,
    module_component_id,
    module_root_scope,
    resolve_callee_fn,
    resolve_import_target_module,
    resolve_type_ref,
)
from codespine.ir.facts import (
    SERIALIZATION_DESERIALIZE_METHODS,
    SERIALIZATION_SERIALIZE_METHODS,
    CodeFacts,
    FunctionFact,
    ModuleFacts,
    TypeFact,
    is_single_private,
    match_component_boundary,
)

_EXPLICIT_UNPACK_SOURCES: frozenset[str] = frozenset({"to_dict", "asdict", "model_dump"})


@dataclass(slots=True)
class _ClusterState:
    uf: UnionFind
    groups: dict[str, list[ClusterShell]]
    parallel_roots: set[str]
    generic_fields: set[str]
    excluded_non_data_types: int
    by_qname: dict[str, ClusterShell]
    by_name: dict[str, list[ClusterShell]]
    fn_by_qname: dict[str, tuple[ModuleFacts, FunctionFact]]
    fn_by_name: dict[str, list[tuple[ModuleFacts, FunctionFact]]]
    var_to_root: dict[tuple[str, str], str]
    hub_barriers: set[str]
    mod_by_id: dict[str, ModuleFacts]
    mod_is_test_map: dict[str, bool]
    shell_mods_map: dict[str, set[str]]
    explicit_components: tuple[str, ...] = ()
    shell_bounds_map: dict[str, set[str]] = field(default_factory=dict)
    reexports: Mapping[str, str] = field(default_factory=dict)
    serial_fn_qnames: set[str] = field(default_factory=set)
    var_to_type: Mapping[tuple[str, str], str] = field(default_factory=dict)
    var_to_shell: Mapping[tuple[str, str], str] = field(default_factory=dict)
    holder_by_qname: Mapping[str, tuple[ModuleFacts, TypeFact]] = field(default_factory=dict)
    resolve_any_ref: Callable[[str, ModuleFacts], str | None] | None = None
    fn_ret_roots: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    fn_owned_param_roots: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    alias_counts: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    touched_scopes: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    touched_comps: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    touched_mods: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    touched_pkgs: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    touched_funcs: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    producers: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    consumers: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    boundary_edges: Counter[str] = field(default_factory=Counter)
    key_sets_by_mod: dict[str, dict[str, set[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(set))
    )
    roundtrip_sites: dict[str, list[ClusterSite]] = field(default_factory=lambda: defaultdict(list))
    private_sites: dict[str, list[ClusterSite]] = field(default_factory=lambda: defaultdict(list))
    unpack_bypass_sites: dict[str, list[ClusterSite]] = field(
        default_factory=lambda: defaultdict(list)
    )
    direct_class_bypass_sites: dict[str, list[ClusterSite]] = field(
        default_factory=lambda: defaultdict(list)
    )
    ext_factory_calls: Counter[str] = field(default_factory=Counter)
    total_factory_calls: Counter[str] = field(default_factory=Counter)
    ext_direct_calls: Counter[str] = field(default_factory=Counter)
    domain_factories: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    has_serializer: dict[str, bool] = field(default_factory=lambda: defaultdict(bool))
    cross_file_refs: dict[str, set[tuple[str, int]]] = field(
        default_factory=lambda: defaultdict(set)
    )
    reparse_sites: dict[str, list[ClusterSite]] = field(default_factory=lambda: defaultdict(list))
    shell_cross_refs: dict[str, set[tuple[str, int]]] = field(
        default_factory=lambda: defaultdict(set)
    )
    shell_mod_reach: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    extra_shells_by_root: dict[str, list[ClusterShell]] = field(
        default_factory=lambda: defaultdict(list)
    )
    carrier_merged_roots: set[str] = field(default_factory=set)

    def to_shell_id(self, ref: str, mod: ModuleFacts) -> str | None:
        return resolve_type_ref(
            ref,
            mod=mod,
            by_qname=self.by_qname,
            by_name=self.by_name,
            reexports=self.reexports,
        )

    def to_root(self, ref: str, mod: ModuleFacts) -> str | None:
        resolved = self.to_shell_id(ref, mod)
        return self.uf.find(resolved) if resolved else None

    def boundary_of(self, mod: ModuleFacts) -> tuple[str, bool]:
        if self.explicit_components:
            matched = match_component_boundary(mod.module_id, self.explicit_components)
            if matched is not None:
                return matched, True
        return mod.package_id or mod.module_id, False


def _seed_cluster_state(
    state: _ClusterState,
    facts: CodeFacts,
) -> None:
    for root, shells in state.groups.items():
        for sh in shells:
            state.touched_scopes[root].add(sh.root_scope)
            state.touched_comps[root].add(sh.component_id)
            state.touched_mods[root].add(sh.module_id)
            state.touched_pkgs[root].add(sh.package_id)
            state.shell_mod_reach[sh.identifier].add(sh.module_id)
            if sh.type_fact and sh.type_fact.serialization_methods:
                state.has_serializer[root] = True

    for (fn_qname, var_name), root in state.var_to_root.items():
        if var_name not in IGNORED_ALIASES:
            state.alias_counts[root][var_name] += 1
        mod, fn = state.fn_by_qname[fn_qname]
        state.touched_scopes[root].add(module_root_scope(mod))
        state.touched_comps[root].add(module_component_id(mod))
        state.touched_mods[root].add(mod.module_id)
        state.touched_pkgs[root].add(mod.package_id)
        state.touched_funcs[root].add(fn.qualified_name)

    for mod in facts.modules:
        fn_bound, _ = state.boundary_of(mod)
        for fn in mod.functions:
            ret_roots = state.fn_ret_roots[fn.qualified_name]
            refs = [
                *([fn.is_constructor_for] if fn.is_constructor_for else []),
                *fn.return_type_refs,
            ]
            for ref in refs:
                if (r := state.to_root(ref, mod)) is not None and r not in ret_roots:
                    ret_roots.append(r)
            param_roots = state.fn_owned_param_roots[fn.qualified_name]
            for param in fn.params:
                for ref in param.type_refs:
                    if (
                        (r := state.to_root(ref, mod)) is not None
                        and fn_bound in state.shell_bounds_map[r]
                        and r not in param_roots
                    ):
                        param_roots.append(r)


def _collect_import_signals(state: _ClusterState, mod: ModuleFacts) -> None:
    mod_is_test = state.mod_is_test_map[mod.module_id]
    mod_comp = module_component_id(mod)
    mod_bound, mod_explicit = state.boundary_of(mod)
    mod_scope = module_root_scope(mod)

    for imp in mod.imports:
        target_ref = f"{imp.source_module}.{imp.symbol}" if imp.symbol != "*" else imp.source_module
        sh_id = state.to_shell_id(target_ref, mod) or (
            state.to_shell_id(imp.symbol, mod) if not imp.is_private else None
        )
        root = state.uf.find(sh_id) if sh_id is not None else None
        if sh_id is not None and mod.module_id != state.by_qname[sh_id].module_id:
            state.shell_mod_reach[sh_id].add(mod.module_id)
            if not mod_is_test:
                state.shell_cross_refs[sh_id].add((mod.module_id, imp.line))

        target_mod = resolve_import_target_module(imp.source_module, state.mod_by_id)
        if target_mod is not None:
            target_bound, target_explicit = state.boundary_of(target_mod)
            same_or_ancestor_pkg = (
                mod.package_id == target_mod.package_id
                or mod.package_id.startswith(f"{target_mod.package_id}.")
            )
            has_explicit_match = mod_explicit or target_explicit
            is_cross_comp = mod_bound != target_bound and (
                has_explicit_match or not same_or_ancestor_pkg
            )
        else:
            target_bound = None
            is_cross_comp = imp.is_private
        sym_priv = imp.symbol != "*" and is_single_private(imp.symbol)
        seg_priv = any(is_single_private(seg) for seg in imp.source_module.split(".") if seg)
        in_export_surface = (
            target_mod is not None
            and not seg_priv
            and imp.symbol in set(target_mod.exported_symbols)
        )
        is_priv_bypass = is_cross_comp and (sym_priv or seg_priv) and not in_export_surface

        if root is not None:
            if mod.module_id not in state.shell_mods_map[root]:
                state.touched_scopes[root].add(mod_scope)
                state.touched_comps[root].add(mod_comp)
                state.touched_mods[root].add(mod.module_id)
                state.touched_pkgs[root].add(mod.package_id)
                state.boundary_edges[root] += 1
                if not mod_is_test:
                    state.cross_file_refs[root].add((mod.module_id, imp.line))
            if is_priv_bypass and any(
                sh.type_fact is not None and not sh.type_fact.is_private
                for sh in state.groups[root]
            ):
                detail = (
                    f"Cross-boundary private import "
                    f"`{imp.source_module}.{imp.symbol}` from `{mod_bound}`"
                )
                state.private_sites[root].append(
                    ClusterSite(mod.file_path, imp.line, imp.symbol, "private_bypass", detail)
                )
            continue

        if is_priv_bypass and imp.symbol != "*":
            resolved_ref = state.reexports.get(target_ref, target_ref)
            if target_bound is None and resolved_ref in state.fn_by_qname:
                target_bound, _ = state.boundary_of(state.fn_by_qname[resolved_ref][0])
            # Attribute once: owned public return type first, else owned public param type.
            ret_roots = state.fn_ret_roots.get(resolved_ref) or state.fn_ret_roots.get(
                target_ref, ()
            )
            param_roots = state.fn_owned_param_roots.get(
                resolved_ref
            ) or state.fn_owned_param_roots.get(target_ref, ())
            priv_root = next(
                (
                    r
                    for r in (*ret_roots, *param_roots)
                    if target_bound is not None
                    and mod_bound != target_bound
                    and target_bound in state.shell_bounds_map[r]
                    and any(
                        sh.type_fact is not None
                        and sh.type_fact.role == "data"
                        and not sh.type_fact.is_private
                        for sh in state.groups[r]
                    )
                ),
                None,
            )
            if priv_root is not None:
                detail = (
                    f"Cross-boundary private import "
                    f"`{imp.source_module}.{imp.symbol}` from `{mod_bound}`"
                )
                state.private_sites[priv_root].append(
                    ClusterSite(mod.file_path, imp.line, imp.symbol, "private_bypass", detail)
                )


def _explicit_mapping_vars(fn: FunctionFact) -> set[str]:
    mapping_vars = {
        rt.target_var
        for rt in fn.roundtrips
        if rt.target_var and rt.via in _EXPLICIT_UNPACK_SOURCES
    }
    for _ in range(max(1, len(fn.assignments))):
        changed = False
        for edge in fn.assignments:
            if edge.kind != "assign":
                continue
            if edge.source in mapping_vars and edge.target not in mapping_vars:
                mapping_vars.add(edge.target)
                changed = True
        if not changed:
            break
    return mapping_vars


def _collect_function_signals(state: _ClusterState, mod: ModuleFacts) -> None:
    mod_is_test = state.mod_is_test_map[mod.module_id]
    mod_comp = module_component_id(mod)
    mod_bound, _ = state.boundary_of(mod)
    mod_scope = module_root_scope(mod)

    for fn in mod.functions:
        fn_roots: set[str] = set()
        direct_fn_roots: set[str] = set()
        ctor_root: str | None = None
        if (
            fn.is_constructor_for
            and (croot := state.to_root(fn.is_constructor_for, mod)) is not None
        ):
            ctor_root = croot
            state.domain_factories[croot].add(fn.qualified_name)
            state.producers[croot].add(fn.qualified_name)
            fn_roots.add(croot)
            direct_fn_roots.add(croot)

        for p in fn.params:
            for ref in p.type_refs:
                if (sh_id := state.to_shell_id(ref, mod)) is not None:
                    r = state.uf.find(sh_id)
                    fn_roots.add(r)
                    direct_fn_roots.add(r)
                    state.consumers[r].add(fn.qualified_name)
                    state.shell_mod_reach[sh_id].add(mod.module_id)
                    if not mod_is_test and mod.module_id != state.by_qname[sh_id].module_id:
                        state.shell_cross_refs[sh_id].add((mod.module_id, fn.line))

        for ref in fn.return_type_refs:
            if (sh_id := state.to_shell_id(ref, mod)) is not None:
                r = state.uf.find(sh_id)
                fn_roots.add(r)
                direct_fn_roots.add(r)
                state.producers[r].add(fn.qualified_name)
                state.shell_mod_reach[sh_id].add(mod.module_id)
                if not mod_is_test and mod.module_id != state.by_qname[sh_id].module_id:
                    state.shell_cross_refs[sh_id].add((mod.module_id, fn.line))

        for edge in fn.assignments:
            if edge.kind != "assign":
                continue
            if (r := state.var_to_root.get((fn.qualified_name, edge.target))) is not None:
                fn_roots.add(r)
                if edge.source in state.by_qname:
                    direct_fn_roots.add(r)
                    state.producers[r].add(fn.qualified_name)
                    state.shell_mod_reach[edge.source].add(mod.module_id)
                    if not mod_is_test and mod.module_id != state.by_qname[edge.source].module_id:
                        state.shell_cross_refs[edge.source].add((mod.module_id, edge.line))

        for call in fn.calls:
            target = resolve_callee_fn(
                call.callee,
                caller_mod=mod,
                fn_by_qname=state.fn_by_qname,
                fn_by_name=state.fn_by_name,
                reexports=state.reexports,
            )
            target_qname = target[1].qualified_name if target else call.callee
            if target and target[1].is_constructor_for:
                if (r := state.to_root(target[1].is_constructor_for, target[0])) is not None:
                    if not mod_is_test:
                        state.total_factory_calls[r] += 1
                        if mod_bound not in state.shell_bounds_map[r]:
                            state.ext_factory_calls[r] += 1
                    fn_roots.add(r)
                    direct_fn_roots.add(r)
            elif (sh_id := state.to_shell_id(call.callee, mod)) is not None:
                r = state.uf.find(sh_id)
                fn_roots.add(r)
                direct_fn_roots.add(r)
                state.producers[r].add(fn.qualified_name)
                state.shell_mod_reach[sh_id].add(mod.module_id)
                if not mod_is_test and mod.module_id != state.by_qname[sh_id].module_id:
                    state.shell_cross_refs[sh_id].add((mod.module_id, call.line))
                if (
                    not mod_is_test
                    and mod_bound not in state.shell_bounds_map[r]
                    and ctor_root != r
                ):
                    state.ext_direct_calls[r] += 1
                    if state.by_qname[sh_id].detail_kind == "class":
                        state.direct_class_bypass_sites[r].append(
                            ClusterSite(
                                mod.file_path,
                                call.line,
                                call.callee.split(".")[-1],
                                "constructor_bypass",
                                f"Direct instantiation `{call.callee}` bypasses domain factory",
                            )
                        )

            if target and call.return_var and target_qname not in state.hub_barriers:
                if (
                    ret_r := state.var_to_root.get((fn.qualified_name, call.return_var))
                ) is not None:
                    direct_fn_roots.add(ret_r)

            if (
                call.arg_var
                and (r := state.var_to_root.get((fn.qualified_name, call.arg_var))) is not None
            ):
                if target_qname not in state.hub_barriers:
                    state.boundary_edges[r] += 1
                state.consumers[r].add(fn.qualified_name)
                fn_roots.add(r)
                direct_fn_roots.add(r)

        attr_edge_roots: set[str] = set()
        for aa in fn.attr_accesses:
            if aa.var_name in IGNORED_ALIASES:
                continue
            r: str | None = None
            if "." in aa.var_name:
                if state.resolve_any_ref is not None:
                    owner_q = resolve_attr_chain_type(
                        fn.qualified_name,
                        aa.var_name,
                        var_to_type=state.var_to_type,
                        holder_by_qname=state.holder_by_qname,
                        resolve_ref=state.resolve_any_ref,
                        var_to_shell=state.var_to_shell,
                    )
                    if owner_q is not None and owner_q in state.by_qname:
                        r = state.uf.find(owner_q)
            else:
                r = state.var_to_root.get((fn.qualified_name, aa.var_name))
            if r is None:
                continue
            fn_roots.add(r)
            if aa.mode == "read" and not any(
                fn.qualified_name.startswith(f"{sh.identifier}.") for sh in state.groups[r]
            ):
                state.consumers[r].add(fn.qualified_name)
            if (
                mod.module_id not in state.shell_mods_map[r]
                and r not in direct_fn_roots
                and r not in attr_edge_roots
            ):
                attr_edge_roots.add(r)
                state.boundary_edges[r] += 1

        for ka in fn.key_accesses:
            if (r := state.var_to_root.get((fn.qualified_name, ka.var_name))) is not None:
                state.key_sets_by_mod[r][mod.module_id].update(ka.keys)
                fn_roots.add(r)

        kw_passthrough_param = (
            fn.params[-1].name
            if (
                fn.params
                and fn.params[-1].name in {"kwargs", "kw", "options"}
                and not fn.params[-1].type_refs
                and not any(
                    ka.var_name == fn.params[-1].name
                    and ka.access_kind == "write"
                    and len(ka.keys) >= CARRIER_MIN_KEYS
                    for ka in fn.key_accesses
                )
            )
            else None
        )
        explicit_mappings = _explicit_mapping_vars(fn)
        for rt in fn.roundtrips:
            if (
                rt.via in SERIALIZATION_DESERIALIZE_METHODS
                or rt.via in SERIALIZATION_SERIALIZE_METHODS
            ):
                continue
            if rt.via == "**unpack" and (
                fn.is_constructor_for
                or (kw_passthrough_param is not None and rt.source_var == kw_passthrough_param)
            ):
                continue
            r = state.var_to_root.get((fn.qualified_name, rt.source_var)) or state.var_to_root.get(
                (fn.qualified_name, rt.target_var)
            )
            if r is None and rt.target_var:
                r = state.to_root(rt.target_var, mod)
            if r is None:
                continue
            is_direct_type_unpack = rt.via == "**unpack" and (
                (bool(rt.target_var) and state.to_root(rt.target_var, mod) == r)
                or any(
                    c.line == rt.line
                    and (sh_id := state.to_shell_id(c.callee, mod)) is not None
                    and state.uf.find(sh_id) == r
                    for c in fn.calls
                )
            )
            if (
                is_direct_type_unpack
                and not mod_is_test
                and mod_bound not in state.shell_bounds_map[r]
                and ctor_root != r
            ):
                state.unpack_bypass_sites[r].append(
                    ClusterSite(
                        mod.file_path,
                        rt.line,
                        rt.target_var or rt.source_var,
                        "constructor_bypass",
                        f"External dict unpack `**{rt.source_var}` bypasses canonical constructor",
                    )
                )
                continue
            if rt.via == "**unpack" and rt.source_var not in explicit_mappings:
                continue
            state.roundtrip_sites[r].append(
                ClusterSite(
                    mod.file_path,
                    rt.line,
                    rt.source_var or rt.target_var,
                    "split_identity",
                    f"{rt.source_kind} <-> {rt.target_kind} conversion via `{rt.via}`",
                )
            )

        for r in fn_roots:
            state.touched_scopes[r].add(mod_scope)
            state.touched_comps[r].add(mod_comp)
            state.touched_mods[r].add(mod.module_id)
            state.touched_pkgs[r].add(mod.package_id)
            state.touched_funcs[r].add(fn.qualified_name)
            if not mod_is_test and mod.module_id not in state.shell_mods_map[r]:
                state.cross_file_refs[r].add((mod.module_id, fn.line))


def _is_external_carrier_member(
    state: _ClusterState,
    member: WeakCarrierNode,
    matched_root: str,
) -> bool:
    if state.boundary_of(member.mod)[0] in state.shell_bounds_map[matched_root]:
        return False
    if member.fn.qualified_name in state.serial_fn_qnames and any(
        member.fn.qualified_name.startswith(f"{sh.identifier}.")
        for sh in state.groups[matched_root]
    ):
        return False
    return not (
        member.fn.is_constructor_for
        and state.to_root(member.fn.is_constructor_for, member.mod) == matched_root
    )


@dataclass(slots=True)
class _MergedCarrierInfo:
    written_keys: set[str] = field(default_factory=set)
    read_keys: set[str] = field(default_factory=set)
    has_dynamic_key: bool = False
    is_serialized_sink: bool = False
    read_unknown: bool = False
    write_sites: list[tuple[str, int, str, set[str]]] = field(default_factory=list)


def _build_carrier_derivation_indices(
    state: _ClusterState,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    fn_typed_roots: dict[str, set[str]] = defaultdict(set)
    for (fn_qname, _var_name), root in state.var_to_root.items():
        fn_typed_roots[fn_qname].add(root)

    fn_constructed_roots: dict[str, set[str]] = defaultdict(set)
    for fn_qname, roots in state.fn_ret_roots.items():
        fn_constructed_roots[fn_qname].update(roots)

    for mod in state.mod_by_id.values():
        for fn in mod.functions:
            constructed = fn_constructed_roots[fn.qualified_name]
            for edge in fn.assignments:
                if edge.kind == "assign" and edge.source in state.by_qname:
                    constructed.add(state.uf.find(edge.source))
            for call in fn.calls:
                if (sh_id := state.to_shell_id(call.callee, mod)) is not None:
                    constructed.add(state.uf.find(sh_id))
                    continue
                target = resolve_callee_fn(
                    call.callee,
                    caller_mod=mod,
                    fn_by_qname=state.fn_by_qname,
                    fn_by_name=state.fn_by_name,
                    reexports=state.reexports,
                )
                if target and target[1].is_constructor_for:
                    if (r := state.to_root(target[1].is_constructor_for, target[0])) is not None:
                        constructed.add(r)
    return fn_typed_roots, fn_constructed_roots


def _member_has_serialization_export(
    state: _ClusterState,
    member: WeakCarrierNode,
    root: str,
    fn_constructed_roots: Mapping[str, set[str]],
) -> bool:
    if root in fn_constructed_roots.get(member.fn.qualified_name, ()):
        return False
    return any(
        rt.source_kind == "record"
        and rt.target_kind == "mapping"
        and rt.via in SERIALIZATION_SERIALIZE_METHODS
        and state.var_to_root.get((member.fn.qualified_name, rt.source_var)) == root
        and (not rt.target_var or rt.target_var in member.var_names)
        for rt in member.fn.roundtrips
    )


def _is_derived_mapping_group(
    state: _ClusterState,
    c_group: list[WeakCarrierNode],
    root: str,
    fn_typed_roots: Mapping[str, set[str]],
    fn_constructed_roots: Mapping[str, set[str]],
) -> bool:
    ext_writers = [
        m for m in c_group if m.written_keys and _is_external_carrier_member(state, m, root)
    ]
    if not ext_writers:
        return any(
            _member_has_serialization_export(state, m, root, fn_constructed_roots) for m in c_group
        )
    return all(
        _member_has_serialization_export(state, m, root, fn_constructed_roots)
        or (
            root in fn_typed_roots.get(m.fn.qualified_name, ())
            and root not in fn_constructed_roots.get(m.fn.qualified_name, ())
        )
        for m in ext_writers
    )


def _find_unique_derived_mapping_root(
    state: _ClusterState,
    c_group: list[WeakCarrierNode],
    group_keys: set[str],
    fn_typed_roots: Mapping[str, set[str]],
    fn_constructed_roots: Mapping[str, set[str]],
    public_roots: Mapping[str, tuple[set[str], dict[str, str]]],
) -> str | None:
    candidates: set[str] = set()
    for m in c_group:
        for rt in m.fn.roundtrips:
            root = state.var_to_root.get((m.fn.qualified_name, rt.source_var))
            if (
                root in public_roots
                and _member_has_serialization_export(state, m, root, fn_constructed_roots)
                and (
                    not group_keys
                    or has_non_generic_carrier_overlap(
                        group_keys, *public_roots[root], state.generic_fields
                    )
                )
            ):
                candidates.add(root)
    writer_roots = {
        r
        for m in c_group
        if m.written_keys
        for r in fn_typed_roots.get(m.fn.qualified_name, ())
        if r in public_roots and r not in candidates
    }
    for root in writer_roots:
        if _is_derived_mapping_group(
            state, c_group, root, fn_typed_roots, fn_constructed_roots
        ) and has_non_generic_carrier_overlap(
            group_keys, *public_roots[root], state.generic_fields
        ):
            candidates.add(root)
    return next(iter(candidates)) if len(candidates) == 1 else None


def _record_carrier_member_reach(
    state: _ClusterState, m: WeakCarrierNode, target_root: str, *, add_consumer: bool
) -> None:
    state.touched_scopes[target_root].add(module_root_scope(m.mod))
    state.touched_comps[target_root].add(module_component_id(m.mod))
    state.touched_mods[target_root].add(m.mod.module_id)
    state.touched_pkgs[target_root].add(m.mod.package_id)
    state.touched_funcs[target_root].add(m.fn.qualified_name)
    if add_consumer:
        state.consumers[target_root].add(m.fn.qualified_name)
    for vn in m.var_names:
        if vn not in IGNORED_ALIASES:
            state.alias_counts[target_root][vn] += 1
    if (
        not state.mod_is_test_map[m.mod.module_id]
        and m.mod.module_id not in state.shell_mods_map[target_root]
    ):
        state.cross_file_refs[target_root].add((m.mod.module_id, m.line))
        state.boundary_edges[target_root] += 1


def _merge_matched_carriers(
    state: _ClusterState, carrier_groups: list[list[WeakCarrierNode]]
) -> tuple[list[list[WeakCarrierNode]], dict[str, _MergedCarrierInfo], dict[tuple[str, str], str]]:
    unmerged: list[list[WeakCarrierNode]] = []
    merged_info: dict[str, _MergedCarrierInfo] = defaultdict(_MergedCarrierInfo)
    merged_carrier_vars: dict[tuple[str, str], str] = {}
    fn_typed_roots, fn_constructed_roots = _build_carrier_derivation_indices(state)
    public_roots: dict[str, tuple[set[str], dict[str, str]]] = {}
    for root, shells in state.groups.items():
        pub_fields = {
            f
            for sh in shells
            if sh.shell_kind == "typed"
            and sh.type_fact
            and sh.type_fact.role == "data"
            and not sh.type_fact.is_private
            for f in sh.fields
        }
        if pub_fields:
            public_roots[root] = (pub_fields, build_alias_to_field(shells))
    for c_group in carrier_groups:
        carrier_kind = next(
            (m.carrier_kind for m in c_group if m.carrier_kind != "unknown"), "mapping"
        )
        is_mapping = carrier_kind != "table"
        group_keys = set().union(*(m.keys for m in c_group))
        matched_root = match_carrier_to_typed_root(group_keys, state.groups, state.generic_fields)
        if matched_root is None:
            if is_mapping:
                derived_root = _find_unique_derived_mapping_root(
                    state, c_group, group_keys, fn_typed_roots, fn_constructed_roots, public_roots
                )
                if derived_root is not None:
                    for m in c_group:
                        _record_carrier_member_reach(state, m, derived_root, add_consumer=True)
                    continue
            unmerged.append(c_group)
            continue
        if not any(_is_external_carrier_member(state, m, matched_root) for m in c_group):
            if is_mapping:
                for m in c_group:
                    _record_carrier_member_reach(state, m, matched_root, add_consumer=True)
            continue
        if is_mapping and _is_derived_mapping_group(
            state, c_group, matched_root, fn_typed_roots, fn_constructed_roots
        ):
            for m in c_group:
                _record_carrier_member_reach(state, m, matched_root, add_consumer=True)
            continue
        state.carrier_merged_roots.add(matched_root)
        info = merged_info[matched_root]
        rep = c_group[0]
        shell_mods = tuple(sorted({m.mod.module_id for m in c_group}))
        non_test_refs = {
            (m.mod.module_id, m.line) for m in c_group if not state.mod_is_test_map[m.mod.module_id]
        }
        c_shell = ClusterShell(
            shell_kind="carrier",
            identifier=f"carrier:{rep.key}",
            name=rep.fn.name,
            detail_kind=carrier_kind,
            module_id=rep.mod.module_id,
            package_id=rep.mod.package_id,
            component_id=module_component_id(rep.mod),
            root_scope=module_root_scope(rep.mod),
            file_path=rep.mod.file_path,
            line=rep.line,
            fields=tuple(sorted(group_keys)),
            type_fact=None,
            shell_reach_modules=shell_mods,
            shell_ref_count=len(non_test_refs),
        )
        state.extra_shells_by_root[matched_root].append(c_shell)
        state.shell_mod_reach[c_shell.identifier].update(shell_mods)
        for m in c_group:
            if not state.mod_is_test_map[m.mod.module_id] and m.mod.module_id != c_shell.module_id:
                state.shell_cross_refs[c_shell.identifier].add((m.mod.module_id, m.line))
            for vn in m.var_names:
                merged_carrier_vars[(m.fn.qualified_name, vn)] = c_shell.identifier
            _record_carrier_member_reach(state, m, matched_root, add_consumer=False)
            if m.written_keys:
                state.producers[matched_root].add(m.fn.qualified_name)
                info.written_keys.update(m.written_keys)
                for k in sorted(m.written_keys):
                    ln = m.write_lines.get(k, m.line)
                    info.write_sites.append((m.mod.file_path, ln, m.fn.name, {k}))
            if m.read_keys or not m.written_keys:
                state.consumers[matched_root].add(m.fn.qualified_name)
                info.read_keys.update(m.read_keys)
            info.has_dynamic_key = info.has_dynamic_key or m.has_dynamic_key
            info.is_serialized_sink = info.is_serialized_sink or m.is_serialized_sink
            info.read_unknown = info.read_unknown or m.read_unknown
            state.key_sets_by_mod[matched_root][m.mod.module_id].update(m.keys)
    return unmerged, merged_info, merged_carrier_vars
