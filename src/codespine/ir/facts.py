"""Language-agnostic CodeFacts intermediate representation (IR 1)."""

from __future__ import annotations

import fnmatch
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, cast

from codespine.ir._facts_items import (
    AccessKind as AccessKind,
)
from codespine.ir._facts_items import (
    AnchorFact as AnchorFact,
)
from codespine.ir._facts_items import (
    AttrAccessFact as AttrAccessFact,
)
from codespine.ir._facts_items import (
    AttrAccessMode as AttrAccessMode,
)
from codespine.ir._facts_items import (
    CallBinding as CallBinding,
)
from codespine.ir._facts_items import (
    CarrierKind as CarrierKind,
)
from codespine.ir._facts_items import (
    ConversionFact as ConversionFact,
)
from codespine.ir._facts_items import (
    FieldMapFact as FieldMapFact,
)
from codespine.ir._facts_items import (
    FlowEdge as FlowEdge,
)
from codespine.ir._facts_items import (
    FlowKind as FlowKind,
)
from codespine.ir._facts_items import (
    ImportFact as ImportFact,
)
from codespine.ir._facts_items import (
    KeyAccessFact as KeyAccessFact,
)
from codespine.ir._facts_items import (
    ParamFact as ParamFact,
)
from codespine.ir._facts_items import (
    RenameFact as RenameFact,
)
from codespine.ir._facts_items import (
    SuppressionFact as SuppressionFact,
)
from codespine.ir._primitives import (
    SERIALIZATION_DESERIALIZE_METHODS as SERIALIZATION_DESERIALIZE_METHODS,
)
from codespine.ir._primitives import (
    SERIALIZATION_METHOD_NAMES as SERIALIZATION_METHOD_NAMES,
)
from codespine.ir._primitives import (
    SERIALIZATION_SERIALIZE_METHODS as SERIALIZATION_SERIALIZE_METHODS,
)
from codespine.ir._primitives import (
    expect_bool as _expect_bool,
)
from codespine.ir._primitives import (
    expect_int as _expect_int,
)
from codespine.ir._primitives import (
    expect_int_map as _expect_int_map,
)
from codespine.ir._primitives import (
    expect_mapping as _expect_mapping,
)
from codespine.ir._primitives import (
    expect_nonneg_int as _expect_nonneg_int,
)
from codespine.ir._primitives import (
    expect_opt_str as _expect_opt_str,
)
from codespine.ir._primitives import (
    expect_seq as _expect_seq,
)
from codespine.ir._primitives import (
    expect_str as _expect_str,
)
from codespine.ir._primitives import (
    expect_str_tuple as _expect_str_tuple,
)
from codespine.ir._primitives import (
    expect_tuple_map as _expect_tuple_map,
)
from codespine.ir._primitives import (
    is_single_private as is_single_private,
)
from codespine.ir._primitives import (
    sorted_tuple_map as _sorted_tuple_map,
)
from codespine.ir.boundary import ConfigReadFact, DynamicImportFact, EntrypointFact

FACTS_SCHEMA_VERSION = "codespine-facts/v4"

TypeKind = Literal["record", "mapping_schema", "class", "interface"]
TypeRole = Literal["data", "exception", "behavior", "interface"]

_TYPE_KINDS: frozenset[str] = frozenset({"record", "mapping_schema", "class", "interface"})
_TYPE_ROLES: frozenset[str] = frozenset({"data", "exception", "behavior", "interface"})
_SERIALIZATION_PATTERN_RE = re.compile(
    r"^(?:to|from)_(?:[A-Za-z0-9_]+_)?(?:dict|json|mapping|row|payload)$"
)


def is_serialization_method_name(name: str) -> bool:
    """Return True for standard or `(to|from)_*_(dict|json|mapping|row|payload)` methods."""

    return name in SERIALIZATION_METHOD_NAMES or bool(_SERIALIZATION_PATTERN_RE.match(name))


@dataclass(frozen=True, slots=True)
class TypeFact:
    """Declared data/model/interface type and its statically visible fields."""

    qualified_name: str
    name: str
    kind: TypeKind
    fields: tuple[str, ...]
    is_private: bool
    line: int
    role: TypeRole = "data"
    method_count: int = 0
    serialization_methods: tuple[str, ...] = ()
    field_type_refs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    bases: tuple[str, ...] = ()
    suffix_behavior_only: bool = False
    field_aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "qualified_name": self.qualified_name,
            "name": self.name,
            "kind": self.kind,
            "fields": list(self.fields),
            "is_private": self.is_private,
            "line": self.line,
            "role": self.role,
            "method_count": self.method_count,
            "serialization_methods": list(self.serialization_methods),
            "field_type_refs": _sorted_tuple_map(self.field_type_refs),
            "bases": list(self.bases),
            "suffix_behavior_only": self.suffix_behavior_only,
            "field_aliases": _sorted_tuple_map(self.field_aliases),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TypeFact:
        kind = _expect_str(data.get("kind"), "TypeFact.kind")
        if kind not in _TYPE_KINDS:
            raise ValueError(f"TypeFact.kind invalid: {kind!r}")
        role = _expect_str(data.get("role"), "TypeFact.role")
        if role not in _TYPE_ROLES:
            raise ValueError(f"TypeFact.role invalid: {role!r}")
        return cls(
            qualified_name=_expect_str(data.get("qualified_name"), "TypeFact.qualified_name"),
            name=_expect_str(data.get("name"), "TypeFact.name"),
            kind=cast(TypeKind, kind),
            fields=_expect_str_tuple(data.get("fields", ()), "TypeFact.fields"),
            is_private=_expect_bool(data.get("is_private"), "TypeFact.is_private"),
            line=_expect_int(data.get("line"), "TypeFact.line"),
            role=cast(TypeRole, role),
            method_count=_expect_nonneg_int(data.get("method_count"), "TypeFact.method_count"),
            serialization_methods=_expect_str_tuple(
                data.get("serialization_methods", ()), "TypeFact.serialization_methods"
            ),
            field_type_refs=_expect_tuple_map(
                data.get("field_type_refs", {}), "TypeFact.field_type_refs"
            ),
            bases=_expect_str_tuple(data.get("bases", ()), "TypeFact.bases"),
            suffix_behavior_only=_expect_bool(
                data.get("suffix_behavior_only", False), "TypeFact.suffix_behavior_only"
            ),
            field_aliases=_expect_tuple_map(
                data.get("field_aliases", {}), "TypeFact.field_aliases"
            ),
        )


@dataclass(frozen=True, slots=True)
class FunctionFact:
    """Function or method signature, dataflow edges, field primitives, and container ops."""

    qualified_name: str
    name: str
    line: int
    is_constructor_for: str | None = None
    params: tuple[ParamFact, ...] = ()
    return_type_refs: tuple[str, ...] = ()
    assignments: tuple[FlowEdge, ...] = ()
    calls: tuple[CallBinding, ...] = ()
    key_accesses: tuple[KeyAccessFact, ...] = ()
    renames: tuple[RenameFact, ...] = ()
    roundtrips: tuple[ConversionFact, ...] = ()
    attr_accesses: tuple[AttrAccessFact, ...] = ()
    field_mappings: tuple[FieldMapFact, ...] = ()
    anchor_refs: tuple[AnchorFact, ...] = ()
    serialized_vars: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "qualified_name": self.qualified_name,
            "name": self.name,
            "line": self.line,
            "is_constructor_for": self.is_constructor_for,
            "params": [p.to_dict() for p in self.params],
            "return_type_refs": list(self.return_type_refs),
            "assignments": [edge.to_dict() for edge in self.assignments],
            "calls": [call.to_dict() for call in self.calls],
            "key_accesses": [ka.to_dict() for ka in self.key_accesses],
            "renames": [r.to_dict() for r in self.renames],
            "roundtrips": [rt.to_dict() for rt in self.roundtrips],
            "attr_accesses": [aa.to_dict() for aa in self.attr_accesses],
            "field_mappings": [fm.to_dict() for fm in self.field_mappings],
            "anchor_refs": [anc.to_dict() for anc in self.anchor_refs],
            "serialized_vars": list(self.serialized_vars),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> FunctionFact:
        return cls(
            qualified_name=_expect_str(data.get("qualified_name"), "FunctionFact.qualified_name"),
            name=_expect_str(data.get("name"), "FunctionFact.name"),
            line=_expect_int(data.get("line"), "FunctionFact.line"),
            is_constructor_for=_expect_opt_str(
                data.get("is_constructor_for"), "FunctionFact.is_constructor_for"
            ),
            params=tuple(
                ParamFact.from_dict(_expect_mapping(item, f"FunctionFact.params[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("params", ()), "FunctionFact.params")
                )
            ),
            return_type_refs=_expect_str_tuple(
                data.get("return_type_refs", ()), "FunctionFact.return_type_refs"
            ),
            assignments=tuple(
                FlowEdge.from_dict(_expect_mapping(item, f"FunctionFact.assignments[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("assignments", ()), "FunctionFact.assignments")
                )
            ),
            calls=tuple(
                CallBinding.from_dict(_expect_mapping(item, f"FunctionFact.calls[{idx}]"))
                for idx, item in enumerate(_expect_seq(data.get("calls", ()), "FunctionFact.calls"))
            ),
            key_accesses=tuple(
                KeyAccessFact.from_dict(_expect_mapping(item, f"FunctionFact.key_accesses[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("key_accesses", ()), "FunctionFact.key_accesses")
                )
            ),
            renames=tuple(
                RenameFact.from_dict(_expect_mapping(item, f"FunctionFact.renames[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("renames", ()), "FunctionFact.renames")
                )
            ),
            roundtrips=tuple(
                ConversionFact.from_dict(_expect_mapping(item, f"FunctionFact.roundtrips[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("roundtrips", ()), "FunctionFact.roundtrips")
                )
            ),
            attr_accesses=tuple(
                AttrAccessFact.from_dict(
                    _expect_mapping(item, f"FunctionFact.attr_accesses[{idx}]")
                )
                for idx, item in enumerate(
                    _expect_seq(data.get("attr_accesses", ()), "FunctionFact.attr_accesses")
                )
            ),
            field_mappings=tuple(
                FieldMapFact.from_dict(_expect_mapping(item, f"FunctionFact.field_mappings[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("field_mappings", ()), "FunctionFact.field_mappings")
                )
            ),
            anchor_refs=tuple(
                AnchorFact.from_dict(_expect_mapping(item, f"FunctionFact.anchor_refs[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("anchor_refs", ()), "FunctionFact.anchor_refs")
                )
            ),
            serialized_vars=_expect_str_tuple(
                data.get("serialized_vars", ()), "FunctionFact.serialized_vars"
            ),
        )


@dataclass(frozen=True, slots=True)
class ModuleFacts:
    """Language-agnostic static facts extracted from a single source module."""

    module_id: str
    package_id: str
    file_path: str
    language: str
    imports: tuple[ImportFact, ...] = ()
    types: tuple[TypeFact, ...] = ()
    functions: tuple[FunctionFact, ...] = ()
    schema_anchors: tuple[AnchorFact, ...] = ()
    intra_file_type_refs: dict[str, int] = field(default_factory=dict)
    root_scope: str = ""
    component_id: str = ""
    exported_symbols: tuple[str, ...] = ()
    entrypoints: tuple[EntrypointFact, ...] = ()
    config_reads: tuple[ConfigReadFact, ...] = ()
    dynamic_imports: tuple[DynamicImportFact, ...] = ()
    suppressions: tuple[SuppressionFact, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "module_id": self.module_id,
            "package_id": self.package_id,
            "root_scope": self.root_scope,
            "component_id": self.component_id,
            "file_path": self.file_path,
            "language": self.language,
            "exported_symbols": list(self.exported_symbols),
            "entrypoints": [ep.to_dict() for ep in self.entrypoints],
            "config_reads": [cr.to_dict() for cr in self.config_reads],
            "dynamic_imports": [di.to_dict() for di in self.dynamic_imports],
            "imports": [imp.to_dict() for imp in self.imports],
            "types": [t.to_dict() for t in self.types],
            "functions": [fn.to_dict() for fn in self.functions],
            "schema_anchors": [anc.to_dict() for anc in self.schema_anchors],
            "intra_file_type_refs": {
                k: self.intra_file_type_refs[k] for k in sorted(self.intra_file_type_refs)
            },
            "suppressions": [sup.to_dict() for sup in self.suppressions],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ModuleFacts:
        return cls(
            module_id=_expect_str(data.get("module_id"), "ModuleFacts.module_id"),
            package_id=_expect_str(data.get("package_id"), "ModuleFacts.package_id"),
            root_scope=_expect_str(data.get("root_scope"), "ModuleFacts.root_scope"),
            component_id=_expect_str(data.get("component_id"), "ModuleFacts.component_id"),
            file_path=_expect_str(data.get("file_path"), "ModuleFacts.file_path"),
            language=_expect_str(data.get("language"), "ModuleFacts.language"),
            exported_symbols=_expect_str_tuple(
                data.get("exported_symbols", ()), "ModuleFacts.exported_symbols"
            ),
            entrypoints=tuple(
                EntrypointFact.from_dict(_expect_mapping(item, f"ModuleFacts.entrypoints[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("entrypoints", ()), "ModuleFacts.entrypoints")
                )
            ),
            config_reads=tuple(
                ConfigReadFact.from_dict(_expect_mapping(item, f"ModuleFacts.config_reads[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("config_reads", ()), "ModuleFacts.config_reads")
                )
            ),
            dynamic_imports=tuple(
                DynamicImportFact.from_dict(
                    _expect_mapping(item, f"ModuleFacts.dynamic_imports[{idx}]")
                )
                for idx, item in enumerate(
                    _expect_seq(data.get("dynamic_imports", ()), "ModuleFacts.dynamic_imports")
                )
            ),
            imports=tuple(
                ImportFact.from_dict(_expect_mapping(item, f"ModuleFacts.imports[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("imports", ()), "ModuleFacts.imports")
                )
            ),
            types=tuple(
                TypeFact.from_dict(_expect_mapping(item, f"ModuleFacts.types[{idx}]"))
                for idx, item in enumerate(_expect_seq(data.get("types", ()), "ModuleFacts.types"))
            ),
            functions=tuple(
                FunctionFact.from_dict(_expect_mapping(item, f"ModuleFacts.functions[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("functions", ()), "ModuleFacts.functions")
                )
            ),
            schema_anchors=tuple(
                AnchorFact.from_dict(_expect_mapping(item, f"ModuleFacts.schema_anchors[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("schema_anchors", ()), "ModuleFacts.schema_anchors")
                )
            ),
            intra_file_type_refs=_expect_int_map(
                data.get("intra_file_type_refs", {}), "ModuleFacts.intra_file_type_refs"
            ),
            suppressions=tuple(
                SuppressionFact.from_dict(_expect_mapping(item, f"ModuleFacts.suppressions[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("suppressions", ()), "ModuleFacts.suppressions")
                )
            ),
        )


@dataclass(frozen=True, slots=True)
class ParseError:
    """Recorded frontend parse or decode failure that did not abort scanning."""

    file_path: str
    message: str
    line: int

    def to_dict(self) -> dict[str, object]:
        return {"file_path": self.file_path, "message": self.message, "line": self.line}

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ParseError:
        return cls(
            file_path=_expect_str(data.get("file_path"), "ParseError.file_path"),
            message=_expect_str(data.get("message"), "ParseError.message"),
            line=_expect_int(data.get("line"), "ParseError.line"),
        )


@dataclass(frozen=True, slots=True)
class CodeFacts:
    """Top-level IR 1 contract shared between language frontends and analysis middle-end."""

    schema_version: str = FACTS_SCHEMA_VERSION
    languages: tuple[str, ...] = ()
    roots: tuple[str, ...] = ()
    modules: tuple[ModuleFacts, ...] = ()
    entrypoints: tuple[EntrypointFact, ...] = ()
    parse_errors: tuple[ParseError, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "languages": list(self.languages),
            "roots": list(self.roots),
            "modules": [mod.to_dict() for mod in self.modules],
            "entrypoints": [ep.to_dict() for ep in self.entrypoints],
            "parse_errors": [err.to_dict() for err in self.parse_errors],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CodeFacts:
        schema_version = _expect_str(data.get("schema_version"), "CodeFacts.schema_version")
        if schema_version != FACTS_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported CodeFacts schema_version: {schema_version!r} "
                f"(expected {FACTS_SCHEMA_VERSION!r})"
            )
        return cls(
            schema_version=schema_version,
            languages=_expect_str_tuple(data.get("languages", ()), "CodeFacts.languages"),
            roots=_expect_str_tuple(data.get("roots", ()), "CodeFacts.roots"),
            modules=tuple(
                ModuleFacts.from_dict(_expect_mapping(item, f"CodeFacts.modules[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("modules", ()), "CodeFacts.modules")
                )
            ),
            entrypoints=tuple(
                EntrypointFact.from_dict(_expect_mapping(item, f"CodeFacts.entrypoints[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("entrypoints", ()), "CodeFacts.entrypoints")
                )
            ),
            parse_errors=tuple(
                ParseError.from_dict(_expect_mapping(item, f"CodeFacts.parse_errors[{idx}]"))
                for idx, item in enumerate(
                    _expect_seq(data.get("parse_errors", ()), "CodeFacts.parse_errors")
                )
            ),
        )

    @classmethod
    def from_json(cls, raw: str) -> CodeFacts:
        loaded = cast(object, json.loads(raw))
        return cls.from_dict(_expect_mapping(loaded, "CodeFacts"))


def match_component_boundary(module_id: str, components: Sequence[str]) -> str | None:
    for raw_pat in components:
        pat = raw_pat.strip()
        if not pat:
            continue
        if fnmatch.fnmatchcase(module_id, pat) or (pat.endswith(".*") and module_id == pat[:-2]):
            prefix = pat[:-2] if pat.endswith(".*") else pat.rstrip("*").rstrip(".")
            if prefix:
                return prefix
            return module_id.split(".")[0]
    return None


def assign_component_hierarchy(
    modules: Sequence[ModuleFacts],
    *,
    components: Sequence[str] = (),
) -> tuple[ModuleFacts, ...]:
    """Derive root_scope and component_id across the scanned module package tree."""

    l2_children: dict[str, set[str]] = defaultdict(set)
    for mod in modules:
        pkg_parts = [part for part in mod.package_id.split(".") if part]
        if len(pkg_parts) >= 3:
            prefix2 = f"{pkg_parts[0]}.{pkg_parts[1]}"
            l2_children[prefix2].add(pkg_parts[2])

    updated: list[ModuleFacts] = []
    for mod in modules:
        root_scope = mod.root_scope or mod.module_id.split(".")[0]
        pkg_parts = [part for part in mod.package_id.split(".") if part]
        naive_default = root_scope if len(pkg_parts) <= 1 else f"{pkg_parts[0]}.{pkg_parts[1]}"
        explicit_comp = match_component_boundary(mod.module_id, components) if components else None
        if explicit_comp is not None:
            component_id = explicit_comp
        elif mod.component_id and mod.component_id != naive_default:
            component_id = mod.component_id
        elif len(pkg_parts) <= 1:
            component_id = root_scope
        elif len(pkg_parts) == 2:
            component_id = f"{pkg_parts[0]}.{pkg_parts[1]}"
        else:
            prefix2 = f"{pkg_parts[0]}.{pkg_parts[1]}"
            if len(l2_children[prefix2]) >= 3:
                component_id = f"{prefix2}.{pkg_parts[2]}"
            else:
                component_id = prefix2
        if mod.root_scope == root_scope and mod.component_id == component_id:
            updated.append(mod)
        else:
            updated.append(replace(mod, root_scope=root_scope, component_id=component_id))
    return tuple(updated)
