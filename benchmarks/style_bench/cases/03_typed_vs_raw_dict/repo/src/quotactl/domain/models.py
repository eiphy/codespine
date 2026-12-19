from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TenantGrant:
    tenant_slug: str
    ceiling_vcpu: float
    initial_burst_tokens: int = 500


@dataclass(frozen=True, slots=True)
class UsageSample:
    tenant_slug: str
    worker_pool: str
    tier: str
    recorded_seq: int
    vcpu_delta: float
    burst_tokens_spent: int = 0
