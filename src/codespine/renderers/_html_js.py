"""Inline JavaScript controller for the adaptive master-detail HTML dashboard."""

from __future__ import annotations

HTML_JS = r"""
const data = JSON.parse(document.getElementById('codespine-data').textContent);
const state = {selectedQuad:null, showNormal:false, axisFilter:null, activeTab:'concepts',
  selectedId:null, selectedHygieneId:null, search:'', theme:'dark', splitPct:62, listPct:42};
let hoveredId = null, lastChartCtx = null, lastStageSize = {W:0, H:0};
let draggingSplit = false, draggingDrawerSplit = false;
const FRICTION_AXES = [
  {key:'split_identity', label:'Split Identity', cap:35, dark:'#fb7185', light:'#e11d48'},
  {key:'contract_leak', label:'Contract Leak', cap:30, dark:'#c084fc', light:'#7c3aed'},
  {key:'schema_churn', label:'Schema Churn', cap:20, dark:'#22d3ee', light:'#0284c7'},
  {key:'cohesion_bloat', label:'Cohesion Bloat', cap:15, dark:'#fbbf24', light:'#d97706'}
];
const EXTRA_AXIS_PALETTE = [{dark:'#f472b6', light:'#db2777'},
  {dark:'#818cf8', light:'#4f46e5'}, {dark:'#fb923c', light:'#ea580c'},
  {dark:'#38bdf8', light:'#0369a1'}, {dark:'#e879f9', light:'#a21caf'}];
const IGNORED_KEYS = new Set(['alias_entropy']);
const ZONE_LBL = {refactor_hotspot:'Hotspot', healthy_spine:'Healthy', local_friction:'Local',
  normal:'Normal', zombie:'Zombie'};
const KIND_LBL = {typed:'Typed Model', carrier:'Dict / Table Carrier', anchor:'Config Anchor'};
const TAB_LBL = {
  concepts:'Concepts', entrypoints:'Entrypoints', config:'Config', zombies:'Zombies',
  hygiene:'Hygiene'
};
const CFG_PRIO = {default_conflict:0, scattered:1, crystallized:2, centralized_raw:3};
const ACRONYMS = new Set(['cli', 'env', 'api', 'dto', 'id', 'url']);
const $ = id => document.getElementById(id);
const onId = (id, ev, fn) => { const el = $(id); if(el) el.addEventListener(ev, fn); };

function esc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}
function formatLabel(raw){
  if(raw == null) return '';
  const parts = String(raw).trim().split(/[_\s]+/).filter(Boolean);
  if(!parts.length) return String(raw);
  return parts.map(p => {
    const low = p.toLowerCase();
    return ACRONYMS.has(low) ? low.toUpperCase() : low.charAt(0).toUpperCase() + low.slice(1);
  }).join(' ');
}
function zoneLabel(z){ return ZONE_LBL[z] || formatLabel(z); }
function kindLabel(k){ return KIND_LBL[k] || formatLabel(k); }
function axisColor(ax){ return state.theme === 'light' ? ax.light : ax.dark; }
function setClass(el, cls, on){
  if(el && el.classList && typeof el.classList.toggle === 'function'){
    el.classList.toggle(cls, !!on);
  }
}
function setVisible(el, on, mode){
  if(el){ el.hidden = !on; if(el.style) el.style.display = on ? (mode || '') : 'none'; }
}
function scrollListTop(){
  const p = $('list-pane'); if(p && typeof p.scrollTop === 'number') p.scrollTop = 0;
}
function scrollDetailTop(){
  const d = $('detail-pane'); if(d && typeof d.scrollTop === 'number') d.scrollTop = 0;
}
function ensureSelectedRowVisible(){
  const panel = $('tab-panel'), pane = $('list-pane');
  if(!panel || typeof panel.querySelector !== 'function') return;
  const row = panel.querySelector('.concept-row.sel');
  if(!row) return;
  if(pane && typeof pane.getBoundingClientRect === 'function' &&
    typeof row.getBoundingClientRect === 'function'){
    const pr = pane.getBoundingClientRect(), rr = row.getBoundingClientRect();
    if(pr.height > 0 && rr.height > 0 && rr.top >= pr.top && rr.bottom <= pr.bottom) return;
  }
  if(typeof row.scrollIntoView === 'function'){
    row.scrollIntoView({block:'nearest', behavior:'smooth'});
  }
}
function resolveActiveAxes(report){
  const axes = FRICTION_AXES.map(ax => ({...ax, maxObserved:ax.cap}));
  const byKey = new Map(axes.map(ax => [ax.key, ax]));
  let extraIdx = 0;
  for(const c of (report.concepts || [])){
    for(const [k, raw] of Object.entries(c.friction_breakdown || {})){
      if(IGNORED_KEYS.has(k) || typeof raw !== 'number' || !Number.isFinite(raw)) continue;
      const cur = byKey.get(k);
      if(cur){ if(raw > cur.maxObserved) cur.maxObserved = raw; continue; }
      const pal = EXTRA_AXIS_PALETTE[extraIdx++ % EXTRA_AXIS_PALETTE.length];
      const added = {key:k, label:formatLabel(k), cap:null,
        maxObserved:Math.max(25, raw), dark:pal.dark, light:pal.light};
      axes.push(added); byKey.set(k, added);
    }
  }
  return axes;
}
const activeAxes = resolveActiveAxes(data);
const conceptsById = new Map((data.concepts || []).map(c => [c.concept_id, c]));
const entrypointsById = new Map((data.entrypoints || []).map(ep => [ep.entrypoint_id, ep]));

function axisValue(c, key){
  const v = Number((c.friction_breakdown || {})[key]);
  return Number.isFinite(v) && v > 0 ? v : 0;
}
function matchesSearch(c, needle){
  if(!needle) return true;
  const ak = Object.keys(c.aliases || {}).join(' ');
  const sh = (c.shells || []).map(s => s.identifier+' '+s.name+' '+s.shell_kind).join(' ');
  const rel = (c.relations || []).map(r => r.target_name+' '+r.via_symbol).join(' ');
  const eps = (c.reachable_entrypoints || []).map(id => {
    const ep = entrypointsById.get(id);
    return ep ? id + ' ' + ep.name + ' ' + ep.module_id : id;
  }).join(' ');
  const hay = c.canonical_name+' '+c.concept_id+' '+ak+' '+sh+' '+rel+' '+eps;
  return hay.toLowerCase().includes(needle);
}
function linkedConceptText(ids){
  return (ids || []).map(cid => {
    const c = conceptsById.get(cid); return c ? c.canonical_name + ' ' + cid : cid;
  }).join(' ');
}
function matchesEpSearch(ep, needle){
  if(!needle) return true;
  const ids = [...(ep.config_concept_ids || []), ...(ep.core_concept_ids || [])];
  const hay = ep.name+' '+ep.kind+' '+ep.module_id+' '+ep.symbol+' '+
    ep.file_path+' '+linkedConceptText(ids);
  return hay.toLowerCase().includes(needle);
}
function matchesCfgSearch(ci, needle){
  if(!needle) return true;
  const linked = linkedConceptText(ci.crystallized_concept_ids);
  return (ci.key+' '+ci.source_kind+' '+ci.status+' '+(ci.modules || []).join(' ')+
    ' '+(ci.sites || []).join(' ')+' '+linked).toLowerCase().includes(needle);
}
function quadCounts(){
  const needle = state.search.trim().toLowerCase();
  const counts = {refactor_hotspot:0, healthy_spine:0, local_friction:0, normal:0};
  for(const c of (data.concepts || [])){
    if(c.zone === 'zombie') continue;
    if(state.axisFilter && axisValue(c, state.axisFilter) <= 0) continue;
    if(matchesSearch(c, needle) && counts[c.zone] != null) counts[c.zone] += 1;
  }
  return counts;
}
function filteredChartConcepts(){
  const needle = state.search.trim().toLowerCase();
  return (data.concepts || []).filter(c => {
    if(c.zone === 'zombie') return false;
    if(state.selectedQuad){ if(c.zone !== state.selectedQuad) return false; }
    else if(!state.showNormal && c.zone === 'normal') return false;
    if(state.axisFilter && axisValue(c, state.axisFilter) <= 0) return false;
    return matchesSearch(c, needle);
  });
}
function filteredZombies(){
  const needle = state.search.trim().toLowerCase();
  return (data.concepts || []).filter(c => c.zone === 'zombie' && matchesSearch(c, needle));
}
function hygieneItems(){
  const hyg = data.hygiene || {};
  const clones = (hyg.clones || []).map(g => ({
    kind:'clone', id:'clone:'+g.group_id, severity:g.severity, item:g,
    text:(g.kind+' '+(g.block_kind||'')+' '+(g.sites||[]).map(
      s=>s.file_path+' '+s.symbol).join(' ')).toLowerCase()
  }));
  const funcs = (hyg.oversized_functions || []).map(f => ({
    kind:'func', id:'fn:'+f.function_id, severity:f.severity, item:f,
    text:(f.qualname+' '+f.function_id+' '+f.file_path).toLowerCase()
  }));
  return [...clones, ...funcs];
}
function filteredHygiene(items){
  const needle = state.search.trim().toLowerCase();
  return needle ? items.filter(x => x.text.includes(needle)) : items;
}
function resolveSelectedId(chartItems, zombies){
  if(state.activeTab === 'zombies'){
    if(zombies.length){
      if(state.selectedId && zombies.some(c => c.concept_id === state.selectedId)){
        return state.selectedId;
      }
      return zombies[0].concept_id;
    }
    if(state.selectedId && chartItems.some(c => c.concept_id === state.selectedId)){
      return state.selectedId;
    }
    return chartItems.length ? chartItems[0].concept_id : null;
  }
  if(state.selectedId && chartItems.some(c => c.concept_id === state.selectedId)){
    return state.selectedId;
  }
  if(state.activeTab !== 'concepts' && state.selectedId &&
    zombies.some(c => c.concept_id === state.selectedId)){
    return state.selectedId;
  }
  return chartItems.length ? chartItems[0].concept_id : null;
}
function selectConcept(targetId, opts){
  const prev = state.selectedId;
  state.selectedId = targetId;
  renderAll();
  if((opts && opts.resetDetailScroll) || state.selectedId !== prev) scrollDetailTop();
}
function jumpToConcept(targetId){
  const obj = conceptsById.get(targetId);
  if(!obj) return;
  if(obj.zone === 'zombie'){
    if(state.activeTab === 'concepts'){
      state.activeTab = 'zombies';
      scrollListTop();
    }
  } else {
    if(state.activeTab === 'zombies'){
      state.activeTab = 'concepts';
      scrollListTop();
    }
    if(obj.zone === 'normal') state.showNormal = true;
    if(state.selectedQuad && state.selectedQuad !== obj.zone) state.selectedQuad = null;
    if(state.axisFilter && axisValue(obj, state.axisFilter) <= 0) state.axisFilter = null;
  }
  const needle = state.search.trim().toLowerCase();
  if(needle && !matchesSearch(obj, needle)){
    state.search = '';
    const se = $('search');
    if(se) se.value = '';
  }
  selectConcept(targetId, {resetDetailScroll:true});
}
function formatConceptChips(ids, prefix){
  return (ids || []).map(cid => {
    const c = conceptsById.get(cid), label = c ? c.canonical_name : cid;
    return '<button type="button" class="chip-jump" data-target="'+esc(cid)+'">'+
      esc(prefix ? prefix + ': ' + label : label)+'</button>';
  }).join('');
}
function bindClickList(root, sel, attrName, fn){
  if(!root) return;
  root.querySelectorAll(sel).forEach(el => {
    el.addEventListener('click', () => fn(el.getAttribute(attrName)));
  });
}
function renderLegend(axes){
  const box = $('chart-legend');
  if(!box) return;
  const zCol = ZERO_THEME[state.theme] || ZERO_THEME.dark;
  const axisHtml = axes.map(ax => {
    const col = axisColor(ax), active = state.axisFilter === ax.key;
    const sty = active ? ' style="border-color:'+col+';box-shadow:0 0 0 1px '+col+' inset"' : '';
    return '<button type="button" class="legend-item legend-btn'+(active ? ' active' : '')+
      '" data-axis="'+esc(ax.key)+'" aria-pressed="'+(active ? 'true' : 'false')+'"'+sty+
      '><span class="legend-swatch" style="background:'+col+'"></span><span>'+
      esc(ax.label)+'</span></button>';
  }).join('');
  const zeroHtml = '<span class="legend-item"><span class="legend-swatch" style="background:'+
    zCol.fill+';opacity:0.65;border:1px solid '+zCol.stroke+
    '"></span><span>Zero Friction</span></span>';
  const sizeHtml = '<span class="legend-item"><span class="legend-size">'+
    '<i style="width:7px;height:7px"></i><i style="width:12px;height:12px"></i>'+
    '</span><span>Area = Touch Frequency</span></span>';
  box.innerHTML = axisHtml + zeroHtml + sizeHtml;
  bindClickList(box, '[data-axis]', 'data-axis', key => {
    state.axisFilter = state.axisFilter === key ? null : key;
    renderAll();
  });
}
function renderQuadPills(){
  const counts = quadCounts();
  const labels = {
    local_friction:'Local Friction', refactor_hotspot:'Hotspots',
    healthy_spine:'Healthy', normal:'Normal'
  };
  document.querySelectorAll('[data-quad]').forEach(btn => {
    const q = btn.getAttribute('data-quad'), n = counts[q] != null ? counts[q] : 0;
    const base = labels[q] || formatLabel(q);
    if(q === 'normal'){
      const on = state.selectedQuad === 'normal' ||
        (state.selectedQuad === null && state.showNormal);
      btn.textContent = base + ' \u00b7 ' + n + (on ? '' : ' (hidden)');
      setClass(btn, 'active', on); setClass(btn, 'is-muted', !on);
      setClass(btn, 'is-dimmed', state.selectedQuad !== null && state.selectedQuad !== 'normal');
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    } else {
      const solo = state.selectedQuad === q;
      btn.textContent = base + ' \u00b7 ' + n;
      setClass(btn, 'active', solo);
      setClass(btn, 'is-dimmed', state.selectedQuad !== null && !solo);
      btn.setAttribute('aria-pressed', solo ? 'true' : 'false');
    }
  });
  const dirty = state.selectedQuad !== null || state.axisFilter !== null || state.showNormal;
  setVisible($('reset-view-btn'), dirty, 'inline-block');
}
function renderConceptRow(c, axes){
  const sel = c.concept_id === state.selectedId ? ' sel' : '';
  const segs = axes.map(ax => ({ax, val:axisValue(c, ax.key)})).filter(s => s.val > 0);
  const denom = Math.max(100, segs.reduce((acc, s) => acc + s.val, 0));
  const barSegs = segs.map(s => '<span class="mini-seg" style="width:'+
    ((s.val / denom) * 100).toFixed(1)+'%;background:'+axisColor(s.ax)+'" title="'+
    esc(s.ax.label)+': '+s.val.toFixed(1)+'"></span>').join('');
  const sm = c.spine_metrics || {}, touches = Number(sm.function_touch_count) || 0;
  return '<div class="concept-row'+sel+'" data-id="'+esc(c.concept_id)+'"><div class="row-top">'+
    '<span class="row-name">'+esc(c.canonical_name)+'</span><span class="badge q-'+esc(c.zone)+
    '">'+esc(zoneLabel(c.zone))+'</span></div><div class="row-meta"><span>'+
    esc(kindLabel(c.primary_kind))+' \u00b7 '+(sm.module_reach || 0)+'m \u00b7 '+touches+
    't</span><span class="row-scores"><span>Spine '+c.spine_score.toFixed(1)+'</span><span>Fric '+
    c.friction_score.toFixed(1)+'</span><span class="mini-bar">'+barSegs+'</span></span></div>'+
    '</div>';
}
function renderTabContent(chartItems, zombies, eps, cfgs, hygItems){
  const panel = $('tab-panel'), pane = $('list-pane');
  if(!panel) return;
  const savedTop = pane && typeof pane.scrollTop === 'number' ? pane.scrollTop : null;
  const restoreScroll = () => {
    if(pane && savedTop !== null && typeof pane.scrollTop === 'number') pane.scrollTop = savedTop;
  };
  const openConcept = cid => selectConcept(cid, {resetDetailScroll:true});
  const openHygiene = hid => { state.selectedHygieneId = hid; renderAll(); scrollDetailTop(); };
  if(state.activeTab === 'hygiene'){
    panel.innerHTML = hygItems.length ? hygItems.map(h => {
      const sel = h.id === state.selectedHygieneId ? ' sel' : '';
      const badge = '<span class="badge h-'+esc(h.severity)+'">'+
        esc(formatLabel(h.severity))+'</span>';
      if(h.kind === 'clone'){
        const g = h.item, lbl = g.block_kind ? g.kind + ':' + g.block_kind : g.kind;
        const first = (g.sites || [])[0];
        const meta = (g.sites||[]).length+' sites \u00b7 '+g.exec_lines+'L'+
          (first ? ' \u00b7 '+first.symbol : '');
        return '<div class="concept-row'+sel+'" data-id="'+esc(h.id)+'"><div class="row-top">'+
          '<span class="row-name">'+esc(lbl)+'</span>'+badge+'</div><div class="row-meta"><span>'+
          esc(meta)+'</span><span>sim '+Number(g.similarity||1).toFixed(2)+'</span></div></div>';
      }
      const f = h.item;
      return '<div class="concept-row'+sel+'" data-id="'+esc(h.id)+'"><div class="row-top">'+
        '<span class="row-name">'+esc(f.qualname)+'</span>'+badge+
        '</div><div class="row-meta"><span>'+
        esc(f.file_path+':'+f.line)+'</span><span>'+f.non_data_lines+'L \u00b7 '+f.branches+
        'br \u00b7 d'+f.max_depth+'</span></div></div>';
    }).join('') : '<div class="sub">No implementation hygiene findings detected.</div>';
    bindClickList(panel, '.concept-row', 'data-id', openHygiene);
    restoreScroll();
    return;
  }
  if(state.activeTab === 'concepts' || state.activeTab === 'zombies'){
    panel.innerHTML = state.activeTab === 'concepts'
      ? (chartItems.length ? chartItems.map(c => renderConceptRow(c, activeAxes)).join('')
          : '<div class="sub">No concepts match active filters.</div>')
      : (zombies.length ? zombies.map(c => {
          const sel = c.concept_id === state.selectedId ? ' sel' : '';
          const sh = (c.shells || [])[0], loc = sh ? sh.file_path + ':' + sh.line : '-';
          const tags = c.pattern_tags || [];
          const reason = tags.includes('UNREACHABLE_ISLAND') ? 'Unreachable Island'
            : (tags.includes('DEAD_CARRIER') ? 'Dead Carrier' : 'Zombie Model');
          return '<div class="concept-row'+sel+'" data-id="'+esc(c.concept_id)+
            '"><div class="row-top"><span class="row-name">'+esc(c.canonical_name)+
            '</span><span class="badge q-zombie">'+esc(reason)+
            '</span></div><div class="row-meta"><span>'+esc(kindLabel(c.primary_kind))+
            '</span><span>'+esc(loc)+'</span></div></div>';
        }).join('') : '<div class="sub">No dead models or unreachable islands detected.</div>');
    bindClickList(panel, '.concept-row', 'data-id', openConcept);
    restoreScroll();
    return;
  }
  if(state.activeTab === 'entrypoints'){
    panel.innerHTML = eps.length ? eps.map(ep => {
      const chips = formatConceptChips(ep.config_concept_ids, 'Cfg') +
        formatConceptChips(ep.core_concept_ids, '');
      const chipBlock = chips ? '<div class="chip-row">'+chips+'</div>'
        : '<div class="sub">No linked typed concepts</div>';
      return '<div class="boundary-item"><div class="boundary-head"><strong>'+esc(ep.name)+
        '</strong><span class="tag">'+esc(formatLabel(ep.kind))+'</span></div><div class="sub">'+
        esc(ep.module_id)+':'+esc(ep.symbol)+' @ '+esc(ep.file_path)+':'+ep.line+' | Reach: '+
        (Number(ep.reachable_module_count) || 0)+' mod(s)</div>'+chipBlock+'</div>';
    }).join('') : '<div class="sub">No matching static entrypoints discovered.</div>';
    bindClickList(panel, '.chip-jump', 'data-target', jumpToConcept);
    restoreScroll();
    return;
  }
  if(state.activeTab === 'config'){
    const sorted = [...cfgs].sort((a, b) =>
      (CFG_PRIO[a.status] != null ? CFG_PRIO[a.status] : 9) -
      (CFG_PRIO[b.status] != null ? CFG_PRIO[b.status] : 9)
    );
    panel.innerHTML = sorted.length ? sorted.map(ci => {
      const cls = ci.status === 'default_conflict' ? ' cfg-alert'
        : (ci.status === 'scattered' ? ' cfg-warn' : '');
      const defs = (ci.default_values || []).length
        ? '<div class="sub">Defaults: '+esc(ci.default_values.join(', '))+'</div>' : '';
      const sites = (ci.sites || []).slice(0, 4).map(esc).join(', ') +
        ((ci.sites || []).length > 4 ? ' (+'+((ci.sites || []).length - 4)+' more)' : '');
      const chips = formatConceptChips(ci.crystallized_concept_ids, 'Typed');
      return '<div class="boundary-item'+cls+'"><div class="boundary-head"><strong>'+esc(ci.key)+
        '</strong><span class="badge cfg-'+esc(ci.status)+'">'+esc(formatLabel(ci.status))+
        '</span></div><div class="sub">'+esc(formatLabel(ci.source_kind))+' | Modules ('+
        (ci.modules || []).length+'): '+esc((ci.modules || []).join(', ') || '-')+'</div>'+defs+
        '<div class="sub">Sites: '+(sites || '-')+'</div>'+
        (chips ? '<div class="chip-row">'+chips+'</div>' : '')+'</div>';
    }).join('') : '<div class="sub">No matching configuration or environment inputs.</div>';
    bindClickList(panel, '.chip-jump', 'data-target', jumpToConcept);
    restoreScroll();
  }
}
function renderDetail(c, axes){
  const box = $('detail');
  if(!box) return;
  if(!c){
    box.innerHTML = '<div class="detail-empty">No matching concept available to inspect. '+
      'Adjust filters or select a concept from the list or chart.</div>';
    return;
  }
  const bars = axes.map(ax => {
    const val = axisValue(c, ax.key), cap = ax.cap != null ? ax.cap : Math.max(25, ax.maxObserved);
    const col = axisColor(ax), valTxt = ax.cap != null ? val.toFixed(1)+'/'+ax.cap : val.toFixed(1);
    return '<div class="bar-row"><span class="bar-lbl"><span class="tip-dot" style="background:'+
      col+'"></span><span>'+esc(ax.label)+'</span></span><div class="bar-track">'+
      '<div class="bar-fill" style="width:'+Math.min(100, (val / cap) * 100).toFixed(0)+
      '%;background:'+col+'"></div></div><span>'+valTxt+'</span></div>';
  }).join('');
  const sites = (c.friction_sites || []).length ? c.friction_sites.map(st =>
    '<div class="site"><strong>'+esc(st.file_path)+':'+st.line+'</strong> ['+
    esc(formatLabel(st.kind))+'] '+esc(st.symbol)+'<div>'+esc(st.detail)+'</div></div>'
  ).join('') : '<div class="sub">No friction evidence recorded.</div>';
  const shells = (c.shells || []).map(s =>
    '<div class="site"><strong>'+esc(s.identifier)+'</strong> ['+esc(formatLabel(s.shell_kind))+
    ' / '+esc(formatLabel(s.detail_kind))+'] @ '+esc(s.file_path)+':'+s.line+
    ' \u00b7 Modules: '+(Number(s.module_reach) || 0)+' \u00b7 Refs: '+(Number(s.ref_count) || 0)+
    '<div class="sub">Fields: '+esc((s.fields || []).join(', ') || '-')+'</div></div>'
  ).join('') || '<div class="sub">No concrete concept shells.</div>';
  const flowPat = c.shell_flow_pattern ||
    ((c.shells || []).length > 1 ? 'disconnected' : 'single_shell');
  const flowItems = (c.shell_flows || []).map(f => {
    const arrow = f.direction === 'bidirectional' ? ' <-> ' : ' -> ';
    const via = (f.via_symbols || []).length ? ' (via '+f.via_symbols.join(', ')+')' : '';
    return esc(f.source_shell + arrow + f.target_shell + via);
  });
  const flowHtml = ((c.shells || []).length > 1 || flowItems.length > 0 ||
    flowPat !== 'single_shell')
    ? '<div class="sub">Shell Flow ('+esc(formatLabel(flowPat))+'): '+
      (flowItems.length ? flowItems.join('; ') : 'No direct cross-shell conversion edges')+'</div>'
    : '';
  const fd = c.field_diff || {shared_fields:[], shell_only_fields:{}, rename_pairs:[]};
  const onlyHtml = Object.entries(fd.shell_only_fields || {})
    .map(([k, v]) => '<div class="sub">Only '+esc(k)+': '+esc(v.join(', '))+'</div>').join('');
  const renHtml = (fd.rename_pairs || []).length ? '<div class="sub">Renames: '+
    fd.rename_pairs.map(([a, b]) => esc(a)+' -> '+esc(b)).join(', ')+'</div>' : '';
  const diffHtml = '<div class="sub">Shared: '+esc((fd.shared_fields || []).join(', ') || '-')+
    '</div>'+onlyHtml+renHtml;
  const fu = c.field_usage || {};
  const fuRows = [
    ['Unused fields (0 business reads)', fu.unused_fields],
    ['Serialized-only fields', fu.serialized_only_fields],
    ['Low-use fields (1 reader)', fu.low_use_fields],
    ['Write-only keys (0 reads)', fu.write_only_keys],
    ['Unbacked read keys', fu.unbacked_read_keys]
  ].filter(p => (p[1] || []).length > 0).map(p =>
    '<div class="sub">'+p[0]+': '+esc((p[1] || []).join(', '))+'</div>').join('');
  const fuHtml = fuRows ? '<div class="sec-h">Field &amp; Key Usage</div>'+fuRows : '';
  const relHtml = (c.relations || []).map(rel => {
    const dirTxt = rel.direction === 'outbound' ? 'Projects to -> ' : 'Projected from <- ';
    return '<div class="site rel-item" data-target="'+esc(rel.target_concept_id)+'"><strong>'+
      esc(dirTxt + rel.target_name)+'</strong> ['+esc(formatLabel(rel.kind))+
      ']<div class="sub">via '+esc(rel.via_symbol)+'</div></div>';
  }).join('') || '<div class="sub">No directed projection relations.</div>';
  const sm = c.spine_metrics || {}, reachEps = c.reachable_entrypoints || [];
  const epCnt = Number(sm.entrypoint_reach != null ? sm.entrypoint_reach : reachEps.length) || 0;
  const epChips = reachEps.length ? reachEps.map(epId => {
    const epObj = entrypointsById.get(epId);
    const lbl = epObj ? epObj.name + ' (' + formatLabel(epObj.kind) + ')' : epId;
    return '<span class="tag">'+esc(lbl)+'</span>';
  }).join('') : '<span class="sub">No statically reachable entrypoints.</span>';
  const tagsHtml = (c.pattern_tags || [])
    .map(t => '<span class="tag">'+esc(formatLabel(t))+'</span>').join('');
  const aliasEntries = Object.entries(c.aliases || {});
  const aliasTxt = aliasEntries.length
    ? aliasEntries.map(([k, v]) => esc(k)+' ('+v+')').join(', ') : 'None';
  const prodTxt = esc((c.producers || []).slice(0, 10).join(', ') || '-');
  const consTxt = esc((c.consumers || []).slice(0, 10).join(', ') || '-');
  const pLen = (c.producers || []).length, cLen = (c.consumers || []).length;
  const mdHtml = '<details class="sec-details"><summary>Secondary Metadata ('+aliasEntries.length+
    ' aliases \u00b7 '+pLen+' producers \u00b7 '+cLen+' consumers)</summary>'+
    '<div class="sub" style="margin-top:6px">Aliases ('+aliasEntries.length+'): '+aliasTxt+
    '</div><div class="sub" style="margin-top:4px">Producers ('+pLen+'): '+prodTxt+
    '</div><div class="sub" style="margin-top:4px">Consumers ('+cLen+'): '+consTxt+
    '</div></details>';
  box.innerHTML = '<div class="detail-head"><div><h2 style="margin:0;font-size:17px">'+
    esc(c.canonical_name)+'</h2><div class="sub">'+esc(kindLabel(c.primary_kind))+' \u00b7 '+
    esc(c.concept_id)+'</div></div><span class="badge q-'+esc(c.zone)+'">'+
    esc(zoneLabel(c.zone))+'</span></div>'+(tagsHtml ? '<div style="margin:6px 0">'+tagsHtml+
    '</div>' : '')+
    '<div class="sub" style="margin:6px 0">Spine: <strong>'+c.spine_score.toFixed(1)+
    '</strong> \u00b7 Friction: <strong>'+c.friction_score.toFixed(1)+'</strong> \u00b7 Scopes: '+
    (Number(sm.root_scope_reach) || 1)+' \u00b7 Components: '+(Number(sm.component_reach) || 1)+
    ' \u00b7 Modules: '+(sm.module_reach || 0)+' \u00b7 Touches: '+
    (Number(sm.function_touch_count) || 0)+' \u00b7 Entrypoints: '+epCnt+'</div>'+
    '<div class="sec-h">'+axes.length+'-Axis Orthogonal Friction</div>'+bars+
    '<div class="sec-h">Friction Evidence (file:line)</div>'+sites+
    '<div class="sec-h">Polymorphic Shells &amp; Field Diff</div>'+shells+flowHtml+diffHtml+fuHtml+
    '<div class="sec-h">Related Lineage</div>'+relHtml+
    '<div class="sec-h">Reachable Entrypoints ('+epCnt+')</div><div>'+epChips+'</div>'+mdHtml;
  bindClickList(box, '.rel-item', 'data-target', jumpToConcept);
}
function renderHygieneDetail(entry){
  const box = $('detail');
  if(!box) return;
  if(!entry){
    box.innerHTML = '<div class="detail-empty">No matching implementation hygiene item.</div>';
    return;
  }
  const badge = '<span class="badge h-'+esc(entry.severity)+'">'+
    esc(formatLabel(entry.severity))+'</span>';
  if(entry.kind === 'clone'){
    const g = entry.item, lbl = g.block_kind ? g.kind + ':' + g.block_kind : g.kind;
    const sites = (g.sites || []).map(st =>
      '<div class="site"><strong>'+esc(st.file_path)+':'+st.line+'-'+st.end_line+'</strong> '+
      esc(st.symbol)+'<div class="sub">Module: '+esc(st.module_id)+' \u00b7 Exec lines: '+
      st.exec_lines+'</div></div>'
    ).join('');
    box.innerHTML = '<div class="detail-head"><div><h2 style="margin:0;font-size:17px">'+
      esc(lbl)+'</h2><div class="sub">'+esc(g.group_id)+'</div></div>'+badge+'</div>'+
      '<div class="sub" style="margin:6px 0">Exec lines: <strong>'+g.exec_lines+
      '</strong> \u00b7 AST nodes: '+g.ast_nodes+' \u00b7 Similarity: '+
      Number(g.similarity||1).toFixed(2)+'</div><div class="sec-h">Clone Sites ('+
      (g.sites||[]).length+')</div>'+sites;
    return;
  }
  const f = entry.item;
  box.innerHTML = '<div class="detail-head"><div><h2 style="margin:0;font-size:17px">'+
    esc(f.qualname)+'</h2><div class="sub">'+esc(f.function_id)+'</div></div>'+badge+'</div>'+
    '<div class="sub" style="margin:6px 0">Non-data lines: <strong>'+f.non_data_lines+
    '</strong> \u00b7 Exec lines: '+f.exec_lines+' \u00b7 Raw lines: '+f.raw_lines+
    ' \u00b7 Branches: <strong>'+f.branches+'</strong> \u00b7 Max depth: '+f.max_depth+'</div>'+
    '<div class="sec-h">Location</div><div class="site"><strong>'+esc(f.file_path)+':'+
    f.line+'-'+f.end_line+'</strong></div>';
}
function renderTabs(conceptCount, epCount, cfgCount, zombieCount, totalZombies, hygCount, totalHyg){
  const counts = {concepts:conceptCount, entrypoints:epCount, config:cfgCount,
    zombies:zombieCount, hygiene:hygCount};
  document.querySelectorAll('[data-tab]').forEach(btn => {
    const t = btn.getAttribute('data-tab'), active = state.activeTab === t;
    btn.textContent = (TAB_LBL[t] || formatLabel(t)) + ' (' + (counts[t] || 0) + ')';
    setClass(btn, 'active', active);
    setClass(btn, 'is-empty',
      (t === 'zombies' && totalZombies === 0) || (t === 'hygiene' && totalHyg === 0));
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
}
function renderDrawer(chartItems, zombies, eps, cfgs, hygItems, totalHyg){
  const totalZombies = (data.concepts || []).filter(c => c.zone === 'zombie').length;
  renderTabs(chartItems.length, eps.length, cfgs.length, zombies.length,
    totalZombies, hygItems.length, totalHyg);
  setVisible($('tab-panel'), true, 'block');
  setVisible($('detail'), true, 'block');
  renderTabContent(chartItems, zombies, eps, cfgs, hygItems);
  if(state.activeTab === 'hygiene'){
    const selHyg = hygItems.find(h => h.id === state.selectedHygieneId) || hygItems[0] || null;
    state.selectedHygieneId = selHyg ? selHyg.id : null;
    renderHygieneDetail(selHyg);
    return;
  }
  const selected = state.selectedId ? conceptsById.get(state.selectedId) : null;
  renderDetail(selected, activeAxes);
}
function renderAll(){
  const needle = state.search.trim().toLowerCase();
  const chartItems = filteredChartConcepts();
  const zombies = filteredZombies();
  const allHyg = hygieneItems();
  const hygItems = filteredHygiene(allHyg);
  const eps = (data.entrypoints || []).filter(ep => matchesEpSearch(ep, needle));
  const cfgs = (data.config_ingress || []).filter(ci => matchesCfgSearch(ci, needle));
  const prevSel = state.selectedId;
  state.selectedId = resolveSelectedId(chartItems, zombies);
  renderLegend(activeAxes);
  renderQuadPills();
  renderChart(chartItems, activeAxes);
  renderDrawer(chartItems, zombies, eps, cfgs, hygItems, allHyg.length);
  if(state.selectedId !== prevSel) scrollDetailTop();
}
function applySplitPct(rawPct){
  const clamped = Math.max(38, Math.min(74, Math.round(rawPct * 10) / 10)), wb = $('workbench');
  state.splitPct = clamped;
  if(wb && wb.style){
    if(typeof wb.style.setProperty === 'function') wb.style.setProperty('--split-pct', clamped+'%');
    wb.style['--split-pct'] = clamped + '%';
  }
  maybeRedrawForStageResize();
}
function applyListPct(rawPct){
  const clamped = Math.max(24, Math.min(68, Math.round(rawPct * 10) / 10)), dp = $('drawer-pane');
  state.listPct = clamped;
  if(dp && dp.style){
    if(typeof dp.style.setProperty === 'function') dp.style.setProperty('--list-pct', clamped+'%');
    dp.style['--list-pct'] = clamped + '%';
  }
}
bindClickList(document, '[data-quad]', 'data-quad', q => {
  if(q === 'normal'){
    if(state.selectedQuad !== null){ state.selectedQuad = null; state.showNormal = true; }
    else state.showNormal = !state.showNormal;
  } else state.selectedQuad = state.selectedQuad === q ? null : q;
  if(state.activeTab === 'zombies') state.activeTab = 'concepts';
  renderAll();
});
onId('reset-view-btn', 'click', () => {
  state.selectedQuad = null; state.axisFilter = null; state.showNormal = false; renderAll();
});
bindClickList(document, '[data-tab]', 'data-tab', t => {
  state.activeTab = t; scrollListTop(); renderAll();
});
onId('search', 'input', ev => {
  state.search = ev && ev.target ? ev.target.value : ''; renderAll();
});
onId('theme-btn', 'click', () => {
  state.theme = state.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', state.theme);
  const tb = $('theme-btn');
  if(tb) tb.textContent = state.theme === 'dark' ? 'Light' : 'Dark';
  renderAll();
});
onId('chart', 'mouseleave', () => clearHover(true));
const errBtn = $('parse-err-btn'), errWrap = $('parse-err-wrap');
if(errBtn && errWrap){
  errBtn.addEventListener('click', () => {
    const isOpen = errWrap.classList && typeof errWrap.classList.toggle === 'function'
      ? errWrap.classList.toggle('open') : false;
    errBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
  });
}
const splitter = $('splitter');
if(splitter){
  splitter.addEventListener('pointerdown', ev => {
    draggingSplit = true; setClass(splitter, 'dragging', true);
    if(ev && ev.pointerId != null && typeof splitter.setPointerCapture === 'function'){
      try{ splitter.setPointerCapture(ev.pointerId); }catch(_e){}
    }
  });
  splitter.addEventListener('dblclick', () => applySplitPct(62));
  splitter.addEventListener('keydown', ev => {
    if(ev && ev.key === 'ArrowLeft') applySplitPct(state.splitPct - 2);
    if(ev && ev.key === 'ArrowRight') applySplitPct(state.splitPct + 2);
  });
}
const drawerSplitter = $('drawer-splitter');
if(drawerSplitter){
  drawerSplitter.addEventListener('pointerdown', ev => {
    draggingDrawerSplit = true; setClass(drawerSplitter, 'dragging', true);
    if(ev && ev.pointerId != null && typeof drawerSplitter.setPointerCapture === 'function'){
      try{ drawerSplitter.setPointerCapture(ev.pointerId); }catch(_e){}
    }
  });
  drawerSplitter.addEventListener('dblclick', () => applyListPct(42));
  drawerSplitter.addEventListener('keydown', ev => {
    if(ev && ev.key === 'ArrowUp'){
      if(typeof ev.preventDefault === 'function') ev.preventDefault();
      applyListPct(state.listPct - 2);
    }
    if(ev && ev.key === 'ArrowDown'){
      if(typeof ev.preventDefault === 'function') ev.preventDefault();
      applyListPct(state.listPct + 2);
    }
  });
}
if(typeof document.addEventListener === 'function'){
  document.addEventListener('pointermove', ev => {
    if(draggingSplit && ev){
      const wb = $('workbench');
      const rect = wb && typeof wb.getBoundingClientRect === 'function'
        ? wb.getBoundingClientRect() : null;
      const width = rect && rect.width > 0 ? rect.width : 1000, left = rect ? (rect.left || 0) : 0;
      applySplitPct(((ev.clientX - left) / width) * 100);
    }
    if(draggingDrawerSplit && ev){
      const dp = $('drawer-pane'), tabsEl = dp && typeof dp.querySelector === 'function'
        ? dp.querySelector('.tabs') : null;
      const rect = dp && typeof dp.getBoundingClientRect === 'function'
        ? dp.getBoundingClientRect() : null;
      const totalH = rect && rect.height > 0 ? rect.height : 600;
      const top = rect ? (rect.top || 0) : 0;
      const tabsRect = tabsEl && typeof tabsEl.getBoundingClientRect === 'function'
        ? tabsEl.getBoundingClientRect() : null;
      const tabsH = tabsRect && tabsRect.height > 0 ? tabsRect.height : 0;
      applyListPct(((ev.clientY - top - tabsH) / totalH) * 100);
    }
  });
  const endDrag = () => {
    if(draggingSplit){ draggingSplit = false; setClass($('splitter'), 'dragging', false); }
    if(draggingDrawerSplit){
      draggingDrawerSplit = false; setClass($('drawer-splitter'), 'dragging', false);
    }
  };
  document.addEventListener('pointerup', endDrag);
  document.addEventListener('pointercancel', endDrag);
  document.addEventListener('keydown', ev => {
    if(!ev) return;
    if(ev.key === 'Escape'){
      if(errWrap) setClass(errWrap, 'open', false);
      if(errBtn) errBtn.setAttribute('aria-expanded', 'false');
      clearHover(true);
      return;
    }
    if(ev.key === 'ArrowDown' || ev.key === 'ArrowUp'){
      const tab = state.activeTab;
      if(tab !== 'concepts' && tab !== 'zombies' && tab !== 'hygiene') return;
      const activeEl = typeof document.activeElement !== 'undefined'
        ? document.activeElement : null;
      const isBlockedEl = el => {
        if(!el) return false;
        const eid = el.id || '';
        if(eid === 'search' || eid === 'splitter' || eid === 'drawer-splitter') return true;
        const tag = typeof el.tagName === 'string' ? el.tagName.toUpperCase() : '';
        return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
      };
      if(isBlockedEl(activeEl) || isBlockedEl(ev.target)) return;
      const delta = ev.key === 'ArrowDown' ? 1 : -1;
      if(tab === 'hygiene'){
        const items = filteredHygiene(hygieneItems());
        if(!items.length) return;
        if(typeof ev.preventDefault === 'function') ev.preventDefault();
        const curIdx = items.findIndex(h => h.id === state.selectedHygieneId);
        const nextIdx = curIdx < 0 ? 0 : Math.max(0, Math.min(items.length - 1, curIdx + delta));
        const nextId = items[nextIdx].id;
        if(nextId !== state.selectedHygieneId){
          state.selectedHygieneId = nextId;
          renderAll();
          scrollDetailTop();
          ensureSelectedRowVisible();
        }
        return;
      }
      const items = tab === 'concepts' ? filteredChartConcepts() : filteredZombies();
      if(!items.length) return;
      if(typeof ev.preventDefault === 'function') ev.preventDefault();
      const curIdx = items.findIndex(c => c.concept_id === state.selectedId);
      const nextIdx = curIdx < 0 ? 0 : Math.max(0, Math.min(items.length - 1, curIdx + delta));
      const nextId = items[nextIdx].concept_id;
      if(nextId !== state.selectedId){
        selectConcept(nextId, {resetDetailScroll:true});
        ensureSelectedRowVisible();
      }
    }
  });
}
const stageEl = $('chart-stage');
if(typeof ResizeObserver === 'function' && stageEl){
  new ResizeObserver(maybeRedrawForStageResize).observe(stageEl);
} else if(typeof window !== 'undefined' && typeof window.addEventListener === 'function'){
  window.addEventListener('resize', maybeRedrawForStageResize);
}
renderAll();
"""
