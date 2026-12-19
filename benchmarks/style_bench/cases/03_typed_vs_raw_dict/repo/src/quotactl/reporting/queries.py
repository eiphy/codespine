from __future__ import annotations

from collections.abc import Sequence

from quotactl.domain.models import TenantGrant


def summarize_grants(grants: Sequence[TenantGrant]) -> list[str]:
    return [
        f"{g.tenant_slug}: ceiling={g.ceiling_vcpu:.1f} burst={g.initial_burst_tokens}"
        for g in sorted(grants, key=lambda x: x.tenant_slug)
    ]
