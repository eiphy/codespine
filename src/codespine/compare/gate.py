"""Gate rule parsing and evaluation for `codespine diff` and `--fail-on`."""

from __future__ import annotations

from collections.abc import Sequence

from codespine.ir.diff import DiffReport

CANONICAL_GATE_RULES: tuple[str, ...] = (
    "new-hotspot",
    "worse-hotspot",
    "new-shadow",
    "new-private-bypass",
    "new-exact-clone",
    "new-oversized-func",
    "debt-increase",
)
RECOMMENDED_GATE_RULES: tuple[str, ...] = (
    "new-hotspot",
    "worse-hotspot",
    "new-shadow",
    "new-private-bypass",
    "new-exact-clone",
    "new-oversized-func",
)
VALID_GATE_TOKENS: frozenset[str] = frozenset((*CANONICAL_GATE_RULES, "recommended", "any"))
_VALID_RULES_DISPLAY = ", ".join((*CANONICAL_GATE_RULES, "recommended", "any"))


class GateRuleError(ValueError):
    """Raised when `--fail-on` contains empty or unknown rule identifiers."""


def parse_fail_on_rules(raw: str | Sequence[str] | None) -> tuple[str, ...]:
    """Parse and validate comma-separated or sequence `--fail-on` rules."""

    if raw is None:
        return ()
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            raise GateRuleError(f"`--fail-on` cannot be empty. Valid rules: {_VALID_RULES_DISPLAY}")
        tokens = [part.strip() for part in stripped.split(",")]
        if any(not tok for tok in tokens):
            raise GateRuleError(
                f"Empty rule token in `--fail-on` value {raw!r}. "
                f"Valid rules: {_VALID_RULES_DISPLAY}"
            )
    else:
        tokens = []
        for item in raw:
            part = item.strip()
            if not part:
                raise GateRuleError(
                    f"Empty rule token in `--fail-on`. Valid rules: {_VALID_RULES_DISPLAY}"
                )
            for sub in part.split(","):
                sub_clean = sub.strip()
                if not sub_clean:
                    raise GateRuleError(
                        f"Empty rule token in `--fail-on` value {item!r}. "
                        f"Valid rules: {_VALID_RULES_DISPLAY}"
                    )
                tokens.append(sub_clean)

    expanded: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token not in VALID_GATE_TOKENS:
            raise GateRuleError(
                f"Unknown `--fail-on` rule {token!r}. Valid rules: {_VALID_RULES_DISPLAY}"
            )
        if token == "any":
            targets = CANONICAL_GATE_RULES
        elif token == "recommended":
            targets = RECOMMENDED_GATE_RULES
        else:
            targets = (token,)
        for rule in targets:
            if rule not in seen:
                seen.add(rule)
                expanded.append(rule)
    return tuple(expanded)


def _rule_triggered(rule: str, report: DiffReport) -> bool:
    if rule == "new-hotspot":
        return any(
            zt.from_zone != "refactor_hotspot" and zt.to_zone == "refactor_hotspot"
            for zt in report.zone_transitions
        ) or any(c.zone == "refactor_hotspot" for c in report.added_concepts)
    if rule == "worse-hotspot":
        return any(
            fd.base_zone == "refactor_hotspot" and fd.delta >= 5.0 for fd in report.friction_deltas
        )
    if rule == "new-shadow":
        return any(site.kind == "parallel_shadow" for site in report.new_friction_sites)
    if rule == "new-private-bypass":
        return any(site.kind == "private_bypass" for site in report.new_friction_sites)
    if rule == "new-exact-clone":
        hd = report.hygiene_diff
        return any(c.severity == "hard" for c in hd.new_clones) or any(
            c.severity == "hard" for c in hd.worsened_clones
        )
    if rule == "new-oversized-func":
        hd = report.hygiene_diff
        return any(f.head_severity == "hard" for f in hd.new_oversized) or any(
            f.head_severity == "hard" for f in hd.worsened_oversized
        )
    if rule == "debt-increase":
        return report.total_debt_delta > 0.0
    raise GateRuleError(f"Unsupported evaluated rule {rule!r}")


def evaluate_gate(
    report: DiffReport,
    fail_on_rules: tuple[str, ...],
) -> tuple[bool, tuple[str, ...]]:
    """Evaluate active gate rules against *report* returning `(gate_passed, failed_rules)`."""

    if not fail_on_rules:
        return True, ()
    failed = tuple(rule for rule in fail_on_rules if _rule_triggered(rule, report))
    return (len(failed) == 0), failed
