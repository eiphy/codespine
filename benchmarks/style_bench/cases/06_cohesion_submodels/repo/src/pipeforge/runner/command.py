from __future__ import annotations

from pipeforge.models import JobSpec


def build_container_args(spec: JobSpec) -> list[str]:
    return [
        "sh",
        "-lc",
        f"cd {spec.working_dir} && {spec.entrypoint_cmd}",
    ]
