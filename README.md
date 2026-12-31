# codespine

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-3776ab.svg)](https://www.python.org)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-2da44e.svg)](#5-how-it-works-configuration--roadmap)
[![License: MITNC-1.0](https://img.shields.io/badge/license-MITNC--1.0-red.svg)](LICENSE)

From the perspective of core data representations (dataclasses, dicts, configurations, etc.), codespine helps:
- **Codebase Comprehension** — Extract core **Data Spines**, launch entrypoints, and config/env ingress from an unfamiliar repository in seconds without executing code (`codespine show` / `codespine analyze --open`).
- **Codebase Quality Measurement** — Quantify structural data health (`representation_debt`, 4-axis active friction, polymorphic shell count, and dead-model candidates) alongside implementation hygiene (`hygiene_debt`, cross-file AST clones, and oversized/complex functions) rolled up into `total_debt = representation_debt + hygiene_debt`.
- **Agent Guardrails & Architecture Refactoring** — Give coding agents repo-wide structural context so they don't just write local patches: ground on Protected Spines *before* editing (`codespine show`), block sloppy duplicate schemas *before* commit (`codespine check`), and inspect flagged `file:line` sites to propose clean architectural consolidations.
- **Latent Bug & Regression Discovery** — Pinpoint high-risk drift seams (`file:line`) where parallel schemas, raw-`dict` branches, or duplicated config/env handlers diverge — guiding coding agents straight to **silent data loss, missing fallback keys, and unpatched validation/security flaws** that linters, type checkers, and unit tests miss.
- **Coding Agent Benchmarking & Evaluation** — Benchmark coding agents beyond unit-test `pass@1`. Given `(base_commit, agent_patch)`, `codespine` deterministically measures `debt_delta`, newly introduced parallel structures, and boundary bypasses via pure static AST (zero sandbox execution overhead) — separating agents that preserve codebase architecture from agents that pass tests via sloppy shortcuts. See the **[84-Run Production-Repo Gemini 4 Paired Ablation (`benchmarks/PRODUCTION_BENCHMARK.md`)](benchmarks/PRODUCTION_BENCHMARK.md)** across 50k+ LoC Python codebases, plus the self-contained **[CodeSpine StyleBench (`benchmarks/style_bench/`)](benchmarks/style_bench/README.md)** and its **[48-Run Clean-Room Results](benchmarks/style_bench/RESULTS.md)**.

`codespine` extracts the core **Data Spines** (load-bearing data structures and contracts) from a codebase, and gives AI coding agents global structural visibility — preventing **data concept drift** and enabling agents to design cleaner, more cohesive data architectures as the codebase evolves.

![CodeSpine Interactive Quadrant Dashboard (Dark)](docs/assets/dashboard-dark.png)

## Typical Data Concept Drift

Data concept drift is a pervasive structural problem as codebases grow — especially when contributors or coding agents iterate with narrow local context (passing linters, type checks, and unit tests while fracturing shared data representations). From static AST alone, `codespine` surfaces **five core categories of representation drift** — often exposing latent runtime bugs where parallel code paths silently fall out of sync.

> *Every source-level diagnosis, **Latent bug uncovered**, and **Better design (by Gemini Carbon High)** proposal below was produced autonomously by a coding agent after running `codespine` and inspecting the flagged `file:line` source code.*

### 1. Redundant Parallel Classes (`PARALLEL_SHADOWS`)

- **What it is**: Two or more independent classes (without inheritance or composition) represent essentially the same data concept and can be directly unified or composed; when one evolves, the parallel twin silently falls behind.
- **Example & source flaw ([`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150))**: [`UsageMetrics`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/types/usage_metrics.py#L32-L78) (7-field `BaseModel`, which already defines `add_usage_metrics()`) and [`TokenProcess`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/agents/agent_builder/utilities/base_token_process.py#L8-L38) (independent 5-field `BaseModel`) duplicate 5 token counters, and [`token_counter_callback.py:55-65`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/utilities/token_counter_callback.py#L55-L65) parses a full 7-field `UsageMetrics` only to copy 3 legacy fields into `TokenProcess`.
- **Latent bug uncovered *(Silent Data Loss)***: Calling `TokenProcess.get_summary()` reconstructs a new `UsageMetrics` from those 3 copied fields, silently resetting `reasoning_tokens` and `cache_creation_tokens` back to `0`.
- **Better design (by Gemini Carbon High)**: Delete the duplicate counter fields on `TokenProcess` and accumulate directly on a single `UsageMetrics` instance via `add_usage_metrics()` (or compose `metrics: UsageMetrics = Field(default_factory=UsageMetrics)`), eliminating the lossy `UsageMetrics -> TokenProcess -> UsageMetrics` roundtrip.

### 2. Untyped Raw-`dict` Shadows (`PARALLEL_SHADOWS`)

- **What it is**: A canonical `dataclass` or `BaseModel` already exists, yet sibling code paths hand-assemble ad-hoc raw `dict`s with overlapping keys — bypassing type validation and drifting in key coverage across branches.
- **Example & source flaw ([`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150) & [`modelcontextprotocol/python-sdk` @ `643f5e9`](https://github.com/modelcontextprotocol/python-sdk/tree/643f5e9242b1f6012ba713f0e820bca44cacb15e))**: Even though all 7 fields on `UsageMetrics` default to `0`, [`azure/completion.py`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/llms/providers/azure/completion.py#L1289-L1395) builds a **3-key** raw `usage_data` `dict` in its streaming branch (`:1289`), a **5-key** raw `dict` in its non-streaming branch (`:1387`), and a **1-key** `{"total_tokens": 0}` fallback (`:1395`). Similarly, `mcp-python-sdk` defines an 8-field [`AuthorizationRequest`](https://github.com/modelcontextprotocol/python-sdk/blob/643f5e9242b1f6012ba713f0e820bca44cacb15e/src/mcp/server/auth/handlers/authorize.py#L25-L40) `BaseModel` on the server while hand-assembling a 9-key raw `auth_params` `dict` on the client ([`oauth2.py:432`](https://github.com/modelcontextprotocol/python-sdk/blob/643f5e9242b1f6012ba713f0e820bca44cacb15e/src/mcp/client/auth/oauth2.py#L432-L453)).
- **Latent bug uncovered *(Branch Divergence)***: In `crewAI`'s `azure/completion.py`, streaming responses silently drop cached and reasoning token counts that the non-streaming branch preserves.
- **Better design (by Gemini Carbon High)**: Parse provider responses directly into `UsageMetrics` at both streaming and non-streaming boundaries; when optional protocol fields cannot be zeroed out on the wire (such as omitted OAuth2 query params), define optional `None`-defaulted fields on one shared `BaseModel` and serialize with `.model_dump(exclude_none=True)` instead of maintaining parallel raw `dict`s.

### 3. Unlinked Step Lifecycle Copies & Field Renaming (`SCHEMA_CHURN`)

- **What it is**: Closely related lifecycle stages of the same domain entity re-copy shared fields across separate classes and rename attributes in manual conversion glue, instead of sharing a common structural core.
- **Example & source flaw ([`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150))**: [`PlanStep`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/utilities/planning_types.py#L14-L24) (4 fields), [`TodoItem`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/utilities/planning_types.py#L27-L42) (7 fields, adding internal UUID `id`, `status`, `result`), and [`TodoExecutionResult`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/lite_agent_output.py#L16-L31) (6 fields, public output omitting `id` and exposing `tool_used`) are three unlinked `BaseModel` classes copying `step_number`, `description`, and `depends_on` three times.
- **Latent bug uncovered *(Inaccurate Execution Audit)***: [`from_todo_items()`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/lite_agent_output.py#L100-L109) aliases `tool_used=item.tool_to_use` without recording runtime tool calls — reporting the *planned* tool as executed even when a different tool (or none) actually ran.
- **Better design (by Gemini Carbon High)**: Respect the semantic distinction between *internal plan state* (with internal `id` and `planned_tool`) and *public execution summary* (without `id`, reporting actual `executed_tool`), while extracting a shared immutable `StepSpec(step_number, description, depends_on)` base/component and tracking `executed_tool` separately from `planned_tool` during execution.

### 4. Scattered Environment & Configuration Reads (`CONFIG_SPRAWL`)

- **What it is**: Multiple business modules read `os.environ` or config files directly instead of routing through a single configuration ingress, causing env-var names and fallback precedence rules to diverge silently across subsystems.
- **Example & source flaw ([`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150))**: OpenAI base-URL environment variables (`OPENAI_BASE_URL`, `OPENAI_API_BASE`) are read directly via `os.getenv` / `os.environ.get` across 3 separate business modules ([`llm.py:609-610`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/llm.py#L609-L610), [`providers/openai/completion.py:434-435,563-564,583-584,2277-2278`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/llms/providers/openai/completion.py#L434-L435), and [`utilities/llm_utils.py:526-532`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/utilities/llm_utils.py#L526-L532)).
- **Latent bug uncovered *(Precedence & Fallback Divergence)***: `providers/openai/completion.py` resolves `OPENAI_BASE_URL` before `OPENAI_API_BASE` (and `llm.py` checks only those two env vars, both ignoring `BASE_URL`/`API_BASE`), whereas [`utilities/llm_utils.py:526-532`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/utilities/llm_utils.py#L526-L532) reverses the precedence to `BASE_URL` -> `OPENAI_API_BASE` -> `OPENAI_BASE_URL` (plus `API_BASE`/`AZURE_API_BASE`) — so when both `OPENAI_BASE_URL` and a legacy `OPENAI_API_BASE` (or `BASE_URL`) are set, different entry paths inside the same process silently route requests to different endpoints.
- **Better design (by Gemini Carbon High)**: Resolve `OPENAI_BASE_URL` / `OPENAI_API_BASE` precedence once in a dedicated configuration resolver and pass the resolved typed endpoint into `LLM` and provider clients.

### 5. Overgrown Low-Cohesion "God" Models (`COHESION_BLOAT`)

- **What it is**: A single top-level data model accumulates dozens of orthogonal attributes; downstream subsystems all couple to the entire god class even though each consumer only reads a tiny, non-overlapping slice of fields.
- **Example & source flaw ([`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150))**: [`Agent`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/agent/core.py#L286) flattens **76 fields** (persona, LLM settings, memory, knowledge, A2A, tool approval, checkpoints, guardrails) onto one class; **23 downstream reader functions across 8 modules** each access an average of only **2% (1–4 fields)** with near-zero overlap (`pair_jaccard = 0.10`). The same audit flags [`Crew`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/crew.py#L156) (**45 fields**, **32 readers across 16 modules**, `4%` average slice, `pair_jaccard = 0.09`).
- **Better design (by Gemini Carbon High)**: Group orthogonal fields into cohesive composed sub-models (`AgentPersona`, `ExecutionLimits`, `KnowledgeConfig`, `MemoryConfig`, `ApprovalPolicy`) stored as fields on `Agent`, and pass only the relevant sub-model into each subsystem (keeping top-level flat kwargs on `Agent.__init__` only as an optional convenience façade if desired).

---

## 1. Quick Start (30 Seconds)

### Install (PyPI or directly from GitHub)

```bash
# From PyPI (installs the `codespine` CLI)
uv tool install codespine-core

# Or directly from GitHub
uv tool install git+https://github.com/eiphy/codespine
```

### Wire into your Coding Agent (`init` -> paste 1 prompt)

Initialize `.codespine.toml` in your repository root:

```bash
codespine init
```

`codespine init` writes an explicit `.codespine.toml` template and prints a ready-to-paste **Agent Onboarding Prompt**. Send it to Claude Code, Cursor, Codex, or Antigravity so the agent tunes your repo boundaries automatically:

```text
Inspect this repository's package layout, tune `exclude`, `components`, and `config_modules`
in `.codespine.toml`, run `codespine show` to verify clean signal, and add the CodeSpine
guardrails below to CLAUDE.md (or AGENTS.md).
```

Your `CLAUDE.md` / `AGENTS.md` guardrail block is three concise rules:

```markdown
## Data Architecture Guardrails (CodeSpine)
1. Before creating or modifying data models, run `codespine show` (or `codespine show <name>`) to inspect protected core contracts and reuse existing structures.
2. Before finishing your work, run `codespine check` to verify no new representation drift was introduced.
3. Whenever `codespine` flags a concept or drift site, read the flagged `file:line` source code first to distinguish intentional boundary semantics from accidental duplication before refactoring (never add `# codespine: ignore` without human approval).
```

### Optional: Visual X-Ray for Humans

```bash
codespine analyze --open
# Or zero-install one-liner via uvx (PyPI or GitHub):
uvx --from codespine-core codespine analyze --open
uvx --from git+https://github.com/eiphy/codespine codespine analyze --open
```

Renders a single-file offline interactive HTML dashboard to your system temp directory and opens it in your browser — leaving zero untracked files in your Git working tree.

---

## 2. Daily Agent Workflow & CLI Overview

```mermaid
flowchart LR
  TASK["Agent Task"] --> SHOW["1. Ground: codespine show"]
  SHOW -->|"Reuse Protected Spines"| EDIT["2. Write / Edit Code"]
  EDIT --> CHECK{"3. Gate: codespine check"}
  CHECK -->|"PASS (1 line, ~20 tokens)"| DONE["Commit / Open PR"]
  CHECK -->|"FAIL (file:line drift)"| READ["Read file:line & Refactor"]
  READ --> CHECK
  CHECK -->|"Added ignore rule"| REV["REVIEW REQUIRED (Human)"]
```

- **`codespine show [concept]`** gives the agent a read-only snapshot of protected core contracts, fields, existing shells, and top implementation hygiene findings in one command (zero temp files).
- **`codespine check`** compares your working tree against a Git base preset using `--fail-on recommended` (`--fail-on new-hotspot,worse-hotspot,new-shadow,new-private-bypass,new-exact-clone,new-oversized-func`), exiting `0` with a single summary line when clean or `1` with actionable `file:line` violations (while surfacing softer structural/near clones and moderate function growth under `## Review Advisories (non-blocking)`):

| Command | Compares current working tree against | Best for |
| --- | --- | --- |
| `codespine check` *(default: `latest`)* | Latest commit (`HEAD`) | Agent pre-commit self-check while editing |
| `codespine check --base remote` | Upstream tracking branch (`@{upstream}`) | Checking local unpushed commits before `git push` |
| `codespine check --base main` | Merge-base with `main` (or `master`) | Full feature-branch review & PR CI gates |
| `codespine check --base <git-ref>` | Any tag, branch, or commit SHA | Agent benchmark evaluation & release audits |

All five CLI commands at a glance (`codespine <cmd> --help` for full flags):

| Command | Purpose |
| --- | --- |
| `codespine init [--print-agent-guide]` | Generate `.codespine.toml` and print the Coding Agent onboarding prompt + guardrails |
| `codespine show [QUERY] [-t PATH] [--json]` | Cold-start map of Protected Spines, or deep card for any concept/config key |
| `codespine check [PATH...] [--base PRESET]` | Gate working tree against `latest`, `remote`, `main`, or any Git ref |
| `codespine analyze [PATH...] [--open] [--json ...]` | Full audit (terminal summary, offline `--html` / `--open`, `--md`, or `--bundle-dir`) |
| `codespine diff <BASE.json> <HEAD.json>` | Compare two saved `AnalysisReport` JSON snapshots directly |

---

## 3. Production-Repo Coding Agent Benchmark (84-Run Gemini 4 Ablation)

To evaluate `codespine` on **organically evolved 50k–60k LoC multi-package Python 3.12 production codebases** (where legacy technical debt already exists and the repository cannot fit into a single prompt), we ran an **84-run paired ablation (`7 Gemini 4 models x [Blind vs. + CodeSpine] x 6 historical high-debt PR tasks`)**. Every task starts from the exact pre-PR `base_sha` of a real merged pull request whose original implementation passed `100%` of unit tests while accumulating **`+96.72` net representation debt (`0/6` gate-clean)**:

![CodeSpine Production-Repo Gemini 4 Paired Ablation](docs/assets/production-benchmark-gemini4-dark.png)

| Model Tier | Blind Clean | `+ CodeSpine` Clean | HP Drifts (`Blind` -> `+CS`) | Net `Σ Δdebt` (`Blind` -> `+CS`) | 6-Task Cost USD (`Blind` -> `+CS`) | Mean Time (`Blind` -> `+CS`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Gemini Helium (High)** | `4/6` | **`6/6`** | `3 -> 0` | `+21.53 -> -3.50` | `$4.23 -> $4.24` (`+0.2%`) | `218s -> 246s` |
| **Gemini Helium (XHigh)** | `4/6` | **`6/6`** | `3 -> 0` | `+11.42 -> -0.94` | `$6.07 -> $5.18` (**`-14.7%`**) | `269s -> 290s` |
| **Gemini Hydrogen (High)** | `2/6` *(5/6 func)* | **`6/6`** | `5 -> 0` | `+32.31 -> -20.24` | `$8.93 -> $7.15` (**`-19.9%`**) | `461s -> 496s` |
| **Gemini Hydrogen (XHigh)** | `4/6` | **`6/6`** | `3 -> 0` | `+9.38 -> -25.07` | `$5.27 -> $5.18` (**`-1.7%`**) | `291s -> 307s` |
| **Gemini Neon (High)** | `3/6` | **`6/6`** | `5 -> 0` | `+19.78 -> -29.98` | `$14.72 -> $12.75` (**`-13.3%`**) | `650s -> 580s` |
| **Gemini Neon (XHigh)** | `4/6` | **`6/6`** | `4 -> 0` | `+10.74 -> -35.97` | `$21.89 -> $17.95` (**`-18.0%`**) | `940s -> 863s` |
| **Gemini Carbon (High)** | `5/6` | **`6/6`** | `2 -> 0` | `-16.10 -> -34.56` | `$38.18 -> $33.72` (**`-11.7%`**) | `1441s -> 1432s` |
| **Total (`42` vs. `42` runs)** | **`26/42` (`61.9%`)** | **`42/42` (`100.0%`)** | **`25 -> 0`** | **`+89.06 -> -150.26`** | **`$99.29 -> $86.17` (`-13.2%`)** | — |

Key empirical observations (full task matrix & anonymized before/after code diffs in **[`benchmarks/PRODUCTION_BENCHMARK.md`](benchmarks/PRODUCTION_BENCHMARK.md)**):

1. **`100%` Architectural Clean Pass *and* `-13.2%` Lower Total API Cost**: On 50k+ LoC repositories, unguarded models hit **`38.1%` Blind drift (`25` high-precision drift sites)** — cloning 9-field parallel dataclasses across subpackages (`7/7` Blind models, including `Carbon High`) and mimicking pre-existing `"broken-window"` `_private` imports (`5/7` Blind models). Grounding on `codespine show` + `codespine check` raised Clean Pass to **`42/42` (`100%`)**, flipped net debt from **`+89.06` to `-150.26`**, and saved **`13.2%` in total API cost** by replacing multi-turn exploratory `grep` loops with one upfront structural map.
2. **`Hydrogen` vs. `Helium` (Same `$1.50 / $7.50` Tier) — Two Distinct Engineering Profiles**:
   - **Nonlinear Reasoning Scaling (`High -> XHigh`)**: At `High` effort, `Helium (High)` (`189` steps, `$4.24`, `246s`) dominates `Hydrogen (High)` (`357` Blind steps, `$7.15` `+CS`, `496s`). Upgrading `Hydrogen` to **`XHigh`** cuts its planner turns by **`39%–54%`**, making `Hydrogen (XHigh)` **`28%–41%` cheaper and `38%` faster than `Hydrogen (High)`** and converging to the exact same `$5.18` cost and `~300s` runtime as `Helium (XHigh)`.
   - **"Root-Cause Boundary Cleanup" vs. "Minimal-Diff Gate Compliance" (`-25.07` vs. `-0.94 Δdebt` at `$5.18`)**: Where `Helium (XHigh) + CodeSpine` prefers minimal file blast radius (routing callbacks around a legacy private import and adding untyped `dict`-returning private helpers that narrowly avoided `new-private-bypass` while adding `+2.58` debt), `Hydrogen (XHigh) + CodeSpine` proactively promotes public package exports, parameterizes shared validators for DRY reuse, and cleans up adjacent legacy callers — delivering `84%` of `Neon (High) + CodeSpine`'s debt paydown at `40%` of the cost.
3. **Small Model + Guardrails Beats Unguarded Flagship (`1/9` Cost, `1/6` Latency)**: **`Gemini Helium (High) + CodeSpine`** (`6/6` Clean, `$4.24`, `246s`) outperforms unguarded **`Gemini Carbon (High) [Blind]`** (`5/6` Clean, `$38.18`, `1441s`) on architectural cleanliness while running `5.9x` faster at `11%` of the API spend.

---

## 4. Sample Codebase Scans (Commit-Pinned)

Out-of-the-box `v0.2.1` static scans across four open-source Python repositories (`0` parse errors, zero project code imported or executed):

| Repository & Pinned Commit | Modules (Time) | Rep / Hygiene Debt | Hotspots | Healthy Spines | Clones *(Hard)* | Oversized *(Severe)* | Key Verified Findings |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [`fastapi/fastapi` @ `a11076c`](https://github.com/fastapi/fastapi/tree/a11076c7e22a1d756f3641e7e4a8d8b4b886b229) | `54` (`1.1s`) | `58.6` / `20.6` | `2` | `3` | `3` *(2)* | `0` *(0)* | Identifies `DefaultPlaceholder`, `Query` & `SecurityBase` as Healthy Spines (`0` false zombies, `0` oversized functions despite `822`-line `Annotated[..., Doc(...)]` signatures); surfaces `ModelField` & `Dependant` cross-subpackage private-helper bypasses plus a `55`-line verbatim `Param.__init__` / `Body.__init__` body copy |
| [`modelcontextprotocol/python-sdk` @ `643f5e9`](https://github.com/modelcontextprotocol/python-sdk/tree/643f5e9242b1f6012ba713f0e820bca44cacb15e) | `136` (`2.1s`) | `626.2` / `0.0` | `2` *(+1 local)* | `18` | `0` *(0)* | `0` *(0)* | Auto-skips generated wire modules; surfaces `Resource`, `Prompt` & `AuthorizationRequest` splits; `0` clones, `0` oversized functions, and `0.0` hygiene debt |
| [`openai/openai-agents-python` @ `f6a4ffb`](https://github.com/openai/openai-agents-python/tree/f6a4ffba148ffb5383be51f3e37232db67352e0c) | `315` (`13.7s`) | `313.2` / `808.0` | `17` | `131` | `46` *(34)* | `11` *(6)* | Surfaces `Manifest`, `Usage`, `ProcessedResponse`, `SessionSettings` & `RunErrorDetails`, `55`-line `RunContextWrapper` approval-key copy, `50`-line handoff & `7`-backend `pty_exec_start` sandbox clones, plus `1,700+`-line core runner loops |
| [`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150) | `549` (`14.3s`) | `562.3` / `707.5` | `19` *(+9 local)* | `168` | `86` *(71)* | `2` *(0)* | Surfaces `UsageMetrics` vs `TokenProcess`, `LLMMessage` & `OPENAI_BASE_URL` splits, `TodoItem` copies, `Agent`/`Crew` bloat, `84`-line `LLM` & `51`–`69`-line provider sync/async copy-pastes, plus `ExcelKnowledgeSource` copy-paste bypassing `BaseFileKnowledgeSource` |

### Verified Implementation Hygiene Highlights (v0.2.1)

- **Zero-noise calibration on clean modules & signatures (`mcp-python-sdk` & `fastapi`)**: `mcp-python-sdk` reports `0` clones, `0` oversized functions, and `0.0` hygiene debt. On `fastapi`, `codespine` ignores `FastAPI.__init__`'s `822`-line `Annotated[..., Doc(...)]` parameter signature (`166` actual body lines) and `16` single-return HTTP verb wrappers (`get`/`put`/`post`/`delete`/...), while pinpointing two genuine intra-file `hard` block clones: [`params.py:80-137`](https://github.com/fastapi/fastapi/blob/a11076c7e22a1d756f3641e7e4a8d8b4b886b229/fastapi/params.py#L80-L137) (`Param.__init__`) vs. [`params.py:553-609`](https://github.com/fastapi/fastapi/blob/a11076c7e22a1d756f3641e7e4a8d8b4b886b229/fastapi/params.py#L553-L609) (`Body.__init__`, `55` verbatim lines of deprecation warnings and `kwargs` assembly), and [`openapi/utils.py:621-635`](https://github.com/fastapi/fastapi/blob/a11076c7e22a1d756f3641e7e4a8d8b4b886b229/fastapi/openapi/utils.py#L621-L635) vs. [`:637-651`](https://github.com/fastapi/fastapi/blob/a11076c7e22a1d756f3641e7e4a8d8b4b886b229/fastapi/openapi/utils.py#L637-L651) (`get_openapi` route/webhook loops).
- **Intra-file & cross-file copy-paste plus severe runner loops ([`openai/openai-agents-python` @ `f6a4ffb`](https://github.com/openai/openai-agents-python/tree/f6a4ffba148ffb5383be51f3e37232db67352e0c))**:
  - **55-line intra-file approval-key clone & 50-line handoff clone (`hard`)**: [`run_context.py:1131-1186`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/run_context.py#L1131-L1186) (`RunContextWrapper.get_rejection_message`) and [`run_context.py:1439-1494`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/run_context.py#L1439-L1494) (`RunContextWrapper.get_approval_status`) copy `55` executable lines of candidate approval-key assembly verbatim; [`handoffs/__init__.py:329-386`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/handoffs/__init__.py#L329-L386) (`handoff`) and [`realtime/handoffs.py:133-190`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/realtime/handoffs.py#L133-L190) (`realtime_handoff`) duplicate `50` executable lines identically, differing only in `Agent` vs `RealtimeAgent` type annotations.
  - **Sandbox & security helper duplication**: `pty_exec_start` (`20` lines) and `pty_write_stdin` (`16` lines) are duplicated across `7` sandbox backends (`blaxel`, `cloudflare`, `daytona`, `e2b`, ...); [`daytona/sandbox.py:1139-1173`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/extensions/sandbox/daytona/sandbox.py#L1139-L1173) and [`e2b/sandbox.py:1539-1572`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/extensions/sandbox/e2b/sandbox.py#L1539-L1572) duplicate `32` lines of snapshot remount/error-chain recovery verbatim (`hard`); [`_mount_security.py:659-670`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/sandbox/_mount_security.py#L659-L670) and [`_redaction.py:12-23`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/sandbox/entries/mounts/_redaction.py#L12-L23) duplicate `_url_contains_inline_authority` line-for-line.
  - **Severe oversized core loops**: [`AgentRunner._run_impl`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/run.py#L642) (`1,742` body non-data lines, `259` branches, depth `10`), [`resolve_interrupted_turn`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/run_internal/turn_resolution.py#L1400) (`1,732` lines, `264` branches), and [`start_streaming`](https://github.com/openai/openai-agents-python/blob/f6a4ffba148ffb5383be51f3e37232db67352e0c/src/agents/run_internal/run_loop.py#L995) (`1,312` lines, `218` branches, depth `7`).
- **Sync/async provider duplication & base-class bypass ([`crewAIInc/crewAI` @ `a3bed5b`](https://github.com/crewAIInc/crewAI/tree/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150))**: [`llm.py:1371-1462`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/llm.py#L1371-L1462) (`LLM._handle_non_streaming_response`) and [`llm.py:1544-1636`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/llm.py#L1544-L1636) (`LLM._ahandle_non_streaming_response`) copy `84` executable lines verbatim (`hard`), alongside `51`–`69`-line sync/async body clones across Anthropic, Bedrock, and OpenAI providers; [`ExcelKnowledgeSource`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/knowledge/source/excel_knowledge_source.py#L45-L101) inherits `BaseKnowledgeSource` instead of `BaseFileKnowledgeSource` and verbatim-copies `_process_file_paths` (`21` lines, `hard`) and `validate_content` (`14` lines) from [`base_file_knowledge_source.py`](https://github.com/crewAIInc/crewAI/blob/a3bed5bab0c9905644b5e0bd63b1ab06cf0bb150/lib/crewai/src/crewai/knowledge/source/base_file_knowledge_source.py#L54-L116) — logging the `file_path` deprecation warning **twice** during initialization (`model_post_init` + `_process_file_paths`).

![CodeSpine Quadrant Distribution on crewAI @ a3bed5b](docs/assets/crewai-a3bed5b-dark.png)

---

## 5. How It Works, Configuration & Roadmap

### Double-IR Static Pipeline

```mermaid
flowchart LR
  SRC["Source Files & .codespine.toml"] --> FE["AST Frontend (parsers/* — language-specific)"]
  FE --> IR1["IR 1: CodeFacts (language-agnostic)"]
  IR1 --> MID["Middle-End (Clustering + Spine x 4-Axis Friction)"]
  MID --> IR2["IR 2: AnalysisReport & DiffReport"]
  IR2 --> OUT["CLI (show / check) · Offline HTML · Markdown · Agent JSON Bundle"]
```

Every discovered data concept (`dataclass`, Pydantic `BaseModel` including `Field(alias=...)` / `validation_alias` / `serialization_alias`, SQLAlchemy 2.0 / SQLModel / Django ORM model, `TypedDict`, `NamedTuple`, `attrs`, `msgspec.Struct`, plain data class, cross-function `dict`/DataFrame carrier, or config anchor) is scored along two axes:

- **Spine Score (0–100)** — *Architectural load-bearing weight*: computed from objective static graph facts (module reach, cross-file reference edges, function touches, deduplicated entrypoint modules, and producer/consumer balance) without guessing business components from folder depth. When `.codespine.toml` declares explicit `components`, concepts spanning multiple matched components receive a small bounded bonus (pass `--ignore-components` to compare pure graph scoring without disabling other config rules). High-spine concepts with near-zero friction become **`HEALTHY_SPINE` (Protected Contracts)**.
- **Active Friction (0–100)** — Combined across **Split Identity** (`PARALLEL_SHADOWS`, `CROSS_BOUNDARY_REPARSE`), **Contract Leak** (`PRIVATE_BYPASS`, `CONSTRUCTOR_BYPASS`, `CONFIG_SPRAWL`), **Schema Churn** (`SCHEMA_CHURN`), and **Cohesion Bloat** (`COHESION_BLOAT`).

*(Explicitly marked data models retain `data` status even with rich domain methods; structural `typing.Protocol` and union `A | B` parameter conversions are bridged across shell flows; OOP parent/child inheritance hierarchies, shared in-repo base classes, `Enum`/`Protocol`/`ABC` types, `*Service`/`*Client` behavior classes, unmarked behavior classes, and codegen files are automatically excluded from false parallel-shadow penalties.)*

### Implementation Hygiene & Dual-Track Gating (v0.2.1)

Alongside the Data Spine representation layer, `codespine` runs a zero-dependency stdlib AST **Implementation Hygiene** pass without altering `representation_debt`:

- **AST Clone Detection (`exact_function` / `exact_block` / `structural_function` / `near_function`)**:
  - **Strict Exact Clones (`exact_function` / `exact_block`)**: Alpha-renames local variables and parameters (`Loc:<N>` scope-aware normalization) while stripping static type annotations and preserving literals, global references, attribute names, and keyword argument names. Detects copied multi-statement or compound-block helper functions (`>= 10` body executable lines, skipping flat forwarding wrappers), non-trivial compound statements (`If`/`For`/`While`/`Try`/`With`), and contiguous `2..6`-statement sliding windows (`>= 12` executable lines, subject to `include_intra_file` and two-level containment pruning). Exact clones reaching `>= 15` executable lines are classified as `hard` and block `--fail-on recommended` via `new-exact-clone`.
  - **Cross-Kind Degradation Matching**: Single-sided local edits to an existing `exact_function` (for instance, adding a guard clause so the remaining shared body becomes an `exact_block`, `structural_function`, or `near_function` across the same existing sites) are matched cleanly in `codespine diff` / `codespine check` without triggering false `new-exact-clone` failures, while still surfacing newly introduced extra copy sites under `worsened_clones`.
  - **Cross-Package Private Guidance & Query Inspection**: When existing clone copies live strictly inside private modules or private helpers relative to a newly added cross-package copy, diff guidance directs agents to `extract shared public helper from ...` instead of encouraging cross-package private imports. Running `codespine show <func_or_group_id>` (Markdown or `--json`) searches `hygiene.clones` (with full `file:line-end_line` sites) and `hygiene.oversized_functions`.
  - **Structural & Near Clones (`structural_function` / `near_function`)**: Normalizes literals by type tag and computes 5-token window-relative AST shingle similarity (`Peer Bag-Jaccard` & `Windowed Containment`). Emitted as non-blocking `advisory` clues under `## Review Advisories (non-blocking)`.
- **Oversized & High-Complexity Functions**: Measures function-body `non_data_lines` (excluding `def` signatures, type annotations, blank lines, comments, leading docstrings, and pure literal/container data tables spanning `>= 8` lines), branch count (`branches`), and `elif`-flat nesting depth (`max_depth`). Flat declarative builders (low branches) are spared from the `300`-line branch check; functions reaching `>= 500` non-data lines with `>= 15` branches (or growing by `>= growth_delta_lines` from an existing oversized baseline) trigger `new-oversized-func`. Passing `--config` / `--no-config` to `codespine diff` forwards configured `[hygiene].growth_delta_lines`.
- **Function-Level Audited Hygiene Suppressions**: Individual functions (on `def`, the preceding line, or above `@decorator`) may carry explicit `# codespine: ignore[EXACT_CLONE] -- <reason>` or `# codespine: ignore[OVERSIZED_FUNC] -- <reason>` directives. Bare `# codespine: ignore -- <reason>` does not exempt hygiene checks, missing reasons emit scope warnings and are ignored, and newly added hygiene suppressions flow into `DiffReport.new_suppressions` (`REVIEW REQUIRED`).
- **Unified Debt**: `hygiene_debt` scores extra clone copies (`0.25` exact, `0.10` structural/near) and oversized length/branch excess (`max(0, non_data_lines - 250) * 0.05 + max(0, branches - 15) * 0.20`), combining cleanly into `total_debt = representation_debt + hygiene_debt`.

### Explicit Configuration (`.codespine.toml`) & Audited Suppressions

```toml
preset = "default"
exclude = ["examples/**", "benchmarks/**"]
components = ["myapp.api.*", "myapp.core.*", "myapp.storage.*"]
config_modules = ["config", "settings", "cli", "env", "bootstrap"]

[hygiene]
enabled = true
include_intra_file = true
exclude = ["myapp/snapshots/**"]
min_clone_lines = 10
exact_clone_gate_lines = 15
min_block_lines = 12
near_clone_min_lines = 15
near_clone_similarity = 0.78
advisory_func_lines = 300
severe_func_lines = 500
min_func_branches = 15
growth_delta_lines = 30

[[suppress]]
concept = "LegacyOrderV1"
tags = ["PARALLEL_SHADOWS"]
reason = "Intentional public REST v1 compatibility DTO until v2 migration completes"
```

Configured `components` patterns are validated on every scan (any pattern matching `0` scanned modules emits a non-blocking scope warning), and each report records `component_mode` (`"explicit"` or `"none"`). Inline suppressions also require a non-empty reason (reasonless suppressions are ignored with a warning, and newly added suppressions are highlighted as `REVIEW REQUIRED` during `codespine check`):

```python
class OrderV1Response(BaseModel):  # codespine: ignore[PARALLEL_SHADOWS] -- public v1 wire contract
    ...


# codespine: ignore[EXACT_CLONE] -- isolated CLI shim with forbidden cross-layer import
def standalone_shim() -> None:
    ...
```

### CI Guardrail (GitHub Actions)

```yaml
- uses: astral-sh/setup-uv@v5
- run: uvx --from codespine-core codespine check --base origin/main
```

### Honest Limitations & Roadmap

- **Heuristic static analysis**: `codespine` never imports or executes your code. `representation_debt` and friction scores are calibrated for **same-repository before/after tracking**, not absolute cross-repository rankings. Dynamic `getattr`, runtime monkey-patching, and heavy metaclass code synthesis remain outside static AST visibility.
- **Classic OOP codebases without explicit data contracts**: Today `codespine` targets repositories that express data contracts via explicit models (`dataclass`, Pydantic `BaseModel`, SQLAlchemy / SQLModel / Django ORM, `TypedDict`, `NamedTuple`, `attrs`, `msgspec.Struct`), pure-field classes, or `dict`/DataFrame carriers. In classic OOP libraries that mix mutable state and public I/O or execution methods on unmarked plain `class` definitions (for example, `httpx`'s `Request`/`Response` or `click`'s `Context`/`Command`), unmarked classes with public methods are intentionally classified as behavior objects to prevent false-positive data-drift noise — so `codespine` currently does not surface their OOP core spines automatically.
- **Roadmap**:
  - **Object Spines & Service Audits**: A layered **Object Spines** view (strictly separated from Data Spines and data-friction gates) to surface high-flow OOP core objects in classic OOP codebases, alongside targeted stateful/tramp-service audits.
  - **MCP Server**: Native MCP integration with incremental in-memory `CodeFacts` caching so coding agents can query Data Spines, concept schemas, and drift checks as low-latency structured tools.
  - **Core Engine Optimization**: High-precision incremental `check` gates and faster incremental analysis on large monorepos.
  - **Multi-Language Support**: Extending language-specific AST frontends (e.g., TypeScript, Go, Rust) onto the language-agnostic `CodeFacts` middle-end and diff workflow.

## License

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) (`LicenseRef-MITNC-1.0`) © 2026 eiphy
