"""Leaf IR 1 fact dataclasses extracted to keep `ir/facts.py` modular and < 800 lines."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from codespine.ir._primitives import (
    expect_bool as _expect_bool,
)
from codespine.ir._primitives import (
    expect_int as _expect_int,
)
from codespine.ir._primitives import (
    expect_opt_str as _expect_opt_str,
)
from codespine.ir._primitives import (
    expect_str as _expect_str,
)
from codespine.ir._primitives import (
    expect_str_tuple as _expect_str_tuple,
)

CarrierKind = Literal["mapping", "table", "unknown"]
AccessKind = Literal["read", "write", "unknown"]
AttrAccessMode = Literal["read", "mutate"]
FlowKind = Literal["assign", "iter_elem", "unpack_ret"]

_CARRIER_KINDS: frozenset[str] = frozenset({"mapping", "table", "unknown"})
_ACCESS_KINDS: frozenset[str] = frozenset({"read", "write", "unknown"})
_ATTR_ACCESS_MODES: frozenset[str] = frozenset({"read", "mutate"})
_FLOW_KINDS: frozenset[str] = frozenset({"assign", "iter_elem", "unpack_ret"})


@dataclass(frozen=True, slots=True)
class ImportFact:
    """Normalized import edge with language-agnostic privacy flag."""

    source_module: str
    symbol: str
    alias: str | None
    is_private: bool
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "source_module": self.source_module,
            "symbol": self.symbol,
            "alias": self.alias,
            "is_private": self.is_private,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ImportFact:
        return cls(
            source_module=_expect_str(data.get("source_module"), "ImportFact.source_module"),
            symbol=_expect_str(data.get("symbol"), "ImportFact.symbol"),
            alias=_expect_opt_str(data.get("alias"), "ImportFact.alias"),
            is_private=_expect_bool(data.get("is_private"), "ImportFact.is_private"),
            line=_expect_int(data.get("line"), "ImportFact.line"),
        )


@dataclass(frozen=True, slots=True)
class ParamFact:
    """Function parameter and referenced domain type names."""

    name: str
    type_refs: tuple[str, ...]
    is_generic_or_untyped: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "type_refs": list(self.type_refs),
            "is_generic_or_untyped": self.is_generic_or_untyped,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ParamFact:
        return cls(
            name=_expect_str(data.get("name"), "ParamFact.name"),
            type_refs=_expect_str_tuple(data.get("type_refs", ()), "ParamFact.type_refs"),
            is_generic_or_untyped=_expect_bool(
                data.get("is_generic_or_untyped"), "ParamFact.is_generic_or_untyped"
            ),
        )


@dataclass(frozen=True, slots=True)
class FlowEdge:
    """Intra-function variable/type/constructor assignment or element-iteration flow."""

    source: str
    target: str
    line: int
    kind: FlowKind = "assign"

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "target": self.target,
            "line": self.line,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FlowEdge:
        kind = _expect_str(data.get("kind", "assign"), "FlowEdge.kind")
        if kind not in _FLOW_KINDS:
            raise ValueError(f"FlowEdge.kind invalid: {kind!r}")
        return cls(
            source=_expect_str(data.get("source"), "FlowEdge.source"),
            target=_expect_str(data.get("target"), "FlowEdge.target"),
            line=_expect_int(data.get("line"), "FlowEdge.line"),
            kind=cast(FlowKind, kind),
        )


@dataclass(frozen=True, slots=True)
class CallBinding:
    """Argument-to-parameter and return binding at a call site."""

    callee: str
    arg_var: str
    param_name: str | None
    param_index: int
    return_var: str | None
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "callee": self.callee,
            "arg_var": self.arg_var,
            "param_name": self.param_name,
            "param_index": self.param_index,
            "return_var": self.return_var,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CallBinding:
        return cls(
            callee=_expect_str(data.get("callee"), "CallBinding.callee"),
            arg_var=_expect_str(data.get("arg_var"), "CallBinding.arg_var"),
            param_name=_expect_opt_str(data.get("param_name"), "CallBinding.param_name"),
            param_index=_expect_int(data.get("param_index"), "CallBinding.param_index"),
            return_var=_expect_opt_str(data.get("return_var"), "CallBinding.return_var"),
            line=_expect_int(data.get("line"), "CallBinding.line"),
        )


@dataclass(frozen=True, slots=True)
class KeyAccessFact:
    """Literal mapping keys or table columns accessed on a variable."""

    var_name: str
    keys: tuple[str, ...]
    carrier_kind: CarrierKind
    line: int
    access_kind: AccessKind = "unknown"
    has_dynamic_key: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "var_name": self.var_name,
            "keys": list(self.keys),
            "carrier_kind": self.carrier_kind,
            "line": self.line,
            "access_kind": self.access_kind,
            "has_dynamic_key": self.has_dynamic_key,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> KeyAccessFact:
        kind = _expect_str(data.get("carrier_kind"), "KeyAccessFact.carrier_kind")
        if kind not in _CARRIER_KINDS:
            raise ValueError(f"KeyAccessFact.carrier_kind invalid: {kind!r}")
        access_kind = _expect_str(data.get("access_kind", "unknown"), "KeyAccessFact.access_kind")
        if access_kind not in _ACCESS_KINDS:
            raise ValueError(f"KeyAccessFact.access_kind invalid: {access_kind!r}")
        return cls(
            var_name=_expect_str(data.get("var_name"), "KeyAccessFact.var_name"),
            keys=_expect_str_tuple(data.get("keys", ()), "KeyAccessFact.keys"),
            carrier_kind=cast(CarrierKind, kind),
            line=_expect_int(data.get("line"), "KeyAccessFact.line"),
            access_kind=cast(AccessKind, access_kind),
            has_dynamic_key=_expect_bool(
                data.get("has_dynamic_key", False), "KeyAccessFact.has_dynamic_key"
            ),
        )


@dataclass(frozen=True, slots=True)
class RenameFact:
    """Explicit key or column rename observed on a carrier variable."""

    var_name: str
    old_key: str
    new_key: str
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "var_name": self.var_name,
            "old_key": self.old_key,
            "new_key": self.new_key,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> RenameFact:
        return cls(
            var_name=_expect_str(data.get("var_name"), "RenameFact.var_name"),
            old_key=_expect_str(data.get("old_key"), "RenameFact.old_key"),
            new_key=_expect_str(data.get("new_key"), "RenameFact.new_key"),
            line=_expect_int(data.get("line"), "RenameFact.line"),
        )


@dataclass(frozen=True, slots=True)
class ConversionFact:
    """Record <-> mapping/table roundtrip or unpacking conversion site."""

    source_var: str
    source_kind: str
    target_var: str
    target_kind: str
    via: str
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "source_var": self.source_var,
            "source_kind": self.source_kind,
            "target_var": self.target_var,
            "target_kind": self.target_kind,
            "via": self.via,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConversionFact:
        return cls(
            source_var=_expect_str(data.get("source_var"), "ConversionFact.source_var"),
            source_kind=_expect_str(data.get("source_kind"), "ConversionFact.source_kind"),
            target_var=_expect_str(data.get("target_var"), "ConversionFact.target_var"),
            target_kind=_expect_str(data.get("target_kind"), "ConversionFact.target_kind"),
            via=_expect_str(data.get("via"), "ConversionFact.via"),
            line=_expect_int(data.get("line"), "ConversionFact.line"),
        )


@dataclass(frozen=True, slots=True)
class AnchorFact:
    """Cross-boundary config file path literal or versioned schema constant."""

    kind: str
    value: str
    line: int
    access_kind: AccessKind = "unknown"
    reader: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "value": self.value,
            "line": self.line,
            "access_kind": self.access_kind,
            "reader": self.reader,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> AnchorFact:
        access_kind = _expect_str(data.get("access_kind"), "AnchorFact.access_kind")
        if access_kind not in _ACCESS_KINDS:
            raise ValueError(f"AnchorFact.access_kind invalid: {access_kind!r}")
        return cls(
            kind=_expect_str(data.get("kind"), "AnchorFact.kind"),
            value=_expect_str(data.get("value"), "AnchorFact.value"),
            line=_expect_int(data.get("line"), "AnchorFact.line"),
            access_kind=cast(AccessKind, access_kind),
            reader=_expect_opt_str(data.get("reader"), "AnchorFact.reader"),
        )


@dataclass(frozen=True, slots=True)
class AttrAccessFact:
    """Attribute read or in-place mutation performed on a variable inside a function."""

    var_name: str
    attr: str
    mode: AttrAccessMode
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "var_name": self.var_name,
            "attr": self.attr,
            "mode": self.mode,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> AttrAccessFact:
        mode = _expect_str(data.get("mode"), "AttrAccessFact.mode")
        if mode not in _ATTR_ACCESS_MODES:
            raise ValueError(f"AttrAccessFact.mode invalid: {mode!r}")
        return cls(
            var_name=_expect_str(data.get("var_name"), "AttrAccessFact.var_name"),
            attr=_expect_str(data.get("attr"), "AttrAccessFact.attr"),
            mode=cast(AttrAccessMode, mode),
            line=_expect_int(data.get("line"), "AttrAccessFact.line"),
        )


@dataclass(frozen=True, slots=True)
class FieldMapFact:
    """Cross-field mapping from a source variable attribute into a constructed target field."""

    src_var: str
    src_field: str
    dst_type: str | None
    dst_field: str
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "src_var": self.src_var,
            "src_field": self.src_field,
            "dst_type": self.dst_type,
            "dst_field": self.dst_field,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FieldMapFact:
        return cls(
            src_var=_expect_str(data.get("src_var"), "FieldMapFact.src_var"),
            src_field=_expect_str(data.get("src_field"), "FieldMapFact.src_field"),
            dst_type=_expect_opt_str(data.get("dst_type"), "FieldMapFact.dst_type"),
            dst_field=_expect_str(data.get("dst_field"), "FieldMapFact.dst_field"),
            line=_expect_int(data.get("line"), "FieldMapFact.line"),
        )


@dataclass(frozen=True, slots=True)
class SuppressionFact:
    """Inline `# codespine: ignore` suppression directive extracted from source comments."""

    line: int
    tags: tuple[str, ...] = ()
    reason: str = ""
    target_line: int | None = None

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "line": self.line,
            "tags": list(self.tags),
            "reason": self.reason,
        }
        if self.target_line is not None:
            out["target_line"] = self.target_line
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> SuppressionFact:
        raw_target = data.get("target_line")
        return cls(
            line=_expect_int(data.get("line"), "SuppressionFact.line"),
            tags=_expect_str_tuple(data.get("tags", ()), "SuppressionFact.tags"),
            reason=_expect_str(data.get("reason", ""), "SuppressionFact.reason"),
            target_line=_expect_int(raw_target, "SuppressionFact.target_line")
            if raw_target is not None
            else None,
        )
