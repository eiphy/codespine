"""Single-file zero-external-link offline interactive HTML dashboard renderer."""

from __future__ import annotations

import html
from dataclasses import dataclass

from codespine.ir.report import AnalysisReport
from codespine.renderers._html_chart_js import HTML_CHART_JS
from codespine.renderers._html_css import HTML_CSS
from codespine.renderers._html_js import HTML_JS


def _safe_json_for_html(report: AnalysisReport) -> str:
    raw = report.to_json(indent=None)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _abbreviate_target(raw: str) -> str:
    norm = raw.replace("\\", "/").strip()
    if not norm:
        return "-"
    parts = [p for p in norm.split("/") if p]
    home_seg = "ho" + "me"
    if norm.startswith("/") and len(parts) >= 2 and parts[0] in {home_seg, "Users"}:
        tail = parts[2:]
        abbr = "~/" + "/".join(tail) if tail else "~"
    elif len(norm) >= 3 and norm[1:3] == ":/" and len(parts) >= 3 and parts[1].lower() == "users":
        tail = parts[3:]
        abbr = "~/" + "/".join(tail) if tail else "~"
    else:
        abbr = norm
    if len(abbr) > 36:
        abbr_parts = [p for p in abbr.split("/") if p]
        if abbr.startswith("~/") and len(abbr_parts) > 3:
            abbr = "~/.../" + "/".join(abbr_parts[-2:])
        elif len(abbr_parts) > 3:
            abbr = ".../" + "/".join(abbr_parts[-2:])
    if len(abbr) > 40:
        abbr = "..." + abbr[-37:]
    return abbr


def _format_targets(targets: tuple[str, ...]) -> tuple[str, str]:
    full = ", ".join(targets) or "-"
    if not targets:
        return "-", "-"
    items = [_abbreviate_target(t) for t in targets]
    display = ", ".join(items[:2]) + (f" (+{len(items) - 2} more)" if len(items) > 2 else "")
    if len(display) > 72:
        display = "..." + display[-69:]
    return html.escape(display, quote=True), html.escape(full, quote=True)


def _render_parse_error_badge(report: AnalysisReport) -> str:
    count = report.stats.parse_error_count
    if count <= 0 and not report.parse_errors:
        return ""
    shown = report.parse_errors[:20]
    items = (
        "".join(
            f"<div class='site'>{html.escape(e.file_path)}:{e.line} - "
            f"{html.escape(e.message)}</div>"
            for e in shown
        )
        or "<div class='sub'>Parse error details unavailable.</div>"
    )
    tip_lines = "\n".join(f"{e.file_path}:{e.line} - {e.message}" for e in shown[:5])
    err_title = html.escape(tip_lines or f"{count} parse error(s)", quote=True)
    plural = "s" if count != 1 else ""
    shown_note = f"first {len(shown)}" if len(report.parse_errors) > len(shown) else f"{len(shown)}"
    return (
        "<div class='err-wrap' id='parse-err-wrap'>"
        f"<button type='button' class='err-pill' id='parse-err-btn' "
        f"aria-expanded='false' title='{err_title}'>"
        f"{count} parse error{plural}</button>"
        "<div class='err-popover' id='parse-err-panel'>"
        f"<div class='err-pop-h'>Parse Errors ({shown_note})</div>"
        f"{items}</div></div>"
    )


@dataclass(frozen=True, slots=True)
class HtmlRenderer:
    """Renders AnalysisReport into a self-contained zero-external-link HTML dashboard."""

    @property
    def name(self) -> str:
        return "html"

    def render(self, report: AnalysisReport) -> str:
        s = report.stats
        health_suffix = ""
        if report.health is not None:
            h = report.health
            tot = h.total_debt if (h.total_debt or h.hygiene_debt) else round(
                h.representation_debt + h.hygiene_debt, 2
            )
            if h.hygiene_debt > 0:
                health_suffix = (
                    f" &middot; debt {tot:.1f} "
                    f"(rep {h.representation_debt:.1f} + hyg {h.hygiene_debt:.1f})"
                )
            else:
                health_suffix = f" &middot; debt {tot:.1f}"
        targets_display, targets_full = _format_targets(report.targets)
        payload = _safe_json_for_html(report)
        parse_err_badge = _render_parse_error_badge(report)

        return (
            "<!doctype html>\n"
            "<html lang='en' data-theme='dark'>\n<head>\n<meta charset='utf-8'>\n"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>\n"
            "<title>codespine Report</title>\n"
            f"<style>{HTML_CSS}</style>\n</head>\n<body>\n"
            "<header class='topbar'>"
            "<div class='hdr-left'>"
            "<h1 class='brand'>codespine</h1>"
            f"<span class='hdr-targets' title='{targets_full}'>{targets_display}</span>"
            "</div>"
            "<div class='hdr-right'>"
            f"<span class='hdr-stat'>{s.module_count} modules &middot; "
            f"{s.concept_count} concepts{health_suffix}</span>"
            f"{parse_err_badge}"
            "<input id='search' type='search' "
            "placeholder='Search concept, shell, alias, or entrypoint...' "
            "aria-label='Search concepts, shells, aliases, or entrypoints'>"
            "<button class='btn theme-btn' id='theme-btn' type='button'>Light</button>"
            "</div></header>\n"
            "<main class='workbench' id='workbench'>\n"
            "<section class='stage-pane' id='stage-pane'>\n"
            "<div id='chart-legend' class='legend'></div>\n"
            "<div class='canvas-stage' id='chart-stage'>\n"
            "<svg id='chart' role='img' aria-label='Spine vs Active Friction Zones'></svg>\n"
            "<button type='button' class='quad-pill quad-tl' data-quad='local_friction' "
            "aria-pressed='false'>Local Friction &middot; 0</button>\n"
            "<button type='button' class='quad-pill quad-tr' data-quad='refactor_hotspot' "
            "aria-pressed='false'>Hotspots &middot; 0</button>\n"
            "<button type='button' class='quad-pill quad-br' data-quad='healthy_spine' "
            "aria-pressed='false'>Healthy &middot; 0</button>\n"
            "<button type='button' class='quad-pill quad-bl is-muted' data-quad='normal' "
            "aria-pressed='false'>Normal &middot; 0</button>\n"
            "<button type='button' class='reset-pill' id='reset-view-btn' hidden>"
            "Reset view</button>\n"
            "</div>\n</section>\n"
            "<div class='splitter' id='splitter' role='separator' "
            "aria-orientation='vertical' aria-label='Resize workbench panes' "
            "tabindex='0'></div>\n"
            "<aside class='drawer-pane' id='drawer-pane'>\n"
            "<nav class='tabs' role='tablist' aria-label='Analysis views'>\n"
            "<button type='button' class='tab-btn active' data-tab='concepts' "
            "role='tab' aria-selected='true'>Concepts (0)</button>\n"
            "<button type='button' class='tab-btn' data-tab='entrypoints' "
            "role='tab' aria-selected='false'>Entrypoints (0)</button>\n"
            "<button type='button' class='tab-btn' data-tab='config' "
            "role='tab' aria-selected='false'>Config (0)</button>\n"
            "<button type='button' class='tab-btn' data-tab='zombies' "
            "role='tab' aria-selected='false'>Zombies (0)</button>\n"
            "<button type='button' class='tab-btn' data-tab='hygiene' "
            "role='tab' aria-selected='false'>Hygiene (0)</button>\n"
            "</nav>\n"
            "<div class='list-pane' id='list-pane'><div id='tab-panel'></div></div>\n"
            "<div class='drawer-splitter' id='drawer-splitter' role='separator' "
            "aria-orientation='horizontal' aria-label='Resize list and detail panes' "
            "tabindex='0'></div>\n"
            "<div class='detail-pane' id='detail-pane'><div id='detail'></div></div>\n"
            "</aside>\n</main>\n"
            "<div id='tooltip' class='tooltip'></div>\n"
            f'<script id="codespine-data" type="application/json">{payload}</script>\n'
            f"<script>(function(){{\n{HTML_CHART_JS}\n{HTML_JS}\n}})();</script>\n</body>\n</html>\n"
        )
