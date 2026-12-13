"""Inline chart rendering and elastic quadrant scaling for the HTML dashboard."""

from __future__ import annotations

HTML_CHART_JS = r"""
const R_MIN = 6.5, R_MAX = 24.0, R_EQ = 11.0;
const ZERO_THEME = {
  dark:{fill:'#34d399',stroke:'#10b981'}, light:{fill:'#10b981',stroke:'#047857'}
};
const QUAD_BOUNDS = {
  refactor_hotspot:[45, 100, 20, 100],
  healthy_spine:[45, 100, 0, 20],
  local_friction:[0, 45, 20, 100],
  normal:[0, 45, 0, 20]
};
const QUAD_TINTS = {
  refactor_hotspot:'var(--hotspot)',
  healthy_spine:'var(--healthy)',
  local_friction:'var(--local)',
  normal:'var(--normal)'
};

function clearHover(redraw){
  hoveredId = null;
  const t = $('tooltip'); if(t) t.style.display = 'none';
  if(redraw) updateLineageOverlay();
}
function fmtTick(v){
  if(!Number.isFinite(v)) return '0';
  return Math.abs(v - Math.round(v)) < 0.05 ? String(Math.round(v)) : v.toFixed(1);
}
function finiteScore(v, fallback){
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
}
function touchFrequency(c){
  const sm = c.spine_metrics || {};
  return Math.max(1, sm.function_touch_count || sm.boundary_edge_count || sm.module_reach || 1);
}
function buildRadiusMap(chartItems){
  const rMap = new Map();
  if(!chartItems.length) return rMap;
  const lfs = chartItems.map(c => Math.log1p(touchFrequency(c)));
  let minLf = lfs[0], maxLf = lfs[0];
  for(const lf of lfs){ if(lf < minLf) minLf = lf; if(lf > maxLf) maxLf = lf; }
  const span = maxLf - minLf, aMin = R_MIN * R_MIN, aSpan = R_MAX * R_MAX - aMin;
  chartItems.forEach((c, i) => {
    const r = span <= 1e-9 ? R_EQ : Math.sqrt(aMin + ((lfs[i] - minLf) / span) * aSpan);
    rMap.set(c.concept_id, r);
  });
  return rMap;
}
function measureStage(){
  const stage = $('chart-stage');
  let rawW = stage ? (stage.clientWidth || 0) : 0, rawH = stage ? (stage.clientHeight || 0) : 0;
  if((!rawW || !rawH) && stage && typeof stage.getBoundingClientRect === 'function'){
    const rect = stage.getBoundingClientRect();
    if(rect){ rawW = rawW || rect.width || 0; rawH = rawH || rect.height || 0; }
  }
  return {W: rawW > 40 ? Math.round(rawW) : 760, H: rawH > 40 ? Math.round(rawH) : 480};
}
function maybeRedrawForStageResize(){
  const sz = measureStage();
  if(sz.W !== lastStageSize.W || sz.H !== lastStageSize.H){
    renderChart(filteredChartConcepts(), activeAxes);
  }
}
function expandClampedRange(rawMin, rawMax, minSpan, boundMin, boundMax){
  const bLo = Math.min(boundMin, rawMin), bHi = Math.max(boundMax, rawMax);
  const cLo = Math.max(bLo, Math.min(bHi, rawMin)), cHi = Math.max(bLo, Math.min(bHi, rawMax));
  const rawSpan = Math.max(0, cHi - cLo);
  const pad = rawSpan > 0 ? Math.max(rawSpan * 0.09, 1.0) : minSpan * 0.5;
  let lo = cLo - pad, hi = cHi + pad;
  if(hi - lo < minSpan){
    const mid = (cLo + cHi) * 0.5;
    lo = mid - minSpan * 0.5; hi = mid + minSpan * 0.5;
  }
  const win = Math.max(minSpan, hi - lo);
  if(lo < bLo){ lo = bLo; hi = Math.min(bHi, bLo + win); }
  if(hi > bHi){ hi = bHi; lo = Math.max(bLo, bHi - win); }
  if(hi - lo < 1e-6){ lo = bLo; hi = Math.max(bLo + minSpan, bHi); }
  return [lo, hi];
}
function computePlotInsets(plotW, plotH){
  const padX = Math.min(18, Math.max(6, Math.round(plotW * 0.03)), plotW * 0.18);
  const padTop = Math.min(18, Math.max(6, Math.round(plotH * 0.045)), plotH * 0.16);
  const padBot = Math.min(20, Math.max(8, Math.round(plotH * 0.055)), plotH * 0.18);
  return {padX, padTop, padBot};
}
function computeLowFrictionBand(chartItems, lowTop, lowBot, enableZeroBand){
  if(!enableZeroBand){
    return {zeroItems:[], posLowItems:[], zeroBandTop:null, zeroBandBot:null,
      zeroLineY:null, posTop:lowTop, posBot:lowBot};
  }
  const lowItems = [], zeroItems = [], posLowItems = [];
  for(const c of chartItems){
    const fr = finiteScore(c.friction_score, 0);
    if(fr >= 20) continue;
    lowItems.push(c);
    if(fr <= 1e-6) zeroItems.push(c);
    else posLowItems.push(c);
  }
  if(!zeroItems.length){
    return {zeroItems, posLowItems, zeroBandTop:null, zeroBandBot:null,
      zeroLineY:null, posTop:lowTop, posBot:lowBot};
  }
  if(!posLowItems.length){
    return {zeroItems, posLowItems, zeroBandTop:lowTop, zeroBandBot:lowBot,
      zeroLineY:null, posTop:lowTop, posBot:lowTop};
  }
  const lowH = Math.max(16, lowBot - lowTop);
  const zeroRatio = Math.max(0.28, Math.min(0.52, zeroItems.length / lowItems.length));
  const zeroLineY = lowBot - zeroRatio * lowH;
  const maxHalfGap = Math.max(1, Math.min(zeroLineY - lowTop, lowBot - zeroLineY) * 0.25);
  const gap = Math.min(8, Math.max(2, lowH * 0.035), maxHalfGap);
  return {zeroItems, posLowItems, zeroBandTop:zeroLineY + gap, zeroBandBot:lowBot,
    zeroLineY, posTop:lowTop, posBot:zeroLineY - gap};
}
function computeChartScale(chartItems, selectedQuad, PL, PR, PT, PB, W, H){
  const plotW = Math.max(80, W - PL - PR), plotH = Math.max(80, H - PT - PB);
  const rightEdge = PL + plotW, bottomEdge = PT + plotH;
  const {padX, padTop, padBot} = computePlotInsets(plotW, plotH);
  if(selectedQuad){
    const bounds = QUAD_BOUNDS[selectedQuad] || [0, 100, 0, 100];
    let zMinX = bounds[0], zMaxX = bounds[1], zMinY = bounds[2], zMaxY = bounds[3];
    if(chartItems.length){
      const xs = chartItems.map(c => finiteScore(c.spine_score, bounds[0]));
      const ys = chartItems.map(c => finiteScore(c.friction_score, bounds[2]));
      [zMinX, zMaxX] = expandClampedRange(
        Math.min(...xs), Math.max(...xs), 12, bounds[0], bounds[1]
      );
      [zMinY, zMaxY] = expandClampedRange(
        Math.min(...ys), Math.max(...ys), 8, bounds[2], bounds[3]
      );
    }
    const innerLeft = PL + padX, innerRight = rightEdge - padX;
    const innerTop = PT + padTop, innerBot = bottomEdge - padBot;
    const innerSpanX = Math.max(1, innerRight - innerLeft);
    const spanX = Math.max(1e-6, zMaxX - zMinX);
    const sx = v => {
      const cv = Math.max(zMinX, Math.min(zMaxX, finiteScore(v, zMinX)));
      return innerLeft + ((cv - zMinX) / spanX) * innerSpanX;
    };
    const isLowQuad = selectedQuad === 'healthy_spine' || selectedQuad === 'normal';
    const band = computeLowFrictionBand(chartItems, innerTop, innerBot, isLowQuad);
    if(band.zeroLineY != null && band.posLowItems.length){
      const posYs = band.posLowItems.map(c => finiteScore(c.friction_score, 0));
      const [posMinY, posMaxY] = expandClampedRange(
        Math.min(...posYs), Math.max(...posYs), 6, 0, 20
      );
      zMinY = 0; zMaxY = posMaxY;
      const posSpanY = Math.max(1e-6, posMaxY - posMinY);
      const posInnerH = Math.max(1, band.posBot - band.posTop);
      const zeroMidY = (band.zeroBandTop + band.zeroBandBot) * 0.5;
      const sy = v => {
        const fv = finiteScore(v, 0);
        if(fv <= 1e-6) return zeroMidY;
        const cv = Math.max(posMinY, Math.min(posMaxY, fv));
        return band.posBot - ((cv - posMinY) / posSpanY) * posInnerH;
      };
      return {mode:'zoom', xMin:zMinX, xMax:zMaxX, yMin:zMinY, yMax:zMaxY,
        xThr:null, yThr:null, plotW, plotH, rightEdge, bottomEdge,
        zeroBandTop:band.zeroBandTop, zeroBandBot:band.zeroBandBot, zeroLineY:band.zeroLineY,
        sx, sy};
    }
    const innerSpanY = Math.max(1, innerBot - innerTop);
    const spanY = Math.max(1e-6, zMaxY - zMinY);
    const sy = v => {
      const cv = Math.max(zMinY, Math.min(zMaxY, finiteScore(v, zMinY)));
      return innerBot - ((cv - zMinY) / spanY) * innerSpanY;
    };
    return {mode:'zoom', xMin:zMinX, xMax:zMaxX, yMin:zMinY, yMax:zMaxY,
      xThr:null, yThr:null, plotW, plotH, rightEdge, bottomEdge,
      zeroBandTop:band.zeroBandTop, zeroBandBot:band.zeroBandBot, zeroLineY:null,
      sx, sy};
  }
  const leftItems = [], rightItems = [], lowFricItems = [], highFricItems = [];
  for(const c of chartItems){
    const sp = finiteScore(c.spine_score, 0), fr = finiteScore(c.friction_score, 0);
    if(sp < 45) leftItems.push(sp); else rightItems.push(sp);
    if(fr < 20) lowFricItems.push(fr); else highFricItems.push(fr);
  }
  let xSplit = 0.45;
  if(chartItems.length){
    if(!leftItems.length) xSplit = 0.14;
    else if(!rightItems.length) xSplit = 0.86;
    else xSplit = Math.max(0.24, Math.min(0.62, leftItems.length / chartItems.length));
  }
  let yTopSplit = 0.80;
  if(chartItems.length){
    if(!highFricItems.length) yTopSplit = 0.15;
    else if(!lowFricItems.length) yTopSplit = 0.85;
    else yTopSplit = Math.max(0.32, Math.min(0.68, highFricItems.length / chartItems.length));
  }
  const xThr = PL + xSplit * plotW, yThr = PT + yTopSplit * plotH;
  const xMin = leftItems.length ? Math.max(0, Math.min(35, Math.min(...leftItems) - 5)) : 0;
  const xMax = rightItems.length ? Math.min(100, Math.max(55, Math.max(...rightItems) + 5)) : 100;
  const yMin = 0;
  const yMax = highFricItems.length
    ? Math.min(100, Math.max(28, Math.max(...highFricItems) + 6)) : 100;
  const leftW = Math.max(8, xThr - PL), rightW = Math.max(8, rightEdge - xThr);
  const leftPad = Math.min(padX, leftW * 0.22), leftThrPad = Math.min(6, leftW * 0.14);
  const rightThrPad = Math.min(6, rightW * 0.14), rightPad = Math.min(padX, rightW * 0.22);
  const leftStart = PL + leftPad, leftRange = Math.max(1, (xThr - leftThrPad) - leftStart);
  const rightStart = xThr + rightThrPad;
  const rightRange = Math.max(1, (rightEdge - rightPad) - rightStart);
  const topH = Math.max(8, yThr - PT), botH = Math.max(8, bottomEdge - yThr);
  const highTop = PT + Math.min(padTop, topH * 0.22);
  const highBot = yThr - Math.min(6, topH * 0.14);
  const highRange = Math.max(1, highBot - highTop);
  const lowTop = yThr + Math.min(8, botH * 0.12);
  const lowBot = bottomEdge - Math.min(padBot, botH * 0.22);
  const band = computeLowFrictionBand(chartItems, lowTop, lowBot, true);
  const posRange = Math.max(1, band.posBot - band.posTop);
  const lowRange = Math.max(1, lowBot - lowTop);
  const leftSpan = Math.max(1e-6, 45 - xMin), rightSpan = Math.max(1e-6, xMax - 45);
  const topSpan = Math.max(1e-6, yMax - 20);
  const sx = v => {
    const cv = Math.max(xMin, Math.min(xMax, finiteScore(v, xMin)));
    return cv < 45
      ? leftStart + ((cv - xMin) / leftSpan) * leftRange
      : rightStart + ((cv - 45) / rightSpan) * rightRange;
  };
  const sy = v => {
    const cv = Math.max(yMin, Math.min(yMax, finiteScore(v, yMin)));
    if(cv >= 20){
      return highBot - ((cv - 20) / topSpan) * highRange;
    }
    if(band.zeroLineY != null){
      if(cv <= 1e-6) return (band.zeroBandTop + band.zeroBandBot) * 0.5;
      return band.posBot - (cv / 20) * posRange;
    }
    return lowBot - (cv / 20) * lowRange;
  };
  return {mode:'panorama', xMin, xMax, yMin, yMax, xThr, yThr,
    plotW, plotH, rightEdge, bottomEdge,
    zeroBandTop:band.zeroBandTop, zeroBandBot:band.zeroBandBot, zeroLineY:band.zeroLineY,
    sx, sy};
}
function computeBubblePositions(chartItems, radiusMap, scale){
  const posById = new Map();
  if(!chartItems.length) return posById;
  const hasZeroBand = scale.zeroBandTop != null && scale.zeroBandBot != null;
  const zeroItems = [];
  for(const c of chartItems){
    const r = radiusMap.get(c.concept_id) || R_EQ;
    const cx = scale.sx(c.spine_score);
    const fr = finiteScore(c.friction_score, 0);
    if(hasZeroBand && fr < 20 && fr <= 1e-6){
      zeroItems.push(c);
    } else {
      posById.set(c.concept_id, {x:cx, y:scale.sy(c.friction_score), r});
    }
  }
  if(!zeroItems.length) return posById;
  const lfs = zeroItems.map(c => Math.log1p(touchFrequency(c)));
  let minLf = lfs[0], maxLf = lfs[0];
  for(const lf of lfs){ if(lf < minLf) minLf = lf; if(lf > maxLf) maxLf = lf; }
  const lfSpan = maxLf - minLf;
  const orderedZero = [...zeroItems].sort((a, b) => {
    const aSel = a.concept_id === state.selectedId ? 1 : 0;
    const bSel = b.concept_id === state.selectedId ? 1 : 0;
    if(aSel !== bSel) return bSel - aSel;
    const tfDiff = touchFrequency(b) - touchFrequency(a);
    if(tfDiff !== 0) return tfDiff;
    const spDiff = finiteScore(b.spine_score, 0) - finiteScore(a.spine_score, 0);
    if(Math.abs(spDiff) > 1e-9) return spDiff;
    return a.concept_id < b.concept_id ? -1 : (a.concept_id > b.concept_id ? 1 : 0);
  });
  const zbTop = scale.zeroBandTop, zbBot = scale.zeroBandBot;
  const bandSpan = Math.max(0, zbBot - zbTop);
  const placed = [];
  const bubbleGap = 2.5;
  for(const c of orderedZero){
    const cx = scale.sx(c.spine_score);
    const r = radiusMap.get(c.concept_id) || R_EQ;
    let bandMinCy = zbTop + r + 2, bandMaxCy = zbBot - r - 2;
    if(bandMinCy > bandMaxCy){
      const hardMin = zbTop + Math.min(r * 0.25, bandSpan * 0.25);
      const hardMax = Math.min(zbBot, scale.bottomEdge - r);
      if(hardMin <= hardMax){
        bandMinCy = hardMin; bandMaxCy = hardMax;
      } else {
        const mid = (zbTop + zbBot) * 0.5;
        bandMinCy = mid; bandMaxCy = mid;
      }
    }
    const lf = Math.log1p(touchFrequency(c));
    const t = lfSpan <= 1e-9 ? 0.5 : (lf - minLf) / lfSpan;
    const anchorFrac = 0.82 - t * 0.64;
    const yPref = bandMinCy + anchorFrac * (bandMaxCy - bandMinCy);
    const nearby = placed.filter(p => Math.abs(p.x - cx) < r + p.r + bubbleGap + 0.5);
    let cy = yPref;
    if(nearby.length && bandMaxCy - bandMinCy > 1e-6){
      const avail = bandMaxCy - bandMinCy;
      const step = Math.max(3, avail / 60);
      const cands = [yPref];
      for(let k = 1, maxK = Math.ceil(avail / step) + 1; k <= maxK; k++){
        const up = yPref - k * step, dn = yPref + k * step;
        if(up >= bandMinCy) cands.push(up);
        if(dn <= bandMaxCy) cands.push(dn);
      }
      if(!cands.includes(bandMinCy)) cands.push(bandMinCy);
      if(!cands.includes(bandMaxCy)) cands.push(bandMaxCy);
      cands.sort((a, b) => (Math.abs(a - yPref) - Math.abs(b - yPref)) || (a - b));
      let bestY = yPref, bestClear = -Infinity, bestDist = Infinity;
      for(const candY of cands){
        let minClear = Infinity;
        for(const p of nearby){
          const clr = Math.hypot(cx - p.x, candY - p.y) - (r + p.r);
          if(clr < minClear) minClear = clr;
        }
        const dist = Math.abs(candY - yPref);
        if(minClear >= bubbleGap){
          bestY = candY; break;
        }
        if(minClear > bestClear + 1e-6 ||
          (Math.abs(minClear - bestClear) <= 1e-6 && dist < bestDist)){
          bestClear = minClear; bestDist = dist; bestY = candY;
        }
      }
      cy = bestY;
    }
    const pos = {x:cx, y:cy, r};
    placed.push(pos);
    posById.set(c.concept_id, pos);
  }
  return posById;
}
function overlapBox(a, b){
  return !(a.x2 <= b.x1 || a.x1 >= b.x2 || a.y2 <= b.y1 || a.y1 >= b.y2);
}
function pickLabelPlacements(chartItems, posById, xMin, xMax, yMin, yMax){
  const sel = state.selectedId ? chartItems.filter(c => c.concept_id === state.selectedId) : [];
  const hotspots = chartItems.filter(c => c.zone === 'refactor_hotspot').slice(0, 12);
  const healthy = [...chartItems.filter(c => c.zone === 'healthy_spine')]
    .sort((a, b) => b.spine_score - a.spine_score).slice(0, 8);
  const fallback = (!hotspots.length && !healthy.length) ? chartItems.slice(0, 8) : [];
  const targets = [], seen = new Set();
  for(const item of [...sel, ...hotspots, ...healthy, ...fallback]){
    if(!seen.has(item.concept_id)){ seen.add(item.concept_id); targets.push(item); }
  }
  const placedBoxes = [], placedLabels = [];
  for(const c of targets){
    const pos = posById.get(c.concept_id);
    if(!pos) continue;
    const cx = pos.x, cy = pos.y, r = pos.r, nm = c.canonical_name;
    const txt = nm.length > 22 ? nm.slice(0, 20) + '..' : nm, w = txt.length * 6.0 + 6, h = 13;
    const offsets = [[r+5,-2,'start'], [-r-5,-2,'end'], [0,-r-6,'middle'], [0,r+14,'middle'],
      [r+5,12,'start'], [-r-5,12,'end'], [r+5,-16,'start'], [r+5,24,'start'],
      [-r-5,-16,'end'], [-r-5,24,'end']];
    for(const [dx, dy, anchor] of offsets){
      const x = cx + dx, y = cy + dy;
      const x1 = anchor === 'start' ? x : (anchor === 'end' ? x - w : x - w / 2);
      const box = {x1, y1:y - 10, x2:x1 + w, y2:y - 10 + h};
      if(box.x1 < xMin || box.x2 > xMax || box.y1 < yMin || box.y2 > yMax) continue;
      if(!placedBoxes.some(b => overlapBox(box, b))){
        placedBoxes.push(box); placedLabels.push({x, y, anchor, txt}); break;
      }
    }
  }
  return placedLabels;
}
function buildBubbleSvg(c, idx, cx, cy, r, axes, isSelected){
  const cxS = cx.toFixed(2), cyS = cy.toFixed(2), rS = r.toFixed(2), cid = esc(c.concept_id);
  const nonZero = [];
  let activeSum = 0;
  for(const ax of axes){
    const val = axisValue(c, ax.key);
    if(val > 0){ nonZero.push({ax, val}); activeSum += val; }
  }
  let defs = '', body = '';
  if(activeSum <= 0 || !nonZero.length){
    const zCol = ZERO_THEME[state.theme] || ZERO_THEME.dark;
    body += '<circle cx="'+cxS+'" cy="'+cyS+'" r="'+rS+'" fill="'+zCol.fill+
      '" fill-opacity="0.42" stroke="'+zCol.stroke+'" stroke-opacity="0.82" stroke-width="1.4"/>';
    if(isSelected){
      body += '<circle cx="'+cxS+'" cy="'+cyS+'" r="'+(r + 3.2).toFixed(2)+
        '" fill="none" stroke="var(--text)" stroke-width="2"/>';
    }
    return {defs:'', group:'<g class="bubble" data-id="'+cid+'" data-r="'+rS+
      '" style="cursor:pointer">'+body+'</g>'};
  }
  const tR = Math.max(0, Math.min(1, (r - R_MIN) / (R_MAX - R_MIN))), sw = 2.0 + tR * 1.4;
  const swS = sw.toFixed(2), gradId = 'cg-' + idx;
  let stops = '', acc = 0;
  if(nonZero.length === 1){
    const col = axisColor(nonZero[0].ax);
    stops = '<stop offset="0%" stop-color="'+col+'" stop-opacity="0.62"/>'+
      '<stop offset="100%" stop-color="'+col+'" stop-opacity="1.0"/>';
  } else {
    nonZero.forEach((seg, sIdx) => {
      const share = seg.val / activeSum, start = acc;
      const end = sIdx === nonZero.length - 1 ? 1 : acc + share;
      acc = end;
      const col = axisColor(seg.ax), pad = Math.min(0.06, share * 0.25);
      const p1 = sIdx === 0 ? 0 : Math.min(end, start + pad);
      const p2 = sIdx === nonZero.length - 1 ? 1 : Math.max(start, end - pad);
      stops += '<stop offset="'+(p1 * 100).toFixed(1)+'%" stop-color="'+col+'"/>';
      if(p2 - p1 > 0.005){
        stops += '<stop offset="'+(p2 * 100).toFixed(1)+'%" stop-color="'+col+'"/>';
      }
    });
  }
  defs += '<linearGradient id="'+gradId+'" x1="15%" y1="15%" x2="85%" y2="85%">'+
    stops+'</linearGradient>';
  body += '<circle cx="'+cxS+'" cy="'+cyS+'" r="'+rS+'" fill="url(#'+gradId+
    ')" fill-opacity="0.53" stroke="none"/>';
  const arcSegs = nonZero.map(seg => ({ax:seg.ax, theta:(seg.val / activeSum) * Math.PI * 2}))
    .filter(seg => seg.theta >= 0.004);
  if(arcSegs.length <= 1){
    const ringCol = axisColor((arcSegs[0] || nonZero[0]).ax);
    body += '<circle cx="'+cxS+'" cy="'+cyS+'" r="'+rS+'" fill="none" stroke="'+ringCol+
      '" stroke-width="'+swS+'" stroke-opacity="0.92"/>';
  } else {
    let thetaSum = 0, angle = -Math.PI / 2;
    for(const seg of arcSegs) thetaSum += seg.theta;
    arcSegs.forEach((seg, sIdx) => {
      const theta = sIdx === arcSegs.length - 1 ? (Math.PI * 2 - (angle + Math.PI / 2))
        : (seg.theta / thetaSum) * Math.PI * 2;
      if(theta < 0.004) return;
      if(theta >= Math.PI * 2 - 0.004){
        body += '<circle cx="'+cxS+'" cy="'+cyS+'" r="'+rS+'" fill="none" stroke="'+
          axisColor(seg.ax)+'" stroke-width="'+swS+'" stroke-opacity="0.92"/>';
        angle += theta; return;
      }
      const nextAngle = angle + theta;
      const x1 = cx + r * Math.cos(angle), y1 = cy + r * Math.sin(angle);
      const x2 = cx + r * Math.cos(nextAngle), y2 = cy + r * Math.sin(nextAngle);
      const d = 'M '+x1.toFixed(2)+' '+y1.toFixed(2)+' A '+rS+' '+rS+' 0 '+
        (theta > Math.PI ? 1 : 0)+' 1 '+x2.toFixed(2)+' '+y2.toFixed(2);
      body += '<path d="'+d+'" fill="none" stroke="'+axisColor(seg.ax)+
        '" stroke-width="'+swS+'" stroke-opacity="0.92" stroke-linecap="butt"/>';
      angle = nextAngle;
    });
  }
  if(isSelected){
    body += '<circle cx="'+cxS+'" cy="'+cyS+'" r="'+(r + sw * 0.5 + 2.5).toFixed(2)+
      '" fill="none" stroke="var(--text)" stroke-width="2"/>';
  }
  return {defs, group:'<g class="bubble" data-id="'+cid+'" data-r="'+rS+
    '" style="cursor:pointer">'+body+'</g>'};
}
function buildLineageSvg(focusId, chartItems, posById){
  if(!focusId || !posById.has(focusId)) return '';
  const focus = chartItems.find(c => c.concept_id === focusId);
  if(!focus) return '';
  const pFocus = posById.get(focusId), seen = new Set(), paths = [];
  for(const rel of (focus.relations || [])){
    const tId = rel.target_concept_id;
    if(!tId || tId === focusId || !posById.has(tId)) continue;
    const dir = rel.direction === 'inbound' ? 'inbound' : 'outbound', key = dir + ':' + tId;
    if(seen.has(key)) continue;
    seen.add(key);
    const pTarget = posById.get(tId);
    const p1 = dir === 'outbound' ? pFocus : pTarget, p2 = dir === 'outbound' ? pTarget : pFocus;
    const dx = p2.x - p1.x, dy = p2.y - p1.y, dist = Math.hypot(dx, dy);
    if(!(dist > 1e-6)) continue;
    const ux = dx / dist, uy = dy / dist, trim = dist > (p1.r + p2.r + 8);
    const sx0 = trim ? p1.x + ux * (p1.r + 2) : p1.x;
    const sy0 = trim ? p1.y + uy * (p1.r + 2) : p1.y;
    const ex0 = trim ? p2.x - ux * (p2.r + 6) : p2.x;
    const ey0 = trim ? p2.y - uy * (p2.r + 6) : p2.y;
    const mx = (sx0 + ex0) * 0.5, my = (sy0 + ey0) * 0.5;
    const bend = Math.min(34, Math.max(14, dist * 0.14));
    const d = 'M '+sx0.toFixed(2)+' '+sy0.toFixed(2)+' Q '+(mx - uy * bend).toFixed(2)+' '+
      (my + ux * bend).toFixed(2)+' '+ex0.toFixed(2)+' '+ey0.toFixed(2);
    paths.push('<path class="lineage-edge lineage-'+dir+'" d="'+d+
      '" marker-end="url(#'+(dir === 'outbound' ? 'arrow-out' : 'arrow-in')+')"/>');
  }
  return paths.join('');
}
function updateLineageOverlay(){
  if(!lastChartCtx) return;
  const svg = $('chart');
  if(!svg) return;
  const focusId = hoveredId || state.selectedId;
  const inner = buildLineageSvg(focusId, lastChartCtx.chartItems, lastChartCtx.posById);
  if(typeof svg.querySelector === 'function'){
    const layer = svg.querySelector('#lineage-layer');
    if(layer){ layer.innerHTML = inner; return; }
  }
  const replaced = svg.innerHTML.replace(
    /<g id="lineage-layer" class="lineage-layer">[\s\S]*?<\/g>/,
    '<g id="lineage-layer" class="lineage-layer">'+inner+'</g>'
  );
  if(replaced !== svg.innerHTML) svg.innerHTML = replaced;
}
function buildAxesBackdropSvg(scale, PL, PT, W, H){
  const {mode, xMin, xMax, yMin, yMax, xThr, yThr, plotW, plotH,
    rightEdge, bottomEdge, zeroLineY} = scale;
  let bg = '', ticks = '';
  if(mode === 'panorama'){
    const hotW = Math.max(0, rightEdge - xThr).toFixed(1);
    const xT = xThr.toFixed(1), yT = yThr.toFixed(1);
    bg += '<rect x="'+xT+'" y="'+PT+'" width="'+hotW+'" height="'+
      Math.max(0, yThr - PT).toFixed(1)+'" fill="var(--hotspot)" fill-opacity="0.06"/>'+
      '<rect x="'+xT+'" y="'+yT+'" width="'+hotW+'" height="'+
      Math.max(0, bottomEdge - yThr).toFixed(1)+'" fill="var(--healthy)" fill-opacity="0.05"/>';
  } else {
    const qTint = QUAD_TINTS[state.selectedQuad] || 'var(--accent)';
    bg += '<rect x="'+PL+'" y="'+PT+'" width="'+plotW+'" height="'+plotH+'" fill="'+
      qTint+'" fill-opacity="0.04"/>';
  }
  bg += '<rect x="'+PL+'" y="'+PT+'" width="'+plotW+'" height="'+plotH+
    '" fill="none" stroke="var(--border)"/>';
  if(zeroLineY != null){
    const zY = zeroLineY.toFixed(1);
    const zLbl = plotW < 360 ? '0 Band' : '0 \u00b7 Zero-Friction Band';
    bg += '<line class="zero-band-line" x1="'+PL+'" y1="'+zY+'" x2="'+rightEdge+'" y2="'+zY+'"/>'+
      '<text class="zero-band-lbl" x="'+(PL + 5)+'" y="'+(zeroLineY + 11).toFixed(1)+
      '" text-anchor="start">'+zLbl+'</text>';
  }
  if(mode === 'panorama'){
    const xT = xThr.toFixed(1), yT = yThr.toFixed(1);
    bg += '<line class="thr-line" x1="'+xT+'" y1="'+PT+'" x2="'+xT+'" y2="'+bottomEdge+
      '" stroke="var(--border)" stroke-dasharray="5,5"/>'+
      '<line class="thr-line" x1="'+PL+'" y1="'+yT+'" x2="'+rightEdge+'" y2="'+yT+
      '" stroke="var(--border)" stroke-dasharray="5,5"/>';
    const x45Left = (rightEdge - xThr) < 42;
    const x45Pos = (x45Left ? xThr - 4 : xThr + 4).toFixed(1);
    const x45Anchor = x45Left ? 'end' : 'start';
    ticks += '<text class="axis-tick" x="'+(PL + 4)+'" y="'+(bottomEdge - 5)+
      '" text-anchor="start" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(xMin)+'</text>'+
      '<text class="axis-tick" x="'+x45Pos+'" y="'+(bottomEdge - 5)+
      '" text-anchor="'+x45Anchor+
      '" fill="var(--muted)" fill-opacity="0.78" font-size="10">45</text>'+
      '<text class="axis-tick" x="'+(rightEdge - 4)+'" y="'+(bottomEdge - 5)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(xMax)+'</text>'+
      '<text class="axis-tick" x="'+(PL - 4)+'" y="'+(bottomEdge - 2)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(yMin)+'</text>'+
      '<text class="axis-tick" x="'+(PL - 4)+'" y="'+(yThr + 3).toFixed(1)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">20</text>'+
      '<text class="axis-tick" x="'+(PL - 4)+'" y="'+(PT + 8)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(yMax)+'</text>';
  } else {
    ticks += '<text class="axis-tick" x="'+(PL + 4)+'" y="'+(bottomEdge - 5)+
      '" text-anchor="start" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(xMin)+'</text>'+
      '<text class="axis-tick" x="'+(rightEdge - 4)+'" y="'+(bottomEdge - 5)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(xMax)+'</text>'+
      '<text class="axis-tick" x="'+(PL - 4)+'" y="'+(bottomEdge - 2)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(yMin)+'</text>'+
      '<text class="axis-tick" x="'+(PL - 4)+'" y="'+(PT + 8)+
      '" text-anchor="end" fill="var(--muted)" fill-opacity="0.78" font-size="10">'+
      fmtTick(yMax)+'</text>';
  }
  const xMid = (PL + plotW / 2).toFixed(1), yMid = (PT + plotH / 2).toFixed(1);
  const xTitle = 'Spine Score (' + fmtTick(xMin) + '\u2013' + fmtTick(xMax) + ')';
  const yTitle = 'Active Friction (' + fmtTick(yMin) + '\u2013' + fmtTick(yMax) + ')';
  const titles = '<text x="'+xMid+'" y="'+(H - 7)+'" text-anchor="middle" fill="var(--muted)" '+
    'font-size="11">'+xTitle+'</text><text x="12" y="'+yMid+'" transform="rotate(-90 12 '+
    yMid+')" text-anchor="middle" fill="var(--muted)" font-size="11">'+yTitle+'</text>';
  return bg + ticks + titles;
}
function renderChart(chartItems, axes){
  const svg = $('chart'), tip = $('tooltip');
  if(!svg) return;
  if(hoveredId && !chartItems.some(x => x.concept_id === hoveredId)) clearHover(false);
  const {W, H} = measureStage();
  lastStageSize = {W, H};
  svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
  const PL = Math.min(46, Math.max(36, Math.round(W * 0.08)));
  const PR = Math.min(18, Math.max(12, Math.round(W * 0.03)));
  const PT = Math.min(36, Math.max(28, Math.round(H * 0.08)));
  const PB = Math.min(54, Math.max(46, Math.round(H * 0.12)));
  const scale = computeChartScale(chartItems, state.selectedQuad, PL, PR, PT, PB, W, H);
  const {rightEdge, bottomEdge} = scale;
  const radiusMap = buildRadiusMap(chartItems);
  const posById = computeBubblePositions(chartItems, radiusMap, scale);
  const drawOrder = [...chartItems].sort((a, b) => {
    const aSel = a.concept_id === state.selectedId ? 1 : 0;
    const bSel = b.concept_id === state.selectedId ? 1 : 0;
    return aSel !== bSel ? aSel - bSel
      : (radiusMap.get(b.concept_id) || R_EQ) - (radiusMap.get(a.concept_id) || R_EQ);
  });
  let defs = [['arrow-out','var(--accent)'], ['arrow-in','var(--healthy)']].map(([id, col]) =>
    '<marker id="'+id+'" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" '+
    'markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 8.5 5 L 0 8.5 z" '+
    'fill="'+col+'"/></marker>').join('');
  let bubblesHtml = '';
  drawOrder.forEach((c, idx) => {
    const pos = posById.get(c.concept_id) || {
      x:scale.sx(c.spine_score), y:scale.sy(c.friction_score),
      r:radiusMap.get(c.concept_id) || R_EQ
    };
    const built = buildBubbleSvg(
      c, idx, pos.x, pos.y, pos.r, axes, c.concept_id === state.selectedId
    );
    defs += built.defs; bubblesHtml += built.group;
  });
  lastChartCtx = {chartItems, posById, scale};
  const lineageInner = buildLineageSvg(hoveredId || state.selectedId, chartItems, posById);
  let out = '<defs>'+defs+'</defs>'+buildAxesBackdropSvg(scale, PL, PT, W, H)+
    '<g id="lineage-layer" class="lineage-layer">'+lineageInner+'</g>'+bubblesHtml;
  pickLabelPlacements(chartItems, posById, PL, rightEdge, PT, bottomEdge).forEach(lbl => {
    out += '<text class="bubble-lbl" x="'+lbl.x.toFixed(1)+'" y="'+lbl.y.toFixed(1)+
      '" text-anchor="'+lbl.anchor+'">'+esc(lbl.txt)+'</text>';
  });
  svg.innerHTML = out;
  const posTip = ev => { if(tip && ev){
    tip.style.left = ((ev.clientX || 0) + 12) + 'px';
    tip.style.top = ((ev.clientY || 0) + 12) + 'px'; } };
  svg.querySelectorAll('.bubble').forEach(el => {
    const cid = el.getAttribute('data-id'), c = chartItems.find(x => x.concept_id === cid);
    if(!c) return;
    el.addEventListener('mouseenter', ev => {
      hoveredId = cid; updateLineageOverlay();
      if(!tip) return;
      const bdRows = axes.map(ax => '<div class="tip-axis"><span class="tip-dot" '+
        'style="background:'+axisColor(ax)+'"></span><span>'+esc(ax.label)+': <strong>'+
        axisValue(c, ax.key).toFixed(1)+'</strong></span></div>').join('');
      const sm = c.spine_metrics || {}, touches = Number(sm.function_touch_count) || 0;
      const epReach = Number(sm.entrypoint_reach) || (c.reachable_entrypoints || []).length || 0;
      tip.style.display = 'block';
      tip.innerHTML = '<strong>'+esc(c.canonical_name)+'</strong> ['+
        esc(kindLabel(c.primary_kind))+']<br>Spine: '+c.spine_score.toFixed(1)+
        ' | Friction: '+c.friction_score.toFixed(1)+'<br>Components: '+
        (Number(sm.component_reach) || 1)+' | Modules: '+sm.module_reach+' | Touches: '+
        touches+' | Entrypoints: '+epReach+'<br>Signals: '+
        esc((c.pattern_tags || []).map(formatLabel).join(', ') || 'None')+bdRows;
      posTip(ev);
    });
    el.addEventListener('mousemove', posTip);
    el.addEventListener('mouseleave', () => clearHover(true));
    el.addEventListener('click', ev => {
      if(ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
      clearHover(false);
      if(state.activeTab === 'zombies'){
        state.activeTab = 'concepts';
        scrollListTop();
      }
      selectConcept(cid, {resetDetailScroll:true});
    });
  });
}
"""
