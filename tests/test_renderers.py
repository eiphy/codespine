"""Focused tests for HTML, Markdown, and JSON renderers (v4 workbench)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from codespine.ir.boundary import ConfigIngressSummary, EntrypointSummary
from codespine.ir.facts import ParseError
from codespine.ir.hygiene import (
    CloneGroup,
    CloneSite,
    HygieneReport,
    OversizedFunction,
    compute_hygiene_summary,
)
from codespine.ir.report import (
    REPORT_SCHEMA_VERSION,
    AnalysisReport,
    ConceptRelation,
    ConceptShell,
    ConceptZone,
    DataConcept,
    FieldDiff,
    FrictionBreakdown,
    FrictionSite,
    ReportSummary,
    ScanStats,
    ShellFlow,
    SpineMetrics,
)
from codespine.renderers import HtmlRenderer, JsonRenderer, MarkdownRenderer


def _sample_report() -> AnalysisReport:
    hotspot = DataConcept(
        concept_id="typed:pkg.order.Order<script>alert(1)</script>",
        canonical_name="Order<script>alert(1)</script>",
        primary_kind="typed",
        spine_score=88.5,
        spine_metrics=SpineMetrics(2, 4, 4, 9, 14, 18, 3, 11, entrypoint_reach=1),
        friction_score=55.0,
        friction_breakdown=FrictionBreakdown(
            split_identity=25.0,
            contract_leak=30.0,
            schema_churn=0.0,
            cohesion_bloat=0.0,
            alias_entropy=1.49,
        ),
        zone="refactor_hotspot",
        pattern_tags=("PARALLEL_SHADOWS", "PRIVATE_BYPASS", "CONSTRUCTOR_BYPASS"),
        aliases={"order": 5, "ord_dto": 3, "payload": 2},
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.order.Order",
                name="Order",
                detail_kind="record",
                module_id="pkg.order",
                file_path="src/pkg/order.py",
                line=12,
                fields=("id", "symbol", "qty"),
                module_reach=9,
                ref_count=14,
                modules=("pkg.order",),
            ),
            ConceptShell(
                shell_kind="carrier",
                identifier="carrier:pkg.dto.build::raw_order",
                name="build",
                detail_kind="mapping",
                module_id="pkg.dto",
                file_path="src/pkg/dto.py",
                line=20,
                fields=("id", "symbol", "quantity"),
                module_reach=2,
                ref_count=3,
                modules=("pkg.dto",),
            ),
        ),
        relations=(
            ConceptRelation(
                target_concept_id="typed:pkg.balance.Balance",
                target_name="Balance",
                kind="layered_projection",
                direction="outbound",
                via_symbol="pkg.order.to_balance",
            ),
        ),
        field_diff=FieldDiff(
            shared_fields=("id", "symbol"),
            shell_only_fields={
                "pkg.order.Order": ("qty",),
                "carrier:pkg.dto.build::raw_order": ("quantity",),
            },
            rename_pairs=(),
        ),
        producers=("pkg.order.build",),
        consumers=("pkg.exec.submit",),
        friction_sites=(
            FrictionSite(
                file_path="src/pkg/exec.py",
                line=42,
                symbol="_helper",
                kind="private_bypass",
                detail="Imports </script><img onerror=alert(1)> private symbol",
            ),
        ),
        reachable_entrypoints=("main_guard:pkg.cli",),
        shell_flow_pattern="unidirectional",
        shell_flows=(
            ShellFlow(
                source_shell="carrier:pkg.dto.build::raw_order",
                target_shell="pkg.order.Order",
                direction="unidirectional",
                via_symbols=("pkg.dto.to_order",),
            ),
        ),
    )
    extra_hotspots = tuple(
        DataConcept(
            concept_id=f"typed:pkg.m{i}.Model{i}",
            canonical_name=f"Model{i}",
            primary_kind="typed",
            spine_score=70.0 - i,
            spine_metrics=SpineMetrics(1, 2, 2, 4, 5, 6, 1, 3),
            friction_score=37.0,
            friction_breakdown=FrictionBreakdown(24.0, 0.0, 0.0, 13.0, 1.52),
            zone="refactor_hotspot",
            pattern_tags=("PARALLEL_SHADOWS", "COHESION_BLOAT"),
            aliases={f"m{i}": 2, f"item{i}": 2, f"obj{i}": 1},
            shells=(),
            relations=(),
            field_diff=FieldDiff(("a", "b", "c"), {}, ()),
            producers=(),
            consumers=(),
            friction_sites=(
                FrictionSite(
                    f"src/m{i}.py", 10 + i, f"Model{i}", "cohesion_bloat", "Low cohesion slice"
                ),
            ),
        )
        for i in range(1, 10)
    )
    healthy = DataConcept(
        concept_id="typed:pkg.balance.Balance",
        canonical_name="Balance",
        primary_kind="typed",
        spine_score=82.0,
        spine_metrics=SpineMetrics(2, 3, 3, 6, 8, 9, 2, 6),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0, 0.0, 1.8),
        zone="healthy_spine",
        pattern_tags=("HEALTHY_SPINE",),
        aliases={"balance": 8, "bal": 4, "ledger_bal": 2},
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.balance.Balance",
                name="Balance",
                detail_kind="record",
                module_id="pkg.balance",
                file_path="src/pkg/balance.py",
                line=7,
                fields=("ccy", "amt"),
            ),
        ),
        relations=(
            ConceptRelation(
                target_concept_id="typed:pkg.order.Order<script>alert(1)</script>",
                target_name="Order<script>alert(1)</script>",
                kind="layered_projection",
                direction="inbound",
                via_symbol="pkg.order.to_balance",
            ),
        ),
        field_diff=FieldDiff(("ccy", "amt"), {}, ()),
        producers=("pkg.balance.load",),
        consumers=("pkg.ledger.post",),
        friction_sites=(),
    )
    local_friction = DataConcept(
        concept_id="carrier:pkg.etl.rows",
        canonical_name="carrier[a, b, c]",
        primary_kind="carrier",
        spine_score=28.0,
        spine_metrics=SpineMetrics(1, 1, 1, 2, 2, 2, 1, 2),
        friction_score=20.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 20.0, 0.0, 0.5),
        zone="local_friction",
        pattern_tags=("SCHEMA_CHURN",),
        aliases={"row": 3},
        shells=(),
        relations=(),
        field_diff=FieldDiff(("a", "b"), {}, (("c", "c_new"),)),
        producers=(),
        consumers=(),
        friction_sites=(
            FrictionSite("src/etl.py", 18, "row", "schema_churn", "Renamed `c` -> `c_new`"),
        ),
    )
    normal = DataConcept(
        concept_id="typed:pkg.misc.SmallItem",
        canonical_name="SmallItem",
        primary_kind="typed",
        spine_score=20.0,
        spine_metrics=SpineMetrics(1, 1, 1, 2, 2, 1, 1, 1),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0, 0.0, 0.0),
        zone="normal",
        pattern_tags=(),
        aliases={"item": 2},
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.misc.SmallItem",
                name="SmallItem",
                detail_kind="record",
                module_id="pkg.misc",
                file_path="src/pkg/misc.py",
                line=4,
                fields=("code",),
            ),
        ),
        relations=(),
        field_diff=FieldDiff(("code",), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )
    zombie = DataConcept(
        concept_id="typed:pkg.old.DeadModel",
        canonical_name="DeadModel",
        primary_kind="typed",
        spine_score=0.0,
        spine_metrics=SpineMetrics(1, 1, 1, 1, 0, 0, 1, 0),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0, 0.0, 0.0),
        zone="zombie",
        pattern_tags=("ZOMBIE_MODEL",),
        aliases={},
        shells=(
            ConceptShell(
                shell_kind="typed",
                identifier="pkg.old.DeadModel",
                name="DeadModel",
                detail_kind="record",
                module_id="pkg.old",
                file_path="src/pkg/old.py",
                line=5,
                fields=("x",),
            ),
        ),
        relations=(),
        field_diff=FieldDiff(("x",), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )
    concepts = (hotspot, *extra_hotspots, healthy, local_friction, normal, zombie)
    entrypoints = (
        EntrypointSummary(
            entrypoint_id="main_guard:pkg.cli",
            name="pkg.cli<script>alert(1)</script>",
            kind="main_guard",
            module_id="pkg.cli",
            symbol="main",
            file_path="src/pkg/cli.py",
            line=10,
            reachable_module_count=8,
            config_concept_ids=(healthy.concept_id,),
            core_concept_ids=(hotspot.concept_id,),
        ),
    )
    config_ingress = (
        ConfigIngressSummary(
            ingress_id="env_var:API_TIMEOUT",
            source_kind="env_var",
            key="API_TIMEOUT<script>alert(1)</script>",
            status="default_conflict",
            modules=("pkg.a", "pkg.b"),
            default_values=("'10'", "'30'"),
            crystallized_concept_ids=(healthy.concept_id,),
            sites=("src/pkg/a.py:5", "src/pkg/b.py:9"),
        ),
    )
    return AnalysisReport(
        targets=("src",),
        stats=ScanStats(
            14,
            14,
            18,
            25,
            len(concepts),
            1,
            excluded_non_data_types=5,
            entrypoint_count=len(entrypoints),
            config_input_count=len(config_ingress),
        ),
        parse_errors=(ParseError("src/bad.py", "invalid syntax", 3),),
        concepts=concepts,
        summary=ReportSummary(
            zone_counts={
                "refactor_hotspot": 1 + len(extra_hotspots),
                "healthy_spine": 1,
                "local_friction": 1,
                "normal": 1,
                "zombie": 1,
            },
            top_hotspot_ids=(hotspot.concept_id, *(c.concept_id for c in extra_hotspots)),
            healthy_spine_ids=(healthy.concept_id,),
            local_friction_ids=(local_friction.concept_id,),
            zombie_ids=(zombie.concept_id,),
        ),
        entrypoints=entrypoints,
        config_ingress=config_ingress,
    )


def test_html_renderer_offline_xss_safe_and_workbench_structure() -> None:
    report = _sample_report()
    assert AnalysisReport.from_json(report.to_json()) == report
    rendered = HtmlRenderer().render(report)
    assert "http://" not in rendered
    assert "https://" not in rendered
    assert "<script>alert(1)</script>" not in rendered
    assert "</script><img" not in rendered
    assert "\\u003cscript\\u003ealert(1)\\u003c/script\\u003e" in rendered
    assert 'id="codespine-data"' in rendered
    assert "function esc(s)" in rendered

    # Legacy widgets removed
    assert "class='kpis'" not in rendered
    assert 'class="kpis"' not in rendered
    assert "Excluded Non-Data" not in rendered
    assert "id='tag-filter'" not in rendered
    assert "id='show-normal'" not in rendered
    assert "data-q=" not in rendered
    assert "Alias Word Cloud" not in rendered
    assert "Shannon entropy" not in rendered

    # Adaptive workbench & compact topbar present
    assert "class='topbar'" in rendered
    assert "14 modules &middot; 14 concepts" in rendered
    assert "id='parse-err-btn'" in rendered
    assert "1 parse error" in rendered
    assert "src/bad.py:3 - invalid syntax" in rendered
    assert "@media(min-width:960px) and (min-aspect-ratio:1/1)" in rendered
    assert "calc(100dvh - var(--hdr-h))" in rendered
    assert "clamp(280px,46dvh,460px)" in rendered
    assert "clamp(180px,32dvh,280px)" in rendered
    assert "--list-pct:42%" in rendered
    assert "id='splitter'" in rendered
    assert "id='list-pane'" in rendered
    assert "id='drawer-splitter'" in rendered
    assert "id='detail-pane'" in rendered
    assert "id='drawer-body'" not in rendered
    assert "inspector-nav" not in rendered
    assert "back-btn" not in rendered
    assert "id='chart-legend'" in rendered
    assert "data-quad='local_friction'" in rendered
    assert "data-quad='refactor_hotspot'" in rendered
    assert "data-quad='healthy_spine'" in rendered
    assert "data-quad='normal'" in rendered
    assert "data-tab='concepts'" in rendered
    assert "data-tab='entrypoints'" in rendered
    assert "data-tab='config'" in rendered
    assert "data-tab='zombies'" in rendered
    assert "data-tab='hygiene'" in rendered
    assert "ResizeObserver" in rendered
    assert "Split Identity" in rendered
    assert "Contract Leak" in rendered
    assert "Schema Churn" in rendered
    assert "Cohesion Bloat" in rendered


def _extract_inline_parts(rendered_html: str) -> tuple[str, str]:
    data_match = re.search(
        r'<script id="codespine-data" type="application/json">(.*?)</script>',
        rendered_html,
        flags=re.DOTALL,
    )
    assert data_match is not None
    scripts = re.findall(r"<script>(.*?)</script>", rendered_html, flags=re.DOTALL)
    assert len(scripts) == 1
    return data_match.group(1), scripts[0]


def _run_inline_js(
    rendered_html: str,
    tmp_path: Path,
    *,
    extra_probe_js: str = "",
    use_resize_observer: bool = True,
    use_query_selector: bool = True,
) -> dict[str, object]:
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required to validate inline dashboard JS"
    raw_json, js_code = _extract_inline_parts(rendered_html)

    js_file = tmp_path / "inline_dashboard.js"
    js_file.write_text(js_code, encoding="utf-8")
    syntax_res = subprocess.run(
        [node_bin, "--check", str(js_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert syntax_res.returncode == 0, syntax_res.stderr

    ro_js = (
        """
const roInstances = [];
class ResizeObserver {
  constructor(cb) { this.cb = cb; this.targets = []; roInstances.push(this); }
  observe(el) { this.targets.push(el); }
  trigger() { this.cb(this.targets.map(target => ({ target }))); }
}
"""
        if use_resize_observer
        else "const roInstances = []; const ResizeObserver = undefined;\n"
    )
    qs_flag = "true" if use_query_selector else "false"

    harness = (
        r"""
const vm = require('vm');
const rawJson = __RAW_JSON__;
const jsCode = __JS_CODE__;
const useQuerySelector = __USE_QS__;
function unescHtml(s) {
  return String(s).replace(/&#39;/g, "'").replace(/&quot;/g, '"')
    .replace(/&gt;/g, '>').replace(/&lt;/g, '<').replace(/&amp;/g, '&');
}
function makeEl(id) {
  const classes = new Set();
  const styleObj = {
    setProperty(k, v) { styleObj[k] = String(v); },
  };
  let htmlBacking = '';
  const el = {
    id,
    get innerHTML() { return htmlBacking; },
    set innerHTML(v) { htmlBacking = String(v); },
    textContent: id === 'codespine-data' ? rawJson : '',
    value: '',
    checked: false,
    hidden: false,
    scrollTop: 0,
    clientWidth: 0,
    clientHeight: 0,
    tagName: id === 'search' ? 'INPUT' : 'DIV',
    scrollIntoViewCount: 0,
    style: styleObj,
    attrs: {},
    childrenBySel: {},
    listeners: {},
    scrollIntoView() { this.scrollIntoViewCount += 1; },
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
      toggle(c, force) {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c); else classes.delete(c);
        return !!force;
      },
    },
    getBoundingClientRect() {
      const fbW = el.id === 'workbench' ? 1000 : 0;
      const fbH = (el.id === 'workbench' || el.id === 'drawer-pane') ? 600 : 0;
      return {
        left: 0,
        top: 0,
        width: el.clientWidth || fbW,
        height: el.clientHeight || fbH,
      };
    },
    setPointerCapture() {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    addEventListener(ev, fn) {
      this.listeners[ev] = this.listeners[ev] || [];
      this.listeners[ev].push(fn);
    },
    trigger(ev, payload) {
      for (const fn of (this.listeners[ev] || [])) fn(payload || { target: this });
    },
    querySelectorAll(sel) {
      const items = [];
      if (sel === '[data-axis]') {
        const re = /data-axis="([^"]*)"/g;
        let m;
        while ((m = re.exec(this.innerHTML)) !== null) {
          const val = m[1];
          const child = makeEl('axis-' + val);
          child.setAttribute('data-axis', val);
          items.push(child);
        }
        this.childrenBySel[sel] = items;
      } else if (sel === '.bubble') {
        const re = /<g class="bubble" data-id="([^"]*)" data-r="([^"]*)"/g;
        let m;
        while ((m = re.exec(this.innerHTML)) !== null) {
          const did = unescHtml(m[1]);
          const child = makeEl('bubble-' + did);
          child.setAttribute('data-id', did);
          child.setAttribute('data-r', m[2]);
          items.push(child);
        }
        this.childrenBySel[sel] = items;
      } else if (sel === '.concept-row') {
        const re = /<div class="concept-row[^"]*" data-id="([^"]*)"/g;
        let m;
        while ((m = re.exec(this.innerHTML)) !== null) {
          const did = unescHtml(m[1]);
          const child = makeEl('row-' + did);
          child.setAttribute('data-id', did);
          items.push(child);
        }
        this.childrenBySel[sel] = items;
      } else if (sel === '.rel-item') {
        const re = /class="site rel-item" data-target="([^"]*)"/g;
        let m;
        while ((m = re.exec(this.innerHTML)) !== null) {
          const tid = unescHtml(m[1]);
          const child = makeEl('rel-' + tid);
          child.setAttribute('data-target', tid);
          items.push(child);
        }
        this.childrenBySel[sel] = items;
      } else if (sel === '.chip-jump') {
        const re = /class="chip-jump" data-target="([^"]*)"/g;
        let m;
        while ((m = re.exec(this.innerHTML)) !== null) {
          const tid = unescHtml(m[1]);
          const child = makeEl('jump-' + tid);
          child.setAttribute('data-target', tid);
          items.push(child);
        }
        this.childrenBySel[sel] = items;
      }
      return items;
    },
  };
  if (useQuerySelector) {
    el.querySelector = function(sel) {
      if (sel !== '#lineage-layer') return null;
      const m = /<g id="lineage-layer" class="lineage-layer">([\s\S]*?)<\/g>/.exec(htmlBacking);
      if (!m) return null;
      return {
        get innerHTML() { return m[1]; },
        set innerHTML(next) {
          htmlBacking = htmlBacking.replace(
            /<g id="lineage-layer" class="lineage-layer">[\s\S]*?<\/g>/,
            '<g id="lineage-layer" class="lineage-layer">' + String(next) + '</g>'
          );
        },
      };
    };
  }
  return el;
}
const els = new Map();
const getEl = id => {
  if (!els.has(id)) els.set(id, makeEl(id));
  return els.get(id);
};
const quadPills = ['local_friction', 'refactor_hotspot', 'healthy_spine', 'normal'].map(q => {
  const b = makeEl('quad-' + q);
  b.setAttribute('data-quad', q);
  return b;
});
const tabBtns = ['concepts', 'entrypoints', 'config', 'zombies', 'hygiene'].map(t => {
  const b = makeEl('tab-' + t);
  b.setAttribute('data-tab', t);
  return b;
});
const docEl = makeEl('html');
docEl.setAttribute('data-theme', 'dark');
const docListeners = {};
const document = {
  documentElement: docEl,
  activeElement: null,
  getElementById: getEl,
  querySelectorAll(sel) {
    if (sel === '[data-quad]') return quadPills;
    if (sel === '[data-tab]') return tabBtns;
    return [];
  },
  addEventListener(ev, fn) {
    docListeners[ev] = docListeners[ev] || [];
    docListeners[ev].push(fn);
  },
  trigger(ev, payload) {
    for (const fn of (docListeners[ev] || [])) fn(payload || {});
  },
};
const winListeners = {};
const window = {
  addEventListener(ev, fn) {
    winListeners[ev] = winListeners[ev] || [];
    winListeners[ev].push(fn);
  },
  trigger(ev, payload) {
    for (const fn of (winListeners[ev] || [])) fn(payload || {});
  },
};
__RO_JS__
vm.runInNewContext(jsCode, {
  document, window, ResizeObserver, Math, Number, String, Set, Map, Array, Object, JSON
});
const getBubbles = () => (getEl('chart').childrenBySel['.bubble'] || []).map(b => ({
  id: b.getAttribute('data-id'),
  r: Number(b.getAttribute('data-r')),
}));
const out = {
  theme: docEl.getAttribute('data-theme'),
  viewBox: getEl('chart').getAttribute('viewBox'),
  legendHtml: getEl('chart-legend').innerHTML,
  chartSvg: getEl('chart').innerHTML,
  tabPanelHtml: getEl('tab-panel').innerHTML,
  detailHtml: getEl('detail').innerHTML,
  detailDisplay: getEl('detail').style.display,
  tabPanelDisplay: getEl('tab-panel').style.display,
  quadLabels: Object.fromEntries(quadPills.map(b => [b.getAttribute('data-quad'), b.textContent])),
  tabLabels: Object.fromEntries(tabBtns.map(b => [b.getAttribute('data-tab'), b.textContent])),
  bubbles: getBubbles(),
};
__EXTRA_PROBE__
process.stdout.write(JSON.stringify(out));
""".replace("__RAW_JSON__", json.dumps(raw_json))
        .replace("__JS_CODE__", json.dumps(js_code))
        .replace("__USE_QS__", qs_flag)
        .replace("__RO_JS__", ro_js)
        .replace("__EXTRA_PROBE__", extra_probe_js)
    )
    runner = tmp_path / "run_harness.js"
    runner.write_text(harness, encoding="utf-8")
    run_res = subprocess.run(
        [node_bin, str(runner)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_res.returncode == 0, run_res.stderr
    return json.loads(run_res.stdout)


def test_html_dashboard_js_4axis_rings_lineage_tabs_and_interactions(tmp_path: Path) -> None:
    report = _sample_report()
    rendered = HtmlRenderer().render(report)

    extra_js = """
const pillByQuad = q => quadPills.find(b => b.getAttribute('data-quad') === q);
const tabByName = t => tabBtns.find(b => b.getAttribute('data-tab') === t);

// 1. Corner quadrant pills: solo hotspot (100% zoom) + reset + toggle normal
out.panChartSvg = getEl('chart').innerHTML;
pillByQuad('refactor_hotspot').trigger('click');
out.hotspotSoloCount = getBubbles().length;
out.hotspotSoloSvg = getEl('chart').innerHTML;
out.hotspotSoloActive = pillByQuad('refactor_hotspot').classList.contains('active');
out.healthyDimmed = pillByQuad('healthy_spine').classList.contains('is-dimmed');
out.resetVisibleOnSolo = getEl('reset-view-btn').style.display;

// Clicking Normal while soloing Hotspots exits solo and reveals Normal nodes
pillByQuad('normal').trigger('click');
out.normalFromSoloCount = getBubbles().length;
getEl('reset-view-btn').trigger('click');

pillByQuad('refactor_hotspot').trigger('click');
pillByQuad('refactor_hotspot').trigger('click');
out.hotspotRestoredCount = getBubbles().length;

pillByQuad('normal').trigger('click');
out.normalShownCount = getBubbles().length;
out.normalShownLabel = pillByQuad('normal').textContent;
pillByQuad('normal').trigger('click');
out.normalHiddenCount = getBubbles().length;
pillByQuad('normal').trigger('click');
getEl('reset-view-btn').trigger('click');
out.afterResetCount = getBubbles().length;
out.afterResetBtnDisplay = getEl('reset-view-btn').style.display;

getEl('parse-err-btn').trigger('click');
out.errExpandedOpen = getEl('parse-err-btn').getAttribute('aria-expanded');
out.errWrapOpen = getEl('parse-err-wrap').classList.contains('open');
document.trigger('keydown', { key: 'Escape' });
out.errExpandedAfterEsc = getEl('parse-err-btn').getAttribute('aria-expanded');

// 2. Master-Detail list click preserves list scrollTop and resets detail scrollTop
getEl('list-pane').scrollTop = 180;
getEl('detail-pane').scrollTop = 240;
const secondRow = (getEl('tab-panel').childrenBySel['.concept-row'] || [])[1];
secondRow.trigger('click');
out.afterRow2DetailHtml = getEl('detail').innerHTML;
out.afterRow2TabPanelDisplay = getEl('tab-panel').style.display;
out.afterRow2TabPanelHtml = getEl('tab-panel').innerHTML;
out.listScrollAfterRow2 = getEl('list-pane').scrollTop;
out.detailScrollAfterRow2 = getEl('detail-pane').scrollTop;

// Hover Order bubble then directly click WITHOUT firing mouseleave on destroyed node
const orderId = 'typed:pkg.order.Order<script>alert(1)</script>';
const orderBubble = (getEl('chart').childrenBySel['.bubble'] || [])
  .find(b => b.getAttribute('data-id') === orderId);
orderBubble.trigger('mouseenter', { clientX: 80, clientY: 90 });
out.tooltipBeforeClick = getEl('tooltip').style.display;
getEl('detail-pane').scrollTop = 150;
orderBubble.trigger('click');
out.tooltipAfterClick = getEl('tooltip').style.display;
out.selectedBubbles = getBubbles();
out.selectedChartSvg = getEl('chart').innerHTML;
out.orderDetailHtml = getEl('detail').innerHTML;
out.orderDetailDisplay = getEl('detail').style.display;
out.orderTabPanelDisplay = getEl('tab-panel').style.display;
out.listScrollAfterBubble = getEl('list-pane').scrollTop;
out.detailScrollAfterBubble = getEl('detail-pane').scrollTop;

// Hover Balance bubble -> inbound lineage + tooltip, then SVG mouseleave clears hover
const balanceBubble = (getEl('chart').childrenBySel['.bubble'] || [])
  .find(b => b.getAttribute('data-id') === 'typed:pkg.balance.Balance');
balanceBubble.trigger('mouseenter', { clientX: 100, clientY: 120 });
out.hoverBalanceSvg = getEl('chart').innerHTML;
out.tooltipHtml = getEl('tooltip').innerHTML;
balanceBubble.trigger('mouseleave');
balanceBubble.trigger('mouseenter', { clientX: 100, clientY: 120 });
getEl('chart').trigger('mouseleave');
out.tooltipAfterSvgLeave = getEl('tooltip').style.display;
out.svgLeaveRestoresInspected = getEl('chart').innerHTML.includes('lineage-outbound');

// Click Related Lineage -> Balance (verify detail scrollTop reset & list scrollTop preserved)
// Blank SVG click and Escape must NOT clear #detail in persistent Master-Detail mode
getEl('detail-pane').scrollTop = 240;
const relBtn = (getEl('detail').childrenBySel['.rel-item'] || [])[0];
relBtn.trigger('click');
out.jumpedDetailHtml = getEl('detail').innerHTML;
out.scrollTopAfterJump = getEl('detail-pane').scrollTop;
out.listScrollAfterJump = getEl('list-pane').scrollTop;
getEl('chart').trigger('click', { target: getEl('chart') });
out.afterBlankClickDetailNonEmpty = getEl('detail').innerHTML.includes('Balance');
balanceBubble.trigger('mouseenter', { clientX: 100, clientY: 120 });
document.trigger('keydown', { key: 'Escape' });
out.tooltipAfterEsc = getEl('tooltip').style.display;
out.afterEscapeDetailHasBalance = getEl('detail').innerHTML.includes('Balance');
out.afterEscapeSvgHasLineage = getEl('chart').innerHTML.includes('lineage-edge');

// 3. Switch tabs: Entrypoints, Config, Zombies + in-place chip jump + keyboard navigation
tabByName('entrypoints').trigger('click');
out.entrypointsTabHtml = getEl('tab-panel').innerHTML;
getEl('list-pane').scrollTop = 95;
getEl('detail-pane').scrollTop = 180;
const epJumpBtn = (getEl('tab-panel').childrenBySel['.chip-jump'] || [])
  .find(b => b.getAttribute('data-target') === 'typed:pkg.balance.Balance');
epJumpBtn.trigger('click');
out.epJumpedDetailHtml = getEl('detail').innerHTML;
out.epListStayedOnEntrypoints = getEl('tab-panel').innerHTML.includes('Main Guard');
out.epListScrollAfterChip = getEl('list-pane').scrollTop;
out.epDetailScrollAfterChip = getEl('detail-pane').scrollTop;

tabByName('config').trigger('click');
out.configTabHtml = getEl('tab-panel').innerHTML;
pillByQuad('refactor_hotspot').trigger('click');
const cfgJumpBtn = (getEl('tab-panel').childrenBySel['.chip-jump'] || [])
  .find(b => b.getAttribute('data-target') === 'typed:pkg.balance.Balance');
cfgJumpBtn.trigger('click');
out.cfgJumpedDetailHasBalance = getEl('detail').innerHTML.includes('Balance');
out.cfgListStayedOnConfig = getEl('tab-panel').innerHTML.includes('Default Conflict');
out.cfgJumpRevealedBalanceBubble = getBubbles().some(
  b => b.id === 'typed:pkg.balance.Balance'
);

tabByName('zombies').trigger('click');
out.zombiesTabHtml = getEl('tab-panel').innerHTML;
out.zombieDetailHtml = getEl('detail').innerHTML;

tabByName('concepts').trigger('click');
out.afterReturnConceptsDetail = getEl('detail').innerHTML;
getEl('list-pane').scrollTop = 140;
getEl('detail-pane').scrollTop = 160;
document.activeElement = null;
document.trigger('keydown', { key: 'ArrowDown' });
out.afterKeyDownDetail = getEl('detail').innerHTML;
out.listScrollAfterKeyDown = getEl('list-pane').scrollTop;
out.detailScrollAfterKeyDown = getEl('detail-pane').scrollTop;
document.trigger('keydown', { key: 'ArrowUp' });
out.afterKeyUpDetail = getEl('detail').innerHTML;

// Focus on search input or drawer-splitter prevents list ArrowDown hijack
document.activeElement = getEl('search');
document.trigger('keydown', { key: 'ArrowDown', target: getEl('search') });
out.keyDownIgnoredOnSearch = getEl('detail').innerHTML.includes('Order');
document.activeElement = getEl('drawer-splitter');
document.trigger('keydown', { key: 'ArrowDown', target: getEl('drawer-splitter') });
out.keyDownIgnoredOnSplitter = getEl('detail').innerHTML.includes('Order');
document.activeElement = null;

// 4. Axis filter toggle + Dark/Light theme + Search
const schemaBtn = (getEl('chart-legend').childrenBySel['[data-axis]'] || [])
  .find(b => b.getAttribute('data-axis') === 'schema_churn');
schemaBtn.trigger('click');
out.filteredLegendHtml = getEl('chart-legend').innerHTML;
out.filteredBubbles = getBubbles().map(b => b.id);

const schemaBtn2 = (getEl('chart-legend').childrenBySel['[data-axis]'] || [])
  .find(b => b.getAttribute('data-axis') === 'schema_churn');
schemaBtn2.trigger('click');
out.unfilteredCount = getBubbles().length;

getEl('theme-btn').trigger('click');
out.lightTheme = docEl.getAttribute('data-theme');
out.lightLegendHtml = getEl('chart-legend').innerHTML;
out.lightChartSvg = getEl('chart').innerHTML;

// 5. Splitter (vertical) and Drawer-Splitter (horizontal) drag, dblclick reset, keyboard
getEl('splitter').trigger('pointerdown', { pointerId: 1 });
document.trigger('pointermove', { clientX: 150 });
out.splitMin = getEl('workbench').style['--split-pct'];
document.trigger('pointermove', { clientX: 900 });
out.splitMax = getEl('workbench').style['--split-pct'];
document.trigger('pointerup');
getEl('splitter').trigger('dblclick');
out.splitReset = getEl('workbench').style['--split-pct'];
getEl('splitter').trigger('keydown', { key: 'ArrowLeft' });
out.splitKeyLeft = getEl('workbench').style['--split-pct'];
getEl('splitter').trigger('keydown', { key: 'ArrowRight' });
out.splitKeyRight = getEl('workbench').style['--split-pct'];

getEl('drawer-splitter').trigger('pointerdown', { pointerId: 2 });
document.trigger('pointermove', { clientY: 50 });
out.listPctMin = getEl('drawer-pane').style['--list-pct'];
document.trigger('pointermove', { clientY: 550 });
out.listPctMax = getEl('drawer-pane').style['--list-pct'];
document.trigger('pointerup');
getEl('drawer-splitter').trigger('dblclick');
out.listPctReset = getEl('drawer-pane').style['--list-pct'];
getEl('drawer-splitter').trigger('keydown', { key: 'ArrowUp' });
out.listPctKeyUp = getEl('drawer-pane').style['--list-pct'];
getEl('drawer-splitter').trigger('keydown', { key: 'ArrowDown' });
out.listPctKeyDown = getEl('drawer-pane').style['--list-pct'];

// 6. ResizeObserver dynamic viewBox recalculation
const stage = getEl('chart-stage');
stage.clientWidth = 960;
stage.clientHeight = 620;
roInstances[0].trigger();
out.wideViewBox = getEl('chart').getAttribute('viewBox');
out.wideChartSvg = getEl('chart').innerHTML;

stage.clientWidth = 420;
stage.clientHeight = 360;
roInstances[0].trigger();
out.narrowViewBox = getEl('chart').getAttribute('viewBox');
out.narrowChartSvg = getEl('chart').innerHTML;

// 7. Empty search state shows empty detail placeholder
const searchEl = getEl('search');
searchEl.value = '__definitely_no_match__';
searchEl.trigger('input', { target: searchEl });
out.emptyListHtml = getEl('tab-panel').innerHTML;
out.emptyDetailHtml = getEl('detail').innerHTML;
out.emptyChartSvg = getEl('chart').innerHTML;
"""
    res = _run_inline_js(rendered, tmp_path, extra_probe_js=extra_js)

    # Initial Master-Detail state: BOTH list and detail visible simultaneously
    assert res["tabPanelDisplay"] == "block"
    assert res["detailDisplay"] == "block"
    assert res["viewBox"] == "0 0 760 480"
    assert "No concepts match" not in str(res["tabPanelHtml"])
    assert "Hotspot" in str(res["tabPanelHtml"])
    assert 'class="concept-row sel" data-id="typed:pkg.order.Order' in str(res["tabPanelHtml"])
    init_detail = str(res["detailHtml"])
    assert "inspector-back" not in init_detail
    assert "Back to" not in init_detail
    assert "Order&lt;script&gt;alert(1)&lt;/script&gt;" in init_detail
    assert "4-Axis Orthogonal Friction" in init_detail
    assert "Projects to -&gt; Balance" in init_detail
    assert res["quadLabels"] == {
        "local_friction": "Local Friction \u00b7 1",
        "refactor_hotspot": "Hotspots \u00b7 10",
        "healthy_spine": "Healthy \u00b7 1",
        "normal": "Normal \u00b7 1 (hidden)",
    }
    assert res["tabLabels"] == {
        "concepts": "Concepts (12)",
        "entrypoints": "Entrypoints (1)",
        "config": "Config (1)",
        "zombies": "Zombies (1)",
        "hygiene": "Hygiene (0)",
    }

    chart_svg = str(res["chartSvg"])
    assert "NaN" not in chart_svg
    assert "undefined" not in chart_svg
    assert "<defs>" in chart_svg
    assert '<linearGradient id="cg-' in chart_svg
    assert "#fb7185" in chart_svg and "#c084fc" in chart_svg and "#fbbf24" in chart_svg
    assert re.search(
        r'<path d="M [0-9.-]+ [0-9.-]+ A [0-9.]+ [0-9.]+ 0 [01] 1 [0-9.-]+ [0-9.-]+"',
        chart_svg,
    )
    assert re.search(
        r'<circle cx="[0-9.-]+" cy="[0-9.-]+" r="6\.50" fill="none" stroke="#22d3ee"',
        chart_svg,
    )
    assert 'fill="#34d399" fill-opacity="0.42"' in chart_svg

    bubbles = res["bubbles"]
    assert isinstance(bubbles, list) and len(bubbles) == 12
    radii_by_id = {b["id"]: b["r"] for b in bubbles}
    order_id = "typed:pkg.order.Order<script>alert(1)</script>"
    carrier_id = "carrier:pkg.etl.rows"
    balance_id = "typed:pkg.balance.Balance"
    assert radii_by_id[order_id] == 24.0
    assert radii_by_id[carrier_id] == 6.5
    assert 6.5 < radii_by_id[balance_id] < 24.0
    assert bubbles[-1]["id"] == order_id
    unselected_radii = [b["r"] for b in bubbles[:-1]]
    assert unselected_radii == sorted(unselected_radii, reverse=True)

    # Corner pills & single-quadrant 100% zoom vs panorama span
    assert res["hotspotSoloCount"] == 10
    assert res["hotspotSoloActive"] is True
    assert res["healthyDimmed"] is True
    assert res["resetVisibleOnSolo"] == "inline-block"
    pan_svg = str(res["panChartSvg"])
    solo_svg = str(res["hotspotSoloSvg"])
    assert 'class="thr-line"' in pan_svg
    assert 'class="thr-line"' not in solo_svg
    assert 'stroke-dasharray="5,5"' in pan_svg
    assert 'stroke-dasharray="5,5"' not in solo_svg

    def _bubble_xy(svg_text: str) -> dict[str, tuple[float, float]]:
        pts: dict[str, tuple[float, float]] = {}
        for m in re.finditer(
            r'<g class="bubble" data-id="([^"]*)"[^>]*><circle cx="([0-9.-]+)" cy="([0-9.-]+)"',
            svg_text,
        ):
            pts[m.group(1)] = (float(m.group(2)), float(m.group(3)))
        return pts

    pan_pts = _bubble_xy(pan_svg)
    solo_pts = _bubble_xy(solo_svg)
    assert len(solo_pts) == 10
    pan_xs = [pan_pts[cid][0] for cid in solo_pts]
    pan_ys = [pan_pts[cid][1] for cid in solo_pts]
    solo_xs = [p[0] for p in solo_pts.values()]
    solo_ys = [p[1] for p in solo_pts.values()]
    assert (max(solo_xs) - min(solo_xs)) > (max(pan_xs) - min(pan_xs)) * 1.4
    assert (max(solo_ys) - min(solo_ys)) > (max(pan_ys) - min(pan_ys)) * 1.4

    assert res["normalFromSoloCount"] == 13
    assert res["hotspotRestoredCount"] == 12
    assert res["normalShownCount"] == 13
    assert res["normalShownLabel"] == "Normal \u00b7 1"
    assert res["normalHiddenCount"] == 12
    assert res["afterResetCount"] == 12
    assert res["afterResetBtnDisplay"] == "none"
    assert res["errExpandedOpen"] == "true"
    assert res["errWrapOpen"] is True
    assert res["errExpandedAfterEsc"] == "false"

    # Master-Detail row click, scroll preservation, bubble Z-order & lineage
    assert "Model1" in str(res["afterRow2DetailHtml"])
    assert res["afterRow2TabPanelDisplay"] == "block"
    assert 'class="concept-row sel" data-id="typed:pkg.m1.Model1"' in str(
        res["afterRow2TabPanelHtml"]
    )
    assert res["listScrollAfterRow2"] == 180
    assert res["detailScrollAfterRow2"] == 0

    assert res["tooltipBeforeClick"] == "block"
    assert res["tooltipAfterClick"] == "none"
    assert res["listScrollAfterBubble"] == 180
    assert res["detailScrollAfterBubble"] == 0
    selected_bubbles = res["selectedBubbles"]
    assert isinstance(selected_bubbles, list) and selected_bubbles[-1]["id"] == order_id
    selected_svg = str(res["selectedChartSvg"])
    assert "lineage-edge lineage-outbound" in selected_svg
    assert 'marker-end="url(#arrow-out)"' in selected_svg
    assert "NaN" not in selected_svg

    hover_svg = str(res["hoverBalanceSvg"])
    assert "lineage-edge lineage-inbound" in hover_svg
    assert 'marker-end="url(#arrow-in)"' in hover_svg
    assert "Touches:" in str(res["tooltipHtml"])
    assert res["tooltipAfterSvgLeave"] == "none"
    assert res["svgLeaveRestoresInspected"] is True

    order_detail = str(res["orderDetailHtml"])
    assert res["orderDetailDisplay"] == "block"
    assert res["orderTabPanelDisplay"] == "block"
    assert "Back to" not in order_detail
    assert "Parallel Shadows" in order_detail
    assert "Constructor Bypass" in order_detail
    assert "PARALLEL_SHADOWS" not in order_detail
    assert "4-Axis Orthogonal Friction" in order_detail
    assert "Friction Evidence (file:line)" in order_detail
    assert "Touches: 14" in order_detail
    assert "Reachable Entrypoints (1)" in order_detail
    assert "Projects to -&gt; Balance" in order_detail
    assert "Modules: 9 \u00b7 Refs: 14" in order_detail
    assert "Modules: 2 \u00b7 Refs: 3" in order_detail
    assert "Shell Flow (Unidirectional):" in order_detail
    assert (
        "carrier:pkg.dto.build::raw_order -&gt; pkg.order.Order (via pkg.dto.to_order)"
        in order_detail
    )
    assert "Alias Word Cloud" not in order_detail
    assert "Shannon entropy" not in order_detail
    assert '<details class="sec-details">' in order_detail
    assert '<details class="sec-details" open' not in order_detail
    assert "Aliases (3)" in order_detail

    assert "Projected from &lt;- Order" in str(res["jumpedDetailHtml"])
    assert res["scrollTopAfterJump"] == 0
    assert res["listScrollAfterJump"] == 180
    assert res["afterBlankClickDetailNonEmpty"] is True
    assert res["tooltipAfterEsc"] == "none"
    assert res["afterEscapeDetailHasBalance"] is True
    assert res["afterEscapeSvgHasLineage"] is True

    # 4-Tab switching, in-place chip jump & ArrowUp/ArrowDown keyboard navigation
    ep_html = str(res["entrypointsTabHtml"])
    assert "pkg.cli&lt;script&gt;alert(1)&lt;/script&gt;" in ep_html
    assert "<script>alert(1)</script>" not in ep_html
    assert "Main Guard" in ep_html
    assert "Balance" in str(res["epJumpedDetailHtml"])
    assert res["epListStayedOnEntrypoints"] is True
    assert res["epListScrollAfterChip"] == 95
    assert res["epDetailScrollAfterChip"] == 0

    cfg_html = str(res["configTabHtml"])
    assert "Default Conflict" in cfg_html
    assert "cfg-default_conflict" in cfg_html
    assert "<script>alert(1)</script>" not in cfg_html
    assert res["cfgJumpedDetailHasBalance"] is True
    assert res["cfgListStayedOnConfig"] is True
    assert res["cfgJumpRevealedBalanceBubble"] is True

    z_html = str(res["zombiesTabHtml"])
    assert "DeadModel" in z_html
    assert "Zombie Model" in z_html
    assert 'class="concept-row sel" data-id="typed:pkg.old.DeadModel"' in z_html
    assert "DeadModel" in str(res["zombieDetailHtml"])
    assert "Back to" not in str(res["zombieDetailHtml"])

    assert "Order&lt;script&gt;alert(1)&lt;/script&gt;" in str(res["afterReturnConceptsDetail"])
    assert "Model1" in str(res["afterKeyDownDetail"])
    assert res["listScrollAfterKeyDown"] == 140
    assert res["detailScrollAfterKeyDown"] == 0
    assert "Order&lt;script&gt;alert(1)&lt;/script&gt;" in str(res["afterKeyUpDetail"])
    assert res["keyDownIgnoredOnSearch"] is True
    assert res["keyDownIgnoredOnSplitter"] is True

    # Axis filter & theme & splitters & resize & empty search
    assert res["filteredBubbles"] == [carrier_id]
    assert 'aria-pressed="true"' in str(res["filteredLegendHtml"])
    assert res["unfilteredCount"] == 12
    assert res["lightTheme"] == "light"
    assert "#e11d48" in str(res["lightLegendHtml"])
    assert "#d97706" in str(res["lightLegendHtml"])
    assert "#e11d48" in str(res["lightChartSvg"])
    assert "#7c3aed" in str(res["lightChartSvg"])
    assert "#0284c7" in str(res["lightChartSvg"])
    assert "#d97706" in str(res["lightChartSvg"])
    assert "#10b981" in str(res["lightChartSvg"])

    assert res["splitMin"] == "38%"
    assert res["splitMax"] == "74%"
    assert res["splitReset"] == "62%"
    assert res["splitKeyLeft"] == "60%"
    assert res["splitKeyRight"] == "62%"
    assert res["listPctMin"] == "24%"
    assert res["listPctMax"] == "68%"
    assert res["listPctReset"] == "42%"
    assert res["listPctKeyUp"] == "40%"
    assert res["listPctKeyDown"] == "42%"
    assert res["wideViewBox"] == "0 0 960 620"
    assert "NaN" not in str(res["wideChartSvg"])
    assert res["narrowViewBox"] == "0 0 420 360"
    assert "NaN" not in str(res["narrowChartSvg"])
    assert "No concepts match active filters." in str(res["emptyListHtml"])
    assert "No matching concept available" in str(res["emptyDetailHtml"])
    assert "NaN" not in str(res["emptyChartSvg"])


def test_html_dashboard_equal_touch_radius_and_dynamic_extra_axis(tmp_path: Path) -> None:
    equal_a = DataConcept(
        concept_id="typed:pkg.a.Alpha",
        canonical_name="Alpha",
        primary_kind="typed",
        spine_score=80.0,
        spine_metrics=SpineMetrics(1, 2, 2, 3, 5, 4, 1, 2),
        friction_score=40.0,
        friction_breakdown=FrictionBreakdown(20.0, 20.0, 0.0, 0.0, 0.5),
        zone="refactor_hotspot",
        pattern_tags=("PARALLEL_SHADOWS",),
        aliases={},
        shells=(),
        relations=(),
        field_diff=FieldDiff((), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )
    equal_b = DataConcept(
        concept_id="typed:pkg.b.Beta",
        canonical_name="Beta",
        primary_kind="typed",
        spine_score=65.0,
        spine_metrics=SpineMetrics(1, 2, 2, 3, 5, 4, 1, 2),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0, 0.0, 0.0),
        zone="healthy_spine",
        pattern_tags=("HEALTHY_SPINE",),
        aliases={},
        shells=(),
        relations=(),
        field_diff=FieldDiff((), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )
    eq_report = AnalysisReport(
        targets=("src",),
        stats=ScanStats(2, 2, 2, 4, 2, 0, excluded_non_data_types=0),
        parse_errors=(),
        concepts=(equal_a, equal_b),
        summary=ReportSummary(
            zone_counts={
                "refactor_hotspot": 1,
                "healthy_spine": 1,
                "local_friction": 0,
                "normal": 0,
                "zombie": 0,
            },
            top_hotspot_ids=(equal_a.concept_id,),
            healthy_spine_ids=(equal_b.concept_id,),
            local_friction_ids=(),
            zombie_ids=(),
        ),
    )
    eq_html = HtmlRenderer().render(eq_report)
    assert "id='parse-err-btn'" not in eq_html
    assert "Parse Errors (" not in eq_html

    eq_res = _run_inline_js(eq_html, tmp_path)
    eq_bubbles = eq_res["bubbles"]
    assert isinstance(eq_bubbles, list)
    assert [b["r"] for b in eq_bubbles] == [11.0, 11.0]

    # Inject a 5th dynamic numeric axis into JSON without modifying IR schema
    raw_json, _ = _extract_inline_parts(eq_html)
    parsed = json.loads(raw_json)
    parsed["concepts"][0]["friction_breakdown"]["custom_drift"] = 18.0
    injected_html = eq_html.replace(raw_json, json.dumps(parsed), 1)

    click_probe = """
const firstRow = (getEl('tab-panel').childrenBySel['.concept-row'] || [])[0];
if (firstRow) firstRow.trigger('click');
out.inspectedDetailHtml = getEl('detail').innerHTML;
"""
    dyn_res = _run_inline_js(injected_html, tmp_path, extra_probe_js=click_probe)
    assert "Custom Drift" in str(dyn_res["legendHtml"])
    assert "#f472b6" in str(dyn_res["chartSvg"])
    assert "NaN" not in str(dyn_res["chartSvg"])
    assert "#f472b6" in str(dyn_res["tabPanelHtml"])
    assert "5-Axis Orthogonal Friction" in str(dyn_res["inspectedDetailHtml"])
    assert "Custom Drift" in str(dyn_res["inspectedDetailHtml"])


def test_html_config_severity_sorting_and_resize_fallback(tmp_path: Path) -> None:
    cfgs = (
        ConfigIngressSummary(
            ingress_id="env_var:CENTRAL",
            source_kind="env_var",
            key="CENTRAL_KEY",
            status="centralized_raw",
            modules=("pkg.cfg",),
            default_values=(),
            crystallized_concept_ids=(),
            sites=("src/pkg/cfg.py:1",),
        ),
        ConfigIngressSummary(
            ingress_id="env_var:CRYST",
            source_kind="env_var",
            key="CRYST_KEY",
            status="crystallized",
            modules=("pkg.cfg",),
            default_values=(),
            crystallized_concept_ids=(),
            sites=("src/pkg/cfg.py:2",),
        ),
        ConfigIngressSummary(
            ingress_id="env_var:SCAT",
            source_kind="env_var",
            key="SCATTERED_KEY",
            status="scattered",
            modules=("pkg.a", "pkg.b"),
            default_values=(),
            crystallized_concept_ids=(),
            sites=("src/pkg/a.py:3",),
        ),
        ConfigIngressSummary(
            ingress_id="env_var:CONFLICT",
            source_kind="env_var",
            key="CONFLICT_KEY",
            status="default_conflict",
            modules=("pkg.a", "pkg.b"),
            default_values=("'1'", "'2'"),
            crystallized_concept_ids=(),
            sites=("src/pkg/a.py:4",),
        ),
    )
    rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(1, 1, 0, 1, 0, 0, config_input_count=len(cfgs)),
        parse_errors=(),
        concepts=(),
        summary=ReportSummary(zone_counts={}, top_hotspot_ids=(), healthy_spine_ids=()),
        entrypoints=(),
        config_ingress=cfgs,
    )
    rendered = HtmlRenderer().render(rep)
    assert "id='parse-err-btn'" not in rendered
    assert "Parse Errors (" not in rendered

    probe = """
const cfgTab = tabBtns.find(b => b.getAttribute('data-tab') === 'config');
cfgTab.trigger('click');
out.sortedCfgHtml = getEl('tab-panel').innerHTML;

const stage = getEl('chart-stage');
stage.clientWidth = 500;
stage.clientHeight = 320;
window.trigger('resize');
out.fallbackResizeViewBox = getEl('chart').getAttribute('viewBox');
"""
    res = _run_inline_js(
        rendered,
        tmp_path,
        extra_probe_js=probe,
        use_resize_observer=False,
        use_query_selector=False,
    )
    cfg_html = str(res["sortedCfgHtml"])
    idx_conflict = cfg_html.index("CONFLICT_KEY")
    idx_scattered = cfg_html.index("SCATTERED_KEY")
    idx_cryst = cfg_html.index("CRYST_KEY")
    idx_central = cfg_html.index("CENTRAL_KEY")
    assert idx_conflict < idx_scattered < idx_cryst < idx_central
    assert "cfg-alert" in cfg_html
    assert "cfg-warn" in cfg_html
    assert res["fallbackResizeViewBox"] == "0 0 500 320"


def test_html_targets_sanitization_and_parse_errors_truncation() -> None:
    deep_user = "/" + "ho" + "me/alice/workspace/organization/platform/awesome-service/src"
    xss_user = "/" + "ho" + "me/bob/proj<script>alert(1)</script>/src"
    errs = tuple(ParseError(f"src/err_{i}.py", f"syntax err {i}", i + 1) for i in range(25))
    rep = AnalysisReport(
        targets=(deep_user, xss_user),
        stats=ScanStats(25, 10, 0, 1, 0, len(errs)),
        parse_errors=errs,
        concepts=(),
        summary=ReportSummary(zone_counts={}, top_hotspot_ids=(), healthy_spine_ids=()),
    )
    rendered = HtmlRenderer().render(rep)
    assert "<script>alert(1)</script>" not in rendered
    hdr_match = re.search(
        r"<span class='hdr-targets' title='([^']*)'>(.*?)</span>",
        rendered,
    )
    assert hdr_match is not None
    title_attr, visible_txt = hdr_match.group(1), hdr_match.group(2)
    assert "awesome-service/src" in title_attr
    assert "alice" not in visible_txt
    assert "bob" not in visible_txt
    assert "awesome-service/src" in visible_txt
    assert visible_txt.startswith("~/.../")

    dom_part = rendered.split('<script id="codespine-data"')[0]
    assert "25 parse errors" in dom_part
    assert "Parse Errors (first 20)" in dom_part
    assert "src/err_19.py:20 - syntax err 19" in dom_part
    assert "src/err_20.py" not in dom_part


def test_html_elastic_quadrant_scale_zoom_and_zero_nan_boundaries(tmp_path: Path) -> None:
    def _mk(
        cid: str,
        name: str,
        spine: float,
        fric: float,
        zone: ConceptZone,
    ) -> DataConcept:
        bd = FrictionBreakdown(fric, 0.0, 0.0, 0.0, 0.0) if fric > 0 else FrictionBreakdown(0, 0, 0)
        return DataConcept(
            concept_id=cid,
            canonical_name=name,
            primary_kind="typed" if zone != "local_friction" else "carrier",
            spine_score=spine,
            spine_metrics=SpineMetrics(1, 2, 2, 3, 5, 4, 1, 2),
            friction_score=fric,
            friction_breakdown=bd,
            zone=zone,
            pattern_tags=("HEALTHY_SPINE",) if zone == "healthy_spine" else (),
            aliases={},
            shells=(),
            relations=(),
            field_diff=FieldDiff((), {}, ()),
            producers=(),
            consumers=(),
            friction_sites=(),
        )

    # 1. Healthy-only panorama (with hidden Normal): collapses empty left & top bands
    healthy_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(5, 5, 5, 10, 5, 0),
        concepts=(
            _mk("typed:h1", "SpineA", 46.0, 0.0, "healthy_spine"),
            _mk("typed:h2", "SpineB", 58.0, 6.0, "healthy_spine"),
            _mk("typed:h3", "SpineC", 68.0, 10.0, "healthy_spine"),
            _mk("typed:h4", "SpineD", 78.0, 14.0, "healthy_spine"),
            _mk("typed:n1", "HiddenNorm", 22.0, 0.0, "normal"),
        ),
        summary=ReportSummary(
            zone_counts={"healthy_spine": 4, "normal": 1},
            top_hotspot_ids=(),
            healthy_spine_ids=("typed:h1", "typed:h2", "typed:h3", "typed:h4"),
        ),
    )
    healthy_probe = """
out.panSvg = getEl('chart').innerHTML;
quadPills.find(b => b.getAttribute('data-quad') === 'healthy_spine').trigger('click');
out.zoomSvg = getEl('chart').innerHTML;
getEl('reset-view-btn').trigger('click');
out.restoredSvg = getEl('chart').innerHTML;
"""
    h_res = _run_inline_js(
        HtmlRenderer().render(healthy_rep),
        tmp_path,
        extra_probe_js=healthy_probe,
    )
    pan_svg = str(h_res["panSvg"])
    zoom_svg = str(h_res["zoomSvg"])
    assert "NaN" not in pan_svg and "Infinity" not in pan_svg
    assert "NaN" not in zoom_svg and "Infinity" not in zoom_svg
    assert "Spine Score (0\u201383)" in pan_svg
    assert 'class="thr-line"' in pan_svg
    assert 'class="thr-line"' not in zoom_svg
    assert 'class="thr-line"' in str(h_res["restoredSvg"])

    thr_matches = re.findall(
        r'<line class="thr-line" x1="([0-9.-]+)" y1="([0-9.-]+)" x2="([0-9.-]+)" y2="([0-9.-]+)"',
        pan_svg,
    )
    assert len(thr_matches) == 2
    x_thr = float(thr_matches[0][0])
    y_thr = float(thr_matches[1][1])
    assert x_thr < 0.25 * 760
    assert y_thr < 0.28 * 480

    def _pts(svg_text: str) -> list[tuple[float, float]]:
        return [
            (float(m.group(1)), float(m.group(2)))
            for m in re.finditer(
                r'<g class="bubble"[^>]*><circle cx="([0-9.-]+)" cy="([0-9.-]+)"',
                svg_text,
            )
        ]

    pan_pts = _pts(pan_svg)
    zoom_pts = _pts(zoom_svg)
    assert len(pan_pts) == 4 and len(zoom_pts) == 4
    assert all(cx >= x_thr - 0.5 and cy >= y_thr - 0.5 for cx, cy in pan_pts)
    assert (max(x for x, _ in zoom_pts) - min(x for x, _ in zoom_pts)) > (
        max(x for x, _ in pan_pts) - min(x for x, _ in pan_pts)
    )
    assert (max(y for _, y in zoom_pts) - min(y for _, y in zoom_pts)) > (
        max(y for _, y in pan_pts) - min(y for _, y in pan_pts)
    )

    # 2. Local-friction-only folding: collapses empty right & bottom bands
    local_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(2, 2, 2, 4, 2, 0),
        concepts=(
            _mk("carrier:l1", "LocalA", 12.0, 25.0, "local_friction"),
            _mk("carrier:l2", "LocalB", 30.0, 50.0, "local_friction"),
        ),
        summary=ReportSummary(
            zone_counts={"local_friction": 2},
            top_hotspot_ids=(),
            healthy_spine_ids=(),
            local_friction_ids=("carrier:l1", "carrier:l2"),
        ),
    )
    l_res = _run_inline_js(HtmlRenderer().render(local_rep), tmp_path)
    l_svg = str(l_res["chartSvg"])
    l_thr = re.findall(
        r'<line class="thr-line" x1="([0-9.-]+)" y1="([0-9.-]+)" x2="([0-9.-]+)" y2="([0-9.-]+)"',
        l_svg,
    )
    assert len(l_thr) == 2
    assert float(l_thr[0][0]) > 0.75 * 760
    assert float(l_thr[1][1]) > 0.70 * 480
    assert "Spine Score (7\u2013100)" in l_svg
    assert "Active Friction (0\u201356)" in l_svg

    narrow_local_probe = """
const stage = getEl('chart-stage');
stage.clientWidth = 320;
stage.clientHeight = 360;
roInstances[0].trigger();
out.narrowLocalSvg = getEl('chart').innerHTML;
"""
    nl_res = _run_inline_js(
        HtmlRenderer().render(local_rep), tmp_path, extra_probe_js=narrow_local_probe
    )
    tick_45 = 'text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">45</text>'
    assert tick_45 in str(nl_res["narrowLocalSvg"])

    # Jumping from Concepts tab to a zombie ConceptRelation switches to Zombies tab
    rel_zombie_base = DataConcept(
        concept_id="typed:active.Model",
        canonical_name="ActiveModel",
        primary_kind="typed",
        spine_score=72.0,
        spine_metrics=SpineMetrics(1, 2, 2, 3, 5, 4, 1, 2),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0),
        zone="healthy_spine",
        pattern_tags=("HEALTHY_SPINE",),
        aliases={},
        shells=(),
        relations=(
            ConceptRelation(
                target_concept_id="typed:island.DeadIsland",
                target_name="DeadIsland",
                kind="layered_projection",
                direction="inbound",
                via_symbol="island.to_active",
            ),
        ),
        field_diff=FieldDiff((), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )
    rel_zombie_target = DataConcept(
        concept_id="typed:island.DeadIsland",
        canonical_name="DeadIsland",
        primary_kind="typed",
        spine_score=10.0,
        spine_metrics=SpineMetrics(1, 1, 1, 1, 0, 0, 1, 0),
        friction_score=0.0,
        friction_breakdown=FrictionBreakdown(0.0, 0.0, 0.0),
        zone="zombie",
        pattern_tags=("UNREACHABLE_ISLAND",),
        aliases={},
        shells=(),
        relations=(
            ConceptRelation(
                target_concept_id="typed:active.Model",
                target_name="ActiveModel",
                kind="layered_projection",
                direction="outbound",
                via_symbol="island.to_active",
            ),
        ),
        field_diff=FieldDiff((), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )
    z_rel_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(2, 2, 2, 3, 2, 0),
        concepts=(rel_zombie_base, rel_zombie_target),
        summary=ReportSummary(
            zone_counts={"healthy_spine": 1, "zombie": 1},
            top_hotspot_ids=(),
            healthy_spine_ids=("typed:active.Model",),
            zombie_ids=("typed:island.DeadIsland",),
        ),
    )
    z_rel_probe = """
getEl('list-pane').scrollTop = 75;
const relItem = (getEl('detail').childrenBySel['.rel-item'] || [])[0];
if (relItem) relItem.trigger('click');
out.zDetailHtml = getEl('detail').innerHTML;
out.zListScrollReset = getEl('list-pane').scrollTop;
out.zTabActive = tabBtns.find(b => b.getAttribute('data-tab') === 'zombies')
  .classList.contains('active');

getEl('list-pane').scrollTop = 60;
const backRel = (getEl('detail').childrenBySel['.rel-item'] || [])[0];
if (backRel) backRel.trigger('click');
out.backDetailHtml = getEl('detail').innerHTML;
out.backListScrollReset = getEl('list-pane').scrollTop;
out.backConceptsActive = tabBtns.find(b => b.getAttribute('data-tab') === 'concepts')
  .classList.contains('active');

tabBtns.find(b => b.getAttribute('data-tab') === 'zombies').trigger('click');
const activeBubble = (getEl('chart').childrenBySel['.bubble'] || [])
  .find(b => b.getAttribute('data-id') === 'typed:active.Model');
if (activeBubble) activeBubble.trigger('click');
out.bubbleFromZombieDetail = getEl('detail').innerHTML;
out.bubbleFromZombieConceptsActive = tabBtns.find(b => b.getAttribute('data-tab') === 'concepts')
  .classList.contains('active');
"""
    zr_res = _run_inline_js(HtmlRenderer().render(z_rel_rep), tmp_path, extra_probe_js=z_rel_probe)
    assert "DeadIsland" in str(zr_res["zDetailHtml"])
    assert zr_res["zListScrollReset"] == 0
    assert zr_res["zTabActive"] is True
    assert "ActiveModel" in str(zr_res["backDetailHtml"])
    assert zr_res["backListScrollReset"] == 0
    assert zr_res["backConceptsActive"] is True
    assert "ActiveModel" in str(zr_res["bubbleFromZombieDetail"])
    assert zr_res["bubbleFromZombieConceptsActive"] is True

    # 3. Empty, single-concept, and identical-score datasets stay NaN/Infinity-free
    empty_rep = AnalysisReport(targets=("src",), stats=ScanStats(0, 0, 0, 0, 0, 0))
    zoom_all_probe = """
for (const q of ['local_friction', 'refactor_hotspot', 'healthy_spine']) {
  quadPills.find(b => b.getAttribute('data-quad') === q).trigger('click');
  out['svg_' + q] = getEl('chart').innerHTML;
}
"""
    e_res = _run_inline_js(
        HtmlRenderer().render(empty_rep),
        tmp_path,
        extra_probe_js=zoom_all_probe,
    )
    assert "No matching concept available" in str(e_res["detailHtml"])
    for key in ("chartSvg", "svg_local_friction", "svg_refactor_hotspot", "svg_healthy_spine"):
        assert "NaN" not in str(e_res[key]) and "Infinity" not in str(e_res[key])

    single_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(1, 1, 1, 2, 1, 0),
        concepts=(_mk("typed:s1", "SoloHealthy", 82.0, 0.0, "healthy_spine"),),
        summary=ReportSummary(
            zone_counts={"healthy_spine": 1},
            top_hotspot_ids=(),
            healthy_spine_ids=("typed:s1",),
        ),
    )
    s_res = _run_inline_js(
        HtmlRenderer().render(single_rep),
        tmp_path,
        extra_probe_js=zoom_all_probe,
    )
    for key in ("chartSvg", "svg_local_friction", "svg_refactor_hotspot", "svg_healthy_spine"):
        assert "NaN" not in str(s_res[key]) and "Infinity" not in str(s_res[key])

    tied_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(2, 2, 2, 4, 2, 0),
        concepts=(
            _mk("typed:t1", "TiedA", 70.0, 40.0, "refactor_hotspot"),
            _mk("typed:t2", "TiedB", 70.0, 40.0, "refactor_hotspot"),
        ),
        summary=ReportSummary(
            zone_counts={"refactor_hotspot": 2},
            top_hotspot_ids=("typed:t1", "typed:t2"),
            healthy_spine_ids=(),
        ),
    )
    t_res = _run_inline_js(HtmlRenderer().render(tied_rep), tmp_path, extra_probe_js=zoom_all_probe)
    for key in ("chartSvg", "svg_local_friction", "svg_refactor_hotspot", "svg_healthy_spine"):
        assert "NaN" not in str(t_res[key]) and "Infinity" not in str(t_res[key])


def test_markdown_renderer_sections_and_budget_control() -> None:
    report = _sample_report()
    md_full = MarkdownRenderer(token_budget=4000).render(report)
    assert "Excluded Non-Data Types | 5" in md_full
    assert "| Entrypoints | 1 |" in md_full
    assert "| Config Inputs | 1 |" in md_full
    assert "| Debt per Module |" in md_full
    assert "## Entrypoints & Config Ingress" in md_full
    assert "Entrypoint Reach" in md_full
    assert "Local Friction | 1" in md_full
    assert "Normal | 1" in md_full
    assert "split_identity=25.0/35" in md_full
    assert "contract_leak=30.0/30" in md_full
    assert "schema_churn=0.0/20" in md_full
    assert "cohesion_bloat=0.0/15" in md_full
    assert "alias_entropy=1.49" in md_full
    assert "CONSTRUCTOR_BYPASS" in md_full
    assert "Related Concept Lineage" in md_full
    assert "src/pkg/exec.py:42" in md_full
    assert "## HEALTHY_SPINE Protection Zone" in md_full
    assert "Balance" in md_full
    assert "## ZOMBIE_MODEL Candidates" in md_full
    assert "DeadModel" in md_full

    md_tight = MarkdownRenderer(token_budget=550).render(report)
    assert len(md_tight) <= 550 * 4 + 300
    assert "## HEALTHY_SPINE Protection Zone" in md_tight
    assert "Omitted" in md_tight or "Trimmed" in md_tight


def test_json_renderer_is_deterministic_and_roundtrips() -> None:
    report = _sample_report()
    out1 = JsonRenderer().render(report)
    out2 = JsonRenderer().render(report)
    assert out1 == out2
    parsed = json.loads(out1)
    assert parsed["schema_version"] == REPORT_SCHEMA_VERSION
    assert parsed["stats"]["excluded_non_data_types"] == 5
    assert parsed["summary"]["zombie_ids"] == ["typed:pkg.old.DeadModel"]
    assert AnalysisReport.from_json(out1) == report

    try:
        ConceptRelation.from_dict(
            {
                "target_concept_id": "typed:a.B",
                "target_name": "B",
                "kind": "variant_family",
                "direction": "outbound",
                "via_symbol": "a.f",
            }
        )
    except ValueError as exc:
        assert "ConceptRelation.kind invalid" in str(exc)
    else:
        raise AssertionError("Expected ValueError for removed RelationKind 'variant_family'")


def _mk_chart_concept(
    cid: str,
    name: str,
    spine: float,
    fric: float,
    zone: ConceptZone,
    *,
    touches: int = 4,
    relations: tuple[ConceptRelation, ...] = (),
) -> DataConcept:
    bd = FrictionBreakdown(fric, 0.0, 0.0, 0.0, 0.0) if fric > 0 else FrictionBreakdown(0, 0, 0)
    return DataConcept(
        concept_id=cid,
        canonical_name=name,
        primary_kind="typed" if zone != "local_friction" else "carrier",
        spine_score=spine,
        spine_metrics=SpineMetrics(1, 2, 2, 3, touches, max(2, touches), 1, 2),
        friction_score=fric,
        friction_breakdown=bd,
        zone=zone,
        pattern_tags=("HEALTHY_SPINE",) if zone == "healthy_spine" else (),
        aliases={},
        shells=(),
        relations=relations,
        field_diff=FieldDiff((), {}, ()),
        producers=(),
        consumers=(),
        friction_sites=(),
    )


def _extract_chart_geometry(
    svg_text: str,
) -> tuple[
    tuple[float, float, float, float],
    list[tuple[float, float, float, float]],
    list[float],
    dict[str, tuple[float, float, float]],
]:
    rect_m = re.search(
        r'<rect x="([0-9.-]+)" y="([0-9.-]+)" width="([0-9.-]+)" '
        r'height="([0-9.-]+)" fill="none" stroke="var\(--border\)"/>',
        svg_text,
    )
    assert rect_m is not None
    pl = float(rect_m.group(1))
    pt = float(rect_m.group(2))
    right_edge = pl + float(rect_m.group(3))
    bottom_edge = pt + float(rect_m.group(4))
    thrs = [
        (float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)))
        for m in re.finditer(
            r'<line class="thr-line" x1="([0-9.-]+)" y1="([0-9.-]+)" '
            r'x2="([0-9.-]+)" y2="([0-9.-]+)"',
            svg_text,
        )
    ]
    zlines = [
        float(m.group(1))
        for m in re.finditer(
            r'<line class="zero-band-line" x1="[0-9.-]+" y1="([0-9.-]+)"',
            svg_text,
        )
    ]
    bubbles: dict[str, tuple[float, float, float]] = {}
    for m in re.finditer(
        r'<g class="bubble" data-id="([^"]*)" data-r="([0-9.-]+)"'
        r'[^>]*><circle cx="([0-9.-]+)" cy="([0-9.-]+)"',
        svg_text,
    ):
        bubbles[m.group(1)] = (float(m.group(2)), float(m.group(3)), float(m.group(4)))
    return (pl, pt, right_edge, bottom_edge), thrs, zlines, bubbles


def test_html_zero_friction_band_pure_and_beeswarm_alignment(tmp_path: Path) -> None:
    cluster_concepts = tuple(
        _mk_chart_concept(
            f"typed:pure.c{i}",
            f"ClusterNode{i}",
            72.0,
            0.0,
            "healthy_spine",
            touches=2 + i * 6,
        )
        for i in range(4)
    )
    spread_concepts = (
        _mk_chart_concept(
            "typed:pure.hub",
            "CoreSpineHub",
            86.0,
            0.0,
            "healthy_spine",
            touches=30,
            relations=(
                ConceptRelation(
                    target_concept_id="typed:pure.leaf",
                    target_name="LeafConfig",
                    kind="layered_projection",
                    direction="outbound",
                    via_symbol="pure.to_leaf",
                ),
            ),
        ),
        _mk_chart_concept(
            "typed:pure.leaf",
            "LeafConfig",
            52.0,
            0.0,
            "healthy_spine",
            touches=2,
        ),
        _mk_chart_concept(
            "typed:pure.edge_lo", "EdgeHealthy", 45.5, 0.0, "healthy_spine", touches=8
        ),
        _mk_chart_concept("typed:pure.edge_hi", "EdgeTop", 96.0, 0.0, "healthy_spine", touches=16),
        *(
            _mk_chart_concept(
                f"typed:pure.s{i}",
                f"SpineS{i}",
                56.0 + i * 4.5,
                0.0,
                "healthy_spine",
                touches=4 + (i % 5) * 3,
            )
            for i in range(8)
        ),
        *(
            _mk_chart_concept(
                f"typed:pure.n{i}",
                f"NormZero{i}",
                14.0 + i * 7.5,
                0.0,
                "normal",
                touches=3 + i * 3,
            )
            for i in range(4)
        ),
    )
    all_concepts = cluster_concepts + spread_concepts
    rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(10, 10, 10, 20, len(all_concepts), 0),
        concepts=all_concepts,
        summary=ReportSummary(
            zone_counts={"healthy_spine": 16, "normal": 4},
            top_hotspot_ids=(),
            healthy_spine_ids=tuple(
                c.concept_id for c in all_concepts if c.zone == "healthy_spine"
            ),
        ),
    )
    rendered = HtmlRenderer().render(rep)
    probe = """
out.panSvg = getEl('chart').innerHTML;
const hubBubble = (getEl('chart').childrenBySel['.bubble'] || [])
  .find(b => b.getAttribute('data-id') === 'typed:pure.hub');
hubBubble.trigger('click');
out.hubSelectedSvg = getEl('chart').innerHTML;
out.hubDetailHtml = getEl('detail').innerHTML;
hubBubble.trigger('mouseenter', { clientX: 40, clientY: 60 });
out.hubTooltipHtml = getEl('tooltip').innerHTML;

quadPills.find(b => b.getAttribute('data-quad') === 'normal').trigger('click');
out.withNormalSvg = getEl('chart').innerHTML;
getEl('reset-view-btn').trigger('click');

quadPills.find(b => b.getAttribute('data-quad') === 'healthy_spine').trigger('click');
out.zoomHealthySvg = getEl('chart').innerHTML;
getEl('reset-view-btn').trigger('click');
out.restoredSvg = getEl('chart').innerHTML;
"""
    res1 = _run_inline_js(rendered, tmp_path, extra_probe_js=probe)
    res2 = _run_inline_js(rendered, tmp_path, extra_probe_js=probe)
    assert res1["panSvg"] == res2["panSvg"]
    assert res1["withNormalSvg"] == res2["withNormalSvg"]
    assert res1["zoomHealthySvg"] == res2["zoomHealthySvg"]

    pan_svg = str(res1["panSvg"])
    norm_svg = str(res1["withNormalSvg"])
    zoom_svg = str(res1["zoomHealthySvg"])
    hub_svg = str(res1["hubSelectedSvg"])
    for txt in (pan_svg, norm_svg, zoom_svg, hub_svg, str(res1["restoredSvg"])):
        assert "NaN" not in txt and "Infinity" not in txt
        assert 'class="zero-band-line"' not in txt

    (pl, pt, right_edge, bottom_edge), thrs, _zl, pan_pts = _extract_chart_geometry(pan_svg)
    assert len(thrs) == 2
    x_thr = thrs[0][0]
    y_thr = thrs[1][1]
    assert len(pan_pts) == 16
    assert all(
        x_thr < cx < right_edge and y_thr < cy <= bottom_edge - r + 0.01
        for r, cx, cy in pan_pts.values()
    )
    pan_ys = [cy for _, _, cy in pan_pts.values()]
    assert max(pan_ys) - min(pan_ys) > 40.0

    # Same spine_score cluster keeps identical cx and avoids overlaps vertically
    cluster_xs = [pan_pts[f"typed:pure.c{i}"][1] for i in range(4)]
    assert max(cluster_xs) - min(cluster_xs) < 1e-6
    for i in range(4):
        for j in range(i + 1, 4):
            r1, x1, y1 = pan_pts[f"typed:pure.c{i}"]
            r2, x2, y2 = pan_pts[f"typed:pure.c{j}"]
            dist = ((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5
            assert dist >= r1 + r2 - 0.01

    # Higher touchFrequency anchors higher (smaller y in SVG) than low touchFrequency
    assert pan_pts["typed:pure.hub"][2] < pan_pts["typed:pure.leaf"][2]

    # Lineage arc & bubble label share final Beeswarm coordinates, and scores stay 0.0
    _, _, _, hub_pts = _extract_chart_geometry(hub_svg)
    r_hub, hx, hy = hub_pts["typed:pure.hub"]
    r_leaf, lx, ly = hub_pts["typed:pure.leaf"]
    edge_m = re.search(
        r'<g id="lineage-layer" class="lineage-layer">'
        r'<path[^>]*d="M ([0-9.-]+) ([0-9.-]+) Q [^ ]+ [^ ]+ ([0-9.-]+) ([0-9.-]+)"',
        hub_svg,
    )
    assert edge_m is not None
    sx0, sy0, ex0, ey0 = (float(edge_m.group(k)) for k in range(1, 5))
    assert abs(((sx0 - hx) ** 2 + (sy0 - hy) ** 2) ** 0.5 - (r_hub + 2.0)) < 0.25
    assert abs(((ex0 - lx) ** 2 + (ey0 - ly) ** 2) ** 0.5 - (r_leaf + 6.0)) < 0.25
    assert sy0 < bottom_edge - 10.0 and ey0 < bottom_edge - 10.0

    lbl_m = re.search(
        r'<text class="bubble-lbl" x="([0-9.-]+)" y="([0-9.-]+)"[^>]*>CoreSpineHub</text>',
        hub_svg,
    )
    assert lbl_m is not None
    lbl_x, lbl_y = float(lbl_m.group(1)), float(lbl_m.group(2))
    assert abs(lbl_x - hx) <= r_hub + 12.0 and abs(lbl_y - hy) <= r_hub + 30.0
    assert "Friction: 0.0" in str(res1["hubTooltipHtml"])
    assert "Friction: <strong>0.0</strong>" in str(res1["hubDetailHtml"])

    # With Normal enabled, left & right quadrants stay strictly separated at xThr
    _, norm_thrs, _, norm_pts = _extract_chart_geometry(norm_svg)
    nx_thr, ny_thr = norm_thrs[0][0], norm_thrs[1][1]
    assert len(norm_pts) == 20
    for c in all_concepts:
        r, cx, cy = norm_pts[c.concept_id]
        assert ny_thr < cy <= bottom_edge - r + 0.01
        if c.spine_score < 45.0:
            assert pl < cx < nx_thr
        else:
            assert nx_thr < cx < right_edge

    # Single-quadrant Healthy focus expands across full chart height cleanly
    (zpl, zpt, zre, zbe), zthrs, _, zoom_pts = _extract_chart_geometry(zoom_svg)
    assert zthrs == []
    assert len(zoom_pts) == 16
    assert all(zpl < cx < zre and zpt < cy <= zbe - r + 0.01 for r, cx, cy in zoom_pts.values())
    zoom_ys = [cy for _, _, cy in zoom_pts.values()]
    assert max(zoom_ys) - min(zoom_ys) > 40.0


def test_html_zero_friction_band_mixed_density_and_narrow_boundaries(tmp_path: Path) -> None:
    mixed_concepts = (
        *(
            _mk_chart_concept(
                f"typed:mix.z{i}",
                f"ZeroH{i}",
                50.0 + (i % 4) * 10.0,
                0.0,
                "healthy_spine",
                touches=2 + i * 3,
            )
            for i in range(10)
        ),
        *(
            _mk_chart_concept(
                f"typed:mix.nz{i}",
                f"ZeroN{i}",
                15.0 + (i % 2) * 15.0,
                0.0,
                "normal",
                touches=2 + i * 2,
            )
            for i in range(4)
        ),
        _mk_chart_concept("typed:mix.n_edge0", "ZeroNormEdge0", 0.0, 0.0, "normal", touches=3),
        _mk_chart_concept(
            "typed:mix.h_edge45", "ZeroEdge45", 45.0, 0.0, "healthy_spine", touches=6
        ),
        _mk_chart_concept("typed:mix.p1", "PosLowA", 54.0, 1.2, "healthy_spine", touches=6),
        _mk_chart_concept("typed:mix.p2", "PosLowB", 66.0, 5.5, "healthy_spine", touches=10),
        _mk_chart_concept("typed:mix.p3", "PosLowC", 74.0, 11.0, "healthy_spine", touches=14),
        _mk_chart_concept("typed:mix.p4", "PosLowD", 82.0, 16.5, "healthy_spine", touches=18),
        _mk_chart_concept("typed:mix.pn", "PosNorm", 28.0, 7.0, "normal", touches=5),
        _mk_chart_concept("typed:mix.h1", "HotspotA", 78.0, 34.0, "refactor_hotspot", touches=20),
        _mk_chart_concept(
            "typed:mix.h2", "HotspotEdge100", 100.0, 100.0, "refactor_hotspot", touches=25
        ),
        _mk_chart_concept("carrier:mix.l1", "LocalA", 20.0, 28.0, "local_friction", touches=7),
    )
    mixed_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(12, 12, 12, 24, len(mixed_concepts), 0),
        concepts=mixed_concepts,
        summary=ReportSummary(
            zone_counts={
                "healthy_spine": 15,
                "normal": 6,
                "refactor_hotspot": 2,
                "local_friction": 1,
            },
            top_hotspot_ids=("typed:mix.h1", "typed:mix.h2"),
            healthy_spine_ids=tuple(
                c.concept_id for c in mixed_concepts if c.zone == "healthy_spine"
            ),
            local_friction_ids=("carrier:mix.l1",),
        ),
    )
    mixed_probe = """
out.panSvg = getEl('chart').innerHTML;
quadPills.find(b => b.getAttribute('data-quad') === 'normal').trigger('click');
out.withNormalSvg = getEl('chart').innerHTML;
getEl('reset-view-btn').trigger('click');

quadPills.find(b => b.getAttribute('data-quad') === 'healthy_spine').trigger('click');
out.zoomHealthySvg = getEl('chart').innerHTML;
quadPills.find(b => b.getAttribute('data-quad') === 'refactor_hotspot').trigger('click');
out.zoomHotspotSvg = getEl('chart').innerHTML;
getEl('reset-view-btn').trigger('click');

const stage = getEl('chart-stage');
stage.clientWidth = 320;
stage.clientHeight = 280;
roInstances[0].trigger();
out.narrowPanSvg = getEl('chart').innerHTML;
quadPills.find(b => b.getAttribute('data-quad') === 'healthy_spine').trigger('click');
out.narrowZoomSvg = getEl('chart').innerHTML;
"""
    m_res = _run_inline_js(HtmlRenderer().render(mixed_rep), tmp_path, extra_probe_js=mixed_probe)
    by_id = {c.concept_id: c for c in mixed_concepts}

    for key in ("panSvg", "withNormalSvg", "zoomHealthySvg", "narrowPanSvg", "narrowZoomSvg"):
        svg_txt = str(m_res[key])
        assert "NaN" not in svg_txt and "Infinity" not in svg_txt
        assert 'class="zero-band-line"' in svg_txt
        assert 'class="zero-band-lbl"' in svg_txt

    assert 'class="zero-band-line"' not in str(m_res["zoomHotspotSvg"])
    assert "NaN" not in str(m_res["zoomHotspotSvg"])

    for key in ("withNormalSvg", "narrowPanSvg"):
        (pl, pt, right_edge, bottom_edge), thrs, zlines, pts = _extract_chart_geometry(
            str(m_res[key])
        )
        assert len(thrs) == 2 and len(zlines) == 1
        x_thr, y_thr, zero_line_y = thrs[0][0], thrs[1][1], zlines[0]
        assert y_thr < zero_line_y < bottom_edge
        zero_ys: list[float] = []
        for cid, (r, cx, cy) in pts.items():
            c = by_id[cid]
            assert pl + 4.0 <= cx <= right_edge - 4.0 and pt + 4.0 <= cy <= bottom_edge - 4.0
            if c.spine_score < 45.0:
                assert cx < x_thr
            else:
                assert cx >= x_thr
            if c.friction_score >= 20.0:
                assert cy <= y_thr
            elif c.friction_score > 1e-6:
                assert y_thr <= cy < zero_line_y
            else:
                assert zero_line_y < cy <= bottom_edge - r + 0.01
                zero_ys.append(cy)
        assert pts["typed:mix.h_edge45"][1] > x_thr
        assert pts["typed:mix.h2"][1] <= right_edge - 4.0
        assert pts["typed:mix.h2"][2] >= pt + 4.0
        if key == "withNormalSvg":
            assert pts["typed:mix.n_edge0"][1] >= pl + 4.0
            assert max(zero_ys) - min(zero_ys) > 30.0

    # Mixed single-quadrant Healthy focus keeps zero-band separation both wide and narrow
    for key in ("zoomHealthySvg", "narrowZoomSvg"):
        (pl, pt, right_edge, bottom_edge), zthrs, zlines, pts = _extract_chart_geometry(
            str(m_res[key])
        )
        assert zthrs == [] and len(zlines) == 1
        zero_line_y = zlines[0]
        for cid, (r, cx, cy) in pts.items():
            c = by_id[cid]
            assert pl <= cx <= right_edge
            if c.friction_score > 1e-6:
                assert pt <= cy < zero_line_y
            else:
                assert zero_line_y < cy <= bottom_edge - r + 0.01

    # Ultra-dense identical-coordinate stress test: deterministic fallback & millisecond runtime
    dense_concepts = tuple(
        _mk_chart_concept(
            f"typed:dense.d{i:03d}",
            f"DenseNode{i}",
            70.0,
            0.0,
            "healthy_spine",
            touches=1 + (i % 12),
        )
        for i in range(120)
    )
    dense_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(20, 20, 20, 40, len(dense_concepts), 0),
        concepts=dense_concepts,
        summary=ReportSummary(
            zone_counts={"healthy_spine": len(dense_concepts)},
            top_hotspot_ids=(),
            healthy_spine_ids=tuple(c.concept_id for c in dense_concepts),
        ),
    )
    dense_probe = """
const t0 = Date.now();
quadPills.find(b => b.getAttribute('data-quad') === 'healthy_spine').trigger('click');
out.zoomMs = Date.now() - t0;
out.denseZoomSvg = getEl('chart').innerHTML;
"""
    d_res = _run_inline_js(HtmlRenderer().render(dense_rep), tmp_path, extra_probe_js=dense_probe)
    zoom_ms = d_res["zoomMs"]
    assert isinstance(zoom_ms, (int, float)) and zoom_ms < 500
    dense_svg = str(d_res["denseZoomSvg"])
    assert "NaN" not in dense_svg and "Infinity" not in dense_svg
    (_dpl, dpt, _dre, dbe), _dthrs, _dzl, dense_pts = _extract_chart_geometry(dense_svg)
    assert len(dense_pts) == 120
    assert all(dpt < cy <= dbe - r + 0.01 for r, _cx, cy in dense_pts.values())
    dense_xs = [cx for _, cx, _ in dense_pts.values()]
    assert max(dense_xs) - min(dense_xs) < 1e-6

    # Positive-only low friction (zeroItems == 0) keeps inset margins without zero-band line
    pos_only_rep = AnalysisReport(
        targets=("src",),
        stats=ScanStats(3, 3, 3, 6, 3, 0),
        concepts=(
            _mk_chart_concept("typed:po1", "PosOnlyA", 48.0, 2.0, "healthy_spine", touches=5),
            _mk_chart_concept("typed:po2", "PosOnlyB", 72.0, 8.0, "healthy_spine", touches=8),
            _mk_chart_concept("typed:po3", "PosOnlyC", 96.0, 15.0, "healthy_spine", touches=12),
        ),
        summary=ReportSummary(
            zone_counts={"healthy_spine": 3},
            top_hotspot_ids=(),
            healthy_spine_ids=("typed:po1", "typed:po2", "typed:po3"),
        ),
    )
    po_res = _run_inline_js(HtmlRenderer().render(pos_only_rep), tmp_path)
    po_svg = str(po_res["chartSvg"])
    assert "NaN" not in po_svg and "Infinity" not in po_svg
    assert 'class="zero-band-line"' not in po_svg
    (ppl, ppt, pre, pbe), pthrs, _, po_pts = _extract_chart_geometry(po_svg)
    assert len(pthrs) == 2
    assert all(
        pthrs[0][0] < cx < pre and pthrs[1][1] < cy < pbe - 4.0 for _r, cx, cy in po_pts.values()
    )
    assert ppl < pre and ppt < pbe


def test_html_hygiene_tab_arrow_keyboard_navigation(tmp_path: Path) -> None:
    clones = (
        CloneGroup(
            group_id="g_alpha",
            kind="exact_function",
            severity="hard",
            exec_lines=18,
            ast_nodes=42,
            similarity=1.0,
            sites=(
                CloneSite("pkg/a.py", "pkg.a", "fn_alpha", 10, 28, 18),
                CloneSite("pkg/b.py", "pkg.b", "fn_alpha_copy", 12, 30, 18),
            ),
        ),
    )
    funcs = (
        OversizedFunction(
            function_id="pkg.heavy.process_batch",
            file_path="pkg/heavy.py",
            module_id="pkg.heavy",
            qualname="process_batch",
            line=5,
            end_line=350,
            raw_lines=345,
            exec_lines=290,
            non_data_lines=320,
            branches=16,
            max_depth=5,
            severity="advisory",
        ),
    )
    hyg = HygieneReport(
        summary=compute_hygiene_summary(clones, funcs),
        clones=clones,
        oversized_functions=funcs,
    )
    base_rep = _sample_report()
    hyg_rep = AnalysisReport(
        targets=base_rep.targets,
        stats=base_rep.stats,
        concepts=base_rep.concepts,
        entrypoints=base_rep.entrypoints,
        config_ingress=base_rep.config_ingress,
        parse_errors=base_rep.parse_errors,
        health=base_rep.health,
        summary=base_rep.summary,
        hygiene=hyg,
    )
    probe = """
const tabByName = t => tabBtns.find(b => b.getAttribute('data-tab') === t);
tabByName('hygiene').trigger('click');
out.initialDetail = getEl('detail').innerHTML;
out.initialTabHtml = getEl('tab-panel').innerHTML;
getEl('detail-pane').scrollTop = 120;
document.activeElement = null;
document.trigger('keydown', { key: 'ArrowDown' });
out.afterDownDetail = getEl('detail').innerHTML;
out.afterDownTabHtml = getEl('tab-panel').innerHTML;
out.afterDownDetailScroll = getEl('detail-pane').scrollTop;
document.trigger('keydown', { key: 'ArrowUp' });
out.afterUpDetail = getEl('detail').innerHTML;
document.activeElement = getEl('search');
document.trigger('keydown', { key: 'ArrowDown', target: getEl('search') });
out.afterBlockedSearchDetail = getEl('detail').innerHTML;
"""
    res = _run_inline_js(HtmlRenderer().render(hyg_rep), tmp_path, extra_probe_js=probe)
    assert "fn_alpha" in str(res["initialDetail"])
    assert "process_batch" in str(res["afterDownDetail"])
    assert 'class="concept-row sel" data-id="fn:pkg.heavy.process_batch"' in str(
        res["afterDownTabHtml"]
    )
    assert res["afterDownDetailScroll"] == 0
    assert "fn_alpha" in str(res["afterUpDetail"])
    assert "fn_alpha" in str(res["afterBlockedSearchDetail"])
