# AIOps Agent

**English** · [Português](README.pt-BR.md)

[![CI](https://github.com/allanbrunobr/aiops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/allanbrunobr/aiops-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Rust](https://img.shields.io/badge/rust-PyO3%20(optional)-orange)
![Status](https://img.shields.io/badge/status-proof--of--concept-yellow)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

An **incident response proof of concept** that combines an LLM, RAG and a multi-agent state machine to diagnose incidents and propose mitigations from observability data (logs, metrics and traces).

The pipeline covers the full incident lifecycle: telemetry sanitization, preprocessing, context compression, semantic search over past incidents, ReAct diagnosis, mitigation proposal, safety verification and postmortem generation.

The implementation is based on seven academic AIOps papers (2024–2025). See [Academic references](#academic-references).

![How AIOps Agent works: the agent predicts the incident, warns the channel, runs the diagnosis, proposes a fix and waits for human approval](docs/screenshots/how-it-works.gif)

<sub>Illustrative animated overview, built from real outputs of the project. Below, the actual demo dashboard.</sub>

![Demo dashboard: a connection pool exhaustion incident from normal operation to alert, sped up](docs/screenshots/demo.gif)

<sub>Demo dashboard (`python interfaces/demo/server.py`), sped up. Risk score, latency drift prediction and logs as the incident develops.</sub>

## Features in action

Real terminal output of recent features, recorded by [`scripts/record_feature_gifs.py`](scripts/record_feature_gifs.py) (reproducible: `.venv/bin/python scripts/record_feature_gifs.py`; needs [`agg`](https://github.com/asciinema/agg)). Long outputs are excerpts; `[... omitted ...]` marks each cut.

![Continuous monitor: ticks with score, ETA and saturation until the first escalation](docs/screenshots/continuous-monitor.gif)

<sub>**Continuous monitor** (`python main.py --monitor --source csv://… --no-llm`): zero-token ticks (score, ETA, saturation) until the first escalation. The proposal is simulated and needs human approval (exit 3).</sub>

![Multi-metric correlation: risk score with and without the Spearman signal](docs/screenshots/multimetric-correlation.gif)

<sub>**Multi-metric correlation** (MM1, opt-in via `monitor.correlation_enabled`): score with the feature off vs on, plus the Spearman strength of the co-rising metrics. Run through `ContinuousMonitor` directly with the default profile; the `--monitor` CLI does not expose this flag yet.</sub>

![V1 diagnosis: root cause, safety verification and postmortem](docs/screenshots/v1-diagnosis.gif)

<sub>**V1 diagnosis** (`python main.py --no-llm --no-rag --output-format json`): root cause, safety verdict (needs review) and postmortem, without an LLM.</sub>

![Human feedback loop: approving or rejecting a mitigation changes the skill score](docs/screenshots/feedback-loop.gif)

<sub>**Human feedback** (`--feedback-skill … --feedback-decision approved|rejected`): the reviewer decision moves the skill utility score (run against a copy of the memory DB).</sub>

> The documentation is in English. Code comments, docstrings and the narrative demo mode (`/demo/story`) are in Portuguese.

---

## Contents

- [Key features](#key-features)
- [Alert loop: measured results](#alert-loop-measured-results)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [CLI usage](#cli-usage)
- [Vigia Barato — continuous monitoring](#vigia-barato--continuous-monitoring)
- [Demo dashboard](#demo-dashboard)
- [Slack notifications](#slack-notifications)
- [Configuration](#configuration)
- [Integrations](#integrations)
- [Rust extension (optional)](#rust-extension-optional)
- [Tests and CI](#tests-and-ci)
- [Local Docker environment](#local-docker-environment)
- [Repository layout](#repository-layout)
- [Academic references](#academic-references)
- [Known limitations](#known-limitations)
- [Further documentation](#further-documentation)
- [License](#license)

---

## Key features

- **State machine orchestration** (`IDLE → DETECTING → DIAGNOSING → MITIGATING → VERIFYING → RESOLVED`) with rollback.
- **ReAct diagnosis with Claude**: the agent iteratively queries logs, metrics, traces and the knowledge base.
- **Heuristic mode** (`--no-llm`): runs the full pipeline with no LLM calls and no cost.
- **Telemetry preprocessing**: Drain3 for logs, 3-sigma detection for metrics and p95 filtering for traces.
- **Priority-based context compression** within a token budget.
- **RAG** over past incidents with FAISS and `sentence-transformers` (`all-MiniLM-L6-v2`, 384 dimensions).
- **Safety layers**: sanitization against adversarial payloads, *blast radius* calculation, version/CVE checks and *Transactional No-Regression* (TNR). TNR verification is **simulated** in this prototype — no action is ever executed on real infrastructure (see `SECURITY.md`): the pre-action snapshot is derived from incident telemetry, the post-action snapshot is a declared deterministic projection of the action's effect, and reports/audit events carry `verification_mode: "simulated"` so simulation is never presented as real validation.
- **Predictive detection**: risk score and degradation ETA before the incident happens.
- **Interfaces**: CLI, real-time web dashboard (WebSocket), MCP server (stdio/SSE), A2A API and webhook normalizers (Grafana, PagerDuty, Databricks).
- **Honest terminal state**: `RESOLVED` with `success=true` only when TNR was *measured* or the action is read-only and auto-approved by policy; otherwise the run ends `AWAITING_APPROVAL` with exit `3` (see [Terminal state](#terminal-state-resolved-vs-awaiting_approval)).
- **Human feedback loop**: an operator's approved/rejected verdict on a mitigation feeds back into the skill ranking (see [Human feedback on mitigations](#human-feedback-on-mitigations)).
- **Agent self-telemetry**: LLM calls, tokens, latency and escalations are counted by the agent itself (see [Agent self-telemetry](#agent-self-telemetry)).
- **Progressive Slack notifications** (Block Kit) and optional Jira issue creation.
- **Optional Rust acceleration** (PyO3) for the performance-critical stages, with automatic fallback to Python.

---

## Alert loop: measured results

What the agent does today in this loop: a Grafana alert rule fires → webhook (`infra/run_webhook_server.py`) → when the alert carries the label `aiops_telemetry=loki`, the agent pulls the real log lines from Loki ([`interfaces/http/webhook/loki_telemetry.py`](interfaces/http/webhook/loki_telemetry.py)) → Blueprint pipeline in `--no-llm` mode, where the diagnosis comes from a keyword heuristic (`agents/diagnoser.py`) → local card draft in markdown when `AIOPS_DRAFT_DIR` is set ([`interfaces/http/webhook/card_draft.py`](interfaces/http/webhook/card_draft.py)). Slack ran in dry-run and Jira was not called. All runs used toy services with real bugs on a local Docker host.

| Card | What it measured | Result | Source |
|---|---|---|---|
| AIOPS-108 | 3 real bugs in families the heuristic already knew (connection pool, memory, schema), with logs from a local Loki | **3/3**. Proves the end-to-end path, not coverage. | [`teste-loop/aiops-108/RESULTADO.md`](teste-loop/aiops-108/RESULTADO.md) |
| AIOPS-109 | 3 bugs outside the known families (deadlock, retry storm, fd leak) | **0/3** | [`teste-loop/aiops-109/RESULTADO.md`](teste-loop/aiops-109/RESULTADO.md) |
| AIOPS-110 | The heuristic gained rules for those 3 families, using the 109 cases as training | Regression tests only; not a measurement | [`teste-loop/aiops-110/PLANO.md`](teste-loop/aiops-110/PLANO.md) |
| AIOPS-111 | Attempt to measure with "new" bugs | **0/1 in generalization**. r1 and r2 repeated the wording of the 110 tests, so they count as regression; only r3 was new, and it missed. | [`teste-loop/aiops-111/RESULTADO.md`](teste-loop/aiops-111/RESULTADO.md) (errata) |
| AIOPS-113 | Bugs written by an isolated author who never read the heuristic | **1/3 overall, 0/2 on bugs with new keyword wording**. The only hit came from the standard OS message (`[Errno 24] Too many open files`). | [`teste-loop/aiops-113/RESULTADO.md`](teste-loop/aiops-113/RESULTADO.md) |

**Lesson:** the `--no-llm` heuristic only recognizes what it has already seen. It is useful for triage (affected service, regression of known cases), not for diagnosing a new kind of failure. Since AIOPS-110, when it misses, it returns `low` confidence and a generic cause (in AIOPS-109, r1 missed with `medium`). Summary: [`docs/loop-alerta-aprendizados-108-113.md`](docs/loop-alerta-aprendizados-108-113.md).

These numbers were measured before AIOPS-101 (the diagnoser, the sanitizer and the Loki reader changed afterwards), and the loop was not rerun.

**Method:**
- The plan and the expected causes (and, from AIOPS-109 on, the prediction) were committed before the first trigger (see the `PLANO.md` of each card; in AIOPS-113, [`teste-loop/aiops-113/autor/PLANO.md`](teste-loop/aiops-113/autor/PLANO.md) and [`teste-loop/aiops-113/PREVISAO.md`](teste-loop/aiops-113/PREVISAO.md)).
- In AIOPS-113 the bugs came from an isolated author; their files were recorded with SHA-256 and checked by grep against the earlier tests before the run.
- Raw Loki exports are versioned (`teste-loop/aiops-111/loki-export/`, `teste-loop/aiops-113/loki-export/`).
- Stop rule: below 2/3, stop after the last round and do not change the heuristic during the measurement.

**Security (AIOPS-101, plan in [`teste-loop/aiops-101/PLANO.md`](teste-loop/aiops-101/PLANO.md)):**
- Alert text, log lines and API/tool responses are treated as untrusted data. In LLM prompts they go inside `<untrusted_data>` blocks, with a system rule and neutralized markers ([`core/untrusted.py`](core/untrusted.py)).
- Alert and log fields are escaped in the card draft, Slack and Jira; in Loki, the stream label wins over a `service` field written in the log body.
- The service name does not choose the mitigator action: the heuristic sets a fault family and the mitigator maps it through a fixed table ([`tests/test_mitigator_fault_family.py`](tests/test_mitigator_fault_family.py)).

**Limits of these numbers:** proof of concept; actions are proposed, never executed; the LLM mode was not measured in this loop; toy services on a local Docker host, not production.

---

## Architecture

### Pipeline flow

```
 Alert / observability data (simulated or Databricks)
        │
        ▼
 TelemetrySanitizer ─── blocks adversarial payloads (reward hacking)
        │
        ▼
 Aggregator ─────────── Drain3 (logs) · 3-sigma (metrics) · p95 (traces)
        │
        ▼
 ContextCompressor ──── priority-based compression within the token budget
        │
        ▼
 RAG Retriever ──────── FAISS + sentence-transformers (384d)
        │
        ▼
 Orchestrator (state machine)
   IDLE → DETECTING → DIAGNOSING → MITIGATING → VERIFYING → RESOLVED
        ├─ Diagnoser ──────── ReAct loop with Claude (logs, metrics, traces, search)
        ├─ PreValidator ───── blast radius and risk score
        ├─ VersionValidator ─ version and CVE checks
        └─ TNR ────────────── rollback if service health gets worse
        │
        ▼
 Postmortem (Markdown/JSON) · Slack · Jira
```

The project has one execution engine, the Blueprint Engine (V1): a typed graph in `blueprint/`, wired through `app/builders.py`. `python main.py` runs it by default. The old sequential V0 engine was retired in F5-4; `--pipeline-v1` is still accepted as a deprecated no-op.

### Layers

The code follows a layered (ports and adapters) architecture. Decisions are recorded in [`docs/adr/`](docs/adr/).

| Layer | Directory | Responsibility |
|-------|-----------|----------------|
| Domain | `domain/` | Immutable entities (`IncidentState`, `NormalizedAlert`, `MitigationAction`) with no external dependencies |
| Application | `application/ports/` | Ports (`LLMClient`, `IncidentStore`, `CredentialProvider`, `Reporter`) |
| Adapters | `adapters/` | Port implementations (Anthropic, in-memory storage, env credentials, reporters) |
| Interfaces | `interfaces/` | Entry points: HTTP, MCP and demo |
| Composition | `app/builders.py` | Composition root: builds and wires the dependencies |

---

## Quick start

### Prerequisites

- Python 3.12 or later
- (Optional) `ANTHROPIC_API_KEY` for LLM mode
- (Optional) Stable Rust toolchain to build the native extension

### Installation

```bash
git clone https://github.com/allanbrunobr/aiops-agent.git
cd aiops-agent

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` includes PyTorch, FAISS and `sentence-transformers`, so the first install downloads a few hundred MB.

### Minimal configuration

```bash
cp .env.example .env.local
# Edit .env.local and set ANTHROPIC_API_KEY (only needed in LLM mode)
```

### First run

```bash
# Offline demo after installation: no API call or model download
python main.py --no-llm --no-rag

# Full pipeline with Claude
python main.py
```

The default scenario (`payment-pool-exhaustion`) simulates connection pool exhaustion in `payment-svc` after a faulty deploy. The result is rendered in the terminal with `rich`, and the postmortem is written to `output/`.

- On the first run **with RAG enabled**, the embedding model (`all-MiniLM-L6-v2`) is downloaded from Hugging Face. Use `--no-rag` to skip this step or to run offline.
- In the default scenario, the CLI ends with **exit code `3`**. This is expected: the proposed mitigation has medium risk and waits for human approval. See [Exit codes](#cli-usage).

---

## CLI usage

```bash
python main.py [options]
```

| Option | Description | Default |
|--------|-------------|---------|
| `--no-llm` | Heuristic mode, no calls to Claude | off |
| `--no-rag` | Do not build the RAG index (faster startup) | off |
| `--rebuild-rag` | Rebuild the RAG index, ignoring the cache | off |
| `--compact` | Compact terminal output | off |
| `--scenario NAME` | `payment-pool-exhaustion`, `memory-leak` or `unknown-fault` | `payment-pool-exhaustion` |
| `--data-source SOURCE` | `simulated` or `databricks` | `simulated` |
| `--pipeline-v1` | **Deprecated no-op**: the Blueprint Engine (V1) is the only pipeline | — |
| `--config FILE` | YAML file with analysis thresholds | `config/defaults.yaml` |
| `--output-dir DIR` | Postmortem output directory | `output/` |
| `--output-format FORMAT` | `markdown`, `json` or `both` | `markdown` |
| `--tracker TRACKER` | Create an issue after diagnosis (`jira` or `none`) | no tracker |

> `--data-source databricks` cannot be combined with `--scenario`.

**Exit codes**

| Code | Meaning |
|------|---------|
| `0` | Pipeline completed with no regression and no action awaiting approval. Without a post-action health measurement, TNR reports `not_verified`, not success |
| `1` | Invalid arguments, or an unrecoverable error in a pipeline stage |
| `2` | TNR `regression`, `rollback_complete` or `error` (post-action health worse, rolled back, or measurement unreliable) |
| `3` | Action awaiting human approval: blocked/`NEEDS_REVIEW` by the safety layer, or proposed but not verified |

Precedence: **2 > 3 > 0** (regression wins over approval). Full matrix: [`docs/exit-codes.md`](docs/exit-codes.md).

### Terminal state: `RESOLVED` vs `AWAITING_APPROVAL`

The run's final state is classified by a pure function (`domain/terminal_state.py::classify_terminal`, labels in `interfaces/cli/exit_codes.py`):

| State | `success` | When |
|-------|-----------|------|
| `RESOLVED` | `true` | TNR was **measured** (`verification_mode` `real`/`measured`) and succeeded; or the proposed action is read-only and auto-approved by policy (`APPROVED`: no human approval required + LOW risk + allowlist); or no action was proposed |
| `AWAITING_APPROVAL` | `false` | An action was proposed but not verified by a measurement (`not_verified`, or TNR `simulated`), or the safety verdict is `NEEDS_REVIEW` → exit `3` |
| `FAILED` | `false` | TNR `regression`, `rollback_complete` or `error` → exit `2` |

There is never `RESOLVED` + `success=true` with an unverified TNR and a pending action. Since TNR is simulated in this prototype, the default scenario ends `AWAITING_APPROVAL` with exit `3` — that is the honest outcome, not a failure of the run. Matrix and rationale: [`docs/exit-codes.md`](docs/exit-codes.md).

### Human feedback on mitigations

An operator can record whether a mitigation (a skill) was useful. The verdict (`approved`/`rejected`) is stored in a `mitigation_feedback` table and fed into that skill's score (`rag/memory.py::record_mitigation_feedback`, EMA with α=0.3), so it influences ranking over time.

```bash
python main.py --feedback-skill seed-connection-pool \
               --feedback-incident INC-123 \
               --feedback-decision rejected \
               --reviewer alice --reason "did not help"   # --reviewer defaults to 'operator'; --reason is optional
```

The three `--feedback-*` flags go together (otherwise exit `1`). This mode does not run the pipeline; it prints the new score and exits `0` (unknown skill: exit `1`). **Honest scope:** the feedback is a signal of *perceived usefulness*. It does not replace measured TNR, a single verdict shifts a score without fixing it, and `--reason` is audit text only (not validated). Details: [`docs/human-feedback-loop.md`](docs/human-feedback-loop.md).

---

## Vigia Barato — continuous monitoring

`--monitor` mode: a **cheap** layer (zero tokens, no LLM) watches metric series tick by tick (EWMA + trend + ETA to saturation). Only when it predicts saturation does it **escalate** to the **deep** layer (V1 diagnosis, the same Blueprint Engine). Full guide: [`docs/continuous-monitor.md`](docs/continuous-monitor.md).

```bash
# Replay a CSV (simulated clock, no real waiting); 5 ticks
python main.py --monitor --source csv://path/to/metrics.csv --ticks 5 --no-llm

# Prometheus (real clock and sleep; runs until Ctrl+C if there is no --ticks)
python main.py --monitor --source prometheus://localhost:9090 --interval 60 --no-llm

# End-to-end demo on the HPA scenario (writes the CSV to a temporary directory)
python scripts/run_continuous_demo.py
```

| Flag | Description | Default |
|------|-------------|---------|
| `--monitor` | Turns the mode on (exclusive: does not combine with `--scenario`, `--data-source databricks`, `--tracker`) | off |
| `--source URL` | Required: `csv://<file>` or `prometheus://<url>` | — |
| `--interval SECONDS` | Interval between ticks (> 0) | `60` |
| `--ticks N` | Runs N ticks and exits | no limit |
| `--monitor-service NAME` | Service reported in the escalation | `hpa-demo` |

**`--monitor` exit codes:** `0` no escalation · `1` invalid arguments/source or failure · `3` an escalation happened (human approval required).

**Escalation governance (EG1).** The "one open incident → one diagnosis" deduplication of `EscalationHook` can be **persisted across restarts**, but it is *opt-in*: only with `state_path` (`EscalationHook(..., state_path=...)`); without it everything stays in memory. There is no CLI flag for this. The monitor also exposes a *self-health* (`ContinuousMonitor.health`: ticks processed, escalations, last escalation, source state `OK`/`FAIL` and consecutive failures), written to the log. This is governance of the watcher itself, not high availability. Code: `pipeline/continuous_monitor.py`.

**Observed-load check (AL1).** The synthetic backtest is circular (calibrated and measured on the same generator). For *this* check the circularity was broken: `scripts/observed_workload.py` starts a capped "leaker" subprocess (≤ 250 MB, ≤ 90 s), measures its **real** RSS via `ps -o rss=` (an OS number, not our formula) and replays the CSV through `ContinuousMonitor`.

```bash
python -m scripts.observed_workload --output-dir /tmp/obs
```

**Honest label:** this is an *observed controlled experiment* — 1 metric (RSS), 1 ramp, 1 dev machine — and it is **not** production recall/precision, nor does it validate the monitor under real service load. Lead times observed in the recorded measurements: ≈ 20 s (150 MB in 30 s) and ≈ 53 s (200 MB in 60 s); they vary by machine. Details and limits: [`docs/vigia-barato-backtest.md`](docs/vigia-barato-backtest.md#checagem-independente-carga-observada).

**Honest scope.** This is a proof of concept: the data is simulated, the flow is fail-closed, and the monitor **never executes against infrastructure** — it only proposes (TNR verification always `simulated`) and every action requires human approval. There is no claim of 24/7 production operation. Measured recall/precision/lead time are in [`docs/vigia-barato-backtest.md`](docs/vigia-barato-backtest.md), with their limits (e.g. HPA is not detected on every seed).

---

## Demo dashboard

A web dashboard that simulates incidents in real time. The backend (FastAPI + WebSocket) and the static frontend are served by the same process.

```bash
source .venv/bin/activate
python interfaces/demo/server.py            # default port: 47891
python interfaces/demo/server.py --port 8080
```

Open **http://localhost:47891/demo/**.

> Use the virtualenv interpreter (`.venv/bin/python`). With the system Python, dependencies such as `structlog` may be missing. In that case the log shows `SlackNotifier init falhou` and the demo pipeline may be incomplete.

**Security defaults:** the demo binds to `127.0.0.1`. Mutation endpoints
(`start`/`stop`/`reset`/`compare`/`speed`) are open in dev mode; set
`AIOPS_DEMO_TOKEN` to require the `X-Demo-Token` header on them (recommended
before exposing the server beyond localhost). Slack notifications are
**dry-run by default** — real sends require both `SLACK_BOT_TOKEN` and the
explicit opt-in `AIOPS_DEMO_SLACK_REAL=1`. The webhook server follows the same
opt-in pattern via `AIOPS_WEBHOOK_SLACK_REAL=1`.

### Scenarios

| Scenario | Simulated duration | Behavior |
|----------|--------------------|----------|
| Payment Pool Exhaustion | 32 min | `connection_pool_active` rises from 5% to 86% along a logistic curve |
| Pool Exhaustion + Recovery | 40 min | Pool exhaustion; at minute 25 the Ops team raises `max_connections` and the system recovers |
| JVM Memory Leak | 60 min | `memory_used_mb` grows linearly from 2048 MB to 7987 MB |
| Unknown Fault Mode | 40 min | Unseen log templates appear at minute 5; latency spikes at minute 10 |

Each tick of logs, metrics and traces is streamed over WebSocket. When the risk score crosses the threshold, the agent runs the diagnosis and proposes a fix.

### Narrative mode (`/demo/story`)

A page for presentations. It uses the same WebSocket and overlays a Portuguese narrative on each phase (`PLAYING → DEGRADING → WARNING → ALERT → INCIDENT → RESOLVED`), with a simulated Slack message, projected financial impact and an animated timeline.

```
http://localhost:47891/demo/story?scenario=payment-pool-exhaustion
http://localhost:47891/demo/story?scenario=payment-pool-recovery
```

Only these two scenarios have a narrative. The others show only the technical panels. The narrative content is available at `GET /demo/api/narrative/{scenario}`.

### Native window (macOS, optional)

```bash
.venv/bin/pip install pywebview
.venv/bin/python interfaces/demo/desktop_app.py
```

The launcher starts the server in a subprocess, waits for `/demo/` to respond and opens a WebKit window. The server stops when the window is closed.

### Optional demo features

- **LLM diagnosis**: set `ANTHROPIC_API_KEY` in `.env.local`. Without the key, the demo uses heuristics.
- **Slack notifications**: set `SLACK_BOT_TOKEN` and `SLACK_CHANNEL`. The demo publishes the `prediction.warning`, `prediction.critical`, `diagnosis.completed` and `incident.resolved` events.

---

## Slack notifications

`SlackNotifier` posts the incident to the channel as soon as the pipeline starts, tracks the progress of each stage and posts the diagnosis at the end. The diagnosis includes the root cause, evidence, confidence, risk level, *blast radius* and the proposed fix. The screenshots below come from a test workspace.

<img src="docs/screenshots/slack-connection-pool.png" alt="AIOps Agent Bot messages in #aiops-alerts: incident opened and full diagnosis of a connection pool exhaustion" width="760">

<details>
<summary>More diagnoses (expired TLS certificate, memory leak, RBAC)</summary>

<br>

<img src="docs/screenshots/slack-circuit-breaker.png" alt="Diagnosis: an expired mTLS certificate opens the payment-gateway circuit breaker" width="760">

<img src="docs/screenshots/slack-oom-tls.png" alt="Diagnoses: memory leak with OOMKilled and an expired TLS certificate" width="760">

<img src="docs/screenshots/slack-rbac-403.png" alt="Diagnosis: a wrong RBAC role mapping causes HTTP 403 on write operations" width="760">

</details>

To set up a real Slack App, see [`infra/SLACK-SETUP.md`](infra/SLACK-SETUP.md). To test without a workspace, use the mock described in [Local Docker environment](#local-docker-environment).

---

## Configuration

### Environment variables

The CLI, the demo and the local webhook server load `.env.local` and then `.env` from the repository root (`config/env.py`). Variables already set in the process win, and `.env.local` wins over `.env`. Copy [`.env.example`](.env.example). The OAuth HMAC secret, when set, is `AIOPS_MCP__OAUTH__JWT_SECRET` and must be at least 32 bytes.

MCP and A2A authentication (`mcp.auth_method` in `config/defaults.yaml`):

- `oauth21`: Bearer JWT issued by the built-in authorization server through a PKCE authorization-code flow — `POST /auth/authorize` (client id, scopes, `code_challenge`, `audience`) returns a one-shot code; `POST /auth/token` (code + `code_verifier`) returns the token. Tokens carry `iss` and an `aud` of `mcp` or `a2a`; the other surface rejects them. Signing is HS256, or RS256 when `private_key_path`/`public_key_path` are set (the JWKS endpoint publishes the key in use).
- `header` (default): `X-Client-Id` **and** `X-Client-Secret` are required and compared in constant time. The shipped clients have an empty `secret`, so nothing authenticates until you set one (YAML or `AIOPS_MCP__OAUTH__ALLOWED_CLIENTS`).
- `federated`: Bearer JWT from the OIDC issuers listed in `trusted_issuers`; unknown `kid` is rejected after a single JWKS refresh.

On the SSE transport, `POST /mcp/messages` only accepts messages from the principal that opened the session; another authenticated client gets `404`, as if the session did not exist.

Build the optional Rust extension with the same interpreter you use to run tests:

```bash
maturin build --release --interpreter .venv/bin/python --manifest-path rust/Cargo.toml
```

`tests/rust` is skipped when `_aiops_rust` is not installed. `uv.lock` records the resolved dependencies; use `uv sync --frozen` to reproduce them.

| Variable | Purpose | Required |
|----------|---------|----------|
| `ANTHROPIC_API_KEY` | Diagnosis with Claude | Only in LLM mode |
| `AIOPS_LLM_MODEL` | Claude model (default: `claude-sonnet-4-20250514`) | No |
| `SLACK_BOT_TOKEN` / `SLACK_CHANNEL` | Slack notifications | No |
| `SLACK_API_BASE_URL` | Alternative Slack API URL (for example, the mock in `infra/`) | No |
| `GRAFANA_WEBHOOK_TOKEN` | Grafana webhook authentication | No |
| `DATABRICKS_HOST` / `DATABRICKS_TOKEN` / `DATABRICKS_WAREHOUSE_ID` | `--data-source databricks` | Only with Databricks |
| `JIRA_URL` / `JIRA_EMAIL` / `JIRA_API_TOKEN` / `JIRA_PROJECT_KEY` | `--tracker jira` | Only with Jira |

> Never commit `.env*` files with real credentials. `.gitignore` already excludes them.

### Configuration files

- [`config/defaults.yaml`](config/defaults.yaml): analysis thresholds, Blueprint Engine, webhook, Slack and MCP settings. Values can be overridden by environment variables named `AIOPS_<SECTION>__<FIELD>` (prefix `AIOPS_`, nesting with `__`; for example, `AIOPS_MCP__OAUTH__JWT_SECRET`).
- `rag` block in `config/defaults.yaml`: domain reranker (`reranker_enabled`, Tier 1 signal fusion), optional cross-encoder (`cross_encoder_enabled`, downloads a Hugging Face model), Chain-of-Thought retriever (`cot_enabled`) and the per-service `service_criticality_map` consumed by the reranker.

---

## Integrations

| Integration | Location | Notes |
|-------------|----------|-------|
| Slack | `interfaces/http/notifications/slack.py` | Progressive Block Kit, exponential retry and local fallback in `output/`. Guide: [`infra/SLACK-SETUP.md`](infra/SLACK-SETUP.md) |
| Jira | `tools/jira_tracker.py` | Enabled with `--tracker jira` |
| Databricks | `tools/databricks_connector.py` | Real data source via `--data-source databricks` |
| MCP | `interfaces/mcp/` | Tools `diagnose_incident`, `validate_action` and `search_incidents`. stdio and SSE transports, with rate limiting, OAuth 2.1 (PKCE) and session binding |
| A2A | `interfaces/http/routes/a2a.py` | Agent-to-agent API mounted by the HTTP app |
| Webhooks | `interfaces/http/webhook/` | Normalizers for Grafana, PagerDuty and Databricks, with deduplication |

MCP server over stdio (Claude Desktop and local use):

```bash
python -m interfaces.mcp.server
```

HTTP app (health, A2A, OAuth server and, when `mcp.enabled: true` with `transport: sse`, MCP over SSE), on `127.0.0.1:47893` by default:

```bash
python -m interfaces.http                      # --host, --port, --config
```

A2A requires a Bearer JWT, and the OAuth server is mounted only when a signing key is configured (see [`SECURITY.md`](SECURITY.md)). MCP over SSE is off by default; when enabled, its default `auth_method` is `header`. Knowledge routes require the `aiops:knowledge` scope; admin routes and agent metrics require `aiops:admin`. The accuracy and pipeline-history routers are not mounted.

### Agent self-telemetry

`AgentTelemetry` (`core/agent_telemetry.py`) counts the agent's own activity: LLM calls, input/output tokens, latency (p50/p90/p99) and escalations. The HTTP app shares one collector with its A2A and MCP diagnosis pipelines. `GET /metrics` returns Prometheus text; `GET /api/v1/metrics/agent` returns JSON. Both require a bearer JWT with `aiops:admin`.

> **Honest scope:** these are in-memory counters of one process (reset on restart), useful to see what the agent costs — not a monitoring backend. CLI runs, separate webhook workers and monitor escalations in other processes do not contribute to these counters. Token counts depend on the response carrying `usage`; calls without usage still count toward calls and latency.

---

## Rust extension (optional)

The performance-critical stages (`log_parser`, `metric_filter`, `trace_filter`, `context_compressor`, `telemetry_sanitizer`, `cusum_ewma`, `trace_predictor`) have Rust implementations exposed through PyO3 as the `_aiops_rust` module. Without the extension, the pipeline falls back to the Python implementations automatically.

```bash
scripts/build_rust.sh            # development build into .venv
scripts/build_rust.sh --release  # optimized build (required for benchmarks)
cargo test --manifest-path rust/Cargo.toml
```

---

## Tests and CI

Test tools are separate from runtime dependencies. From the repository root:

```bash
uv sync --frozen --no-install-project --group test
source .venv/bin/activate
python -m pytest tests/                                # full suite
python -m pytest tests/ -m unit                        # unit tests (no ML, no API)
python -m pytest tests/ -m "integration or snapshot"   # integration and snapshot tests
```

Available markers: `unit`, `integration`, `snapshot` and `slow`, defined in `pyproject.toml`.

The tests in `tests/rust/` require the [Rust extension](#rust-extension-optional) to be built. Without it, run `python -m pytest tests/ --ignore=tests/rust`. The performance benchmark only passes with the `--release` build.

The [`.github/workflows/ci.yml`](.github/workflows/ci.yml) workflow checks lint and types, unit tests, integration and snapshots, real RAG, and the Rust extension (format, Clippy, tests and Python parity). A security job checks locked dependencies with pip-audit and cargo audit, and scans Python with Bandit. The real-RAG job downloads and caches embedding models; no LLM API key is required.

To reproduce CI locally:

```bash
scripts/ci-local.sh              # all jobs
scripts/ci-local.sh unit         # a single job: unit | integration | rust
```

---

## Local Docker environment

The [`infra/`](infra/) directory starts an end-to-end environment for testing alert intake: an exporter simulates `payment-svc` metrics, Prometheus scrapes them, Grafana evaluates the alert rules and sends a webhook to the AIOps Agent. A Slack API mock is included.

```bash
docker compose -f infra/docker-compose.yaml up -d --build   # Prometheus, Grafana, exporter and Slack mock
GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local python infra/run_webhook_server.py   # port 47890
bash infra/test-webhook.sh                                  # sends a simulated Grafana alert
```

| Service | Address |
|---------|---------|
| Grafana | http://localhost:3001 (`admin` / `aiops123`) |
| Prometheus | http://localhost:9090 |
| Metrics exporter | http://localhost:9101/metrics |
| Slack mock | http://localhost:47892/_mock/messages |
| Webhook server | http://localhost:47890/health |

To send notifications to the mock instead of the real Slack, set `SLACK_API_BASE_URL=http://localhost:47892/api/` and `SLACK_BOT_TOKEN=xoxb-mock-token`. The full walkthrough is in [`infra/README.md`](infra/README.md).

---

## Repository layout

```
aiops-agent/
├── main.py              # CLI and pipeline orchestration
├── agents/              # Orchestrator, Diagnoser, Detector, Mitigator, skill router/evolver, A2A client
├── pipeline/            # Sanitizer, parsers, filters, aggregator, compressor, predictors and risk scoring
├── rag/                 # FAISS indexing, retrievers, reranker, query expansion and memory
├── safety/              # PreValidator, TNR, VersionValidator and auditing
├── blueprint/           # Blueprint Engine (pipeline as a typed graph)
├── domain/              # Immutable domain entities
├── application/ports/   # Application-layer ports
├── adapters/            # Port implementations (LLM, persistence, credentials, reporters)
├── app/                 # Composition root
├── interfaces/
│   ├── demo/            # Web dashboard (FastAPI + WebSocket) and narrative mode
│   ├── http/            # FastAPI app: health, webhooks, notifications, A2A, admin
│   └── mcp/             # MCP server (stdio/SSE) and rate limiter
├── auth/                # OAuth 2.1, PKCE, JWT/OIDC validation
├── core/                # Logging, lifecycle and shared protocols
├── config/              # YAML configuration and loader (pydantic-settings)
├── data/                # Simulated scenarios, models, knowledge base and golden sets
├── tools/               # Connectors (Databricks, Jira, Slack, FAISS)
├── validation/          # Validation runner and scenarios (RAG, knowledge)
├── rust/                # Native extension `_aiops_rust` (PyO3)
├── infra/               # Docker environment (Prometheus, Grafana) for local testing
├── scripts/             # Rust build, local CI and scenario generator
├── tests/               # Unit, integration and snapshot tests
└── docs/                # Architecture, ADRs, guides and reference papers
```

To create a new incident scenario, use `scripts/new_scenario.py` and the template in [`docs/contributing/scenario-template.md`](docs/contributing/scenario-template.md).

---

## Academic references

| Technique | Paper | Where it is used |
|-----------|-------|------------------|
| State machine orchestration with rollback | STRATUS (NeurIPS 2025) | `agents/orchestrator.py`, `safety/tnr.py` |
| Iterative ReAct diagnosis with tools | OpsAgent (2025) | `agents/diagnoser.py` |
| Multi-signal correlation (logs, metrics, traces) | RCACopilot (Microsoft, 2024) | `pipeline/aggregator.py` |
| Priority-based context compression | Acon (2025) | `pipeline/context_compressor.py` |
| Token budget allocation for observability | AOI (2025) | `pipeline/context_compressor.py` |
| Tool-assisted RAG for RCA | TAMO (2025) | `rag/` |
| Defense against adversarial telemetry (AIOpsShield) | When AIOps Become "AI Oops" (2025) | `pipeline/telemetry_sanitizer.py`, `safety/` |

The papers are cited by title in [`docs/index.md`](docs/index.md). The PDF files are not in the repository.

---

## Known limitations

- **Webhook diagnoses run without LLM or RAG.** By default `PipelineRunner` uses simulated telemetry (fixed sample logs, metrics and traces); only alerts labelled `aiops_telemetry=loki` use real log lines from Loki. Alert metadata is real; with simulated telemetry the diagnosis is not evidence about the sending service.
- **The `--no-llm` heuristic does not diagnose new kinds of failure.** 0/3 on unknown families (AIOPS-109) and 0/2 on bugs with new keyword wording (AIOPS-113); see [Alert loop: measured results](#alert-loop-measured-results). The LLM mode was not measured in that loop.
- **Terminal state ≠ validated fix.** With TNR simulated, a proposed action ends `AWAITING_APPROVAL` (exit `3`); `RESOLVED` is reserved for measured TNR or read-only auto-approved actions.
- **The detection numbers are not production numbers.** The Vigia backtest is synthetic (circular); the observed-load check (AL1) is one controlled RSS ramp on one machine. Neither is recall/precision on real services, and the monitor has not been run 24/7 in production.
- Escalation state persistence (EG1) is opt-in via the API only (no CLI flag); agent self-telemetry is process-local.
- This is a **proof of concept**. Mitigation actions are proposed and validated, but they are not executed against real infrastructure.

---

## Further documentation

| Document | Contents |
|----------|----------|
| [`docs/index.md`](docs/index.md) | Documentation index |
| [`docs/architecture.md`](docs/architecture.md) | Architecture decisions, state machine and safety layers |
| [`docs/development-guide.md`](docs/development-guide.md) | Development environment and conventions |
| [`docs/exit-codes.md`](docs/exit-codes.md) | Terminal state (`RESOLVED`/`AWAITING_APPROVAL`/`FAILED`) and TNR × exit code matrix |
| [`docs/human-feedback-loop.md`](docs/human-feedback-loop.md) | Human feedback loop on mitigations (FB1) |
| [`docs/continuous-monitor.md`](docs/continuous-monitor.md) | Vigia Barato guide |
| [`docs/vigia-barato-backtest.md`](docs/vigia-barato-backtest.md) | Synthetic backtest and independent observed-load check (AL1) |
| [`docs/adr/`](docs/adr/) | Architecture Decision Records |
| [`infra/README.md`](infra/README.md) | Local Docker environment (Grafana, Prometheus, Slack mock) |
| [`infra/SLACK-SETUP.md`](infra/SLACK-SETUP.md) | Setting up a real Slack App |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Contribution guide |

---

## License

Distributed under the MIT License. See [`LICENSE`](LICENSE) for details.
