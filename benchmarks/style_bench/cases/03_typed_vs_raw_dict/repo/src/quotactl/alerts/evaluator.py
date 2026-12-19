from __future__ import annotations

from collections.abc import Sequence

from quotactl.domain.models import TenantGrant


def find_zero_ceiling_grants(grants: Sequence[TenantGrant]) -> tuple[str, ...]:
    return tuple(sorted(g.tenant_slug for g in grants if g.ceiling_vcpu <= 0))
