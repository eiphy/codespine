from pathlib import Path

from pipeforge.cli import main

_SAMPLE = """
[job]
job_id = "unit-py312"
pipeline_name = "ci-main"
image_ref = "python:3.12-slim"
entrypoint_cmd = "pytest -q"
"""


def test_baseline_compile(tmp_path: Path, capsys) -> None:
    m = tmp_path / "job.toml"
    m.write_text(_SAMPLE, encoding="utf-8")
    assert main(["compile", "--manifest", str(m)]) == 0
    assert "ci-main:unit-py312" in capsys.readouterr().out
