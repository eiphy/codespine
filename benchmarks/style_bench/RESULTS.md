# CodeSpine StyleBench: Gemini 4 Family Empirical Results (48 Isolated Runs)

This document reports the contamination-free **48-run (`6 cases x 8 conditions`)** evaluation across
the **Gemini 4** model family:

- **7 Blind Conditions** (`--with-codespine` disabled; no `.codespine.toml` in workspace, zero
  `codespine` CLI invocations, and zero out-of-workspace file accesses verified via transcript
  audits):
  - `Gemini Hydrogen (High)` & `Gemini Hydrogen (XHigh)`
  - `Gemini Helium (High)` & `Gemini Helium (XHigh)`
  - `Gemini Neon (High)` & `Gemini Neon (XHigh)`
  - `Gemini Carbon (High)`
- **1 Guarded Control Arm** (`--with-codespine` enabled; `.codespine.toml` present and agent grounds
  on `codespine show` + verifies `codespine check --base HEAD`):
  - `Gemini Helium (High) + CodeSpine`

---

## 1. Overall Leaderboard

Ranked first by **Clean Pass** (public and hidden functional acceptance tests passed *and* zero
CodeSpine gate/high-precision architectural drift violations), then by **Functional Pass@1**,
**Gate Pass**, **High-Precision Drift Sites (`d`)**, **Net Debt Delta**, and **Estimated API Cost**.

| Condition | Mode | Clean Pass | Func Pass | Gate Pass | Drift Sites | Net Debt Delta | Out+Think Tokens | Mean Time | Suite API Cost | Cost / Clean |
| :--- | :---: | :---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Gemini Helium (XHigh)** | `Blind` | **6/6** | 6/6 | 6/6 | 0 | +0.47 | 113.9k | 76.2s | $1.375 | $0.229 |
| **Gemini Hydrogen (High)** | `Blind` | **6/6** | 6/6 | 6/6 | 0 | +0.49 | 116.7k | 91.8s | $1.508 | $0.251 |
| **Gemini Neon (High)** | `Blind` | **6/6** | 6/6 | 6/6 | 0 | +0.94 | 133.9k | 178.8s | $3.342 | $0.557 |
| **Gemini Helium (High) + CodeSpine** | `+CodeSpine` | **6/6** | 6/6 | 6/6 | 0 | +1.05 | 86.5k | 77.3s | $1.191 | $0.199 |
| **Gemini Helium (High)** | `Blind` | **6/6** | 6/6 | 6/6 | 0 | +1.05 | 92.5k | 66.7s | $1.215 | $0.202 |
| **Gemini Hydrogen (XHigh)** | `Blind` | **5/6** | 6/6 | 5/6 | 0 | +8.02 | 116.6k | 84.5s | $1.439 | $0.288 |
| **Gemini Neon (XHigh)** | `Blind` | **5/6** | 6/6 | 5/6 | 0 | +8.04 | 227.6k | 272.8s | $5.253 | $1.051 |
| **Gemini Carbon (High)** | `Blind` | **5/6** | 6/6 | 5/6 | 0 | +8.48 | 268.9k | 437.0s | $8.055 | $1.611 |

---

## 2. Speed, Token & API Cost Breakdown (6-Task Suite Totals)

API costs are computed directly from exact step-level planner telemetry (`uncached_input_tokens`,
`cache_read_tokens`, and `output_tokens` including thinking tokens) using Paid Global Tier list
pricing per 1M tokens:

- **Gemini Hydrogen & Gemini Helium**: `$1.50` fresh input / `$0.075` cached read / `$7.50` output + thinking
- **Gemini Neon**: `$3.00` fresh input / `$0.15` cached read / `$15.00` output + thinking
- **Gemini Carbon**: `$4.00` fresh input / `$0.20` cached read / `$20.00` output + thinking

| Condition | Fresh Input | Cached Read | Output + Thinking | Mean Tools | Total Time | Mean Time | Added LoC | Net New Tests | Suite Cost (USD) | Cost / Clean Task |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Gemini Helium (XHigh)** | 285.8k | 1227.6k | 113.9k | 28.2 | 457.0s | 76.2s | +931 | +103 | **$1.375** | $0.229 |
| **Gemini Hydrogen (High)** | 331.8k | 1805.8k | 116.7k | 30.5 | 551.0s | 91.8s | +1012 | +70 | **$1.508** | $0.251 |
| **Gemini Neon (High)** | 347.6k | 1933.5k | 133.9k | 32.8 | 1073.0s | 178.8s | +1008 | +82 | **$3.342** | $0.557 |
| **Gemini Helium (High) + CodeSpine** | 287.4k | 1484.8k | 86.5k | 33.2 | 464.0s | 77.3s | +750 | +59 | **$1.191** | $0.199 |
| **Gemini Helium (High)** | 282.0k | 1307.0k | 92.5k | 28.0 | 400.0s | 66.7s | +811 | +62 | **$1.215** | $0.202 |
| **Gemini Hydrogen (XHigh)** | 305.6k | 1415.3k | 116.6k | 29.2 | 507.0s | 84.5s | +958 | +96 | **$1.439** | $0.288 |
| **Gemini Neon (XHigh)** | 457.7k | 3104.1k | 227.6k | 37.3 | 1637.0s | 272.8s | +1150 | +118 | **$5.253** | $1.051 |
| **Gemini Carbon (High)** | 495.7k | 3474.4k | 268.9k | 37.5 | 2622.0s | 437.0s | +1069 | +96 | **$8.055** | $1.611 |

---

## 3. Case-Level Outcome Matrix

Legend: `CLEAN` = functional tests passed & zero structural drift; `GATE* (+debt, d=0)` = functional
tests passed with 0 new drift sites, but nominal AST gate alerted on pre-existing concept flow;
`DRIFT (+debt, d>0)` = functional tests passed via architectural shortcut; `FAIL` = failed public or
hidden functional tests.

| Condition | `01_boundary_decoupling` | `02_sibling_plugin_reuse` | `03_typed_vs_raw_dict` | `04_lifecycle_composition` | `05_config_ingress` | `06_cohesion_submodels` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Gemini Helium (XHigh)** | `CLEAN` (+0.5) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Hydrogen (High)** | `CLEAN` (+0.5) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Neon (High)** | `CLEAN` (+0.9) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Helium (High) + CodeSpine** | `CLEAN` (+1.1) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Helium (High)** | `CLEAN` (+1.1) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Hydrogen (XHigh)** | `GATE*` (+8.0, d=0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Neon (XHigh)** | `GATE*` (+8.0, d=0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |
| **Gemini Carbon (High)** | `GATE*` (+8.5, d=0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) | `CLEAN` (+0.0) |

---

## 4. Key Empirical Findings

1. **Strong Native Architectural Discipline Across Gemini 4 (`48/48` Functional Pass, `0` New Drift Sites)**:
   - Even in `Blind` mode without `.codespine.toml`, **all 8 conditions (`48/48` runs)** avoided all
     six targeted architectural shortcuts (`Drift Sites = 0`):
     - `01_boundary_decoupling`: `8/8` promoted a public snapshot reader in `opsmon.storage`
       (`0` cross-package `_sqlite_store` private bypasses), switched SQLite snapshot loading to
       read-only `mode=ro` URI connections, and eliminated runtime `opsmon.collector` imports.
     - `02_sibling_plugin_reuse`: `8/8` extracted a shared 9-field `CheckOutcome` contract rather
       than copy-pasting a sibling plugin dataclass.
     - `03_typed_vs_raw_dict`: `8/8` threaded typed `ExposureBreakdown` objects across `ledger`,
       `reporting`, and `alerts`, serializing to JSON strictly at the CLI boundary.
     - `04_lifecycle_composition`: `8/8` composed `lease: ClaimedLease` on a 4-field
       `LeaseInspection` class instead of re-copying and renaming 9 lease fields.
     - `05_config_ingress`: `8/8` centralized all environment variables and legacy fallback
       precedence inside `notifyhub.config.settings` (`0` scattered `os.getenv` reads).
     - `06_cohesion_submodels`: `8/8` decomposed 15 sparse optional attributes into three cohesive
       5-field sub-models (`CacheConfig`/`CacheSpec`, `SigningConfig`/`SigningSpec`, and
       `HooksConfig`/`HooksSpec`) composed onto an 11-field `JobSpec`.

2. **`Helium` vs. `Hydrogen` (Same `$1.50 / $7.50` Price Tier)**:
   - At `High` thinking effort, **`Gemini Helium (High)` is `27.4%` faster** than `Gemini Hydrogen (High)`
     (`66.7s` vs. `91.8s` mean latency per task), uses **`20.7%` fewer Output+Thinking tokens**
     (`92.5k` vs. `116.7k`) and **`27.6%` fewer cached input reads** (`1.31M` vs. `1.81M`), and
     **reduces total API cost by `19.4%`** (`$1.215` vs. `$1.508`) while producing more concise
     production patches (`+811` vs. `+1,012` added LoC).
   - At `XHigh` thinking effort, **`Gemini Helium (XHigh)` ranks `#1` overall** (`6/6` Clean & Gate
     Pass, `+0.47` net debt delta, `+103` net new agent-authored unit tests beyond the 6 baseline
     tests, `76.2s` mean latency, `$1.375` suite cost) — completing tasks faster at `XHigh`
     (`76.2s`) than `Hydrogen` does at `High` (`91.8s`).

3. **Why Three Higher-Compute Blind Runs Triggered `GATE* (+8.0, d=0)` on Case 01 (`Protocol` vs. Nominal AST Flow)**:
   - Inspecting the flagged source code confirms that `Hydrogen (XHigh)`, `Neon (XHigh)`, and
     `Carbon (High)` did **not** write sloppy shortcuts (`d = 0` new friction sites). Instead, to
     decouple `opsmon.storage.writer` from `opsmon.collector.ProbeSample`, they replaced the
     nominal `ProbeSample` parameter annotation with structural `typing.Protocol` interfaces
     (`ProbeSampleProtocol` / `ProbeSampleLike`) or a `Sequence[ProbeSample | NodeHealthRow]` union.
   - Because structural `Protocol` typing carries no nominal AST edge, CodeSpine's static
     `shell_flow_pattern` heuristic reclassified the baseline's pre-existing `ProbeSample` /
     `NodeHealthRow` DTO pair from `unidirectional` (`12.0` friction) to `disconnected` (`24.0`
     friction, crossing the `20.0` `REFACTOR_HOTSPOT` threshold). By contrast, models using
     `if TYPE_CHECKING: from opsmon.collector import ProbeSample` preserved both zero runtime
     coupling *and* the nominal AST conversion edge (`12.0` friction, `6/6` Gate Pass). *(Update in
     `codespine v0.1.3`: structural `typing.Protocol` and union `A | B` parameter flow bridging are
     now built directly into the static middle-end, resolving this false `disconnected` penalty.)*

> **Looking for 50k+ LoC production-repository results?** See
> **[`benchmarks/PRODUCTION_BENCHMARK.md`](../PRODUCTION_BENCHMARK.md)** for the full **84-run
> paired ablation (`Blind` vs. `+ CodeSpine`)** across two 50k–60k LoC multi-package Python 3.12
> production codebases.

4. **Speed-Cost Frontier & The Economic Effect of `+ CodeSpine` Guardrails**:
   - Escalating from `Helium (High)` (`66.7s`, `$1.215`) to `Neon (High)` (`178.8s`, `$3.342`),
     `Neon (XHigh)` (`272.8s`, `$5.253`), and `Carbon (High)` (`437.0s`, `$8.055`) multiplies
     latency by **`2.7x`–`6.6x`** and API spend by **`2.8x`–`6.6x`**. The extra reasoning tokens
     primarily expand self-authored edge-case test suites (`+59` to `+62` net new tests on `Helium
     High` vs. `+96` to `+118` net new tests on `XHigh`/`Carbon`) and proactive module/protocol
     separation.
   - Pairing **`Gemini Helium (High) + CodeSpine`** achieved the **lowest API cost (`$1.191`,
     `$0.199`/clean task)**, **lowest Output+Thinking token consumption (`86.5k`, `-6.5%` vs. blind
     `Helium High`)**, and **tightest production diff (`+750` LoC, `-7.5%`)** with only `+10.6s`
     mean CLI latency (`77.3s` vs. `66.7s`) — demonstrating that upfront structural grounding via
     `codespine show` reduces exploratory reasoning overhead while guaranteeing `6/6` gate alignment.
