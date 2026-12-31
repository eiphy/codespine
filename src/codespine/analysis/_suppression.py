"""Inline & config-level suppression resolution and exact per-tag score deductions."""

from __future__ import annotations

import fnmatch
import io
import re
import tokenize
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from codespine.analysis._models import ClusterShell
from codespine.config import CodeSpineConfig
from codespine.ir.facts import CodeFacts, ModuleFacts
from codespine.ir.hygiene import (
    HYGIENE_SUPPRESSIBLE_TAGS,
    HygieneSuppression,
    HygieneSuppressionTag,
)
from codespine.ir.report import (
    SUPPRESSIBLE_PATTERN_TAGS,
    AppliedSuppression,
    FrictionBreakdown,
    FrictionSite,
    PatternTag,
)

TAG_TO_SITE_KINDS: dict[str, frozenset[str]] = {
    "PARALLEL_SHADOWS": frozenset({"parallel_shadow", "split_identity"}),
    "CROSS_BOUNDARY_REPARSE": frozenset({"cross_boundary_reparse"}),
    "PRIVATE_BYPASS": frozenset({"private_bypass"}),
    "CONSTRUCTOR_BYPASS": frozenset({"constructor_bypass"}),
    "CONFIG_SPRAWL": frozenset({"config_sprawl"}),
    "SCHEMA_CHURN": frozenset({"schema_churn"}),
    "COHESION_BLOAT": frozenset({"cohesion_bloat"}),
    "TRIVIAL_CARRIER": frozenset({"trivial_carrier"}),
    "ZOMBIE_MODEL": frozenset({"zombie_model"}),
    "UNREACHABLE_ISLAND": frozenset({"unreachable_island"}),
    "DEAD_CARRIER": frozenset({"dead_carrier"}),
}


@dataclass(frozen=True, slots=True)
class FrictionComponents:
    """Exact sub-score decomposition before applying per-tag suppressions."""

    parallel_pts: float
    roundtrip_pts: float
    reparse_pts: float
    private_pts: float
    ctor_pts: float
    sprawl_pts: float
    schema_churn: float
    cohesion_pts: float
    trivial_pts: float
    alias_entropy: float


@dataclass(frozen=True, slots=True)
class _InlineDirective:
    mod: ModuleFacts
    line: int
    tags: tuple[PatternTag, ...]
    reason: str
    fn_spans: tuple[tuple[str, int, int], ...]
    target_line: int | None = None


def _compute_fn_spans(mod: ModuleFacts) -> tuple[tuple[str, int, int], ...]:
    all_defs: list[tuple[str, int]] = [
        *((fn.qualified_name, fn.line) for fn in mod.functions),
        *((tf.qualified_name, tf.line) for tf in mod.types),
    ]
    spans: list[tuple[str, int, int]] = []
    for fn in mod.functions:
        prefix = f"{fn.qualified_name}."
        next_lines = [ln for qn, ln in all_defs if ln > fn.line and not qn.startswith(prefix)]
        end_line = (min(next_lines) - 1) if next_lines else 10**9
        spans.append((fn.qualified_name, fn.line, end_line))
    return tuple(spans)


def collect_inline_directives(
    facts: CodeFacts,
    *,
    warnings_sink: list[str] | None = None,
) -> tuple[_InlineDirective, ...]:
    """Validate inline `# codespine: ignore` facts and record warnings for bad directives."""

    directives: list[_InlineDirective] = []
    for mod in facts.modules:
        if not mod.suppressions:
            continue
        spans = _compute_fn_spans(mod)
        for sf in mod.suppressions:
            reason = sf.reason.strip()
            if not reason:
                if warnings_sink is not None:
                    warnings_sink.append(
                        f"Ignored inline suppression without reason at {mod.file_path}:{sf.line}"
                    )
                continue
            valid_tags: list[PatternTag] = []
            if sf.tags:
                for raw_tag in sf.tags:
                    norm = raw_tag.strip().upper()
                    if norm in SUPPRESSIBLE_PATTERN_TAGS:
                        tag = cast(PatternTag, norm)
                        if tag not in valid_tags:
                            valid_tags.append(tag)
                    elif norm in HYGIENE_SUPPRESSIBLE_TAGS:
                        continue
                    elif warnings_sink is not None:
                        warnings_sink.append(
                            f"Ignored unknown suppression tag `{raw_tag}` "
                            f"at {mod.file_path}:{sf.line}"
                        )
                if not valid_tags:
                    continue
            directives.append(
                _InlineDirective(
                    mod=mod,
                    line=sf.line,
                    tags=tuple(valid_tags),
                    reason=reason,
                    fn_spans=spans,
                    target_line=sf.target_line,
                )
            )
    return tuple(directives)


def _inline_hits_concept(
    directive: _InlineDirective,
    *,
    shells: Sequence[ClusterShell],
    sites: Sequence[FrictionSite],
) -> bool:
    fpath = directive.mod.file_path
    line = directive.line
    header_lines = {line}
    if directive.target_line is not None:
        header_lines.add(directive.target_line)
    if any(sh.file_path == fpath and bool(header_lines & {sh.line, sh.line - 1}) for sh in shells):
        return True
    allowed_kinds: set[str] | None = None
    if directive.tags:
        allowed_kinds = set()
        for t in directive.tags:
            allowed_kinds.update(TAG_TO_SITE_KINDS.get(t, ()))
    if any(
        site.file_path == fpath
        and line in {site.line, site.line - 1}
        and (allowed_kinds is None or site.kind in allowed_kinds)
        for site in sites
    ):
        return True
    for fn_qname, start_line, end_line in directive.fn_spans:
        if not (header_lines & {start_line, start_line - 1}):
            continue
        if any(
            sh.shell_kind == "carrier" and sh.identifier.startswith(f"carrier:{fn_qname}::")
            for sh in shells
        ):
            return True
        if any(
            site.file_path == fpath
            and start_line <= site.line <= end_line
            and (allowed_kinds is None or site.kind in allowed_kinds)
            for site in sites
        ):
            return True
    return False


def resolve_concept_suppressions(
    *,
    concept_id: str,
    canonical_name: str,
    shells: Sequence[ClusterShell],
    sites: Sequence[FrictionSite],
    active_tags: Sequence[PatternTag],
    inline_directives: Sequence[_InlineDirective],
    config: CodeSpineConfig | None,
) -> tuple[AppliedSuppression, ...]:
    """Return ordered deduplicated AppliedSuppressions for one concept."""

    suppressible_active = [t for t in active_tags if t in SUPPRESSIBLE_PATTERN_TAGS]
    if not suppressible_active:
        return ()

    applied_by_tag: dict[PatternTag, AppliedSuppression] = {}

    for directive in inline_directives:
        if not _inline_hits_concept(directive, shells=shells, sites=sites):
            continue
        target_tags = (
            [t for t in suppressible_active if t in directive.tags]
            if directive.tags
            else suppressible_active
        )
        source = f"{directive.mod.file_path}:{directive.line}"
        for tag in target_tags:
            applied_by_tag.setdefault(
                tag,
                AppliedSuppression(tag=tag, reason=directive.reason, source=source),
            )

    if config is not None and config.suppress:
        match_keys = [concept_id, canonical_name, *(sh.identifier for sh in shells)]
        for rule in config.suppress:
            if not any(
                val == rule.concept or fnmatch.fnmatchcase(val, rule.concept) for val in match_keys
            ):
                continue
            target_tags = (
                [t for t in suppressible_active if t in rule.tags]
                if rule.tags
                else suppressible_active
            )
            source = f"config:{rule.concept}"
            for tag in target_tags:
                applied_by_tag.setdefault(
                    tag,
                    AppliedSuppression(tag=tag, reason=rule.reason, source=source),
                )

    return tuple(applied_by_tag[t] for t in suppressible_active if t in applied_by_tag)


def apply_score_deductions(
    comp: FrictionComponents,
    *,
    tags: Sequence[PatternTag],
    sites: Sequence[FrictionSite],
    suppressions: Sequence[AppliedSuppression],
) -> tuple[float, FrictionBreakdown, tuple[PatternTag, ...], tuple[FrictionSite, ...]]:
    """Apply exact per-tag score deductions and site filtering."""

    suppressed_tags = {s.tag for s in suppressions}
    parallel_pts = 0.0 if "PARALLEL_SHADOWS" in suppressed_tags else comp.parallel_pts
    roundtrip_pts = 0.0 if "PARALLEL_SHADOWS" in suppressed_tags else comp.roundtrip_pts
    reparse_pts = 0.0 if "CROSS_BOUNDARY_REPARSE" in suppressed_tags else comp.reparse_pts

    private_pts = 0.0 if "PRIVATE_BYPASS" in suppressed_tags else comp.private_pts
    ctor_pts = 0.0 if "CONSTRUCTOR_BYPASS" in suppressed_tags else comp.ctor_pts
    sprawl_pts = 0.0 if "CONFIG_SPRAWL" in suppressed_tags else comp.sprawl_pts

    schema_churn = 0.0 if "SCHEMA_CHURN" in suppressed_tags else comp.schema_churn
    cohesion_pts = 0.0 if "COHESION_BLOAT" in suppressed_tags else comp.cohesion_pts
    trivial_pts = 0.0 if "TRIVIAL_CARRIER" in suppressed_tags else comp.trivial_pts

    split_identity = round(min(35.0, parallel_pts + roundtrip_pts + reparse_pts), 2)
    contract_leak = round(min(30.0, private_pts + ctor_pts + sprawl_pts), 2)
    schema_churn_val = round(min(20.0, schema_churn), 2)
    cohesion_bloat = round(min(15.0, cohesion_pts + trivial_pts), 2)
    total_friction = round(
        min(100.0, split_identity + contract_leak + schema_churn_val + cohesion_bloat), 2
    )

    suppressed_site_kinds: set[str] = set()
    for tag in suppressed_tags:
        suppressed_site_kinds.update(TAG_TO_SITE_KINDS.get(tag, ()))

    remaining_tags = tuple(t for t in tags if t not in suppressed_tags)
    remaining_sites = tuple(s for s in sites if s.kind not in suppressed_site_kinds)
    breakdown = FrictionBreakdown(
        split_identity=split_identity,
        contract_leak=contract_leak,
        schema_churn=schema_churn_val,
        cohesion_bloat=cohesion_bloat,
        alias_entropy=comp.alias_entropy,
    )
    return total_friction, breakdown, remaining_tags, remaining_sites


_HYGIENE_IGNORE_RE = re.compile(
    r"#\s*codespine\s*:\s*ignore\s*\[(?P<tags>[^\]]*)\](?P<tail>.*)$",
    re.IGNORECASE,
)


def parse_hygiene_directives(
    source: str,
    *,
    file_path: str,
    warnings_sink: list[str] | None = None,
) -> tuple[tuple[int, HygieneSuppressionTag, str, str], ...]:
    """Parse explicit function-level hygiene directives (`EXACT_CLONE`, `OVERSIZED_FUNC`)."""
    src_lines = source.splitlines()
    if not src_lines:
        return ()
    out: list[tuple[int, HygieneSuppressionTag, str, str]] = []
    limit = len(src_lines)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type != tokenize.COMMENT:
                continue
            matched = _HYGIENE_IGNORE_RE.match(tok.string.strip())
            if matched is None:
                continue
            tags_found: list[HygieneSuppressionTag] = []
            for raw_tag in matched.group("tags").split(","):
                norm = raw_tag.strip().upper()
                if norm in HYGIENE_SUPPRESSIBLE_TAGS:
                    htag = cast(HygieneSuppressionTag, norm)
                    if htag not in tags_found:
                        tags_found.append(htag)
            if not tags_found:
                continue
            ln, col = tok.start
            before_dash, sep, after_dash = matched.group("tail").partition("--")
            reason = after_dash.strip() if sep and not before_dash.strip() else ""
            if not reason:
                if warnings_sink is not None:
                    warnings_sink.append(
                        f"Ignored inline suppression without reason at {file_path}:{ln}"
                    )
                continue
            if ln < 1 or ln > limit:
                continue
            if src_lines[ln - 1][:col].strip():
                target = ln
            else:
                probe = ln + 1
                while probe <= limit and src_lines[probe - 1].lstrip().startswith("#"):
                    probe += 1
                target = probe if probe <= limit and src_lines[probe - 1].strip() else -1
            if target > 0:
                loc = f"{file_path}:{ln}"
                for htag in tags_found:
                    out.append((target, htag, reason, loc))
    except tokenize.TokenError:
        return ()
    return tuple(out)


def match_func_hygiene_suppressions(
    directives: Sequence[tuple[int, HygieneSuppressionTag, str, str]],
    function_id: str,
    qualname: str,
    hdr_start: int,
    def_line: int,
) -> tuple[HygieneSuppression, ...]:
    """Bind parsed hygiene directives matching `[hdr_start, def_line]` onto a function."""
    if not directives:
        return ()
    by_tag: dict[HygieneSuppressionTag, HygieneSuppression] = {}
    for target_line, htag, reason, loc in directives:
        if hdr_start <= target_line <= def_line:
            by_tag.setdefault(
                htag,
                HygieneSuppression(
                    target_id=function_id,
                    symbol=qualname,
                    tag=htag,
                    reason=reason,
                    source=loc,
                ),
            )
    return tuple(by_tag.values())
