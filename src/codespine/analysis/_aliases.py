"""Conflict-safe field alias normalization helpers for concept clustering and diffs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from codespine.analysis._models import ClusterShell


def build_alias_to_field(shells: Sequence[ClusterShell]) -> dict[str, str]:
    """Build an unambiguous `wire_alias -> canonical_field` map across `shells`.

    Canonical field collision checks intentionally scope to typed shells that
    declare non-empty `field_aliases`, so unaliased camelCase `TypedDict` twins
    and untyped dict carriers normalize against declared Pydantic wire aliases
    while self-collisions, multi-target alias collisions, and collisions with
    another alias-declaring model's canonical field are safely skipped.
    """

    canonical_fields: set[str] = set()
    alias_targets: dict[str, set[str]] = defaultdict(set)
    for sh in shells:
        if sh.shell_kind != "typed" or sh.type_fact is None or not sh.type_fact.field_aliases:
            continue
        canonical_fields.update(sh.fields)
        for field_name, aliases in sh.type_fact.field_aliases.items():
            if field_name not in sh.fields:
                continue
            for alias in aliases:
                if alias and alias != field_name:
                    alias_targets[alias].add(field_name)

    return {
        alias: next(iter(targets))
        for alias, targets in sorted(alias_targets.items())
        if len(targets) == 1 and alias not in canonical_fields
    }


def canonicalize_keys(keys: set[str], alias_to_field: Mapping[str, str]) -> set[str]:
    """Map any wire aliases present in `keys` onto their canonical field names."""

    if not alias_to_field:
        return set(keys)
    return {alias_to_field.get(key, key) for key in keys}


def canonicalize_typed_pair(
    shell_a: ClusterShell,
    shell_b: ClusterShell,
) -> tuple[set[str], set[str]]:
    """Normalize both typed shells' field sets via their unambiguous shared alias map."""

    alias_to_field = build_alias_to_field((shell_a, shell_b))
    return (
        canonicalize_keys(set(shell_a.fields), alias_to_field),
        canonicalize_keys(set(shell_b.fields), alias_to_field),
    )
