from __future__ import annotations

from pipeforge.models import JobSpec


def validate_job_identity(spec: JobSpec) -> str:
    if not spec.job_id or not spec.pipeline_name or not spec.image_ref:
        raise ValueError("job_id, pipeline_name, and image_ref are required")
    return f"{spec.pipeline_name}:{spec.job_id}@{spec.image_ref}"
