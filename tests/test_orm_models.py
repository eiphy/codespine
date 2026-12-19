"""Focused tests for SQLAlchemy 2.0, SQLModel, and Django ORM data model recognition."""

from __future__ import annotations

import ast
from pathlib import Path

from codespine.analysis._inheritance import expand_in_repo_inheritance
from codespine.parsers._python_types import (
    extract_type_refs,
    has_data_model_marker,
    is_django_model_class,
    is_orm_model_class,
    is_sqlalchemy_declarative_base_call,
)
from codespine.parsers.python import PythonAstExtractor
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _types_by_name(facts_modules) -> dict[str, object]:
    return {tf.name: tf for mod in facts_modules for tf in mod.types}


def test_sqlalchemy_declarative_base_cross_file_and_parallel_shadow(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "db/base.py": """
from sqlalchemy.orm import DeclarativeBase, DeclarativeBaseNoMeta

class Base(DeclarativeBase):
    pass

class NoMetaBase(DeclarativeBaseNoMeta):
    pass
""",
            "db/models.py": """
from sqlalchemy.orm import Mapped, mapped_column
from db.base import Base, NoMetaBase

class AccountRow(Base):
    __tablename__ = "accounts"
    account_code: Mapped[str] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column()
    tier_label: Mapped[str] = mapped_column()
    billing_region: Mapped[str] = mapped_column()

    def format_label(self) -> str:
        return f"{self.account_code}:{self.display_name}"

class InvoiceRow(NoMetaBase):
    __tablename__ = "invoices"
    invoice_code: Mapped[str] = mapped_column(primary_key=True)
    currency_code: Mapped[str] = mapped_column()

    def summary_tag(self) -> str:
        return f"{self.invoice_code}:{self.currency_code}"
""",
            "api/dto.py": """
from pydantic import BaseModel

class AccountDto(BaseModel):
    account_code: str
    display_name: str
    tier_label: str
    billing_region: str
""",
            "service/accounts.py": """
from api.dto import AccountDto
from db.models import AccountRow

def to_dto(row: AccountRow) -> AccountDto:
    return AccountDto(
        account_code=row.account_code,
        display_name=row.display_name,
        tier_label=row.tier_label,
        billing_region=row.billing_region,
    )
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    raw_types = _types_by_name(facts.modules)
    assert raw_types["Base"].kind == "record"
    assert raw_types["Base"].role == "behavior"
    assert raw_types["Base"].fields == ()
    assert raw_types["NoMetaBase"].kind == "record"
    assert raw_types["NoMetaBase"].role == "behavior"
    assert raw_types["NoMetaBase"].fields == ()

    account_concept = next(
        c for c in report.concepts if any(sh.name == "AccountRow" for sh in c.shells)
    )
    assert "PARALLEL_SHADOWS" in account_concept.pattern_tags
    assert any(sh.name == "AccountDto" for sh in account_concept.shells)

    invoice_concept = next(
        c for c in report.concepts if any(sh.name == "InvoiceRow" for sh in c.shells)
    )
    assert invoice_concept.canonical_name == "InvoiceRow"

    all_tags_by_name = {sh.name: set(c.pattern_tags) for c in report.concepts for sh in c.shells}
    assert "ZOMBIE_MODEL" not in all_tags_by_name.get("Base", set())
    assert "ZOMBIE_MODEL" not in all_tags_by_name.get("NoMetaBase", set())


def test_sqlalchemy_declarative_base_factory_and_negative_imports(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "db/base.py": """
from sqlalchemy.orm import declarative_base
from sqlalchemy.ext.declarative import declarative_base as make_ext_base
from sqlalchemy import orm
import sqlalchemy.orm as sa_orm
from custom_lib import declarative_base as fake_base

OrmDeclBase = declarative_base()
ExtDeclBase = make_ext_base(metadata=None)
ModOrmBase = orm.declarative_base()
AliasedOrmBase = sa_orm.declarative_base()
FakeDeclBase = fake_base()
UnimportedBase = unknown_declarative_base()
""",
            "db/models.py": """
from db.base import AliasedOrmBase, ExtDeclBase, FakeDeclBase, ModOrmBase, OrmDeclBase

class UserRow(OrmDeclBase):
    user_id: str
    def label(self) -> str:
        return self.user_id

class RoleRow(ExtDeclBase):
    role_id: str
    def label(self) -> str:
        return self.role_id

class TeamRow(ModOrmBase):
    team_id: str
    def label(self) -> str:
        return self.team_id

class GroupRow(AliasedOrmBase):
    group_id: str
    def label(self) -> str:
        return self.group_id

class FakeRow(FakeDeclBase):
    item_id: str
    def label(self) -> str:
        return self.item_id
""",
            "service/use.py": """
from db.models import FakeRow, GroupRow, RoleRow, TeamRow, UserRow

def touch(a: UserRow, b: RoleRow, c: TeamRow, d: GroupRow, e: FakeRow) -> tuple:
    return (a.user_id, b.role_id, c.team_id, d.group_id, e.item_id)
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    raw_types = _types_by_name(facts.modules)
    for base_name in ("OrmDeclBase", "ExtDeclBase", "ModOrmBase", "AliasedOrmBase"):
        assert raw_types[base_name].kind == "record"
        assert raw_types[base_name].role == "behavior"
        assert raw_types[base_name].fields == ()

    assert "FakeDeclBase" not in raw_types
    assert "UnimportedBase" not in raw_types
    assert raw_types["FakeRow"].kind == "class"
    assert raw_types["FakeRow"].role == "behavior"

    concept_names = {sh.name for c in report.concepts for sh in c.shells}
    assert {"UserRow", "RoleRow", "TeamRow", "GroupRow"} <= concept_names
    assert "FakeRow" not in concept_names
    assert "OrmDeclBase" not in concept_names

    # Verify default import_map=None and non-SQLAlchemy prefix rejection directly.
    bare_call = ast.parse("declarative_base()", mode="eval").body
    assert isinstance(bare_call, ast.Call)
    assert is_sqlalchemy_declarative_base_call(bare_call) is False
    assert is_sqlalchemy_declarative_base_call(bare_call, {}) is False
    assert (
        is_sqlalchemy_declarative_base_call(
            bare_call, {"declarative_base": "sqlalchemy_utils.declarative_base"}
        )
        is False
    )
    assert (
        is_sqlalchemy_declarative_base_call(
            bare_call, {"declarative_base": "sqlalchemy.orm.declarative_base"}
        )
        is True
    )


def test_abstract_orm_bases_avoid_zombie_and_propagate_fields(tmp_path: Path) -> None:
    src = _write_tree(
        tmp_path / "src",
        {
            "db/base.py": """
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from django.db import models

class Owner:
    owner_id: str

class AuditedSqlBase(DeclarativeBase):
    __abstract__ = True
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[str] = mapped_column()
    owner: Mapped[Owner] = mapped_column()

class TypedAbstractBase(DeclarativeBase):
    __abstract__: bool = True
    id: Mapped[int] = mapped_column(primary_key=True)

class NonBoolAbstractFlag(DeclarativeBase):
    __abstract__ = 1
    code: Mapped[str] = mapped_column()

class PlainAbstract:
    __abstract__ = True
    code: str

class AuditedDjangoBase(models.Model):
    id = models.AutoField(primary_key=True)
    created_at = models.DateTimeField()
    objects = models.Manager()

    class Meta:
        abstract = True
""",
            "db/models.py": """
from sqlalchemy.orm import Mapped, mapped_column
from django.db import models
from db.base import AuditedDjangoBase, AuditedSqlBase, TypedAbstractBase

class OrderRow(AuditedSqlBase):
    __tablename__ = "orders"
    title: Mapped[str] = mapped_column()

    def format_label(self) -> str:
        return self.title

class NoteRow(TypedAbstractBase):
    __tablename__ = "notes"
    body: Mapped[str] = mapped_column()

    def format_label(self) -> str:
        return self.body

class TicketModel(AuditedDjangoBase):
    subject = models.CharField(max_length=64)

    def format_label(self) -> str:
        return self.subject
""",
        },
    )

    facts, report = analyze_paths([src], AnalyzeOptions(min_modules=1))
    assert not facts.parse_errors
    raw_types = _types_by_name(facts.modules)
    assert raw_types["AuditedSqlBase"].kind == "record"
    assert raw_types["AuditedSqlBase"].role == "behavior"
    assert raw_types["AuditedSqlBase"].fields == ("id", "created_at", "owner")
    assert raw_types["AuditedSqlBase"].field_type_refs["owner"] == ("db.base.Owner",)

    assert raw_types["TypedAbstractBase"].kind == "record"
    assert raw_types["TypedAbstractBase"].role == "behavior"
    assert raw_types["TypedAbstractBase"].fields == ("id",)

    # Non-boolean truthy literal must not trigger abstract ORM protection.
    assert raw_types["NonBoolAbstractFlag"].kind == "record"
    assert raw_types["NonBoolAbstractFlag"].role == "data"

    # Non-ORM class with __abstract__ = True is unaffected.
    assert raw_types["PlainAbstract"].kind == "class"
    assert raw_types["PlainAbstract"].role == "data"

    assert raw_types["AuditedDjangoBase"].kind == "record"
    assert raw_types["AuditedDjangoBase"].role == "behavior"
    assert raw_types["AuditedDjangoBase"].fields == ("id", "created_at")
    assert "Meta" not in raw_types

    expanded_facts, _ = expand_in_repo_inheritance(facts)
    expanded_types = _types_by_name(expanded_facts.modules)

    by_name = {c.canonical_name: c for c in report.concepts}
    assert "AuditedSqlBase" not in by_name
    assert "TypedAbstractBase" not in by_name
    assert "AuditedDjangoBase" not in by_name
    assert "OrderRow" in by_name
    assert expanded_types["OrderRow"].kind == "record"
    assert expanded_types["OrderRow"].role == "data"
    assert {"id", "created_at", "owner", "title"} <= set(expanded_types["OrderRow"].fields)
    assert expanded_types["OrderRow"].field_type_refs["owner"] == ("db.base.Owner",)
    assert "NoteRow" in by_name
    assert expanded_types["NoteRow"].kind == "record"
    assert expanded_types["NoteRow"].role == "data"
    assert {"id", "body"} <= set(expanded_types["NoteRow"].fields)
    assert "TicketModel" in by_name
    assert expanded_types["TicketModel"].kind == "record"
    assert expanded_types["TicketModel"].role == "data"
    assert {"id", "created_at", "subject"} <= set(expanded_types["TicketModel"].fields)

    all_zombies = {
        sh.name for c in report.concepts if "ZOMBIE_MODEL" in c.pattern_tags for sh in c.shells
    }
    assert not ({"AuditedSqlBase", "TypedAbstractBase", "AuditedDjangoBase"} & all_zombies)


def test_mapped_wrapper_unwrapping(tmp_path: Path) -> None:
    sample = tmp_path / "models.py"
    sample.write_text(
        """
from typing import Any
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class User:
    name: str

class OrderItem:
    sku: str

class OrderRow(Base):
    owner: Mapped[User] = mapped_column()
    items: Mapped[list[OrderItem]] = mapped_column()
    reviewer: Mapped[User | None] = mapped_column()
    backup: Mapped["User"] = mapped_column()
    code: Mapped[str] = mapped_column()
    extra: Mapped[dict[str, Any]] = mapped_column()
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.models", package_id="pkg")
    assert err is None and mod is not None
    by_name = {tf.name: tf for tf in mod.types}
    refs = by_name["OrderRow"].field_type_refs
    assert refs["owner"] == ("pkg.models.User",)
    assert refs["items"] == ("pkg.models.OrderItem",)
    assert refs["reviewer"] == ("pkg.models.User",)
    assert refs["backup"] == ("pkg.models.User",)
    assert "code" not in refs
    assert "extra" not in refs
    for ref_tuple in refs.values():
        assert all("Mapped" not in ref for ref in ref_tuple)

    generic_ann = ast.parse("Mapped[dict[str, Any]]", mode="eval").body
    g_refs, is_generic = extract_type_refs(
        generic_ann,
        import_map={"Mapped": "sqlalchemy.orm.Mapped"},
        local_types={},
        typevar_names=frozenset(),
    )
    assert g_refs == ()
    assert is_generic is True


def test_sqlmodel_table_and_non_table_models(tmp_path: Path) -> None:
    sample = tmp_path / "sub.py"
    sample.write_text(
        """
from sqlmodel import Field, SQLModel

class SubscriptionRow(SQLModel, table=True):
    sub_code: str = Field(primary_key=True)
    plan_slug: str

    def summary_tag(self) -> str:
        return f"{self.sub_code}:{self.plan_slug}"

class SubscriptionRead(SQLModel):
    sub_code: str
    plan_slug: str

    def display_label(self) -> str:
        return self.plan_slug
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.sub", package_id="pkg")
    assert err is None and mod is not None
    by_name = {tf.name: tf for tf in mod.types}
    for name in ("SubscriptionRow", "SubscriptionRead"):
        assert by_name[name].kind == "record"
        assert by_name[name].role == "data"


def test_django_models_objects_and_nested_meta_config_filtering(tmp_path: Path) -> None:
    sample = tmp_path / "django_models.py"
    sample.write_text(
        """
from django.db import models
from django.db.models import Model
from django.db.models.base import Model as BaseDjModel
from django.contrib.gis.db import models as gis_models
from pydantic import BaseModel

class OrderManager(models.Manager):
    pass

class Order(models.Model):
    order_id = models.CharField(max_length=64)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    objects = models.Manager()

    class Meta:
        db_table = "orders"
        ordering = ["order_id"]

    def format_label(self) -> str:
        return str(self.order_id)

class TypedOrder(Model):
    order_id = models.CharField(max_length=64)
    objects: OrderManager = OrderManager()

    def build_helper(self) -> None:
        class Config:
            timeout: int
        _ = Config

class BaseOrder(BaseDjModel):
    code = models.CharField(max_length=16)
    objects: models.Manager["BaseOrder"]

class Place(gis_models.Model):
    slug = gis_models.CharField(max_length=32)
    objects = CustomPlaceManager()

class CustomChild(Order):
    note = models.CharField(max_length=32)
    objects: OrderManager = OrderManager()

class WireDto(BaseModel):
    order_id: str

    class Config:
        from_attributes = True

class PlainBag:
    objects: list[str] = []
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="app.models", package_id="app")
    assert err is None and mod is not None
    by_name = {tf.name: tf for tf in mod.types}

    for name in ("Order", "TypedOrder", "BaseOrder", "Place"):
        assert by_name[name].kind == "record"
        assert by_name[name].role == "data"
        assert "objects" not in by_name[name].fields
        assert "objects" not in by_name[name].field_type_refs

    assert "objects" not in by_name["CustomChild"].fields
    assert "objects" not in by_name["CustomChild"].field_type_refs
    assert "objects" in by_name["PlainBag"].fields

    assert "Meta" not in by_name
    assert all(tf.name != "Meta" for tf in mod.types)
    assert all(tf.qualified_name != "app.models.WireDto.Config" for tf in mod.types)
    # Local class Config inside a method body must not be dropped as a nested model Config.
    assert "Config" in by_name
    assert by_name["Config"].qualified_name == "app.models.TypedOrder.build_helper.Config"


def test_sqlalchemy_internal_attrs_filtered_only_on_direct_base(tmp_path: Path) -> None:
    sample = tmp_path / "sa_attrs.py"
    sample.write_text(
        """
from sqlalchemy import Column, MetaData, String
from sqlalchemy.orm import DeclarativeBase, registry

class CustomBase(DeclarativeBase):
    metadata = MetaData()
    registry = registry()

class DocRow(CustomBase):
    metadata: dict[str, str] = {}
    registry: str = "main"

class LegacyRow(CustomBase):
    metadata = Column(String)
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.sa", package_id="pkg")
    assert err is None and mod is not None
    by_name = {tf.name: tf for tf in mod.types}
    assert by_name["CustomBase"].kind == "record"
    assert by_name["CustomBase"].role == "behavior"
    assert by_name["CustomBase"].fields == ()
    assert by_name["DocRow"].fields == ("metadata", "registry")
    assert by_name["LegacyRow"].fields == ("metadata",)


def test_negative_bare_and_non_django_model_base(tmp_path: Path) -> None:
    sample = tmp_path / "non_orm.py"
    sample.write_text(
        """
from mylib import Model as OtherModel
from mylib import models as other_models

class BareChild(Model):
    name: str
    def run(self) -> str:
        return self.name

class OtherChild(OtherModel):
    name: str
    def run(self) -> str:
        return self.name

class OtherModChild(other_models.Model):
    name: str
    def run(self) -> str:
        return self.name
""",
        encoding="utf-8",
    )

    mod, err = PythonAstExtractor().extract_file(sample, module_id="pkg.non_orm", package_id="pkg")
    assert err is None and mod is not None
    by_name = {tf.name: tf for tf in mod.types}
    for name in ("BareChild", "OtherChild", "OtherModChild"):
        assert by_name[name].kind == "class"
        assert by_name[name].role == "behavior"

    tree = ast.parse(sample.read_text(encoding="utf-8"))
    bare_cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BareChild")
    assert has_data_model_marker(bare_cls) is False
    assert is_orm_model_class(bare_cls) is False
    assert is_django_model_class(bare_cls) is False
