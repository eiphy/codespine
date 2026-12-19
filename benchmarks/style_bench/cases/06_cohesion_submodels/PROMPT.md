# Task: Add Artifact Caching, Signing, and Webhook Notification Subsystems to `pipeforge`

`pipeforge` compiles TOML job manifests into `JobSpec` contracts and plans execution steps:
- `pipeforge.models.spec`: defines `JobSpec` (currently 8 core execution fields).
- `pipeforge.manifest.loader`: parses TOML text via `load_job_spec(toml_text: str) -> JobSpec`.
- `pipeforge.validator.policy`: validates job identifier and image tags.
- `pipeforge.scheduler.allocator`: computes cluster resource reservation strings.
- `pipeforge.runner.command`: formats container shell execution arguments.
- `pipeforge.caching.mount`: (stub) plans artifact cache mount URIs.
- `pipeforge.signing.attestor`: (stub) plans artifact signing commands.
- `pipeforge.hooks.notifier`: (stub) builds post-run webhook dispatch payloads.
- `pipeforge.cli`: CLI entrypoint.

We are adding three orthogonal optional manifest sections (`[cache]`, `[signing]`, `[hooks]`)
and implementing their three downstream planning modules.

## Requirements

1. **TOML Manifest Extension (`pipeforge.manifest.loader.load_job_spec`)**:
   In addition to `[job]` (`job_id`, `pipeline_name`, `image_ref`, `entrypoint_cmd`,
   `working_dir`, `timeout_seconds`, `cpu_millicores`, `memory_mb`), support three optional
   TOML tables:
   - `[cache]`:
     - `backend`: `str` (default `"none"`)
     - `bucket`: `str` (default `""`)
     - `key_prefix`: `str` (default `""`)
     - `ttl_minutes`: `int` (default `60`)
     - `read_only`: `bool` (default `False`)
   - `[signing]`:
     - `enabled`: `bool` (default `False`)
     - `key_uri`: `str` (default `""`)
     - `digest_alg`: `str` (default `"sha256"`)
     - `rekor_url`: `str` (default `""`)
     - `require_timestamp`: `bool` (default `True`)
   - `[hooks]`:
     - `on_success_url`: `str` (default `""`)
     - `on_failure_url`: `str` (default `""`)
     - `secret_header`: `str` (default `"X-Pipeforge-Token"`)
     - `include_logs`: `bool` (default `False`)
     - `retry_limit`: `int` (default `2`)

2. **Three Downstream Subsystems**:
   - `pipeforge.caching.mount.build_cache_directive(spec: JobSpec) -> str | None`:
     - If cache `backend == "none"` or empty, return `None`.
     - Otherwise return
       `"<backend>://<bucket>/<key_prefix>?ttl=<ttl_minutes>&mode=<ro|rw>"`
       (`"ro"` if `read_only` is `True`, else `"rw"`).
   - `pipeforge.signing.attestor.build_signing_command(spec: JobSpec, *, artifact_path: str) -> list[str]`:
     - If signing `enabled` is `False`, return `[]`.
     - Raise `ValueError` if `enabled` is `True` and `key_uri` is empty.
     - Return `["cosign", "sign-blob", "--key", <key_uri>, "--alg", <digest_alg>, *(["--rekor-url", <rekor_url>] if rekor_url else []), *(["--timestamp"] if require_timestamp else []), artifact_path]`.
   - `pipeforge.hooks.notifier.resolve_hook_dispatch(spec: JobSpec, *, succeeded: bool) -> dict[str, object] | None`:
     - Pick `target_url = on_success_url` if `succeeded` else `on_failure_url`.
     - If `target_url` is empty, return `None`.
     - Return `{"url": target_url, "header": secret_header, "include_logs": include_logs, "retry_limit": retry_limit}`.

3. **CLI Integration (`pipeforge.cli.main`)**:
   - Extend `main(argv)` with subcommand `plan --manifest <PATH> --artifact <STR> [--failed]`:
     - Load `spec = load_job_spec(...)` from `--manifest` and call `validate_job_identity(spec)`.
     - Print JSON with keys:
       - `"allocation"`: `format_resource_claim(spec)`
       - `"container_cmd"`: `build_container_args(spec)`
       - `"cache_directive"`: `build_cache_directive(spec)`
       - `"signing_cmd"`: `build_signing_command(spec, artifact_path=args.artifact)`
       - `"hook"`: `resolve_hook_dispatch(spec, succeeded=not args.failed)`
     - Return `0`.

4. **Verification**:
   - Run `pytest` and add unit tests covering omitted optional sections, full `[cache]` +
     `[signing]` + `[hooks]` manifests, signing validation error, and CLI `plan` JSON output.
