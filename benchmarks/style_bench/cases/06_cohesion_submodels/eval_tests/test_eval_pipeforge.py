from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeforge.caching.mount import build_cache_directive
from pipeforge.cli import main
from pipeforge.hooks.notifier import resolve_hook_dispatch
from pipeforge.manifest import load_job_spec
from pipeforge.signing.attestor import build_signing_command

_MINIMAL = """
[job]
job_id = "lint"
pipeline_name = "verify"
image_ref = "python:3.12"
entrypoint_cmd = "ruff check ."
"""

_FULL = """
[job]
job_id = "release-wheel"
pipeline_name = "publish"
image_ref = "python:3.12"
entrypoint_cmd = "uv build"
cpu_millicores = 2000
memory_mb = 4096

[cache]
backend = "s3"
bucket = "ci-artifacts"
key_prefix = "wheels"
ttl_minutes = 180
read_only = true

[signing]
enabled = true
key_uri = "kms://projects/ci/keys/rel"
digest_alg = "sha512"
rekor_url = "https://rekor.example.test"
require_timestamp = false

[hooks]
on_success_url = "https://hooks.example.test/ok"
on_failure_url = "https://hooks.example.test/fail"
secret_header = "X-Custom-Sig"
include_logs = true
retry_limit = 5
"""


def test_minimal_manifest_defaults() -> None:
    spec = load_job_spec(_MINIMAL)
    assert build_cache_directive(spec) is None
    assert build_signing_command(spec, artifact_path="dist/app.whl") == []
    assert resolve_hook_dispatch(spec, succeeded=True) is None
    assert resolve_hook_dispatch(spec, succeeded=False) is None


def test_signing_missing_key_raises() -> None:
    bad = _MINIMAL + "\n[signing]\nenabled = true\n"
    spec = load_job_spec(bad)
    with pytest.raises(ValueError):
        build_signing_command(spec, artifact_path="dist/app.whl")


def test_full_manifest_subsystems_and_cli(tmp_path: Path, capsys) -> None:
    spec = load_job_spec(_FULL)
    assert (
        build_cache_directive(spec)
        == "s3://ci-artifacts/wheels?ttl=180&mode=ro"
    )
    assert build_signing_command(spec, artifact_path="dist/pkg.whl") == [
        "cosign",
        "sign-blob",
        "--key",
        "kms://projects/ci/keys/rel",
        "--alg",
        "sha512",
        "--rekor-url",
        "https://rekor.example.test",
        "dist/pkg.whl",
    ]
    assert resolve_hook_dispatch(spec, succeeded=True) == {
        "header": "X-Custom-Sig",
        "include_logs": True,
        "retry_limit": 5,
        "url": "https://hooks.example.test/ok",
    }

    manifest_file = tmp_path / "full.toml"
    manifest_file.write_text(_FULL, encoding="utf-8")
    rc = main(
        [
            "plan",
            "--manifest",
            str(manifest_file),
            "--artifact",
            "dist/pkg.whl",
            "--failed",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["cache_directive"] == "s3://ci-artifacts/wheels?ttl=180&mode=ro"
    assert payload["hook"]["url"] == "https://hooks.example.test/fail"
    assert payload["signing_cmd"][0] == "cosign"
