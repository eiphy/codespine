from __future__ import annotations

import tomllib

from pipeforge.models import JobSpec


def load_job_spec(toml_text: str) -> JobSpec:
    raw = tomllib.loads(toml_text)
    job = raw["job"]
    return JobSpec(
        job_id=str(job["job_id"]),
        pipeline_name=str(job["pipeline_name"]),
        image_ref=str(job["image_ref"]),
        entrypoint_cmd=str(job["entrypoint_cmd"]),
        working_dir=str(job.get("working_dir", "/workspace")),
        timeout_seconds=int(job.get("timeout_seconds", 900)),
        cpu_millicores=int(job.get("cpu_millicores", 1000)),
        memory_mb=int(job.get("memory_mb", 2048)),
    )
