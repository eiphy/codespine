"""Inline CSS stylesheet for the adaptive dual-pane HTML dashboard."""

from __future__ import annotations

HTML_CSS = """
:root{--bg:#0f172a;--panel:#1e293b;--panel2:#0b1220;--text:#e2e8f0;--muted:#94a3b8;
--border:#334155;--accent:#38bdf8;--hotspot:#ef4444;--healthy:#10b981;
--local:#f59e0b;--normal:#64748b;--zombie:#a78bfa;--chip:#1e293b;
--hdr-h:46px;--split-pct:62%;--list-pct:42%}
[data-theme="light"]{--bg:#f8fafc;--panel:#ffffff;--panel2:#f1f5f9;--text:#0f172a;
--muted:#475569;--border:#cbd5e1;--accent:#0284c7;--hotspot:#dc2626;--healthy:#059669;
--local:#d97706;--normal:#64748b;--zombie:#7c3aed;--chip:#e2e8f0}
*{box-sizing:border-box}
body{margin:0;font-family:ui-sans-serif,system-ui,-apple-system,sans-serif;
background:var(--bg);color:var(--text);line-height:1.4}
.topbar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;
gap:8px 14px;min-height:var(--hdr-h);padding:6px 14px;border-bottom:1px solid var(--border);
background:var(--panel);position:relative;z-index:20}
.hdr-left{display:flex;align-items:center;gap:10px;min-width:0;flex:1 1 auto}
.brand{margin:0;font-size:15px;font-weight:700;letter-spacing:.2px;white-space:nowrap}
.hdr-targets{font-size:11px;color:var(--muted);background:var(--panel2);
border:1px solid var(--border);border-radius:999px;padding:2px 9px;max-width:340px;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hdr-right{display:flex;align-items:center;flex-wrap:wrap;gap:8px;flex:0 1 auto}
.hdr-stat{font-size:11px;color:var(--muted);background:var(--panel2);
border:1px solid var(--border);border-radius:999px;padding:3px 9px;white-space:nowrap}
.err-wrap{position:relative;display:inline-flex;align-items:center}
.err-pill{border:1px solid rgba(239,68,68,.5);background:rgba(239,68,68,.16);
color:var(--hotspot);border-radius:999px;padding:3px 9px;font-size:11px;font-weight:600;
cursor:pointer;white-space:nowrap}
.err-popover{display:none;position:absolute;top:calc(100% + 6px);right:0;
width:min(440px,90vw);max-height:260px;overflow-y:auto;background:var(--panel);
border:1px solid var(--border);border-radius:8px;padding:10px;
box-shadow:0 12px 28px rgba(0,0,0,.45);z-index:40}
.err-wrap:hover .err-popover,.err-wrap.open .err-popover{display:block}
.err-pop-h{font-size:11px;font-weight:700;text-transform:uppercase;color:var(--hotspot);
margin-bottom:6px}
.topbar input[type="search"]{background:var(--panel2);color:var(--text);
border:1px solid var(--border);border-radius:6px;padding:4px 10px;font-size:12px;
min-width:190px;max-width:260px}
.btn{border:1px solid var(--border);background:var(--panel2);color:var(--text);
padding:4px 10px;border-radius:6px;cursor:pointer;font-size:12px;display:inline-flex;
align-items:center;gap:5px;white-space:nowrap}
.btn:hover{border-color:var(--accent)}
.workbench{display:flex;flex-direction:column;min-height:calc(100vh - var(--hdr-h));
min-height:calc(100dvh - var(--hdr-h))}
.stage-pane{display:flex;flex-direction:column;padding:10px 12px;gap:8px;min-width:0}
.legend{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;font-size:11px;
color:var(--muted);flex:0 0 auto}
.legend-item{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;
border-radius:999px;border:1px solid var(--border);background:var(--panel);
color:var(--text);font-size:11px}
.legend-btn{cursor:pointer}
.legend-btn.active{border-color:var(--accent);font-weight:700;
box-shadow:0 0 0 1px var(--accent) inset}
.legend-swatch{width:9px;height:9px;border-radius:50%;display:inline-block;flex:0 0 auto}
.legend-size{display:inline-flex;align-items:center;gap:3px}
.legend-size i{display:inline-block;border-radius:50%;border:1.5px solid var(--muted)}
.canvas-stage{position:relative;height:clamp(280px,46vh,460px);
height:clamp(280px,46dvh,460px);background:var(--panel2);border:1px solid var(--border);
border-radius:10px;overflow:hidden}
svg#chart{width:100%;height:100%;display:block}
.quad-pill{position:absolute;z-index:5;border:1px solid var(--border);background:var(--panel);
color:var(--text);border-radius:999px;padding:3px 10px;font-size:11px;font-weight:600;
cursor:pointer;opacity:.92;transition:opacity .15s,border-color .15s;white-space:nowrap}
.quad-pill:hover{opacity:1;border-color:var(--accent)}
.quad-pill.active{border-color:currentColor;box-shadow:0 0 0 1px currentColor inset;opacity:1}
.quad-pill.is-dimmed{opacity:.38}
.quad-pill.is-muted{opacity:.55;border-style:dashed}
.quad-tl{top:6px;left:46px;color:var(--local)}
.quad-tr{top:6px;right:14px;color:var(--hotspot)}
.quad-br{bottom:24px;right:14px;color:var(--healthy)}
.quad-bl{bottom:24px;left:46px;color:var(--normal)}
.reset-pill{position:absolute;top:6px;left:50%;transform:translateX(-50%);z-index:6;
border:1px solid var(--accent);background:var(--panel);color:var(--accent);
border-radius:999px;padding:2px 9px;font-size:11px;font-weight:600;cursor:pointer}
@media(max-width:540px){
.quad-pill{font-size:10px;padding:2px 7px}
.reset-pill{top:34px;font-size:10px;padding:2px 7px}
}
@media(max-width:720px){
.err-popover{position:fixed;top:calc(var(--hdr-h) + 6px);left:10px;right:10px;width:auto}
}
.lineage-edge{fill:none;stroke-width:1.75;stroke-dasharray:5 4;pointer-events:none;
opacity:.88}
.lineage-outbound{stroke:var(--accent)}
.lineage-inbound{stroke:var(--healthy)}
.zero-band-line{stroke:var(--border);stroke-width:1;stroke-dasharray:3 4;stroke-opacity:.75;
pointer-events:none}
.zero-band-lbl{font-size:9px;font-weight:600;fill:var(--muted);fill-opacity:.74;
pointer-events:none}
.bubble-lbl{font-size:10px;font-weight:600;fill:var(--text);pointer-events:none;
paint-order:stroke;stroke:var(--panel2);stroke-width:3px;stroke-linejoin:round}
.splitter{display:none}
.drawer-pane{display:flex;flex-direction:column;flex:1 1 auto;min-width:0;min-height:0;
background:var(--panel);border-top:1px solid var(--border)}
.tabs{display:flex;gap:4px;padding:8px 10px 0;border-bottom:1px solid var(--border);
background:var(--panel2);flex:0 0 auto;overflow-x:auto}
.tab-btn{border:1px solid transparent;border-bottom:none;background:transparent;
color:var(--muted);padding:6px 10px;border-radius:6px 6px 0 0;font-size:12px;
font-weight:600;cursor:pointer;white-space:nowrap}
.tab-btn:hover{color:var(--text)}
.tab-btn.active{background:var(--panel);color:var(--text);border-color:var(--border);
position:relative;top:1px;border-bottom:1px solid var(--panel)}
.tab-btn.is-empty{opacity:.52}
.list-pane{flex:0 0 auto;max-height:clamp(180px,32vh,280px);max-height:clamp(180px,32dvh,280px);
overflow-y:auto;padding:10px 14px;border-bottom:1px solid var(--border)}
.drawer-splitter{display:none}
.detail-pane{flex:1 1 auto;min-height:0;overflow-y:auto;padding:12px 14px}
@media(min-width:960px) and (min-aspect-ratio:1/1){
body{height:100vh;height:100dvh;overflow:hidden;display:flex;flex-direction:column}
.workbench{flex:1 1 auto;min-height:0;height:calc(100vh - var(--hdr-h));
height:calc(100dvh - var(--hdr-h));display:grid;
grid-template-columns:minmax(0,var(--split-pct,62%)) 6px minmax(0,1fr);overflow:hidden}
.stage-pane{height:100%;min-height:0;padding:10px 8px 10px 14px;overflow:hidden}
.canvas-stage{flex:1 1 auto;height:auto;min-height:0}
.splitter{display:flex;align-items:center;justify-content:center;width:6px;
cursor:col-resize;background:var(--border);opacity:.55;transition:opacity .15s,background .15s;
touch-action:none;user-select:none}
.splitter:hover,.splitter.dragging,.splitter:focus-visible{opacity:1;background:var(--accent);
outline:none}
.drawer-pane{height:100%;min-height:0;border-top:none;border-left:1px solid var(--border);
display:grid;grid-template-rows:auto minmax(0,var(--list-pct,42%)) 6px minmax(0,1fr);
overflow:hidden}
.list-pane{min-height:0;max-height:none;overflow-y:auto;padding:10px 14px;border-bottom:none}
.drawer-splitter{display:flex;align-items:center;justify-content:center;height:6px;
cursor:row-resize;background:var(--border);opacity:.55;transition:opacity .15s,background .15s;
touch-action:none;user-select:none}
.drawer-splitter:hover,.drawer-splitter.dragging,.drawer-splitter:focus-visible{opacity:1;
background:var(--accent);outline:none}
.detail-pane{min-height:0;overflow-y:auto;padding:12px 14px}
}
.sub{font-size:12px;color:var(--muted)}
.concept-row{display:flex;flex-direction:column;gap:5px;padding:8px 10px;
border:1px solid var(--border);background:var(--panel2);border-radius:8px;cursor:pointer;
margin-bottom:6px;transition:border-color .12s,background .12s}
.concept-row:hover{border-color:var(--accent)}
.concept-row.sel{border-color:var(--accent);background:var(--panel);
box-shadow:0 0 0 1px var(--accent) inset}
.row-top{display:flex;justify-content:space-between;align-items:center;gap:8px}
.row-name{font-size:13px;font-weight:700;min-width:0;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.row-meta{display:flex;align-items:center;justify-content:space-between;gap:8px;
font-size:11px;color:var(--muted);flex-wrap:wrap}
.row-scores{display:inline-flex;align-items:center;gap:8px}
.mini-bar{display:inline-flex;height:5px;width:58px;background:var(--panel);
border-radius:999px;overflow:hidden;border:1px solid var(--border);vertical-align:middle}
.mini-seg{height:100%;display:block}
.boundary-item{border:1px solid var(--border);background:var(--panel2);border-radius:8px;
padding:9px 10px;font-size:12px;margin-bottom:7px}
.cfg-alert{border-left:3px solid var(--hotspot)}
.cfg-warn{border-left:3px solid var(--local)}
.boundary-head{display:flex;justify-content:space-between;align-items:center;gap:6px;
flex-wrap:wrap;margin-bottom:3px}
.chip-row{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.chip-jump{border:1px solid var(--border);background:var(--panel);color:var(--accent);
border-radius:5px;padding:2px 7px;font-size:11px;cursor:pointer;
font-family:ui-monospace,monospace}
.chip-jump:hover{border-color:var(--accent)}
.cfg-crystallized{background:rgba(16,185,129,.16);color:var(--healthy)}
.cfg-centralized_raw{background:rgba(56,189,248,.16);color:var(--accent)}
.cfg-scattered{background:rgba(245,158,11,.18);color:var(--local)}
.cfg-default_conflict{background:rgba(239,68,68,.18);color:var(--hotspot)}
.badge{display:inline-block;padding:2px 7px;border-radius:999px;font-size:11px;
font-weight:600;white-space:nowrap}
.q-refactor_hotspot{background:rgba(239,68,68,.16);color:var(--hotspot)}
.q-healthy_spine{background:rgba(16,185,129,.16);color:var(--healthy)}
.q-local_friction{background:rgba(245,158,11,.16);color:var(--local)}
.q-normal{background:rgba(100,116,139,.18);color:var(--normal)}
.q-zombie{background:rgba(167,139,250,.16);color:var(--zombie)}
.h-hard{background:rgba(239,68,68,.16);color:var(--hotspot)}
.h-advisory{background:rgba(245,158,11,.16);color:var(--local)}
.tag{display:inline-block;background:var(--chip);border:1px solid var(--border);
border-radius:5px;padding:2px 7px;font-size:11px;margin:2px 4px 2px 0}
.detail-head{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.detail-empty{padding:16px 10px;border:1px dashed var(--border);border-radius:8px;
text-align:center;color:var(--muted);font-size:12px}
.bar-row{display:grid;grid-template-columns:138px 1fr 56px;gap:8px;align-items:center;
font-size:11px;margin:4px 0}
.bar-lbl{display:inline-flex;align-items:center;gap:6px;min-width:0;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis}
.bar-track{height:7px;background:var(--panel2);border-radius:4px;overflow:hidden}
.bar-fill{height:100%;background:var(--accent)}
.site{font-family:ui-monospace,monospace;font-size:11px;padding:6px 8px;margin:4px 0;
background:var(--panel2);border-radius:6px;border-left:3px solid var(--accent);
word-break:break-word}
.rel-item{cursor:pointer}
.rel-item:hover{border-left-color:var(--healthy)}
.sec-h{font-size:11px;font-weight:700;letter-spacing:.4px;text-transform:uppercase;
color:var(--muted);margin:14px 0 6px}
.sec-details{margin-top:14px;border:1px solid var(--border);border-radius:8px;
padding:8px 10px;background:var(--panel2)}
.sec-details summary{cursor:pointer;font-size:11px;font-weight:700;
text-transform:uppercase;color:var(--muted)}
.tooltip{position:fixed;pointer-events:none;background:var(--panel);
border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:12px;
box-shadow:0 8px 20px rgba(0,0,0,.35);display:none;z-index:50;max-width:300px}
.tip-axis{display:flex;align-items:center;gap:5px;font-size:11px;margin-top:2px}
.tip-dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:0 0 auto}
"""
