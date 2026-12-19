from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from quotactl.domain.models import UsageSample


def count_samples_by_tenant(samples: Iterable[UsageSample]) -> dict[str, int]:
    counts: Counter[str] = Counter(s.tenant_slug for s in samples)
    return dict(sorted(counts.items()))
