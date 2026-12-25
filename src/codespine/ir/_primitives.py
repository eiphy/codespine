"""Shared validation, privacy, and serialization primitives for IR modules."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import cast

SERIALIZATION_METHOD_NAMES: frozenset[str] = frozenset(
    {
        "to_dict",
        "from_dict",
        "to_json",
        "from_json",
        "model_dump",
        "model_validate",
        "as_dict",
        "asdict",
        "to_mapping",
        "from_mapping",
        "to_row",
        "from_row",
        "to_payload",
        "from_payload",
    }
)
SERIALIZATION_DESERIALIZE_METHODS: frozenset[str] = frozenset(
    {
        "from_dict",
        "from_json",
        "model_validate",
        "from_mapping",
        "from_row",
        "from_payload",
    }
)
SERIALIZATION_SERIALIZE_METHODS: frozenset[str] = frozenset(
    {
        "to_dict",
        "to_json",
        "model_dump",
        "as_dict",
        "asdict",
        "to_mapping",
        "to_row",
        "to_payload",
        "dict",
    }
)


def is_single_private(name: str) -> bool:
    """Return True for single-leading-underscore private identifiers (not dunder)."""

    return (
        len(name) > 1
        and name.startswith("_")
        and not (name.startswith("__") and name.endswith("__"))
    )


def expect_mapping(value: object, field_name: str) -> Mapping[str, object]:
    """Validate that value is a mapping and narrow its type."""

    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a mapping")
    return cast(Mapping[str, object], value)


def expect_seq(value: object, field_name: str) -> Sequence[object]:
    """Validate that value is a non-string sequence."""

    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"{field_name} must be a sequence")
    return value


def expect_str(value: object, field_name: str) -> str:
    """Validate that value is a string."""

    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    return value


def expect_opt_str(value: object, field_name: str) -> str | None:
    """Validate that value is None or a string."""

    if value is None:
        return None
    return expect_str(value, field_name)


def expect_int(value: object, field_name: str) -> int:
    """Validate that value is a strict int (excluding bool)."""

    if type(value) is not int:
        raise ValueError(f"{field_name} must be an integer")
    return value


def expect_bool(value: object, field_name: str) -> bool:
    """Validate that value is a strict bool."""

    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a boolean")
    return value


def expect_str_tuple(value: object, field_name: str) -> tuple[str, ...]:
    """Validate a sequence of strings and return an immutable tuple."""

    seq = expect_seq(value, field_name)
    return tuple(expect_str(item, f"{field_name}[{idx}]") for idx, item in enumerate(seq))


def expect_nonneg_int(value: object, field_name: str) -> int:
    """Validate a non-negative strict integer."""

    val = expect_int(value, field_name)
    if val < 0:
        raise ValueError(f"{field_name} must be >= 0")
    return val


def expect_int_map(value: object, field_name: str) -> dict[str, int]:
    """Validate a mapping of string keys to non-negative integers in sorted key order."""

    raw = expect_mapping(value, field_name)
    result: dict[str, int] = {}
    for k in sorted(raw):
        key = expect_str(k, f"{field_name}.key")
        result[key] = expect_nonneg_int(raw[k], f"{field_name}[{key!r}]")
    return result


def expect_float(value: object, field_name: str) -> float:
    """Validate a finite numeric scalar and return float."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field_name} must be finite")
    return result


def expect_tuple_map(value: object, field_name: str) -> dict[str, tuple[str, ...]]:
    """Validate a mapping from string keys to string tuples in sorted key order."""

    raw = expect_mapping(value, field_name)
    result: dict[str, tuple[str, ...]] = {}
    for k in sorted(raw):
        key = expect_str(k, f"{field_name}.key")
        result[key] = expect_str_tuple(raw[k], f"{field_name}[{key!r}]")
    return result


def sorted_int_map(mapping: Mapping[str, int]) -> dict[str, int]:
    """Return a dict copy sorted by key for deterministic serialization."""

    return {k: mapping[k] for k in sorted(mapping)}


def sorted_tuple_map(mapping: Mapping[str, tuple[str, ...]]) -> dict[str, list[str]]:
    """Return a JSON-ready dict of lists sorted by key for deterministic serialization."""

    return {k: list(mapping[k]) for k in sorted(mapping)}


_expect_mapping = expect_mapping
_expect_seq = expect_seq
_expect_str = expect_str
_expect_opt_str = expect_opt_str
_expect_int = expect_int
_expect_bool = expect_bool
_expect_str_tuple = expect_str_tuple
_expect_nonneg_int = expect_nonneg_int
_expect_int_map = expect_int_map
_expect_float = expect_float
_expect_tuple_map = expect_tuple_map
_sorted_int_map = sorted_int_map
_sorted_tuple_map = sorted_tuple_map
