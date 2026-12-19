"""Focused tests for static Pydantic field alias extraction and equivalence clustering."""

from __future__ import annotations

import json
from pathlib import Path

from codespine.analysis._aliases import (
    build_alias_to_field,
    canonicalize_keys,
    canonicalize_typed_pair,
)
from codespine.analysis._carriers import match_carrier_to_typed_root
from codespine.analysis._inheritance import expand_in_repo_inheritance
from codespine.analysis._models import ClusterShell, jaccard
from codespine.ir.facts import FACTS_SCHEMA_VERSION, TypeFact
from codespine.parsers._python_aliases import to_camel, to_pascal, to_snake
from codespine.parsers.python import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _materialize_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def _make_typed_shell(
    qname: str,
    name: str,
    fields: tuple[str, ...],
    field_aliases: dict[str, tuple[str, ...]] | None = None,
) -> ClusterShell:
    mod_id = qname.rpartition(".")[0]
    tf = TypeFact(
        qualified_name=qname,
        name=name,
        kind="record",
        fields=fields,
        is_private=False,
        line=1,
        role="data",
        field_aliases=dict(field_aliases or {}),
    )
    return ClusterShell(
        shell_kind="typed",
        identifier=qname,
        name=name,
        detail_kind="record",
        module_id=mod_id,
        package_id=mod_id,
        component_id=mod_id,
        root_scope=mod_id,
        file_path=f"{mod_id}.py",
        line=1,
        fields=fields,
        type_fact=tf,
    )


def test_builtin_alias_generators_boundaries() -> None:
    assert to_camel("") == ""
    assert to_camel("___") == "___"
    assert to_camel("first_name") == "firstName"
    assert to_camel("_first_name_") == "_firstName_"
    assert to_camel("item_2_name") == "item2Name"
    assert to_camel("name") == "name"

    assert to_pascal("") == ""
    assert to_pascal("first_name") == "FirstName"
    assert to_pascal("_first_name_") == "_FirstName_"
    assert to_pascal("item_2_name") == "Item2Name"

    assert to_snake("") == ""
    assert to_snake("firstName") == "first_name"
    assert to_snake("HTTPResponse") == "http_response"
    assert to_snake("getHTTPResponseCode") == "get_http_response_code"
    assert to_snake("UserID") == "user_id"
    assert to_snake("item2Name") == "item2_name"
    assert to_snake("first-name") == "first_name"


def test_explicit_field_aliases_and_safe_ignores(tmp_path: Path) -> None:
    sample = tmp_path / "models.py"
    sample.write_text(
        """
from pydantic import AliasChoices, AliasPath, BaseModel, Field

DYN_ALIAS = "dynamicName"

class ExplicitAliases(BaseModel):
    first_name: str = Field(alias="firstName")
    last_name: str = Field(
        validation_alias=AliasChoices(
            "lastName", "familyName", AliasPath("u", "last"), DYN_ALIAS
        )
    )
    middle_name: str = Field(validation_alias="middleName", serialization_alias="midName")
    email_addr: str = Field(serialization_alias="emailAddress")
    same_name: str = Field(alias="same_name")
    empty_alias: str = Field(alias="")
    dyn_only: str = Field(alias=DYN_ALIAS)
    _secret: str = Field(alias="secretWire")

class SqlModelStyle(BaseModel):
    account_id: str = Field(alias="accountId")

class UnimportedField:
    item_code: str = Field(alias="itemCode")
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.models", package_id="pkg")
    assert err is None and mod is not None
    by_name = {t.name: t for t in mod.types}

    explicit = by_name["ExplicitAliases"]
    assert "_secret" not in explicit.fields
    assert explicit.field_aliases == {
        "email_addr": ("emailAddress",),
        "first_name": ("firstName",),
        "last_name": ("familyName", "lastName"),
        "middle_name": ("midName", "middleName"),
    }
    assert by_name["SqlModelStyle"].field_aliases == {"account_id": ("accountId",)}
    assert by_name["UnimportedField"].field_aliases == {"item_code": ("itemCode",)}

    aliased_imports = tmp_path / "aliased_imports.py"
    aliased_imports.write_text(
        """
from pydantic import AliasChoices as AC, BaseModel, ConfigDict as CD, Field as F

class AliasedPydantic(BaseModel):
    model_config = CD(extra="forbid")

    first_name: str = F(alias="firstName")
    alt_name: str = F(validation_alias=AC("altName", "backupName"))
""",
        encoding="utf-8",
    )
    aliased_mod, aliased_err = PythonAstExtractor().extract_file(
        aliased_imports, module_id="pkg.aliased", package_id="pkg"
    )
    assert aliased_err is None and aliased_mod is not None
    aliased_tf = aliased_mod.types[0]
    assert "model_config" not in aliased_tf.fields
    assert aliased_tf.field_aliases == {
        "alt_name": ("altName", "backupName"),
        "first_name": ("firstName",),
    }

    non_pydantic_file = tmp_path / "other.py"
    non_pydantic_file.write_text(
        """
from django.db.models import Field

class NonPydantic:
    first_name: str = Field(alias="firstName")
""",
        encoding="utf-8",
    )
    other_mod, other_err = PythonAstExtractor().extract_file(
        non_pydantic_file, module_id="pkg.other", package_id="pkg"
    )
    assert other_err is None and other_mod is not None
    assert other_mod.types[0].field_aliases == {}


def test_sqlmodel_field_and_bare_field_acceptance(tmp_path: Path) -> None:
    sample = tmp_path / "sql_and_bare.py"
    sample.write_text(
        """
from sqlmodel import Field

class SqlAlias:
    order_ref: str = Field(alias="orderRef")
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.sql", package_id="pkg")
    assert err is None and mod is not None
    assert mod.types[0].field_aliases == {"order_ref": ("orderRef",)}

    bare = tmp_path / "bare.py"
    bare.write_text(
        """
class BareAlias(AppBase):
    unit_price: float = Field(alias="unitPrice")
""",
        encoding="utf-8",
    )
    bare_mod, bare_err = PythonAstExtractor().extract_file(
        bare, module_id="pkg.bare", package_id="pkg"
    )
    assert bare_err is None and bare_mod is not None
    assert bare_mod.types[0].field_aliases == {"unit_price": ("unitPrice",)}


def test_alias_generator_configs_overrides_and_model_config_filtering(tmp_path: Path) -> None:
    sample = tmp_path / "configs.py"
    sample.write_text(
        """
from typing import ClassVar
from pydantic import BaseModel, ConfigDict, Field, alias_generators
from pydantic.alias_generators import to_camel
from pydantic_settings import BaseSettings

def custom_gen(name: str) -> str:
    return name.upper()

class V2Camel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    first_name: str
    last_name: str = Field(alias="surname")
    opt_out: str = Field(alias="opt_out")
    keep_gen_with_none: str = Field(alias=None)
    dyn_override: str = Field(alias=DYN_ALIAS)
    extra_val: str = Field(validation_alias="extraInput")
    ser_only: str = Field(serialization_alias="serOut")

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

class V2DictPascal(BaseModel):
    model_config = {"alias_generator": alias_generators.to_pascal}

    account_tier: str
    retry_count: int

class V2AnnSnake(BaseSettings):
    model_config: ConfigDict = ConfigDict(alias_generator=to_snake)

    apiHost: str
    HTTPPort: int

class V2ClassVarConfig(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(alias_generator=to_camel)

    user_name: str

class V1ConfigModel(BaseModel):
    order_id: str
    total_amount: float

    class Config:
        alias_generator = to_camel

class CustomGenIgnored(BaseModel):
    model_config = ConfigDict(alias_generator=custom_gen)

    first_name: str

    class Config:
        alias_generator = to_camel

class LambdaGenIgnored(BaseModel):
    model_config = ConfigDict(alias_generator=lambda s: s.upper())

    first_name: str

class CrossFileSubclass(AppBase):
    model_config: ConfigDict = ConfigDict(alias_generator=to_camel)

    billing_code: str

class CrossFileDictSubclass(AppBase):
    model_config = {"alias_generator": to_camel}

    billing_code: str

class CrossFileAnnDictSubclass(AppBase):
    model_config: dict[str, object] = {"alias_generator": to_camel}

    billing_code: str

class ExtraForbidOnly(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str

class PlainConfigHolder:
    model_config = {"debug": True}
    label: str
""",
        encoding="utf-8",
    )
    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.configs", package_id="pkg")
    assert err is None and mod is not None
    by_name = {t.name: t for t in mod.types}

    v2_camel = by_name["V2Camel"]
    assert "model_config" not in v2_camel.fields
    assert "model_config" not in v2_camel.field_type_refs
    assert "full_name" not in v2_camel.field_aliases
    assert v2_camel.field_aliases == {
        "extra_val": ("extraInput", "extraVal"),
        "first_name": ("firstName",),
        "keep_gen_with_none": ("keepGenWithNone",),
        "last_name": ("surname",),
        "ser_only": ("serOnly", "serOut"),
    }

    v2_pascal = by_name["V2DictPascal"]
    assert "model_config" not in v2_pascal.fields
    assert v2_pascal.field_aliases == {
        "account_tier": ("AccountTier",),
        "retry_count": ("RetryCount",),
    }

    v2_snake = by_name["V2AnnSnake"]
    assert "model_config" not in v2_snake.fields
    assert "model_config" not in v2_snake.field_type_refs
    assert v2_snake.field_aliases == {
        "HTTPPort": ("http_port",),
        "apiHost": ("api_host",),
    }

    v2_classvar = by_name["V2ClassVarConfig"]
    assert "model_config" not in v2_classvar.fields
    assert v2_classvar.field_aliases == {"user_name": ("userName",)}

    v1 = by_name["V1ConfigModel"]
    assert v1.field_aliases == {
        "order_id": ("orderId",),
        "total_amount": ("totalAmount",),
    }

    assert by_name["CustomGenIgnored"].field_aliases == {}
    assert by_name["LambdaGenIgnored"].field_aliases == {}

    cross = by_name["CrossFileSubclass"]
    assert "model_config" not in cross.fields
    assert "model_config" not in cross.field_type_refs
    assert cross.field_aliases == {"billing_code": ("billingCode",)}

    cross_dict = by_name["CrossFileDictSubclass"]
    assert "model_config" not in cross_dict.fields
    assert cross_dict.field_aliases == {"billing_code": ("billingCode",)}

    cross_ann_dict = by_name["CrossFileAnnDictSubclass"]
    assert "model_config" not in cross_ann_dict.fields
    assert "model_config" not in cross_ann_dict.field_type_refs
    assert cross_ann_dict.field_aliases == {"billing_code": ("billingCode",)}

    extra_only = by_name["ExtraForbidOnly"]
    assert "model_config" not in extra_only.fields
    assert extra_only.field_aliases == {}

    plain = by_name["PlainConfigHolder"]
    assert "model_config" in plain.fields

    shadow_file = tmp_path / "shadowed_pydantic.py"
    shadow_file.write_text(
        """
from myapp import BaseModel
from custom_gen import to_camel

class ShadowedBase(BaseModel):
    model_config = {"debug": True}
    label: str

class ShadowedGen(BaseModel):
    model_config = {"alias_generator": to_camel}
    first_name: str
""",
        encoding="utf-8",
    )
    shadow_mod, shadow_err = PythonAstExtractor().extract_file(
        shadow_file, module_id="pkg.shadowed", package_id="pkg"
    )
    assert shadow_err is None and shadow_mod is not None
    shadow_by_name = {t.name: t for t in shadow_mod.types}
    assert shadow_by_name["ShadowedBase"].fields == ("model_config", "label")
    assert shadow_by_name["ShadowedGen"].field_aliases == {}


def test_type_fact_field_aliases_roundtrip_and_legacy_v4_compat() -> None:
    tf = TypeFact(
        qualified_name="pkg.models.Customer",
        name="Customer",
        kind="record",
        fields=("first_name", "account_tier"),
        is_private=False,
        line=4,
        field_aliases={"first_name": ("firstName",), "account_tier": ("accountTier",)},
    )
    serialized = tf.to_dict()
    assert serialized["field_aliases"] == {
        "account_tier": ["accountTier"],
        "first_name": ["firstName"],
    }
    assert TypeFact.from_dict(serialized) == tf

    legacy = dict(serialized)
    legacy.pop("field_aliases")
    loaded = TypeFact.from_dict(json.loads(json.dumps(legacy)))
    assert loaded.field_aliases == {}
    assert FACTS_SCHEMA_VERSION == "codespine-facts/v4"


def test_in_repo_inheritance_propagates_and_overrides_field_aliases(tmp_path: Path) -> None:
    src = _materialize_tree(
        tmp_path,
        {
            "base/models.py": """
from pydantic import BaseModel, Field

class AppBase(BaseModel):
    first_name: str = Field(alias="firstName")
    account_tier: str = Field(alias="accountTier")
""",
            "child/models.py": """
from base.models import AppBase
from pydantic import Field

class CustomerChild(AppBase):
    account_tier: str = Field(alias="tierCode")
    email_addr: str = Field(alias="emailAddress")
""",
        },
    )
    facts, _ = analyze_paths([src], AnalyzeOptions(min_modules=1))
    expanded, _ = expand_in_repo_inheritance(facts)
    mod_by_id = {m.module_id: m for m in expanded.modules}
    child_tf = next(t for t in mod_by_id["child.models"].types if t.name == "CustomerChild")
    assert child_tf.fields == ("first_name", "account_tier", "email_addr")
    assert child_tf.field_aliases == {
        "account_tier": ("tierCode",),
        "email_addr": ("emailAddress",),
        "first_name": ("firstName",),
    }


def test_carrier_and_typeddict_matching_and_field_diff_without_inflation(tmp_path: Path) -> None:
    src = _materialize_tree(
        tmp_path,
        {
            "schemas/customer.py": """
from pydantic import AliasChoices, BaseModel, Field

class CustomerPayload(BaseModel):
    first_name: str = Field(validation_alias=AliasChoices("firstName", "givenName"))
    last_name: str = Field(alias="lastName")
    email_addr: str = Field(alias="emailAddress")
    account_tier: str = Field(serialization_alias="accountTier")
""",
            "client/dict_client.py": """
def send_customer(first: str, last: str, email: str, tier: str) -> dict[str, str]:
    body = {
        "firstName": first,
        "givenName": first,
        "lastName": last,
        "emailAddress": email,
        "accountTier": tier,
    }
    return body

def read_customer(body: dict[str, str]) -> str:
    return (
        f"{body['firstName']} {body['givenName']} "
        f"{body['lastName']} {body['emailAddress']} {body['accountTier']}"
    )
""",
            "wire/typed_shadow.py": """
from typing import TypedDict

class CustomerWire(TypedDict):
    firstName: str
    lastName: str
    emailAddress: str
    accountTier: str
""",
        },
    )
    customer_shell = _make_typed_shell(
        "schemas.customer.CustomerPayload",
        "CustomerPayload",
        ("first_name", "last_name", "email_addr", "account_tier"),
        {
            "first_name": ("firstName", "givenName"),
            "last_name": ("lastName",),
            "email_addr": ("emailAddress",),
            "account_tier": ("accountTier",),
        },
    )
    wire_shell = _make_typed_shell(
        "wire.typed_shadow.CustomerWire",
        "CustomerWire",
        ("firstName", "lastName", "emailAddress", "accountTier"),
    )

    alias_map = build_alias_to_field((customer_shell,))
    mapped_carrier = canonicalize_keys(
        {"firstName", "givenName", "lastName", "emailAddress", "accountTier"},
        alias_map,
    )
    assert jaccard(mapped_carrier, set(customer_shell.fields)) == 1.0
    assert (
        match_carrier_to_typed_root(
            {"firstName", "givenName", "lastName", "emailAddress", "accountTier"},
            {customer_shell.identifier: [customer_shell]},
            set(),
        )
        == customer_shell.identifier
    )

    fields_a, fields_b = canonicalize_typed_pair(customer_shell, wire_shell)
    assert fields_a == fields_b == {"first_name", "last_name", "email_addr", "account_tier"}

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    cust_tf = next(
        t
        for m in facts.modules
        if m.module_id == "schemas.customer"
        for t in m.types
        if t.name == "CustomerPayload"
    )
    assert len(cust_tf.fields) == 4

    concept = next(c for c in report.concepts if c.canonical_name == "CustomerPayload")
    assert "PARALLEL_SHADOWS" in concept.pattern_tags
    assert {sh.name for sh in concept.shells} >= {"CustomerPayload", "CustomerWire"}
    assert any(sh.shell_kind == "carrier" for sh in concept.shells)
    assert concept.field_diff.shared_fields == (
        "account_tier",
        "email_addr",
        "first_name",
        "last_name",
    )
    assert concept.field_diff.shell_only_fields == {}
    assert concept.field_diff.rename_pairs == ()


def test_ambiguous_aliases_are_skipped_safely() -> None:
    self_conflict = _make_typed_shell(
        "mod_a.SelfConflict",
        "SelfConflict",
        ("first_name", "name"),
        {"first_name": ("name",)},
    )
    assert build_alias_to_field((self_conflict,)) == {}

    model_a = _make_typed_shell(
        "mod_a.ModelA",
        "ModelA",
        ("first_name", "alpha_a", "beta_a"),
        {"first_name": ("sharedName",)},
    )
    model_b = _make_typed_shell(
        "mod_b.ModelB",
        "ModelB",
        ("full_name", "alpha_b", "beta_b"),
        {"full_name": ("sharedName",)},
    )
    assert build_alias_to_field((model_a, model_b)) == {}

    decl_a = _make_typed_shell(
        "mod_a.DeclA",
        "DeclA",
        ("user_code", "region"),
        {"user_code": ("code",)},
    )
    decl_b = _make_typed_shell(
        "mod_b.DeclB",
        "DeclB",
        ("code", "other_field"),
        {"other_field": ("otherField",)},
    )
    assert build_alias_to_field((decl_a, decl_b)) == {"otherField": "other_field"}
    assert canonicalize_typed_pair(decl_a, decl_b) == (
        {"user_code", "region"},
        {"code", "other_field"},
    )

    swap_a = _make_typed_shell(
        "mod_a.SwapA",
        "SwapA",
        ("first_name", "region"),
        {"first_name": ("firstName",)},
    )
    swap_b = _make_typed_shell(
        "mod_b.SwapB",
        "SwapB",
        ("firstName", "region"),
        {"firstName": ("first_name_alt",)},
    )
    assert build_alias_to_field((swap_a, swap_b)) == {"first_name_alt": "firstName"}
    assert canonicalize_typed_pair(swap_a, swap_b) == (
        {"first_name", "region"},
        {"firstName", "region"},
    )

    same_root_conflict = match_carrier_to_typed_root(
        {"sharedName", "alpha_a", "beta_a"},
        {model_a.identifier: [model_a, model_b]},
        set(),
    )
    assert same_root_conflict is None


def test_alias_generator_end_to_end_and_ambiguous_non_merge(tmp_path: Path) -> None:
    gen_dir = _materialize_tree(
        tmp_path / "gen_case",
        {
            "schemas/order.py": """
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

class OrderRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    order_code: str
    unit_price: float
    buyer_region: str
    ship_method: str
""",
            "client/order_wire.py": """
def emit_order(code: str, price: float, region: str, method: str) -> dict[str, object]:
    payload = {
        "orderCode": code,
        "unitPrice": price,
        "buyerRegion": region,
        "shipMethod": method,
    }
    return payload

def read_order(payload: dict[str, object]) -> str:
    return (
        f"{payload['orderCode']}:{payload['unitPrice']}:"
        f"{payload['buyerRegion']}:{payload['shipMethod']}"
    )
""",
        },
    )
    facts, report = analyze_paths([gen_dir], AnalyzeOptions(min_modules=1))
    order_tf = next(
        t
        for m in facts.modules
        if m.module_id == "schemas.order"
        for t in m.types
        if t.name == "OrderRequest"
    )
    assert order_tf.fields == ("order_code", "unit_price", "buyer_region", "ship_method")
    order_concept = next(c for c in report.concepts if c.canonical_name == "OrderRequest")
    assert "PARALLEL_SHADOWS" in order_concept.pattern_tags
    assert order_concept.field_diff.shared_fields == (
        "buyer_region",
        "order_code",
        "ship_method",
        "unit_price",
    )
    assert order_concept.field_diff.shell_only_fields == {}
    assert order_concept.field_diff.rename_pairs == ()

    amb_dir = _materialize_tree(
        tmp_path / "amb_case",
        {
            "pkg_a/alpha.py": """
from pydantic import BaseModel, Field

class AlphaItem(BaseModel):
    alpha_one: str = Field(alias="wireOne")
    alpha_two: str = Field(alias="wireTwo")
    alpha_three: str = Field(alias="wireThree")
""",
            "pkg_b/beta.py": """
from pydantic import BaseModel, Field

class BetaItem(BaseModel):
    beta_one: str = Field(alias="wireOne")
    beta_two: str = Field(alias="wireTwo")
    beta_three: str = Field(alias="wireThree")
""",
        },
    )
    _, amb_report = analyze_paths([amb_dir], AnalyzeOptions(min_modules=1))
    names = {c.canonical_name for c in amb_report.concepts}
    assert {"AlphaItem", "BetaItem"} <= names
