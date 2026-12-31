"""AST clone detection (exact, block, structural, near) and complexity classification."""

from __future__ import annotations

import ast
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from codespine.analysis._hygiene_ast import (
    _COMPOUND_BLOCK_NODES,
    _MIN_BLOCK_AST_NODES,
    _MIN_FUNCTION_AST_NODES,
    _MIN_LOOSE_AST_NODES,
    _MIN_NEAR_AST_NODES,
    _MIN_NEAR_SHINGLES,
    _NESTED_DEF_NODES,
    _SHINGLE_SIZE,
    _count_lines_in_range,
    _extract_file_functions,
    _filter_clone_stmts,
    _matches_hygiene_exclude,
    _ParsedFunc,
    _serialize_normalized,
    _stmt_shape,
    _StmtShape,
)
from codespine.analysis._models import is_test_module
from codespine.config import HygieneConfig
from codespine.discovery import DiscoveredFile
from codespine.ir.hygiene import (
    CloneGroup,
    CloneSite,
    HygieneReport,
    HygieneSeverity,
    OversizedFunction,
    compute_hygiene_summary,
)

_MAX_SHINGLE_BUCKET = 25
_SLIDING_WINDOW_SIZE = 6
_WINDOW_SIZES: tuple[int, ...] = (2, 3, 4, 5, 6)
_PEER_AST_RATIO = 0.75
_CompoundSig = tuple[type[ast.AST], tuple[_StmtShape, ...], int]
_WinSig = tuple[int, tuple[_StmtShape, ...]]
_SiteOverride = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class _StmtSeq:
    seq_id: str
    fn: _ParsedFunc
    stmts: tuple[ast.stmt, ...]


@dataclass(frozen=True, slots=True)
class _NearEdge:
    nbr: int
    score: float
    nbr_site: _SiteOverride | None
    self_site: _SiteOverride | None


def _classify_oversized(
    funcs: Sequence[_ParsedFunc], config: HygieneConfig
) -> tuple[OversizedFunction, ...]:
    out: list[OversizedFunction] = []
    adv_ln, sev_ln = config.advisory_func_lines, config.severe_func_lines
    for fn in funcs:
        if any(s.tag == "OVERSIZED_FUNC" for s in fn.hygiene_suppressions):
            continue
        many_b, ndl = fn.branches >= config.min_func_branches, fn.non_data_lines
        sev: HygieneSeverity | None = (
            "hard"
            if ndl >= sev_ln and many_b
            else "advisory"
            if (ndl >= adv_ln and many_b) or ndl >= sev_ln
            else None
        )
        if sev is not None:
            out.append(
                OversizedFunction(
                    fn.function_id,
                    fn.file_path,
                    fn.module_id,
                    fn.qualname,
                    fn.line,
                    fn.end_line,
                    fn.raw_lines,
                    fn.exec_lines,
                    ndl,
                    fn.branches,
                    fn.max_depth,
                    sev,
                )
            )
    return tuple(
        sorted(
            out,
            key=lambda f: (
                0 if f.severity == "hard" else 1,
                -f.non_data_lines,
                -f.branches,
                f.function_id,
                f.file_path,
            ),
        )
    )


def _norm_func_stmts(fn: _ParsedFunc, stmts: Sequence[ast.stmt]) -> tuple[str, int]:
    d, nodes, _ = _serialize_normalized(
        stmts,
        fn.local_names,
        strip_literals=False,
        dead_stmt_ids=fn.dead_stmt_ids,
        scope_locals=fn.scope_locals,
        scope_own_locals=fn.scope_own_locals,
    )
    return d, nodes


def _sort_sites(sites: Sequence[CloneSite]) -> tuple[CloneSite, ...]:
    return tuple(
        sorted(sites, key=lambda s: (s.file_path, s.line, s.end_line, s.symbol, s.module_id))
    )


def _func_sites(funcs: Sequence[_ParsedFunc]) -> tuple[CloneSite, ...]:
    return _sort_sites(
        [
            CloneSite(m.file_path, m.module_id, m.qualname, m.line, m.end_line, m.exec_lines)
            for m in funcs
        ]
    )


def _is_contained_in_any(
    sites: Sequence[CloneSite], containers: Sequence[CloneGroup]
) -> bool:
    return any(
        all(
            any(
                s.file_path == o.file_path and o.line <= s.line and s.end_line <= o.end_line
                for o in g.sites
            )
            for s in sites
        )
        for g in containers
    )


def _has_non_nested_pair(funcs: Sequence[_ParsedFunc]) -> bool:
    for idx, a in enumerate(funcs):
        for b in funcs[idx + 1 :]:
            if a.file_path != b.file_path or a.end_line < b.line or b.end_line < a.line:
                return True
    return False


def _select_compatible_block_sites(
    entries: Sequence[tuple[CloneSite, int, str]], *, include_intra_file: bool
) -> tuple[tuple[CloneSite, ...], int, str] | None:
    dedup: dict[tuple[str, int, int], tuple[CloneSite, int, str]] = {}
    for site, ast_n, bkind in entries:
        key = (site.file_path, site.line, site.end_line)
        prev = dedup.get(key)
        if (
            prev is None
            or (prev[2] == "Window" and bkind != "Window")
            or (bkind == prev[2] and ast_n > prev[1])
        ):
            dedup[key] = (site, ast_n, bkind)
    unique_entries = list(dedup.values())
    if not include_intra_file:
        if len({s.file_path for s, _, _ in unique_entries}) < 2:
            return None
        kept = unique_entries
    else:
        ordered = sorted(
            unique_entries, key=lambda e: (e[0].file_path, e[0].end_line, e[0].line)
        )
        kept = []
        last_fp, last_end = "", -1
        for entry in ordered:
            s = entry[0]
            if s.file_path != last_fp or s.line > last_end:
                kept.append(entry)
                last_fp, last_end = s.file_path, s.end_line
        if len(kept) < 2:
            return None
    bkind = next(
        (k for _, _, k in kept if k not in {"Window", "Body"}),
        next((k for _, _, k in kept if k == "Body"), kept[0][2]),
    )
    return _sort_sites([s for s, _, _ in kept]), min(n for _, n, _ in kept), bkind


def _group_clone_functions(
    funcs: Sequence[_ParsedFunc],
    *,
    min_exec: int,
    min_ast: int,
    get_hash: Callable[[_ParsedFunc], str],
    kind: str,
    gate_lines: int | None = None,
    require_strict_diff: bool = False,
    allow_intra_file: bool = False,
    prune_self_nested: bool = False,
) -> tuple[list[CloneGroup], dict[str, str]]:
    by_hash: dict[str, list[_ParsedFunc]] = defaultdict(list)
    for fn in funcs:
        if fn.exec_lines >= min_exec and fn.ast_nodes >= min_ast and (h := get_hash(fn)):
            by_hash[h].append(fn)
    cands: list[tuple[CloneGroup, list[_ParsedFunc]]] = []
    for d in sorted(by_hash):
        ms = by_hash[d]
        file_ok = (
            _has_non_nested_pair(ms)
            if allow_intra_file
            else len({m.file_path for m in ms}) >= 2
        )
        if not file_ok or (require_strict_diff and len({m.strict_hash for m in ms}) < 2):
            continue
        gid, min_m = f"{kind}:{d[:16]}", min(m.exec_lines for m in ms)
        sev: HygieneSeverity = "hard" if gate_lines and min_m >= gate_lines else "advisory"
        sites = _func_sites(ms)
        cands.append(
            (CloneGroup(gid, kind, sev, min_m, min(m.ast_nodes for m in ms), 1.0, sites), ms)
        )
    cands.sort(key=lambda pair: (-pair[0].exec_lines, -pair[0].ast_nodes, pair[0].group_id))
    groups: list[CloneGroup] = []
    fn_to_group: dict[str, str] = {}
    for g, ms in cands:
        if prune_self_nested and _is_contained_in_any(g.sites, groups):
            fn_to_group.update({m.func_key: g.group_id for m in ms})
            continue
        groups.append(g)
        fn_to_group.update({m.func_key: g.group_id for m in ms})
    return groups, fn_to_group


def _walk_compound_blocks(
    stmt: ast.stmt,
    *,
    fn: _ParsedFunc,
    min_blk: int,
    by_sig: dict[_CompoundSig, list[tuple[_ParsedFunc, ast.stmt, int, int]]],
) -> None:
    if (cls := type(stmt)) in _NESTED_DEF_NODES:
        return
    if cls in _COMPOUND_BLOCK_NODES and isinstance(stmt, _COMPOUND_BLOCK_NODES):
        s_end = stmt.end_lineno or stmt.lineno
        if (blk_ex := _count_lines_in_range(fn.exec_lines_sorted, stmt.lineno, s_end)) < min_blk:
            return
        body_clean = _filter_clone_stmts(stmt.body, fn.dead_stmt_ids)
        orelse_clean = _filter_clone_stmts(getattr(stmt, "orelse", ()), fn.dead_stmt_ids)
        shapes = tuple(_stmt_shape(s, fn.dead_stmt_ids) for s in body_clean)
        by_sig[(cls, shapes, len(orelse_clean))].append((fn, stmt, s_end, blk_ex))
    elif (
        cls is not ast.Match
        or _count_lines_in_range(fn.exec_lines_sorted, stmt.lineno, stmt.end_lineno or stmt.lineno)
        < min_blk
    ):
        return
    for seq in (
        *(getattr(stmt, a, ()) for a in ("body", "orelse", "finalbody")),
        *(g.body for g in (*getattr(stmt, "handlers", ()), *getattr(stmt, "cases", ()))),
    ):
        for child in seq:
            _walk_compound_blocks(child, fn=fn, min_blk=min_blk, by_sig=by_sig)


def _collect_fn_sequences(
    fn: _ParsedFunc, *, min_blk: int, gate_ln: int
) -> list[_StmtSeq]:
    """Collect top-level and eligible nested compound statement sequences for sliding windows."""
    seqs: list[_StmtSeq] = []
    seq_counter = 0

    def _add_seq(stmts: tuple[ast.stmt, ...]) -> None:
        nonlocal seq_counter
        if len(stmts) >= min(_WINDOW_SIZES):
            seq_counter += 1
            seqs.append(_StmtSeq(f"{fn.func_key}:{seq_counter}", fn, stmts))
        for child in stmts:
            if isinstance(child, _NESTED_DEF_NODES):
                continue
            for attr in ("body", "orelse", "finalbody"):
                raw_sub = getattr(child, attr, ())
                if raw_sub:
                    _maybe_recurse(raw_sub)
            for grp in (*getattr(child, "handlers", ()), *getattr(child, "cases", ())):
                if grp.body:
                    _maybe_recurse(grp.body)

    def _maybe_recurse(raw_sub: Sequence[ast.stmt]) -> None:
        sub = _filter_clone_stmts(raw_sub, fn.dead_stmt_ids)
        if not sub:
            return
        s_ln, e_ln = sub[0].lineno, sub[-1].end_lineno or sub[-1].lineno
        if _count_lines_in_range(fn.exec_lines_sorted, s_ln, e_ln) >= min(min_blk, gate_ln):
            _add_seq(sub)

    if fn.clone_stmts:
        _add_seq(fn.clone_stmts)
    return seqs


def _merge_sliding_windows(
    windows: Sequence[tuple[int, _StmtSeq, int, str]],
    *,
    include_intra_file: bool,
) -> dict[str, list[tuple[CloneSite, int, str]]]:
    """Merge consecutive matched windows only when full merged AST hashes stay equal."""
    seq_by_id: dict[str, _StmtSeq] = {}
    by_hash: dict[tuple[int, str], list[tuple[str, int]]] = defaultdict(list)
    for wsize, seq, s_idx, digest in windows:
        seq_by_id[seq.seq_id] = seq
        by_hash[(wsize, digest)].append((seq.seq_id, s_idx))

    pairs_by_wsize: dict[tuple[int, str, str], set[tuple[int, int]]] = defaultdict(set)
    for (wsize, _), occs in by_hash.items():
        if not include_intra_file and len({seq_by_id[sid].fn.file_path for sid, _ in occs}) < 2:
            continue
        ordered = sorted(occs)
        for i, (sid_a, sa) in enumerate(ordered):
            fp_a = seq_by_id[sid_a].fn.file_path
            for sid_b, sb in ordered[i + 1 :]:
                fp_b = seq_by_id[sid_b].fn.file_path
                if not include_intra_file and fp_a == fp_b:
                    continue
                if sid_a == sid_b and sb < sa + wsize:
                    continue
                pairs_by_wsize[(wsize, sid_a, sid_b)].add((sa, sb))

    merged: set[tuple[str, int, int]] = set()
    hash_cache: dict[tuple[str, int, int], str] = {}

    def _slice_hash(sid: str, start: int, end: int) -> str:
        key = (sid, start, end)
        cached = hash_cache.get(key)
        if cached is None:
            seq = seq_by_id[sid]
            cached = _norm_func_stmts(seq.fn, seq.stmts[start:end])[0]
            hash_cache[key] = cached
        return cached

    for (wsize, sid_a, sid_b), pset in pairs_by_wsize.items():
        covered: list[tuple[int, int, int, int]] = []
        for sa, sb in sorted(pset):
            if any(
                cs_a <= sa and sa + wsize <= ce_a and cs_b <= sb and sb + wsize <= ce_b
                for cs_a, ce_a, cs_b, ce_b in covered
            ):
                continue
            span = wsize
            while (sa + span - wsize + 1, sb + span - wsize + 1) in pset:
                next_span = span + 1
                if sid_a == sid_b and sa + next_span > sb:
                    break
                if _slice_hash(sid_a, sa, sa + next_span) != _slice_hash(
                    sid_b, sb, sb + next_span
                ):
                    break
                span = next_span
            covered.append((sa, sa + span, sb, sb + span))
            merged.update(((sid_a, sa, sa + span), (sid_b, sb, sb + span)))

    grouped: dict[str, list[tuple[CloneSite, int, str]]] = defaultdict(list)
    for sid, s_idx, e_idx in sorted(merged):
        seq = seq_by_id[sid]
        stmts = seq.stmts[s_idx:e_idx]
        s_ln, e_ln = stmts[0].lineno, stmts[-1].end_lineno or stmts[-1].lineno
        d, nodes = _norm_func_stmts(seq.fn, stmts)
        grouped[d].append(
            (
                CloneSite(
                    seq.fn.file_path,
                    seq.fn.module_id,
                    seq.fn.qualname,
                    s_ln,
                    e_ln,
                    _count_lines_in_range(seq.fn.exec_lines_sorted, s_ln, e_ln),
                ),
                nodes,
                "Window",
            )
        )
    return grouped


def _detect_exact_block_clones(
    funcs: Sequence[_ParsedFunc], exact_fn_groups: Sequence[CloneGroup], config: HygieneConfig
) -> list[CloneGroup]:
    cmp_sigs: dict[_CompoundSig, list[tuple[_ParsedFunc, ast.stmt, int, int]]] = defaultdict(list)
    win_sigs: dict[_WinSig, list[tuple[_StmtSeq, int, tuple[ast.stmt, ...]]]] = defaultdict(list)
    min_blk, gate_ln = config.min_block_lines, config.exact_clone_gate_lines
    include_intra = config.include_intra_file
    block_hashes: dict[str, list[tuple[CloneSite, int, str]]] = defaultdict(list)

    for fn in funcs:
        for stmt in fn.body_stmts:
            _walk_compound_blocks(stmt, fn=fn, min_blk=min_blk, by_sig=cmp_sigs)
        if len(fn.clone_stmts) > 1 and fn.ast_nodes >= _MIN_BLOCK_AST_NODES:
            b_start = fn.clone_stmts[0].lineno
            b_end = fn.clone_stmts[-1].end_lineno or fn.clone_stmts[-1].lineno
            if (b_ex := _count_lines_in_range(fn.exec_lines_sorted, b_start, b_end)) >= min_blk:
                d, b_nodes = _norm_func_stmts(fn, fn.clone_stmts)
                if b_nodes >= _MIN_BLOCK_AST_NODES:
                    site = CloneSite(
                        fn.file_path, fn.module_id, fn.qualname, b_start, b_end, b_ex
                    )
                    block_hashes[d].append((site, b_nodes, "Body"))
        for seq in _collect_fn_sequences(fn, min_blk=min_blk, gate_ln=gate_ln):
            shapes = tuple(_stmt_shape(s, fn.dead_stmt_ids) for s in seq.stmts)
            for wsize in _WINDOW_SIZES:
                if len(seq.stmts) < wsize:
                    continue
                thresh = min_blk if wsize == _SLIDING_WINDOW_SIZE else gate_ln
                for idx in range(len(seq.stmts) - wsize + 1):
                    w = seq.stmts[idx : idx + wsize]
                    e_ln = w[-1].end_lineno or w[-1].lineno
                    if _count_lines_in_range(fn.exec_lines_sorted, w[0].lineno, e_ln) >= thresh:
                        win_sigs[(wsize, shapes[idx : idx + wsize])].append((seq, idx, w))

    for es in cmp_sigs.values():
        if len(es) < 2 or (not include_intra and len({e[0].file_path for e in es}) < 2):
            continue
        for fn, stmt, s_end, blk_ex in es:
            d, nodes = _norm_func_stmts(fn, (stmt,))
            if nodes >= _MIN_BLOCK_AST_NODES:
                site = CloneSite(
                    fn.file_path, fn.module_id, fn.qualname, stmt.lineno, s_end, blk_ex
                )
                block_hashes[d].append((site, nodes, type(stmt).__name__))

    windows: list[tuple[int, _StmtSeq, int, str]] = []
    for (wsize, _), w_es in win_sigs.items():
        if len(w_es) < 2 or (not include_intra and len({e[0].fn.file_path for e in w_es}) < 2):
            continue
        for seq, idx, win_stmts in w_es:
            d, w_n = _norm_func_stmts(seq.fn, win_stmts)
            if w_n + 1 >= _MIN_BLOCK_AST_NODES:
                windows.append((wsize, seq, idx, d))

    for d, w_entries in _merge_sliding_windows(
        windows, include_intra_file=include_intra
    ).items():
        block_hashes[d].extend(w_entries)

    cands: list[tuple[str, int, int, str, tuple[CloneSite, ...]]] = []
    for d in sorted(block_hashes):
        sel = _select_compatible_block_sites(block_hashes[d], include_intra_file=include_intra)
        if sel is None:
            continue
        sites, ast_n, bkind = sel
        exec_ln = min(s.exec_lines for s in sites)
        cands.append((f"exact_block:{d[:16]}", exec_ln, ast_n, bkind, sites))
    cands.sort(key=lambda c: (-c[1], -c[2], c[0]))

    retained: list[CloneGroup] = []
    for gid, exec_ln, ast_n, bkind, sites in cands:
        if not _is_contained_in_any(sites, (*exact_fn_groups, *retained)):
            sev: HygieneSeverity = "hard" if exec_ln >= gate_ln else "advisory"
            retained.append(CloneGroup(gid, "exact_block", sev, exec_ln, ast_n, 1.0, sites, bkind))
    return retained


def _multiset_intersection(
    a: tuple[tuple[int, int], ...], b: tuple[tuple[int, int], ...]
) -> int:
    ia = ib = inter = 0
    la, lb = len(a), len(b)
    while ia < la and ib < lb:
        ka, ca = a[ia]
        kb, cb = b[ib]
        if ka == kb:
            inter += ca if ca <= cb else cb
            ia += 1
            ib += 1
        elif ka < kb:
            ia += 1
        else:
            ib += 1
    return inter


def _best_window_containment(
    short_fn: _ParsedFunc, long_fn: _ParsedFunc, sim_threshold: float
) -> tuple[float, _SiteOverride] | None:
    """Compute max local multiset containment of short_fn inside long_fn token stream."""
    t_a, t_b = len(short_fn.s_toks), len(long_fn.s_toks)
    if t_a < _SHINGLE_SIZE or t_b < _SHINGLE_SIZE or short_fn.shingle_total <= 0:
        return None
    w_toks = min(t_b, max(t_a, math.ceil(1.25 * t_a)))
    k_wins = max(1, w_toks - _SHINGLE_SIZE + 1)
    step = max(1, t_a // 8)
    long_seq = long_fn.shingle_seq
    n_seq = len(long_seq)
    short_map = dict(short_fn.shingles)
    starts = list(range(0, max(1, n_seq - k_wins + 1), step))
    tail_start = max(0, n_seq - k_wins)
    if starts[-1] != tail_start:
        starts.append(tail_start)

    best_inter = -1
    best_span_w = n_seq + 1
    best_bounds: tuple[int, int] | None = None
    for start in starts:
        end_k = min(n_seq, start + k_wins)
        win_cnt = Counter(long_seq[start:end_k])
        inter_wt = sum(min(c_a, win_cnt[h]) for h, c_a in short_map.items() if h in win_cnt)
        if inter_wt < best_inter:
            continue
        m_min = m_max = -1
        for pos in range(start, end_k):
            if long_seq[pos] in short_map:
                if m_min < 0:
                    m_min = pos
                m_max = pos
        if m_min < 0:
            continue
        span_w = m_max - m_min
        if inter_wt > best_inter or span_w < best_span_w:
            best_inter = inter_wt
            best_span_w = span_w
            best_bounds = (m_min, m_max)

    if best_bounds is None:
        return None
    score = best_inter / short_fn.shingle_total
    if score < sim_threshold:
        return None
    w_spans = long_fn.s_spans[best_bounds[0] : best_bounds[1] + _SHINGLE_SIZE]
    w_line = min(lo for lo, _ in w_spans)
    w_end = max(hi for _, hi in w_spans)
    w_exec = max(1, _count_lines_in_range(long_fn.exec_lines_sorted, w_line, w_end))
    return score, (w_line, w_end, w_exec)


def _site_for_near(fn: _ParsedFunc, override: _SiteOverride | None) -> CloneSite:
    if override is None:
        return CloneSite(
            fn.file_path, fn.module_id, fn.qualname, fn.line, fn.end_line, fn.exec_lines
        )
    w_line, w_end, w_exec = override
    return CloneSite(fn.file_path, fn.module_id, fn.qualname, w_line, w_end, w_exec)


def _prune_in_larger_blocks(
    groups: Sequence[CloneGroup], blocks: Sequence[CloneGroup]
) -> list[CloneGroup]:
    return [
        g
        for g in groups
        if not _is_contained_in_any(g.sites, [b for b in blocks if b.exec_lines > g.exec_lines])
    ]


def _detect_structural_and_near_clones(
    funcs: Sequence[_ParsedFunc],
    exact_fn_groups: Sequence[CloneGroup],
    exact_block_groups: Sequence[CloneGroup],
    exact_fn_to_group: Mapping[str, str],
    config: HygieneConfig,
) -> list[CloneGroup]:
    raw_structural, fn_to_structural = _group_clone_functions(
        funcs,
        min_exec=max(12, config.min_clone_lines),
        min_ast=_MIN_LOOSE_AST_NODES,
        get_hash=lambda f: f.loose_hash,
        kind="structural_function",
        require_strict_diff=True,
        allow_intra_file=False,
    )
    structural_groups = _prune_in_larger_blocks(raw_structural, exact_block_groups)
    enclosing_groups = (*exact_fn_groups, *structural_groups)
    fn_ancestors: dict[str, set[str]] = defaultdict(set)
    fn_host_blocks: dict[str, set[str]] = defaultdict(set)
    for fn in funcs:
        for grp in (*enclosing_groups, *exact_block_groups):
            is_blk = grp.kind == "exact_block"
            if (
                not (is_blk and grp.exec_lines <= fn.exec_lines)
                and any(
                    o.file_path == fn.file_path
                    and (o.symbol != fn.qualname if is_blk else True)
                    and o.line <= fn.line
                    and fn.end_line <= o.end_line
                    for o in grp.sites
                )
            ):
                fn_ancestors[fn.func_key].add(grp.group_id)
            elif is_blk and any(
                o.file_path == fn.file_path and fn.line <= o.line and o.end_line <= fn.end_line
                for o in grp.sites
            ):
                fn_host_blocks[fn.func_key].add(grp.group_id)
    near_cands = [
        fn
        for fn in funcs
        if fn.exec_lines >= config.near_clone_min_lines
        and fn.ast_nodes >= _MIN_NEAR_AST_NODES
        and fn.shingle_total >= _MIN_NEAR_SHINGLES
        and len(fn.shingles) >= 5
    ]
    inverted: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for idx, fn in enumerate(near_cands):
        for sh, cnt in fn.shingles:
            inverted[sh].append((idx, cnt))
    fps = [fn.file_path for fn in near_cands]
    shift = max(1, len(near_cands).bit_length())
    key_mask = (1 << shift) - 1
    pair_counts: dict[int, int] = defaultdict(int)
    capped = [0] * len(near_cands)
    for posting in inverted.values():
        if (plen := len(posting)) > _MAX_SHINGLE_BUCKET:
            for idx, cnt in posting:
                capped[idx] += cnt
        elif plen >= 2:
            for pos in range(plen - 1):
                i, cnt_i = posting[pos]
                fp_i, base = fps[i], i << shift
                for pos2 in range(pos + 1, plen):
                    j, cnt_j = posting[pos2]
                    if fp_i != fps[j]:
                        pair_counts[base | j] += cnt_i if cnt_i <= cnt_j else cnt_j

    sim = config.near_clone_similarity
    adj: dict[int, list[_NearEdge]] = defaultdict(list)
    for pkey in sorted(pair_counts):
        count = pair_counts[pkey]
        i, j = pkey >> shift, pkey & key_mask
        fa, fb = near_cands[i], near_cands[j]
        fk_a, fk_b = fa.func_key, fb.func_key
        anc_a, anc_b = fn_ancestors.get(fk_a, set()), fn_ancestors.get(fk_b, set())
        if (
            ((g := exact_fn_to_group.get(fk_a)) and g == exact_fn_to_group.get(fk_b))
            or ((g := fn_to_structural.get(fk_a)) and g == fn_to_structural.get(fk_b))
            or (anc_a & (anc_b | fn_host_blocks.get(fk_b, set())))
            or (anc_b & fn_host_blocks.get(fk_a, set()))
        ):
            continue
        cap_bound = count + min(capped[i], capped[j])
        n_min, n_max = (fa.ast_nodes, fb.ast_nodes) if fa.ast_nodes <= fb.ast_nodes else (
            fb.ast_nodes,
            fa.ast_nodes,
        )
        if n_min / n_max >= _PEER_AST_RATIO:
            la, lb = fa.shingle_total, fb.shingle_total
            min_t, max_t = (la, lb) if la <= lb else (lb, la)
            upper = min(min_t, cap_bound)
            if min_t / max_t < sim or upper / (la + lb - upper) < sim:
                continue
            inter = _multiset_intersection(fa.shingles, fb.shingles)
            score = inter / (la + lb - inter)
            if score >= sim:
                adj[i].append(_NearEdge(j, score, None, None))
                adj[j].append(_NearEdge(i, score, None, None))
        else:
            short_is_a = fa.ast_nodes <= fb.ast_nodes
            short_fn, long_fn = (fa, fb) if short_is_a else (fb, fa)
            upper = min(short_fn.shingle_total, long_fn.shingle_total, cap_bound)
            if upper / short_fn.shingle_total < sim:
                continue
            global_inter = _multiset_intersection(short_fn.shingles, long_fn.shingles)
            if global_inter / short_fn.shingle_total < sim:
                continue
            win_match = _best_window_containment(short_fn, long_fn, sim)
            if win_match is None:
                continue
            score, long_override = win_match
            ovr_i = None if short_is_a else long_override
            ovr_j = long_override if short_is_a else None
            adj[i].append(_NearEdge(j, score, ovr_j, ovr_i))
            adj[j].append(_NearEdge(i, score, ovr_i, ovr_j))

    visited: set[int] = set()
    near_groups: list[CloneGroup] = []
    while len(visited) < len(adj):
        best_medoid = -1
        best_rank: tuple[int, float, int] = (-1, -1.0, -1)
        for u, edges in adj.items():
            if u in visited:
                continue
            active = [e for e in edges if e.nbr not in visited]
            if not active:
                continue
            rank = (len(active), sum(e.score for e in active), -u)
            if rank > best_rank:
                best_rank = rank
                best_medoid = u
        if best_medoid < 0:
            break
        active_edges = [e for e in adj[best_medoid] if e.nbr not in visited]
        visited.add(best_medoid)
        for e in active_edges:
            visited.add(e.nbr)
        medoid_fn = near_cands[best_medoid]
        medoid_ovrs = [e.self_site for e in active_edges if e.self_site is not None]
        medoid_ovr = (
            max(
                (e for e in active_edges if e.self_site is not None),
                key=lambda e: e.score,
            ).self_site
            if medoid_ovrs
            else None
        )
        member_idxs = [best_medoid, *(e.nbr for e in active_edges)]
        members = [near_cands[idx] for idx in member_idxs]
        if len({m.file_path for m in members}) < 2:
            continue
        sites = _sort_sites(
            [
                _site_for_near(medoid_fn, medoid_ovr),
                *(_site_for_near(near_cands[e.nbr], e.nbr_site) for e in active_edges),
            ]
        )
        if _is_contained_in_any(sites, enclosing_groups):
            continue
        near_groups.append(
            CloneGroup(
                f"near_function:{min(m.loose_hash for m in members)[:16]}",
                "near_function",
                "advisory",
                min(s.exec_lines for s in sites),
                min(m.ast_nodes for m in members),
                round(sum(e.score for e in active_edges) / len(active_edges), 4),
                sites,
            )
        )
    return [*structural_groups, *near_groups]


def analyze_hygiene(
    files: Sequence[DiscoveredFile],
    *,
    config: HygieneConfig,
    base_dir: Path | None = None,
    warnings_sink: list[str] | None = None,
) -> HygieneReport:
    """Analyze Python source files for AST clones and oversized/high-complexity functions."""
    if not config.enabled:
        return HygieneReport()
    all_funcs = [
        fn
        for item in files
        if item.language == "python"
        and item.file_path.suffix == ".py"
        and not (
            is_test_module(str(item.file_path), item.module_id)
            or (n := item.file_path.name) == "conftest.py"
            or n.startswith("test_")
            or n.endswith("_test.py")
            or _matches_hygiene_exclude(item, config.exclude, base_dir)
        )
        for fn in _extract_file_functions(item, config=config, warnings_sink=warnings_sink)
    ]
    suppressions = tuple(
        sorted(
            (sup for fn in all_funcs for sup in fn.hygiene_suppressions),
            key=lambda s: (s.source, s.tag, s.target_id, s.symbol),
        )
    )
    clone_funcs = [
        fn for fn in all_funcs if not any(s.tag == "EXACT_CLONE" for s in fn.hygiene_suppressions)
    ]
    oversized = _classify_oversized(all_funcs, config)
    exact_fn_groups, exact_fn_to_group = _group_clone_functions(
        clone_funcs,
        min_exec=config.min_clone_lines,
        min_ast=_MIN_FUNCTION_AST_NODES,
        get_hash=lambda f: f.strict_hash,
        kind="exact_function",
        gate_lines=config.exact_clone_gate_lines,
        allow_intra_file=config.include_intra_file,
        prune_self_nested=True,
    )
    exact_block_groups = _detect_exact_block_clones(clone_funcs, exact_fn_groups, config)
    pruned_exact_fns = _prune_in_larger_blocks(exact_fn_groups, exact_block_groups)
    near_and_struct = _detect_structural_and_near_clones(
        clone_funcs, pruned_exact_fns, exact_block_groups, exact_fn_to_group, config
    )
    all_clones = tuple(
        sorted(
            (*pruned_exact_fns, *exact_block_groups, *near_and_struct),
            key=lambda g: (0 if g.severity == "hard" else 1, -g.exec_lines, g.kind, g.group_id),
        )
    )
    return HygieneReport(
        compute_hygiene_summary(all_clones, oversized, suppressions),
        all_clones,
        oversized,
        suppressions,
    )
