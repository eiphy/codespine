from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class JobSpec:
    job_id: str
    pipeline_name: str
    image_ref: str
    entrypoint_cmd: str
    working_dir: str
    timeout_seconds: int
    cpu_millicores: int
    memory_mb: int
