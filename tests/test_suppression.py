"""Focused tests for inline and configured suppressions, score deductions, and reporting."""

from __future__ import annotations

import json
from pathlib import Path

from codespine import AnalyzeOptions, BundleRenderer, MarkdownRenderer, analyze_paths


def _write_tree(base: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return base


def _by_name(concepts: tuple, name: str):
    for concept in concepts:
        if concept.canonical_name == name or any(sh.name == name for sh in concept.shells):
            return concept
    raise AssertionError(f"Concept {name!r} not found in {[c.canonical_name for c in concepts]}")


def test_inline_suppression_reason_required_and_per_tag_deductions(tmp_path: Path) -> None:
    _write_tree(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/domain/__init__.py": "",
            "pkg/domain/order.py": """
from dataclasses import dataclass

@dataclass
class Order:
    order_id: str
    amount: float
    currency: str

    @classmethod
    def create(cls, order_id: str, amount: float, currency: str) -> "Order":
        return cls(order_id=order_id, amount=amount, currency=currency)

    @classmethod
    def from_dict(cls, raw: dict) -> "Order":
        return cls(**raw)

def _internal_make(order_id: str) -> Order:
    return Order.create(order_id, 1.0, "USD")

def make_sample() -> Order:
    return Order.create("sample", 2.0, "USD")
""",
            "pkg/api/__init__.py": "",
            "pkg/api/shadow.py": """
from dataclasses import dataclass
from pkg.domain.order import Order, _internal_make  # codespine: ignore[PRIVATE_BYPASS]

@dataclass
class OrderDto:  # codespine: ignore[PARALLEL_SHADOWS, BOGUS_TAG] -- Intentional API DTO boundary
    order_id: str
    amount: float
    currency: str

def use_order(raw_id: str) -> OrderDto:
    other = _internal_make(raw_id)
    return OrderDto(order_id=other.order_id, amount=other.amount, currency=other.currency)
""",
            "pkg/ingest/__init__.py": "",
            "pkg/ingest/loader.py": """
from pkg.domain.order import Order

def load_order(payload: dict) -> str:
    built = Order(**payload)  # codespine: ignore[CONSTRUCTOR_BYPASS] -- Factory tested in caller
    return built.order_id
""",
            "pkg/app.py": """
from pkg.api.shadow import use_order
from pkg.domain.order import Order, make_sample
from pkg.ingest.loader import load_order

def main() -> None:
    o1 = Order.create("a", 1.0, "USD")
    o2 = Order.create("b", 2.0, "EUR")
    _ = make_sample()
    _ = use_order(o1.order_id + o2.order_id)
    _ = load_order({"order_id": "x", "amount": 1.0, "currency": "USD"})

if __name__ == "__main__":
    main()
""",
            "pkg/infra/__init__.py": "",
            "pkg/infra/zombies.py": """
from dataclasses import dataclass

# codespine: ignore[ZOMBIE_MODEL] -- Dynamically discovered plugin schema
@dataclass
class PluginEvent:
    kind: str
    payload: str
""",
        },
    )

    _, report = analyze_paths([tmp_path], AnalyzeOptions(min_modules=1))

    # Empty reason on PRIVATE_BYPASS and unknown tag BOGUS_TAG both emit scope warnings.
    assert any("without reason" in w.lower() for w in report.scope_warnings)
    assert any("BOGUS_TAG" in w for w in report.scope_warnings)

    order = _by_name(report.concepts, "Order")
    # Order stays in concepts; PARALLEL_SHADOWS & CONSTRUCTOR_BYPASS were suppressed,
    # while un-reasoned PRIVATE_BYPASS remains active!
    assert "PARALLEL_SHADOWS" not in order.pattern_tags
    assert "CONSTRUCTOR_BYPASS" not in order.pattern_tags
    assert "PRIVATE_BYPASS" in order.pattern_tags
    assert order.friction_breakdown.split_identity == 0.0
    assert all(
        site.kind not in {"parallel_shadow", "split_identity", "constructor_bypass"}
        for site in order.friction_sites
    )
    assert any(site.kind == "private_bypass" for site in order.friction_sites)
    sup_tags = {s.tag for s in order.suppressions}
    assert sup_tags == {"PARALLEL_SHADOWS", "CONSTRUCTOR_BYPASS"}

    # PluginEvent had ZOMBIE_MODEL suppressed via decorator-adjacent line -> exits zombie zone.
    plugin = _by_name(report.concepts, "PluginEvent")
    assert plugin.zone != "zombie"
    assert "ZOMBIE_MODEL" not in plugin.pattern_tags
    assert any(s.tag == "ZOMBIE_MODEL" for s in plugin.suppressions)

    # Markdown and Bundle both render Suppressed Findings with concept, tag, reason, and source.
    md = MarkdownRenderer().render(report)
    assert "## Suppressed Findings" in md
    assert "Intentional API DTO boundary" in md
    assert "Factory tested in caller" in md

    bundle_files = BundleRenderer().render_files(report)
    index_data = json.loads(bundle_files["index.json"])
    assert index_data["health"]["suppressed_count"] >= 2
    assert any(
        item["tag"] == "PARALLEL_SHADOWS" and "Intentional API DTO boundary" in item["reason"]
        for item in index_data["suppressed_findings"]
    )


def test_config_suppress_deducts_schema_churn_cohesion_bloat_and_config_sprawl(
    tmp_path: Path,
) -> None:
    _write_tree(
        tmp_path,
        {
            ".codespine.toml": """
[[suppress]]
concept = "WideRecord*"
tags = ["SCHEMA_CHURN", "COHESION_BLOAT"]
reason = "External analytics schema matches upstream warehouse columns"

[[suppress]]
concept = "*MY_TOKEN"
tags = ["CONFIG_SPRAWL"]
reason = "Intentional multi-module env lookup during migration"

[[suppress]]
concept = "OrphanEvent"
reason = "Loaded dynamically by entry-point registry"
""",
            "pkg/__init__.py": "",
            "pkg/analytics/__init__.py": "",
            "pkg/analytics/records.py": """
from dataclasses import dataclass

@dataclass
class WideRecord:
    f1: int = 1
    f2: int = 2
    f3: int = 3
    f4: int = 4
    f5: int = 5
    f6: int = 6
    f7: int = 7
    f8: int = 8
    f9: int = 9
    f10: int = 10
    f11: int = 11
    f12: int = 12
    f13: int = 13

def slice_a(rec: WideRecord) -> int:
    return rec.f1 + rec.f2

def slice_b(rec: WideRecord) -> int:
    return rec.f8 + rec.f9

def transform(frame):
    return frame.rename(columns={"f1": "col_1"})
""",
            "pkg/worker_a/__init__.py": "",
            "pkg/worker_a/job.py": """
import os

def read_token_a() -> str:
    return os.getenv("MY_TOKEN", "")
""",
            "pkg/worker_b/__init__.py": "",
            "pkg/worker_b/job.py": """
import os

def read_token_b() -> str:
    return os.getenv("MY_TOKEN", "")
""",
            "pkg/orphan.py": """
from dataclasses import dataclass

@dataclass
class OrphanEvent:
    kind: str
""",
            "pkg/main.py": """
from pkg.analytics.records import WideRecord, slice_a, slice_b, transform
from pkg.worker_a.job import read_token_a
from pkg.worker_b.job import read_token_b

def main() -> None:
    rec = WideRecord()
    _ = slice_a(rec) + slice_b(rec)
    _ = transform(None)
    _ = read_token_a() + read_token_b()

if __name__ == "__main__":
    main()
""",
        },
    )

    # Baseline without config vs with config
    _, unsuppressed = analyze_paths([tmp_path], AnalyzeOptions(min_modules=1, no_config=True))
    _, suppressed = analyze_paths([tmp_path], AnalyzeOptions(min_modules=1))

    wide_raw = _by_name(unsuppressed.concepts, "WideRecord")
    wide_sup = _by_name(suppressed.concepts, "WideRecord")
    assert wide_sup.friction_breakdown.cohesion_bloat == 0.0
    assert wide_sup.friction_breakdown.schema_churn == 0.0
    assert "COHESION_BLOAT" not in wide_sup.pattern_tags
    assert "SCHEMA_CHURN" not in wide_sup.pattern_tags
    assert wide_sup.friction_score <= wide_raw.friction_score

    token_raw = _by_name(unsuppressed.concepts, "MY_TOKEN")
    token_sup = _by_name(suppressed.concepts, "MY_TOKEN")
    assert "CONFIG_SPRAWL" in token_raw.pattern_tags
    assert "CONFIG_SPRAWL" not in token_sup.pattern_tags
    assert token_sup.friction_breakdown.contract_leak == 0.0
    assert any(s.source == "config:*MY_TOKEN" for s in token_sup.suppressions)

    orphan_raw = _by_name(unsuppressed.concepts, "OrphanEvent")
    orphan_sup = _by_name(suppressed.concepts, "OrphanEvent")
    assert orphan_raw.zone == "zombie"
    assert orphan_sup.zone != "zombie"
    assert suppressed.health is not None
    assert suppressed.health.zombie_count == 0
    assert suppressed.health.suppressed_count >= 2


def test_inline_comment_edge_syntax_and_unknown_tag_only(tmp_path: Path) -> None:
    _write_tree(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/app.py": """
from dataclasses import dataclass

def main() -> None:
    pass

if __name__ == "__main__":
    main()
""",
            "pkg/models.py": """
from dataclasses import dataclass

@dataclass
class EmptyBracketZombie:  # codespine: ignore[] -- should warn, not wildcard suppress
    item_id: str

@dataclass
class UnknownOnlyZombie:  # codespine: ignore[NO_SUCH_TAG] -- unknown tag only
    item_id: str

@dataclass
class IgnoreHyphenZombie:  # codespine: ignore-something -- unrelated comment text
    item_id: str
""",
        },
    )

    _, report = analyze_paths([tmp_path], AnalyzeOptions(min_modules=1))
    assert any("NO_SUCH_TAG" in w for w in report.scope_warnings)
    assert any("unknown suppression tag ``" in w.lower() for w in report.scope_warnings)

    for name in ("EmptyBracketZombie", "UnknownOnlyZombie", "IgnoreHyphenZombie"):
        concept = _by_name(report.concepts, name)
        assert concept.zone == "zombie"
        assert concept.suppressions == ()
