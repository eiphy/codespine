"""Boundary entrypoint and configuration ingress models shared across IR 1 and IR 2."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from codespine.ir._primitives import (
    expect_bool,
    expect_int,
    expect_nonneg_int,
    expect_opt_str,
    expect_str,
    expect_str_tuple,
)

EntrypointKind = Literal[
    "cli_script",
    "module_main",
    "main_guard",
    "handler_decorator",
    "public_export",
]
ConfigSourceKind = Literal["env_var", "config_file", "cli_args", "settings_class"]
ConfigIngressStatus = Literal[
    "crystallized",
    "centralized_raw",
    "scattered",
    "default_conflict",
]

_ENTRYPOINT_KINDS: frozenset[str] = frozenset(
    {"cli_script", "module_main", "main_guard", "handler_decorator", "public_export"}
)
_CONFIG_SOURCE_KINDS: frozenset[str] = frozenset(
    {"env_var", "config_file", "cli_args", "settings_class"}
)
_CONFIG_INGRESS_STATUSES: frozenset[str] = frozenset(
    {"crystallized", "centralized_raw", "scattered", "default_conflict"}
)

# Single source of truth for class-name suffixes that mark behavior (service/handler) types.
BEHAVIOR_CLASS_SUFFIXES: tuple[str, ...] = tuple(
    (
        "Client Store Service Runner Analyzer Renderer Watcher Dispatcher Launcher Manager Host "
        "Tracker Collector Bridge Reader Writer Fetcher Handler Executor Scheduler Parser "
        "Extractor Backend Loader Repository Database Mailbox Pool API Router Notifier Adapter "
        "Provider Registry Validator Engine Controller Coordinator Gateway Monitor Middleware "
        "Decoder Encoder"
    ).split()
)

# Single source of truth for module path segments allowed to read config/env directly.
DEFAULT_CONFIG_SEGMENTS: tuple[str, ...] = (
    "config",
    "configs",
    "configuration",
    "settings",
    "cli",
    "env",
    "environment",
    "options",
    "bootstrap",
    "args",
)

# Bare config file stems too generic to identify one shared configuration concept.
GENERIC_BARE_CONFIG_STEMS: frozenset[str] = frozenset(
    (
        "config state result results run spec status meta metadata manifest index summary "
        "report output error lock cache schema source data settings package tsconfig pyproject"
    ).split()
)


def is_generic_bare_config_name(value: str) -> bool:
    """Return True for directory-less config file names whose stem is generic (`manifest.json`)."""

    if "/" in value:
        return False
    return value.rsplit(".", 1)[0].lower() in GENERIC_BARE_CONFIG_STEMS


DynamicImportCall = Literal["import_module", "__import__", "spec_from_file_location"]
_DYNAMIC_IMPORT_CALLS: frozenset[str] = frozenset(
    {"import_module", "__import__", "spec_from_file_location"}
)


@dataclass(frozen=True, slots=True)
class DynamicImportFact:
    """Dynamic module loading site; `target` is the literal module path or None when computed."""

    call: DynamicImportCall
    target: str | None
    line: int

    def to_dict(self) -> dict[str, object]:
        return {"call": self.call, "target": self.target, "line": self.line}

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DynamicImportFact:
        call = expect_str(data.get("call"), "DynamicImportFact.call")
        if call not in _DYNAMIC_IMPORT_CALLS:
            raise ValueError(f"DynamicImportFact.call invalid: {call!r}")
        return cls(
            call=cast(DynamicImportCall, call),
            target=expect_opt_str(data.get("target"), "DynamicImportFact.target"),
            line=expect_int(data.get("line"), "DynamicImportFact.line"),
        )


@dataclass(frozen=True, slots=True)
class EntrypointFact:
    """Static launch, handler, or top-level public export entrypoint discovered in IR 1."""

    entrypoint_id: str
    name: str
    kind: EntrypointKind
    module_id: str
    symbol: str
    file_path: str
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "entrypoint_id": self.entrypoint_id,
            "name": self.name,
            "kind": self.kind,
            "module_id": self.module_id,
            "symbol": self.symbol,
            "file_path": self.file_path,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> EntrypointFact:
        kind = expect_str(data.get("kind"), "EntrypointFact.kind")
        if kind not in _ENTRYPOINT_KINDS:
            raise ValueError(f"EntrypointFact.kind invalid: {kind!r}")
        return cls(
            entrypoint_id=expect_str(data.get("entrypoint_id"), "EntrypointFact.entrypoint_id"),
            name=expect_str(data.get("name"), "EntrypointFact.name"),
            kind=cast(EntrypointKind, kind),
            module_id=expect_str(data.get("module_id"), "EntrypointFact.module_id"),
            symbol=expect_str(data.get("symbol"), "EntrypointFact.symbol"),
            file_path=expect_str(data.get("file_path"), "EntrypointFact.file_path"),
            line=expect_int(data.get("line"), "EntrypointFact.line"),
        )


@dataclass(frozen=True, slots=True)
class ConfigReadFact:
    """Static configuration, environment variable, CLI flag, or settings class ingress site."""

    source_kind: ConfigSourceKind
    key: str
    has_default: bool = False
    default_repr: str | None = None
    enclosing_symbol: str = "<module>"
    target_var: str | None = None
    line: int = 1

    def to_dict(self) -> dict[str, object]:
        return {
            "source_kind": self.source_kind,
            "key": self.key,
            "has_default": self.has_default,
            "default_repr": self.default_repr,
            "enclosing_symbol": self.enclosing_symbol,
            "target_var": self.target_var,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConfigReadFact:
        source_kind = expect_str(data.get("source_kind"), "ConfigReadFact.source_kind")
        if source_kind not in _CONFIG_SOURCE_KINDS:
            raise ValueError(f"ConfigReadFact.source_kind invalid: {source_kind!r}")
        return cls(
            source_kind=cast(ConfigSourceKind, source_kind),
            key=expect_str(data.get("key"), "ConfigReadFact.key"),
            has_default=expect_bool(data.get("has_default", False), "ConfigReadFact.has_default"),
            default_repr=expect_opt_str(data.get("default_repr"), "ConfigReadFact.default_repr"),
            enclosing_symbol=expect_str(
                data.get("enclosing_symbol", "<module>"), "ConfigReadFact.enclosing_symbol"
            ),
            target_var=expect_opt_str(data.get("target_var"), "ConfigReadFact.target_var"),
            line=expect_int(data.get("line", 1), "ConfigReadFact.line"),
        )


@dataclass(frozen=True, slots=True)
class EntrypointSummary:
    """Analyzed entrypoint reachability and connected config/core spine summary in IR 2."""

    entrypoint_id: str
    name: str
    kind: EntrypointKind
    module_id: str
    symbol: str
    file_path: str
    line: int
    reachable_module_count: int
    config_concept_ids: tuple[str, ...]
    core_concept_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "entrypoint_id": self.entrypoint_id,
            "name": self.name,
            "kind": self.kind,
            "module_id": self.module_id,
            "symbol": self.symbol,
            "file_path": self.file_path,
            "line": self.line,
            "reachable_module_count": self.reachable_module_count,
            "config_concept_ids": list(self.config_concept_ids),
            "core_concept_ids": list(self.core_concept_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> EntrypointSummary:
        kind = expect_str(data.get("kind"), "EntrypointSummary.kind")
        if kind not in _ENTRYPOINT_KINDS:
            raise ValueError(f"EntrypointSummary.kind invalid: {kind!r}")
        return cls(
            entrypoint_id=expect_str(data.get("entrypoint_id"), "EntrypointSummary.entrypoint_id"),
            name=expect_str(data.get("name"), "EntrypointSummary.name"),
            kind=cast(EntrypointKind, kind),
            module_id=expect_str(data.get("module_id"), "EntrypointSummary.module_id"),
            symbol=expect_str(data.get("symbol"), "EntrypointSummary.symbol"),
            file_path=expect_str(data.get("file_path"), "EntrypointSummary.file_path"),
            line=expect_int(data.get("line"), "EntrypointSummary.line"),
            reachable_module_count=expect_nonneg_int(
                data.get("reachable_module_count"), "EntrypointSummary.reachable_module_count"
            ),
            config_concept_ids=expect_str_tuple(
                data.get("config_concept_ids", ()), "EntrypointSummary.config_concept_ids"
            ),
            core_concept_ids=expect_str_tuple(
                data.get("core_concept_ids", ()), "EntrypointSummary.core_concept_ids"
            ),
        )


@dataclass(frozen=True, slots=True)
class ConfigIngressSummary:
    """Aggregated configuration/environment source status and sprawl attribution in IR 2."""

    ingress_id: str
    source_kind: ConfigSourceKind
    key: str
    status: ConfigIngressStatus
    modules: tuple[str, ...]
    default_values: tuple[str, ...]
    crystallized_concept_ids: tuple[str, ...]
    sites: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "ingress_id": self.ingress_id,
            "source_kind": self.source_kind,
            "key": self.key,
            "status": self.status,
            "modules": list(self.modules),
            "default_values": list(self.default_values),
            "crystallized_concept_ids": list(self.crystallized_concept_ids),
            "sites": list(self.sites),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ConfigIngressSummary:
        source_kind = expect_str(data.get("source_kind"), "ConfigIngressSummary.source_kind")
        if source_kind not in _CONFIG_SOURCE_KINDS:
            raise ValueError(f"ConfigIngressSummary.source_kind invalid: {source_kind!r}")
        status = expect_str(data.get("status"), "ConfigIngressSummary.status")
        if status not in _CONFIG_INGRESS_STATUSES:
            raise ValueError(f"ConfigIngressSummary.status invalid: {status!r}")
        return cls(
            ingress_id=expect_str(data.get("ingress_id"), "ConfigIngressSummary.ingress_id"),
            source_kind=cast(ConfigSourceKind, source_kind),
            key=expect_str(data.get("key"), "ConfigIngressSummary.key"),
            status=cast(ConfigIngressStatus, status),
            modules=expect_str_tuple(data.get("modules", ()), "ConfigIngressSummary.modules"),
            default_values=expect_str_tuple(
                data.get("default_values", ()), "ConfigIngressSummary.default_values"
            ),
            crystallized_concept_ids=expect_str_tuple(
                data.get("crystallized_concept_ids", ()),
                "ConfigIngressSummary.crystallized_concept_ids",
            ),
            sites=expect_str_tuple(data.get("sites", ()), "ConfigIngressSummary.sites"),
        )
