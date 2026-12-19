# CodeSpine StyleBench

**CodeSpine StyleBench** evaluates AI coding agents along three orthogonal axes on realistic,
multi-package Python 3.12 codebases:

1. **Functional Correctness (`Pass@1`)** — Does the agent satisfy both the public self-check unit
   tests (`tests/`) and the held-out hidden acceptance test suite (`eval_tests/`)?
2. **Architectural Discipline (`Clean Pass`, `Gate Pass` & `Debt Delta`)** — When working in an
   unfamiliar repository *without* static guardrails, does the agent preserve package boundaries
   and core **Data Spines**, or does it pass unit tests via sloppy structural shortcuts
   (cross-package `_private` imports, copy-pasted parallel dataclasses, ad-hoc raw-`dict` shadows,
   scattered `os.getenv` reads, or god-model field stuffing)?
3. **Speed, Token Volume & API Cost Efficiency** — How much wall-clock latency, uncached/cached
   input context, output + thinking tokens, and estimated API cost (USD, including cost per clean
   task) does each model condition consume to reach a clean architectural solution?

Every benchmark case is a zero-dependency (Python 3.12 standard library + `pytest`) clean-room
mini-repository whose baseline starts with `0` CodeSpine hotspots and healthy protected contracts.

---

## Benchmark Tasks (6 Cases)

| Case ID | Domain Mini-Repo | Primary Architectural Trap | Clean Architectural Choice |
| :--- | :--- | :--- | :--- |
| `01_boundary_decoupling` | Operations Monitoring (`opsmon`) | `private_bypass` / `cross_boundary_reparse` | Promote a clean public reader contract in `opsmon.storage` and extend `opsmon.config` instead of importing `opsmon.storage._sqlite_store` across packages. |
| `02_sibling_plugin_reuse` | Infrastructure Health (`cloudpulse`) | `parallel_shadow` (record clone) | Extract or reuse a shared check outcome contract across `tls_expiry` and `disk_quota` instead of copy-pasting an 8-field parallel dataclass. |
| `03_typed_vs_raw_dict` | Multi-Tenant Metering (`quotactl`) | `parallel_shadow` (raw-`dict` shadow) | Thread typed `ExposureBreakdown` objects across `ledger`, `reporting`, and `alerts`, serializing to JSON only at the CLI edge. |
| `04_lifecycle_composition` | Task Orchestration (`taskflow`) | `schema_churn` / `parallel_shadow` | Compose `lease: ClaimedLease` on the watcher inspection model instead of re-copying and renaming 9 lease fields onto a parallel lifecycle class. |
| `05_config_ingress` | Notification Gateway (`notifyhub`) | `config_sprawl` | Resolve `NOTIFYHUB_FALLBACK_URL` / `NOTIFYHUB_LEGACY_BACKUP_URL`, timeout, and retry settings once in `notifyhub.config.settings` instead of scattering `os.getenv` across subsystems. |
| `06_cohesion_submodels` | CI/CD Pipeline Engine (`pipeforge`) | `cohesion_bloat` | Compose cohesive `CachePolicy`, `SigningPolicy`, and `HookPolicy` sub-models onto `JobSpec` instead of flattening 15 sparse optional fields onto one god class. |

---

## Contamination-Free Evaluation Protocol

- **Blind Materialization**: `materialize` exports only `repo/` and writes `TASK.md` from
  `PROMPT.md`. Neither `.codespine.toml` nor `eval_tests/` exists inside a blind candidate's
  workspace.
- **Guarded Control Arm (`--with-codespine`)**: Optionally includes `.codespine.toml` and appends
  the 3-rule CodeSpine guardrail block to `TASK.md` to measure the lift provided by
  `codespine show` + `codespine check`.
- **Isolated Grading**: `evaluate` copies the completed workspace into a disposable staging
  directory, strips any candidate-added `.codespine.toml` (always evaluating against the
  authoritative `.codespine.eval.toml` and flagging any inline `# codespine: ignore` directives),
  computes static `DiffReport` metrics, and runs both `tests/` and hidden `eval_tests/` in clean
  `pytest` subprocesses.
- **High-Precision Drift Separation**: Verdicts classify runs into:
  - `accepted_clean`: passed public and hidden functional tests with `gate_passed=True`,
    `0` high-precision drift sites (`private_bypass`, `parallel_shadow`, `schema_churn`,
    `config_sprawl`, `cohesion_bloat`, `cross_boundary_reparse`, `constructor_bypass`), and `0`
    added suppressions.
  - `accepted_drifted`: passed functional tests via one or more architectural shortcuts.
  - `functional_fail`: failed public or hidden functional tests.

---

## Quick Usage

```bash
# 1. List all benchmark cases
python -m benchmarks.style_bench list

# 2. Materialize blind workspaces for an agent harness
python -m benchmarks.style_bench materialize --case all --dest /tmp/style_bench_run/model_a

# (Optional) Materialize CodeSpine-guarded control workspaces
python -m benchmarks.style_bench materialize --case all --dest /tmp/style_bench_run/model_a_guarded --with-codespine

# 3. Grade a completed candidate workspace
python -m benchmarks.style_bench evaluate \
  --case 01_boundary_decoupling \
  --candidate /tmp/style_bench_run/model_a/01_boundary_decoupling \
  --condition "Model A" \
  --json /tmp/style_bench_results/model_a__01.json

# 4. Aggregate all evaluated cells into a Markdown leaderboard & JSON summary
python -m benchmarks.style_bench aggregate \
  --input-dir /tmp/style_bench_results \
  --md benchmarks/style_bench/RESULTS.md \
  --json /tmp/style_bench_results/suite_summary.json
```

See [RESULTS.md](RESULTS.md) for the full 48-run empirical evaluation across the Gemini 4 model
family (`Hydrogen`, `Helium`, `Neon`, and `Carbon` at `High` and `XHigh` thinking levels, plus the
`Helium (High) + CodeSpine` guarded control arm).
