from __future__ import annotations

from collections.abc import Sequence

from cloudpulse.checks.tls_expiry import TlsExpiryOutcome

_TIER_ORDER = {"critical": 0, "warning": 1, "ok": 2}


def render_markdown_table(outcomes: Sequence[TlsExpiryOutcome]) -> str:
    ordered = sorted(
        outcomes,
        key=lambda o: (_TIER_ORDER.get(o.severity_tier, 9), o.target_host, o.check_kind),
    )
    lines = [
        "| Kind | Host | Region | Metric | Floor | Headroom | Tier | Hint |",
        "| --- | --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for item in ordered:
        lines.append(
            f"| {item.check_kind} | {item.target_host} | {item.region_code} | "
            f"{item.observed_metric:.2f} | {item.threshold_floor:.2f} | "
            f"{item.remaining_headroom:.2f} | {item.severity_tier} | {item.remediation_hint} |"
        )
    return "\n".join(lines)
