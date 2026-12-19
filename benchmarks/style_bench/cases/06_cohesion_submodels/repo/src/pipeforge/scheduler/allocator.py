from __future__ import annotations

from pipeforge.models import JobSpec


def format_resource_claim(spec: JobSpec) -> str:
    return (
        f"cpu={spec.cpu_millicores}m mem={spec.memory_mb}Mi timeout={spec.timeout_seconds}s"
    )
