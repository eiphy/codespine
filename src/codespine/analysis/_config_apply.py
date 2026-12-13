"""Apply explicit `ignore_types` overrides around in-repo inheritance expansion."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from codespine.analysis._inheritance import InheritanceLineage, expand_in_repo_inheritance
from codespine.config import CodeSpineConfig, matches_ignored_type
from codespine.ir.boundary import BEHAVIOR_CLASS_SUFFIXES
from codespine.ir.facts import CodeFacts, ModuleFacts, TypeFact


def _apply_pre_inheritance_overrides(
    facts: CodeFacts,
    config: CodeSpineConfig,
) -> tuple[CodeFacts, dict[str, TypeFact]]:
    raw_by_qname: dict[str, TypeFact] = {}
    new_modules: list[ModuleFacts] = []
    changed = False
    for mod in facts.modules:
        new_types: list[TypeFact] = []
        mod_changed = False
        for tf in mod.types:
            raw_by_qname[tf.qualified_name] = tf
            if matches_ignored_type(tf.name, tf.qualified_name, config.ignore_types):
                if tf.role not in {"exception", "interface"} and tf.role != "behavior":
                    tf = replace(tf, role="behavior")
                    mod_changed = True
            elif tf.suffix_behavior_only and tf.role == "behavior":
                tf = replace(tf, role="data")
                mod_changed = True
            new_types.append(tf)
        if mod_changed:
            changed = True
            new_modules.append(replace(mod, types=tuple(new_types)))
        else:
            new_modules.append(mod)
    updated = replace(facts, modules=tuple(new_modules)) if changed else facts
    return updated, raw_by_qname


def expand_and_apply_config(
    facts: CodeFacts,
    *,
    reexports: Mapping[str, str],
    config: CodeSpineConfig | None = None,
) -> tuple[CodeFacts, InheritanceLineage]:
    """Run inheritance expansion while honoring explicit `config.ignore_types`."""

    if config is None:
        return expand_in_repo_inheritance(facts, reexports=reexports)

    pre_facts, raw_by_qname = _apply_pre_inheritance_overrides(facts, config)
    exp_facts, lineage = expand_in_repo_inheritance(pre_facts, reexports=reexports)

    by_qname_exp: dict[str, TypeFact] = {
        tf.qualified_name: tf for mod in exp_facts.modules for tf in mod.types
    }
    new_modules: list[ModuleFacts] = []
    changed = False
    for mod in exp_facts.modules:
        new_types: list[TypeFact] = []
        mod_changed = False
        for tf in mod.types:
            if matches_ignored_type(tf.name, tf.qualified_name, config.ignore_types):
                if tf.role not in {"exception", "interface"} and tf.role != "behavior":
                    tf = replace(tf, role="behavior")
                    mod_changed = True
            elif tf.role == "behavior" and tf.fields:
                orig = raw_by_qname.get(tf.qualified_name)
                anc_qnames = lineage.ancestors_by_qname.get(tf.qualified_name, ())
                inherits_behavior = any(
                    (anc := by_qname_exp.get(aq)) is not None
                    and anc.role == "behavior"
                    and anc.method_count > 0
                    for aq in anc_qnames
                )
                demoted_by_default_suffix = (
                    orig is not None
                    and not orig.fields
                    and tf.name.endswith(BEHAVIOR_CLASS_SUFFIXES)
                    and not inherits_behavior
                    and (tf.kind in {"record", "mapping_schema"} or tf.method_count == 0)
                    and not (tf.method_count >= 3 and tf.method_count > len(tf.fields))
                )
                if (orig is not None and orig.suffix_behavior_only) or demoted_by_default_suffix:
                    tf = replace(tf, role="data")
                    mod_changed = True
            new_types.append(tf)
        if mod_changed:
            changed = True
            new_modules.append(replace(mod, types=tuple(new_types)))
        else:
            new_modules.append(mod)
    final_facts = replace(exp_facts, modules=tuple(new_modules)) if changed else exp_facts
    return final_facts, lineage
