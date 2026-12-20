"""Focused tests for Protocol structural inversion and union-typed shell-flow bridging."""

from __future__ import annotations

from pathlib import Path

from codespine.analysis._aliases import build_alias_to_field
from codespine.analysis._models import ClusterShell, ConceptCluster
from codespine.analysis._protocol_flow import (
    collect_protocol_bridge_edges,
    expand_multi_shell_sources,
)
from codespine.ir.facts import (
    CallBinding,
    CodeFacts,
    FieldMapFact,
    FunctionFact,
    ModuleFacts,
    TypeFact,
)
from codespine.ir.report import AnalysisReport, DataConcept
from codespine.pipeline import AnalyzeOptions, analyze_paths


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.lstrip("\n"), encoding="utf-8")
    return root


def _concept_by_shell(report: AnalysisReport, name: str) -> DataConcept:
    for concept in report.concepts:
        if any(sh.name == name for sh in concept.shells):
            return concept
    names = [c.canonical_name for c in report.concepts]
    raise AssertionError(f"Concept with shell {name!r} not found in {names}")


_BASE_UPSTREAM: dict[str, str] = {
    "ops/collector/__init__.py": "from ops.collector.poller import ProbeSample\n",
    "ops/collector/poller.py": """
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class ProbeSample:
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def emit_sample() -> ProbeSample:
    return ProbeSample(node_id="n1", cpu_pct=12.0, mem_pct=34.0, reachable=True)
""",
    "ops/storage/__init__.py": "from ops.storage._store import NodeHealthRow\n",
    "ops/storage/_store.py": """
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class NodeHealthRow:
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def read_rows(rows: tuple[NodeHealthRow, ...]) -> list[str]:
    return [r.node_id for r in rows]
""",
    "ops/dashboard/view.py": """
from ops.collector import ProbeSample
from ops.storage import NodeHealthRow

def show_sample(s: ProbeSample) -> str:
    return f"{s.node_id}:{s.cpu_pct}"

def show_row(r: NodeHealthRow) -> str:
    return f"{r.node_id}:{r.mem_pct}:{r.reachable}"
""",
    "ops/cli/main.py": """
from ops.collector.poller import emit_sample
from ops.dashboard.view import show_sample

def main() -> str:
    return show_sample(emit_sample())

if __name__ == "__main__":
    _ = main()
""",
}


def test_property_protocol_generator_keyword_bridges_unidirectional(tmp_path: Path) -> None:
    root = _write_tree(
        tmp_path / "proto_prop",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from typing import Protocol
from ops.storage._store import NodeHealthRow, read_rows

class SampleProtocol(Protocol):
    @property
    def node_id(self) -> str: ...
    @property
    def cpu_pct(self) -> float: ...
    @property
    def mem_pct(self) -> float: ...
    @property
    def reachable(self) -> bool: ...

def record_snapshot(samples: tuple[SampleProtocol, ...]) -> int:
    rows = tuple(
        NodeHealthRow(
            node_id=s.node_id,
            cpu_pct=s.cpu_pct,
            mem_pct=s.mem_pct,
            reachable=s.reachable,
        )
        for s in samples
    )
    return len(read_rows(rows))
""",
        },
    )
    _, report = analyze_paths([root], AnalyzeOptions(min_modules=1))
    concept = _concept_by_shell(report, "NodeHealthRow")
    assert {sh.name for sh in concept.shells} == {"ProbeSample", "NodeHealthRow"}
    assert concept.shell_flow_pattern == "unidirectional"
    assert len(concept.shell_flows) == 1
    flow = concept.shell_flows[0]
    assert flow.source_shell == "ops.collector.poller.ProbeSample"
    assert flow.target_shell == "ops.storage._store.NodeHealthRow"
    assert flow.direction == "unidirectional"
    assert "ops.storage.writer.record_snapshot" in flow.via_symbols
    assert concept.friction_breakdown.split_identity == 12.0
    assert report.health is not None
    assert report.health.hotspot_count == 0


def test_annotated_protocol_with_upstream_superset_and_sequence_loop(tmp_path: Path) -> None:
    files = {
        **_BASE_UPSTREAM,
        "ops/collector/poller.py": """
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class ProbeSample:
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool
    collected_host: str

def emit_sample() -> ProbeSample:
    return ProbeSample(
        node_id="n1",
        cpu_pct=12.0,
        mem_pct=34.0,
        reachable=True,
        collected_host="h1",
    )
""",
        "ops/storage/writer.py": """
from collections.abc import Sequence
from ops.storage._store import NodeHealthRow, read_rows
from typing import Protocol

class SampleProtocol(Protocol):
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def record_batch(samples: Sequence[SampleProtocol]) -> int:
    rows: list[NodeHealthRow] = []
    for s in samples:
        rows.append(
            NodeHealthRow(
                node_id=s.node_id,
                cpu_pct=s.cpu_pct,
                mem_pct=s.mem_pct,
                reachable=s.reachable,
            )
        )
    return len(read_rows(tuple(rows)))
""",
    }
    _, report = analyze_paths([_write_tree(tmp_path / "proto_super", files)], AnalyzeOptions())
    concept = _concept_by_shell(report, "ProbeSample")
    assert concept.shell_flow_pattern == "unidirectional"
    assert concept.shell_flows[0].source_shell == "ops.collector.poller.ProbeSample"
    assert concept.shell_flows[0].target_shell == "ops.storage._store.NodeHealthRow"
    assert concept.friction_breakdown.split_identity == 12.0


def test_protocol_positional_attribute_construction_bridges(tmp_path: Path) -> None:
    files = {
        **_BASE_UPSTREAM,
        "ops/storage/writer.py": """
from collections.abc import Sequence
from typing import Protocol
from ops.storage._store import NodeHealthRow, read_rows

class SampleProtocol(Protocol):
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def record_positional(samples: Sequence[SampleProtocol]) -> int:
    rows = tuple(
        NodeHealthRow(s.node_id, s.cpu_pct, s.mem_pct, s.reachable)
        for s in samples
    )
    return len(read_rows(rows))
""",
    }
    _, report = analyze_paths([_write_tree(tmp_path / "proto_pos", files)], AnalyzeOptions())
    concept = _concept_by_shell(report, "NodeHealthRow")
    assert concept.shell_flow_pattern == "unidirectional"
    assert "ops.storage.writer.record_positional" in concept.shell_flows[0].via_symbols
    assert concept.friction_breakdown.split_identity == 12.0


def test_union_parameters_bridge_and_preserve_lookup_and_narrowing_guards(
    tmp_path: Path,
) -> None:
    # 4a. Sequence[ProbeSample | NodeHealthRow] returning int (keyword + positional)
    seq_kw_dir = _write_tree(
        tmp_path / "union_seq_kw",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from collections.abc import Sequence
from ops.collector import ProbeSample
from ops.storage._store import NodeHealthRow, read_rows

def record_union(samples: Sequence[ProbeSample | NodeHealthRow]) -> int:
    rows = tuple(
        NodeHealthRow(
            node_id=s.node_id,
            cpu_pct=s.cpu_pct,
            mem_pct=s.mem_pct,
            reachable=s.reachable,
        )
        for s in samples
    )
    return len(read_rows(rows))
""",
        },
    )
    _, rep_seq_kw = analyze_paths([seq_kw_dir], AnalyzeOptions())
    c_seq_kw = _concept_by_shell(rep_seq_kw, "NodeHealthRow")
    assert c_seq_kw.shell_flow_pattern == "unidirectional"
    assert c_seq_kw.friction_breakdown.split_identity == 12.0

    # 4b. Non-explicit prefix `normalize_row(x: ProbeSample | NodeHealthRow) -> NodeHealthRow`
    norm_dir = _write_tree(
        tmp_path / "union_norm",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from ops.collector import ProbeSample
from ops.storage._store import NodeHealthRow

def normalize_row(x: ProbeSample | NodeHealthRow) -> NodeHealthRow:
    if isinstance(x, NodeHealthRow):
        return x
    return NodeHealthRow(x.node_id, x.cpu_pct, x.mem_pct, x.reachable)
""",
        },
    )
    _, rep_norm = analyze_paths([norm_dir], AnalyzeOptions())
    c_norm = _concept_by_shell(rep_norm, "NodeHealthRow")
    assert c_norm.shell_flow_pattern == "unidirectional"
    assert "ops.storage.writer.normalize_row" in c_norm.shell_flows[0].via_symbols

    # 4c. Explicit `to_row(x: ProbeSample | NodeHealthRow) -> NodeHealthRow`
    to_dir = _write_tree(
        tmp_path / "union_to",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from ops.collector import ProbeSample
from ops.storage._store import NodeHealthRow

def to_row(x: ProbeSample | NodeHealthRow) -> NodeHealthRow:
    if isinstance(x, NodeHealthRow):
        return x
    return NodeHealthRow(x.node_id, x.cpu_pct, x.mem_pct, x.reachable)
""",
        },
    )
    _, rep_to = analyze_paths([to_dir], AnalyzeOptions())
    assert _concept_by_shell(rep_to, "NodeHealthRow").shell_flow_pattern == "unidirectional"

    # 4d. Mapping lookup `primary_row_for_view(view: A, rows_by_seq: Mapping[int, B]) -> B`
    #     must stay protected by `is_lookup` and emit no conversion edge A -> B.
    lookup_dir = _write_tree(
        tmp_path / "union_lookup_guard",
        {
            "ledger/events.py": """
from dataclasses import dataclass

@dataclass(frozen=True)
class EventRow:
    seq_no: int
    event_key: str
    window_start: str
    window_end: str
    observed_at: str
    account_ref: str
""",
            "ledger/views.py": """
from collections.abc import Mapping
from dataclasses import dataclass
from ledger.events import EventRow

@dataclass(frozen=True)
class TransferView:
    transfer_id: str
    window_start: str
    window_end: str
    observed_at: str
    from_acct: str
    to_acct: str
    source_rows: tuple[int, ...]

def primary_row_for_view(view: TransferView, rows_by_seq: Mapping[int, EventRow]) -> EventRow:
    return rows_by_seq[view.source_rows[0]]
""",
        },
    )
    _, rep_lookup = analyze_paths([lookup_dir], AnalyzeOptions(min_modules=1))
    ev_c = _concept_by_shell(rep_lookup, "EventRow")
    view_c = _concept_by_shell(rep_lookup, "TransferView")
    assert ev_c.relations == ()
    assert view_c.relations == ()

    # 4e. Pure isinstance narrowing calling a non-constructor helper must NOT create A -> B.
    narrow_dir = _write_tree(
        tmp_path / "union_narrow_guard",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from ops.collector import ProbeSample
from ops.storage._store import NodeHealthRow

def _persist_row(row: NodeHealthRow) -> int:
    return 1 if row.reachable else 0

def dispatch_item(x: ProbeSample | NodeHealthRow) -> int:
    if isinstance(x, NodeHealthRow):
        return _persist_row(x)
    return 0
""",
        },
    )
    _, rep_narrow = analyze_paths([narrow_dir], AnalyzeOptions())
    c_narrow = _concept_by_shell(rep_narrow, "NodeHealthRow")
    assert c_narrow.shell_flow_pattern == "disconnected"
    assert c_narrow.shell_flows == ()

    # 4f. Cross-function CallBinding propagation of union-typed params into untyped helper
    helper_dir = _write_tree(
        tmp_path / "union_call_prop",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from collections.abc import Sequence
from ops.collector import ProbeSample
from ops.storage._store import NodeHealthRow, read_rows

def _build_rows(items):
    return tuple(
        NodeHealthRow(s.node_id, s.cpu_pct, s.mem_pct, s.reachable)
        for s in items
    )

def record_via_helper(samples: Sequence[ProbeSample | NodeHealthRow | None]) -> int:
    return len(read_rows(_build_rows(samples)))
""",
        },
    )
    _, rep_helper = analyze_paths([helper_dir], AnalyzeOptions())
    c_helper = _concept_by_shell(rep_helper, "NodeHealthRow")
    assert c_helper.shell_flow_pattern == "unidirectional"
    assert "ops.storage.writer._build_rows" in c_helper.shell_flows[0].via_symbols
    assert c_helper.friction_breakdown.split_identity == 12.0


def test_protocol_guardrails_reject_trivial_partial_and_unmapped_duplicates(
    tmp_path: Path,
) -> None:
    # 5a. Single-field generic protocol `HasId`
    has_id_dir = _write_tree(
        tmp_path / "guard_has_id",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from typing import Protocol
from ops.storage._store import NodeHealthRow, read_rows

class HasId(Protocol):
    node_id: str

def record_ids(items: tuple[HasId, ...]) -> int:
    rows = tuple(
        NodeHealthRow(node_id=s.node_id, cpu_pct=0.0, mem_pct=0.0, reachable=True)
        for s in items
    )
    return len(read_rows(rows))
""",
        },
    )
    _, rep_has_id = analyze_paths([has_id_dir], AnalyzeOptions())
    c_has_id = _concept_by_shell(rep_has_id, "NodeHealthRow")
    assert c_has_id.shell_flow_pattern == "disconnected"
    assert "PARALLEL_SHADOWS" in c_has_id.pattern_tags
    assert c_has_id.friction_breakdown.split_identity == 24.0

    # 5b. Four-field protocol but only 1/4 (< 50%) shared fields copied
    partial_dir = _write_tree(
        tmp_path / "guard_partial",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from typing import Protocol
from ops.storage._store import NodeHealthRow, read_rows

class SampleProtocol(Protocol):
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def record_partial(items: tuple[SampleProtocol, ...]) -> int:
    rows = tuple(
        NodeHealthRow(node_id=s.node_id, cpu_pct=0.0, mem_pct=0.0, reachable=True)
        for s in items
    )
    return len(read_rows(rows))
""",
        },
    )
    _, rep_partial = analyze_paths([partial_dir], AnalyzeOptions())
    c_partial = _concept_by_shell(rep_partial, "NodeHealthRow")
    assert c_partial.shell_flow_pattern == "disconnected"
    assert "PARALLEL_SHADOWS" in c_partial.pattern_tags
    assert c_partial.friction_breakdown.split_identity == 24.0

    # 6. Protocol defined, but no function maps protocol fields into NodeHealthRow
    unused_dir = _write_tree(
        tmp_path / "guard_unused",
        {
            **_BASE_UPSTREAM,
            "ops/storage/writer.py": """
from typing import Protocol
from ops.storage._store import NodeHealthRow, read_rows

class SampleProtocol(Protocol):
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def summarize_protocol(items: tuple[SampleProtocol, ...]) -> str:
    return ",".join(s.node_id for s in items)

def record_static() -> int:
    row = NodeHealthRow(node_id="n0", cpu_pct=0.0, mem_pct=0.0, reachable=False)
    return len(read_rows((row,)))
""",
        },
    )
    _, rep_unused = analyze_paths([unused_dir], AnalyzeOptions())
    c_unused = _concept_by_shell(rep_unused, "NodeHealthRow")
    assert c_unused.shell_flow_pattern == "disconnected"
    assert "PARALLEL_SHADOWS" in c_unused.pattern_tags
    assert c_unused.friction_breakdown.split_identity == 24.0
    assert rep_unused.health is not None
    assert rep_unused.health.hotspot_count == 1
    assert rep_has_id.health is not None
    assert rep_has_id.health.hotspot_count == 1
    assert rep_partial.health is not None
    assert rep_partial.health.hotspot_count == 1


def test_protocol_helper_unit_guards_enum_and_test_module_skip() -> None:
    assert expand_multi_shell_sources(
        "m.f",
        "x",
        single_shell="m.A",
        var_to_shells={("m.f", "x"): frozenset({"m.B", "m.A"})},
    ) == ("m.A", "m.B")
    assert expand_multi_shell_sources("m.f", "x", single_shell="m.A", var_to_shells={}) == ("m.A",)
    assert expand_multi_shell_sources("m.f", "x", single_shell=None, var_to_shells={}) == ()

    fields = ("node_id", "cpu_pct", "mem_pct", "reachable")
    src_tf = TypeFact("a.Src", "Src", "record", fields, False, 1, role="data")
    dst_tf = TypeFact("b.Dst", "Dst", "record", fields, False, 1, role="data")
    enum_tf = TypeFact("c.SampleEnum", "SampleEnum", "class", fields, False, 1, role="interface")
    proto_tf = TypeFact("c.SampleProto", "SampleProto", "interface", fields, False, 1, "interface")

    src_sh = ClusterShell(
        "typed", "a.Src", "Src", "record", "a", "a", "a", "a", "a.py", 1, fields, src_tf
    )
    dst_sh = ClusterShell(
        "typed", "b.Dst", "Dst", "record", "b", "b", "b", "b", "b.py", 1, fields, dst_tf
    )
    cluster = ConceptCluster("typed:a.Src", "Src", "typed", (src_sh, dst_sh))
    assert build_alias_to_field(cluster.shells) == {}

    enum_fn = FunctionFact(
        qualified_name="c.from_enum",
        name="from_enum",
        line=10,
        is_constructor_for=None,
        params=(),
        return_type_refs=("b.Dst",),
        assignments=(),
        calls=(CallBinding("b.Dst", "e.node_id", None, 0, None, 11),),
        field_mappings=(
            FieldMapFact("e", "node_id", "b.Dst", "node_id", 11),
            FieldMapFact("e", "cpu_pct", "b.Dst", "cpu_pct", 11),
        ),
    )
    test_fn = FunctionFact(
        qualified_name="tests.test_bridge.make_dst",
        name="make_dst",
        line=10,
        is_constructor_for=None,
        params=(),
        return_type_refs=("b.Dst",),
        assignments=(),
        calls=(),
        field_mappings=(
            FieldMapFact("p", "node_id", "b.Dst", "node_id", 11),
            FieldMapFact("p", "cpu_pct", "b.Dst", "cpu_pct", 11),
        ),
    )
    extra_attr_fn = FunctionFact(
        qualified_name="c.from_extra",
        name="from_extra",
        line=20,
        is_constructor_for=None,
        params=(),
        return_type_refs=("b.Dst",),
        assignments=(),
        calls=(),
        field_mappings=(
            FieldMapFact("p", "node_id", "b.Dst", "node_id", 21),
            FieldMapFact("p", "cpu_pct", "b.Dst", "cpu_pct", 21),
            FieldMapFact("p", "not_on_proto", "b.Dst", "mem_pct", 21),
        ),
    )

    valid_fn = FunctionFact(
        qualified_name="c.from_valid",
        name="from_valid",
        line=30,
        is_constructor_for=None,
        params=(),
        return_type_refs=("b.Dst",),
        assignments=(),
        calls=(
            CallBinding("b.Dst", "p.node_id", None, 0, None, 31),
            CallBinding("b.Dst", "p.cpu_pct", None, 1, None, 31),
        ),
        field_mappings=(FieldMapFact("p", "mem_pct", "b.Dst", "mem_pct", 31),),
    )

    mod_a = ModuleFacts("a", "a", "a.py", "python", types=(src_tf,))
    mod_b = ModuleFacts("b", "b", "b.py", "python", types=(dst_tf,))
    mod_c = ModuleFacts(
        "c",
        "c",
        "c.py",
        "python",
        types=(enum_tf, proto_tf),
        functions=(enum_fn, extra_attr_fn, valid_fn),
    )
    mod_t = ModuleFacts(
        "tests.test_bridge", "tests", "tests/test_bridge.py", "python", functions=(test_fn,)
    )
    facts = CodeFacts("4", ("python",), (".",), (mod_a, mod_b, mod_c, mod_t))

    edges = collect_protocol_bridge_edges(
        facts,
        (cluster,),
        by_qname={"a.Src": src_sh, "b.Dst": dst_sh},
        by_name={"Src": (src_sh,), "Dst": (dst_sh,)},
        var_to_type={
            ("c.from_enum", "e"): "c.SampleEnum",
            ("tests.test_bridge.make_dst", "p"): "c.SampleProto",
            ("c.from_extra", "p"): "c.SampleProto",
            ("c.from_valid", "p"): "c.SampleProto",
        },
        holder_by_qname={
            "a.Src": (mod_a, src_tf),
            "b.Dst": (mod_b, dst_tf),
            "c.SampleEnum": (mod_c, enum_tf),
            "c.SampleProto": (mod_c, proto_tf),
        },
    )
    assert edges == {("a.Src", "b.Dst"): {"c.from_valid"}}


def test_protocol_alias_normalization_and_mixed_args(tmp_path: Path) -> None:
    files = {
        "svc/models.py": """
from pydantic import BaseModel, Field

class UpstreamSample(BaseModel):
    node_id: str = Field(alias="nodeId")
    cpu_pct: float = Field(alias="cpuPct")
    mem_pct: float = Field(alias="memPct")
    reachable: bool
""",
        "svc/store.py": """
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class StoredSample:
    nodeId: str
    cpuPct: float
    memPct: float
    reachable: bool
""",
        "svc/writer.py": """
from typing import Protocol
from svc.store import StoredSample

class SampleProtocol(Protocol):
    node_id: str
    cpu_pct: float
    mem_pct: float
    reachable: bool

def store_sample(s: SampleProtocol) -> StoredSample:
    return StoredSample(s.node_id, s.cpu_pct, memPct=s.mem_pct, reachable=s.reachable)
""",
    }
    _, report = analyze_paths([_write_tree(tmp_path / "proto_alias", files)], AnalyzeOptions())
    concept = _concept_by_shell(report, "StoredSample")
    assert {sh.name for sh in concept.shells} == {"UpstreamSample", "StoredSample"}
    assert concept.shell_flow_pattern == "unidirectional"
    assert concept.shell_flows[0].source_shell == "svc.models.UpstreamSample"
    assert concept.shell_flows[0].target_shell == "svc.store.StoredSample"
    assert "svc.writer.store_sample" in concept.shell_flows[0].via_symbols


def test_heterogeneous_union_field_map_skips_shells_missing_src_field() -> None:
    from codespine.analysis._carrier_flow import collect_intra_shell_edges

    fields_ab = ("node_id", "cpu_pct", "mem_pct", "reachable")
    fields_c = ("cpu_pct", "mem_pct", "reachable", "extra_tag")
    tf_a = TypeFact("a.A", "A", "record", fields_ab, False, 1, role="data")
    tf_b = TypeFact("b.B", "B", "record", fields_ab, False, 1, role="data")
    tf_c = TypeFact("c.C", "C", "record", fields_c, False, 1, role="data")
    sh_a = ClusterShell(
        "typed", "a.A", "A", "record", "a", "a", "a", "a", "a.py", 1, fields_ab, tf_a
    )
    sh_b = ClusterShell(
        "typed", "b.B", "B", "record", "b", "b", "b", "b", "b.py", 1, fields_ab, tf_b
    )
    sh_c = ClusterShell(
        "typed", "c.C", "C", "record", "c", "c", "c", "c", "c.py", 1, fields_c, tf_c
    )
    fn = FunctionFact(
        qualified_name="m.build",
        name="build",
        line=1,
        is_constructor_for=None,
        params=(),
        return_type_refs=("b.B",),
        assignments=(),
        calls=(),
        field_mappings=(FieldMapFact("x", "node_id", "b.B", "node_id", 2),),
    )
    mod_a = ModuleFacts("a", "a", "a.py", "python", types=(tf_a,))
    mod_b = ModuleFacts("b", "b", "b.py", "python", types=(tf_b,))
    mod_c = ModuleFacts("c", "c", "c.py", "python", types=(tf_c,))
    mod_m = ModuleFacts("m", "m", "m.py", "python", functions=(fn,))
    facts = CodeFacts("4", ("python",), (".",), (mod_a, mod_b, mod_c, mod_m))
    edges = collect_intra_shell_edges(
        facts,
        by_qname={"a.A": sh_a, "b.B": sh_b, "c.C": sh_c},
        by_name={"A": [sh_a], "B": [sh_b], "C": [sh_c]},
        var_to_shell={},
        var_to_shells={("m.build", "x"): frozenset({"a.A", "b.B", "c.C"})},
        fn_by_qname={"m.build": (mod_m, fn)},
        fn_by_name={"build": [(mod_m, fn)]},
        hub_barriers=set(),
    )
    assert edges == {("a.A", "b.B"): {"m.build"}}
