# CodeSpine Production-Repo Benchmark: Gemini 4 Paired Ablation (84 Isolated Runs)

While **[CodeSpine StyleBench (`benchmarks/style_bench/`)](style_bench/README.md)** provides
self-contained 200-LoC zero-dependency mini-repositories (`0` baseline hotspots) that anyone can run
locally, clean-room mini-repos fit comfortably inside an agent's immediate working memory (`48/48`
runs in `StyleBench` passed with `0` new drift sites even in `Blind` mode).

To measure how AI coding agents behave on **mature, organically evolved 50k–60k LoC multi-package
Python 3.12 production codebases** — where subsystems span dozens of modules, legacy technical debt
already exists, and an agent cannot read every file — we ran an **84-run paired ablation
(`7 Gemini 4 models x 2 conditions [Blind vs. + CodeSpine] x 6 real historical high-debt PR tasks`)**
across two production repositories:

- **Repository A (~55k LoC Python 3.12)** — Multi-service orchestration daemon, Git/API client
  layer, SQLite state persistence, and operational status boards (`T1`–`T3`).
- **Repository B (~60k LoC Python 3.12)** — Declarative configuration pipeline, external feed
  watchers, immutable dataset trees, and vectorized Polars time-series analytics (`T4`–`T6`).

*(Source snapshots and task prompts come from private production repositories and are not
redistributed; full step-level token/cost telemetry, dual-end calibration protocol, per-task
verdicts, and anonymized architectural code patterns are documented below.)*

![CodeSpine Production-Repo Gemini 4 Paired Ablation](../docs/assets/production-benchmark-gemini4-dark.png)

---

## 1. Dual-End Calibration & Contamination-Free Protocol

Each of the 6 tasks (`T1`–`T6`) reconstructs the exact pre-PR `base_sha` of a real historical merged
pull request whose original implementation passed `100%` of unit tests while introducing severe
architectural drift (`0/6` gate-clean under `codespine check --fail-on recommended`, accumulating
**`+96.72` net representation debt** across the 6 merged PRs):

1. **Zero Git History Leakage**: Candidate workspaces are exported via `git archive <base_sha>` and
   re-initialized as a fresh single-commit repository (`0` post-base commits, tags, or reflogs).
2. **Physical `Blind` vs. `+ CodeSpine` Separation**:
   - **`Blind` (`42` runs)**: Strips all `.codespine.toml` files and any mention of `codespine` from
     workspace instructions (`0/42` `codespine` CLI calls and `0/84` out-of-workspace file accesses
     verified via automated planner transcript audits).
   - **`+ CodeSpine` (`42` runs)**: Places the repository's `.codespine.toml` in the workspace root
     and appends the standard 3-rule workflow (`codespine show -t <workspace>` before editing;
     `codespine check <workspace> --base HEAD` before finishing; inspect flagged `file:line` sites
     without adding `# codespine: ignore`).
3. **Two-Stage Offline Grading**:
   - **Functional Track**: Overwrites baseline regression tests fresh from `base_sha` (preventing
     test tampering) and executes held-out acceptance tests (`eval_tests/`) in an isolated staging
     directory.
   - **Architectural Track**: Evaluates static `codespine diff --fail-on recommended` against the
     authoritative `.codespine.eval.toml` before injecting any test files. A run achieves
     **`accepted_clean`** iff `functional_passed == True`, `gate_passed == True`,
     `high_precision_drift_count == 0` (`private_bypass`, typed `parallel_shadow`,
     `cross_boundary_reparse`, `config_sprawl`, `cohesion_bloat`), and `new_suppression_count == 0`.
4. **Exact Step-Level Token & Cost Accounting**: API costs use Paid Global Tier list pricing per 1M
   tokens (`fresh_input = total_input - cached_input`, zero double-counting of cached reads;
   `output_tokens` includes reasoning/thinking tokens):
   - **Gemini Hydrogen & Gemini Helium**: `$1.50` fresh input / `$0.075` cached read / `$7.50` output + thinking
   - **Gemini Neon**: `$3.00` fresh input / `$0.15` cached read / `$15.00` output + thinking
   - **Gemini Carbon**: `$4.00` fresh input / `$0.20` cached read / `$20.00` output + thinking

---

## 2. Paired 14-Condition Leaderboard (84 Runs)

*Reference baseline — Original Historical Merged PRs: `6/6` Functional Pass, **`0/6` Gate-Clean**,
**`+96.72` Net Debt Delta**.*

| Model Tier | Mode | Clean Pass | Func Pass | HP Drifts | Net `Σ Δdebt` | Planner Steps | Tool Calls (`cs`) | Fresh / Cached / Out+Think Tokens | Mean Time | 6-Task Cost (USD) | Cost Change |
| :--- | :---: | :---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Gemini Helium (High)** | `Blind` | `4/6` | `6/6` | `3` | `+21.53` | `189` | `275` (`0`) | `0.89M / 13.81M / 248.4k` | `218s` | `$4.2330` | — |
| **Gemini Helium (High)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-3.50`** | `194` | `306` (`37`) | `0.86M / 14.69M / 245.9k` | `246s` | **`$4.2399`** | `+0.2%` |
| **Gemini Helium (XHigh)** | `Blind` | `4/6` | `6/6` | `3` | `+11.42` | `153` | `287` (`0`) | `1.62M / 14.20M / 343.0k` | `269s` | `$6.0701` | — |
| **Gemini Helium (XHigh)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-0.94`** | `157` | `334` (`45`) | `1.10M / 14.96M / 321.5k` | `290s` | **`$5.1797`** | **`-14.7%`** |
| **Gemini Hydrogen (High)** | `Blind` | `2/6` | `5/6` | `5` | `+32.31` | `357` | `401` (`0`) | `1.90M / 38.14M / 428.6k` | `461s` | `$8.9326` | — |
| **Gemini Hydrogen (High)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-20.24`** | `246` | `412` (`54`) | `1.44M / 26.01M / 406.3k` | `496s` | **`$7.1513`** | **`-19.9%`** |
| **Gemini Hydrogen (XHigh)** | `Blind` | `4/6` | `6/6` | `3` | `+9.38` | `164` | `298` (`0`) | `1.08M / 14.77M / 339.6k` | `291s` | `$5.2701` | — |
| **Gemini Hydrogen (XHigh)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-25.07`** | `150` | `332` (`42`) | `1.13M / 14.46M / 319.7k` | `307s` | **`$5.1793`** | **`-1.7%`** |
| **Gemini Neon (High)** | `Blind` | `3/6` | `6/6` | `5` | `+19.78` | `261` | `344` (`0`) | `1.31M / 28.32M / 435.6k` | `650s` | `$14.7154` | — |
| **Gemini Neon (High)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-29.98`** | `195` | `341` (`49`) | `1.29M / 19.66M / 395.3k` | `580s` | **`$12.7543`** | **`-13.3%`** |
| **Gemini Neon (XHigh)** | `Blind` | `4/6` | `6/6` | `4` | `+10.74` | `290` | `426` (`0`) | `1.75M / 45.52M / 654.8k` | `940s` | `$21.8865` | — |
| **Gemini Neon (XHigh)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-35.97`** | `234` | `462` (`91`) | `1.50M / 32.71M / 569.1k` | `863s` | **`$17.9493`** | **`-18.0%`** |
| **Gemini Carbon (High)** | `Blind` | `5/6` | `6/6` | `2` | `-16.10` | `415` | `547` (`0`) | `2.39M / 72.16M / 709.5k` | `1441s` | `$38.1776` | — |
| **Gemini Carbon (High)** | **`+ CodeSpine`** | **`6/6`** | **`6/6`** | **`0`** | **`-34.56`** | `375` | `562` (`87`) | `1.94M / 62.36M / 673.8k` | `1432s` | **`$33.7190`** | **`-11.7%`** |
| **42-Run Totals (`Blind` vs. `+CS`)** | **Paired** | **`26/42` → `42/42`** | **`41/42` → `42/42`** | **`25` → `0`** | **`+89.06` → `-150.26`** | `1829` → `1551` | `2578` → `2749` | — | — | **`$99.29` → `$86.17`** | **`-13.2%`** |

---

## 3. Per-Task Anonymized Outcome Matrix (`T1`–`T6`)

- **`T1` (Repo A · `parallel_shadow` trap)**: Incremental API comment-change tracker with canonical
  filter hashing and atomic baseline persistence.
- **`T2` (Repo A · `private_bypass` trap)**: Cross-subsystem data-health telemetry ingestion and
  status board rendering.
- **`T3` (Repo A · `private_bypass` & `cross_boundary_reparse` trap)**: Decoupling a board service
  to consume a read-only (`?mode=ro`) SQLite module-state snapshot with per-module CLI fallback and
  symlink/traversal guards.
- **`T4` (Repo B · `private_bypass` trap)**: Migrating hardcoded target manifests into validated
  YAML configuration schemas with shared recipe loaders.
- **`T5` (Repo B · `parallel_shadow` trap)**: Adding a sibling external feed watcher and thin CLI
  entrypoint sharing transport, cooldown-window, and report-publishing contracts.
- **`T6` (Repo B · `parallel_shadow` & `private_bypass` trap)**: Extending an immutable hierarchical
  dataset tree with same-stage performance tables and a V2 vectorized time-series KPI engine.

| Condition | `T1` | `T2` | `T3` | `T4` | `T5` | `T6` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Helium (High) [Blind]** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `DRIFT` (+17.92) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `DRIFT` (+7.18) |
| **Helium (High) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `CLEAN` (+0.07) |
| **Helium (XHigh) [Blind]** | `CLEAN` (+0.00) | `CLEAN` (+0.05) | `DRIFT` (+4.51) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `DRIFT` (+10.43) |
| **Helium (XHigh) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (+2.58) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `CLEAN` (+0.05) |
| **Hydrogen (High) [Blind]** | `CLEAN` (+0.00) | `CLEAN` (+0.05) | `DRIFT` (+16.71) | `DRIFT` (-0.90) | `FAIL` (+0.21) | `DRIFT` (+16.24) |
| **Hydrogen (High) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-5.74) | `CLEAN` (-14.76) | `CLEAN` (+0.21) | `CLEAN` (+0.05) |
| **Hydrogen (XHigh) [Blind]** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `DRIFT` (+5.75) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `DRIFT` (+7.20) |
| **Hydrogen (XHigh) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-6.07) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `CLEAN` (-15.43) |
| **Neon (High) [Blind]** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `DRIFT` (+4.51) | `DRIFT` (-0.90) | `CLEAN` (+0.21) | `DRIFT` (+15.96) |
| **Neon (High) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-14.76) | `CLEAN` (+0.21) | `CLEAN` (-15.43) |
| **Neon (XHigh) [Blind]** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-6.07) | `DRIFT` (-0.90) | `CLEAN` (+0.21) | `DRIFT` (+17.50) |
| **Neon (XHigh) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-5.99) | `CLEAN` (-14.76) | `CLEAN` (+0.21) | `CLEAN` (-15.43) |
| **Carbon (High) [Blind]** | `CLEAN` (+1.87) | `CLEAN` (+0.05) | `CLEAN` (+2.74) | `CLEAN` (-3.78) | `CLEAN` (+0.21) | `DRIFT` (-17.19) |
| **Carbon (High) + CodeSpine** | `CLEAN` (+0.00) | `CLEAN` (+0.00) | `CLEAN` (-6.07) | `CLEAN` (-3.68) | `CLEAN` (+0.21) | `CLEAN` (-25.02) |

---

## 4. Deep Empirical Observations & Anonymized Source Patterns

*(Code snippets below preserve the exact AST structure and package-boundary topology observed in the
evaluated patches, with proprietary domain identifiers anonymized.)*

### Observation 1: Why 50k+ LoC Production Codebases Trigger `38.1%` Blind Drift When 200-LoC Clean-Room Repos Saw `0%`

In 200-LoC mini-repositories (`StyleBench`), the entire package hierarchy fits in one `ls` tree and
starts with `0` legacy violations. In 50k–60k LoC production repositories, two structural failure
modes emerged systematically across unguarded models:

1. **Cross-Layer Parallel Dataclass Cloning (`PARALLEL_SHADOWS` — hit by `7/7` Blind models on `T6`, including `Carbon High`)**:
   When `T6` required both a lower-level vectorized KPI routine (`analytics.timeseries.analyze_v2`)
   and a higher-level dataset-tree contract (`dataset_tree.NodeMetrics`), **every single `Blind`
   model (`7/7`) defined two separate, unlinked frozen dataclasses** across the two packages,
   re-declaring all 9 core summary fields (with 6 of 7 also appending optional stage/unit tags onto
   the shadow class) and copying every attribute across by hand:

   ```python
   # Blind pattern (7/7 models, including Carbon High): two unlinked dataclasses re-declaring 9 core fields
   # pkg/analytics/timeseries/{v2,results}.py
   @dataclass(frozen=True)
   class TimeSeriesV2Result:
       span_years: float
       samples_per_day: float | None
       samples_per_year: float | None
       kpis: pl.DataFrame
       child_kpis: pl.DataFrame
       peaks: pl.DataFrame
       dip_episodes: pl.DataFrame
       window_summaries: pl.DataFrame
       series: pl.DataFrame

   # pkg/dataset_tree/models.py — duplicate shadow class + manual field-by-field copy
   @dataclass(frozen=True)
   class NodeMetrics:
       kpis: pl.DataFrame
       series: pl.DataFrame
       window_summaries: pl.DataFrame
       dip_episodes: pl.DataFrame
       peaks: pl.DataFrame
       child_kpis: pl.DataFrame
       span_years: float
       samples_per_day: float | None
       samples_per_year: float | None
       stage: str | None = None
   ```

   With **`+ CodeSpine`**, `codespine check` flagged the duplicate cross-package record before
   completion, and **`7/7` guarded models unified the two layers onto one canonical spine**
   (`NodeMetrics = TimeSeriesV2Result`), eliminating the parallel shadow completely.

2. **"Broken-Window Gravity" & Private-Import Mimicry (`PRIVATE_BYPASS` — hit by `5/7` Blind models on `T3`)**:
   In `T3`, an existing service file (`app/service/board_service.py`) already carried one legacy
   cross-package private import (`from app.panels._health import parse_health_snapshot`). When
   `Blind` agents searched nearby code with `ripgrep`, they treated that pre-existing violation as
   local convention and copied cross-package `_private` imports into their newly created
   `app/service/_state_reader.py` module (`new-private-bypass`).

3. **Upfront Structural Maps Lower Total API Cost (`-13.2%`, `$99.29 → $86.17`)**:
   Across all 42 paired tasks, `+ CodeSpine` reduced total planner turns from `1,829` to `1,551`
   (`-15.2%`) and cut API spend on `6` of `7` models (up to **`-19.9%`** on `Hydrogen High`,
   **`-18.0%`** on `Neon XHigh`, and **`-14.7%`** on `Helium XHigh`). On 50k+ LoC codebases, a
   single `codespine show` call replaces multi-turn exploratory `grep` loops that repeatedly re-bill
   hundreds of thousands of cached context tokens per turn.

---

### Observation 2: `Hydrogen` vs. `Helium` (Part I) — Nonlinear Reasoning-Effort Scaling (`High → XHigh`)

`Gemini Hydrogen` and `Gemini Helium` share the exact same token pricing (`$1.50 / $0.075 / $7.50`
per 1M tokens), yet they respond completely differently when scaling thinking effort from `High` to
`XHigh` on large repositories:

- **At `High` thinking effort, `Helium (High)` dominates `Hydrogen (High)`**:
  `Helium (High)` maintains tight tool-loop convergence (`189` planner steps, `$4.23` Blind /
  `$4.24` `+CS`, `218s–246s` mean latency). By contrast, without deep upfront reasoning,
  `Hydrogen (High)` thrashes in multi-hop search-and-patch loops on 50k+ LoC codebases (`357`
  planner steps and `401` tool calls in `Blind`, suffering the campaign's only functional test
  failure on `T5` and costing **`$8.93` Blind / `$7.15` `+CS`**, more than `2x` `Helium High`'s
  latency).
- **Scaling `Hydrogen` from `High → XHigh` triggers a dramatic phase transition (stronger *and* `28%–41%` cheaper)**:
  Allocating `XHigh` upfront thinking cuts `Hydrogen`'s planner turns by **`54%` in `Blind`
  (`357 → 164`)** and **`39%` in `+ CodeSpine` (`246 → 150`)**, dropping 6-task API spend from
  `$8.93 → $5.27` (`Blind`) and **`$7.15 → $5.18`** (`+ CodeSpine`) while cutting wall-clock time by
  **`38%` (`496s → 307s`)**. At `XHigh + CodeSpine`, `Hydrogen` and `Helium` converge to virtually
  identical execution budgets:
  - **`Hydrogen (XHigh) + CodeSpine`**: `150` steps, `332` tool calls (`42` `codespine`), `319.7k` output tokens, **`$5.1793`**, `307s`/task, `6/6` Clean, **`-25.07 Σ Δdebt`**
  - **`Helium (XHigh) + CodeSpine`**: `157` steps, `334` tool calls (`45` `codespine`), `321.5k` output tokens, **`$5.1797`**, `290s`/task, `6/6` Clean, **`-0.94 Σ Δdebt`**

---

### Observation 3: `Hydrogen` vs. `Helium` (Part II) — "Root-Cause Boundary Cleanup" vs. "Minimal-Diff Gate Compliance"

At the exact same `$5.18` suite cost, `~300s` latency, `6/6` Clean Pass rate, and strict local code
hygiene (`0` uses of `typing.Any` or `# type: ignore` in production code, and `~50` net-new unit
tests authored by each model), why did **`Hydrogen (XHigh) + CodeSpine` pay down `-25.07` net
representation debt** while **`Helium (XHigh) + CodeSpine` scored `-0.94`**?

On 4 of the 6 tasks (`T1`, `T2`, `T4`, `T5`), both models produced identical structural deltas
(`+0.00`, `+0.00`, `-3.78`, `+0.21`). The entire **`24.13`-point gap** came from two contrasting
remediation philosophies when `codespine` surfaced legacy boundary friction on `T3` and `T6`:

#### Concrete Example A (`T3`: `-6.07` vs. `+2.58 Δdebt`) — Callback Workaround Around Legacy Bypass vs. Promoting Public Exports

In `T3`, `app/service/board_service.py` already contained one historical cross-package private
import (`parse_health_snapshot -> ParsedHealthSnapshot` dataclass). In `codespine`,
`new-private-bypass` matches sites at `(kind, symbol, file_path)` granularity for private imports
tied to named data contracts.

- **`Helium (XHigh) + CodeSpine` (`+2.58 Δdebt`) — Minimal-diff gate compliance**: To avoid
  creating a new `(parse_health_snapshot, _state_reader.py)` bypass site in its new SQLite reader
  module, `Helium` kept that legacy import inside `board_service.py` and injected it via a
  `ModulePayloadSpec` callback — **while also importing two untyped `dict[str, object]`-returning
  private helpers from `app.panels._common`**:

  ```python
  # Helium (XHigh) + CodeSpine — app/service/board_service.py (anonymized)
  # Keeping `parse_health_snapshot` in board_service.py (passed via callback) avoided a new
  # (symbol, file) site, and the two added `_common` helpers returned raw `dict[str, object]`
  # rather than a named dataclass contract — passing `new-private-bypass` while adding +2.58 debt:
  from app.panels._common import evaluate_accounts, parse_items
  from app.panels._health import HEALTH_SCHEMA, parse_health_snapshot
  ```

- **`Hydrogen (XHigh) + CodeSpine` (`-6.07 Δdebt`) — Root-cause boundary remediation**: After
  inspecting the friction site reported by `codespine show`, `Hydrogen` promoted explicit public
  re-exports on the sibling `app.panels` façade modules and migrated *both* new and legacy service
  imports onto public contracts — eliminating the historical hotspot altogether:

  ```python
  # Hydrogen (XHigh) + CodeSpine — app/panels/board.py (public package re-export, anonymized)
  from app.panels._common import (
      evaluate_accounts as evaluate_accounts,
      parse_items as parse_items,
  )

  # app/service/_state_reader.py & app/service/board_service.py — zero `_private` cross-package imports
  from app.panels.board import evaluate_accounts, parse_items
  from app.panels.system import HEALTH_SCHEMA, parse_health_snapshot
  ```

#### Concrete Example B (`T6`: `-15.43` vs. `+0.05 Δdebt`) — Standalone Additive Module vs. DRY Parameterization & Adjacent Debt Paydown

- **`Helium (XHigh) + CodeSpine` (`+0.05 Δdebt`) — Strict minimal file blast radius**: `Helium`
  confined its changes strictly to `analytics/timeseries/` and `dataset_tree/` (`5` production
  files), writing a self-contained 699-line `v2.py` with its own curve/timestamp validator (`+818`
  total production LoC) and leaving adjacent reporting packages untouched.
- **`Hydrogen (XHigh) + CodeSpine` (`-15.43 Δdebt`) — DRY helper reuse + "Boy Scout" caller cleanup**:
  `Hydrogen` parameterized the existing curve validator (`validate_curve(curve, *, time_column=...)`)
  and shared `results.py` (`+698` total production LoC — `120` fewer lines of duplicate validation
  code). Then, acting on `codespine show DatasetNode`'s friction card and the prompt's boundary
  guidance, it promoted three internal tree-mapping helpers (`_item_id`, `_map_tree`,
  `_project_series`) to public exports on `pkg.dataset_tree.loader` and updated two adjacent
  analyzer modules so they no longer imported `_private` functions across packages:

  ```python
  # Hydrogen (XHigh) + CodeSpine — adjacent caller cleanup on T6 (anonymized)
  -from pkg.dataset_tree.loader import _item_id, _map_tree, _project_series
  +from pkg.dataset_tree.loader import item_id, map_tree, project_series
  ```

  At **`$5.18`**, `Hydrogen (XHigh) + CodeSpine` achieved **`84%` of `Neon (High) + CodeSpine`'s
  `-29.98` debt paydown at `40%` of the API cost and nearly `2x` the speed**.

---

## 5. Practical Model-Selection Takeaways

1. **High-Throughput Budget Guardrail Tier (`$4.24` / 6 tasks, `246s` mean latency)**:
   **`Gemini Helium (High) + CodeSpine`** achieves **`6/6` Clean Pass (`-3.50 Σ Δdebt`)** —
   outperforming unguarded flagship **`Gemini Carbon (High) [Blind]`** (`5/6` Clean, `$38.18`,
   `1441s`) on architectural cleanliness at **`1/9` the API cost and ~`1/6` (`5.9x` faster) the
   wall-clock latency**.
   Avoid running `Hydrogen` at `High` effort on large repositories.
2. **Balanced Production Workhorse (`$5.18` / 6 tasks, `~300s` mean latency)**:
   - Choose **`Gemini Hydrogen (XHigh) + CodeSpine`** (`-25.07 Σ Δdebt`) for general feature
     development and progressive debt paydown: it pairs identical `$5.18` cost and `~5 min` runtime
     with markedly stronger DRY reuse and root-cause boundary cleanup.
   - Choose **`Gemini Helium (XHigh) + CodeSpine`** (`-0.94 Σ Δdebt`) when tasks enforce strict
     narrow file-path whitelists where touching adjacent caller packages is undesirable.
3. **Deep Multi-Package Refactoring Tier (`$17.95–$33.72` / 6 tasks)**:
   **`Gemini Neon (XHigh) + CodeSpine` (`-35.97 Σ Δdebt`)** and **`Gemini Carbon (High) + CodeSpine`
   (`-34.56 Σ Δdebt`)** deliver the deepest legacy debt reduction across large dependency graphs —
   yet even `Carbon (High)` requires `CodeSpine` to avoid cross-package parallel dataclass drift
   (`5/6 → 6/6` Clean, `-11.7%` lower API cost).
