# Auditoria da Sessão — aiops-agent

> **Propósito deste documento.** Registro completo e honesto de tudo o que foi feito nesta sessão de trabalho no repositório `aiops-agent`, para que **outros modelos** possam analisar o trabalho, **encontrar falhas** e **sugerir melhorias**. Está organizado para revisão crítica: cada fase traz commits reais, o que mudou, por quê, e a evidência de verificação. A seção [§7 Fraquezas e riscos conhecidos](#7-fraquezas-e-riscos-conhecidos-leia-com-ceticismo) e a [§9 Eixos de revisão sugeridos](#9-eixos-de-revisão-sugeridos-para-modelos-analisadores) são o ponto de partida para quem vai auditar.
>
> **Repositório:** `github.com/allanbrunobr/aiops-agent` (público, MIT).
> **Estado final verificado:** `HEAD = origin/main = 76ee36d` (sync 0/0). CI **5/5 jobs verde** (badge `passing`). Suíte unit **2213 passed / 7 skipped**; snapshot **17 passed**; `mypy` **Success** em produção (121 files) + tests/scripts (219 files); `ruff check` + `ruff format` limpos.
> **Datas da sessão:** 2026-11-19 → 2026-11-30.
> **Modelo que escreveu o código:** Claude (sonnet) via workers isolados; coordenação/revisão/gates por Pi (Qwen). Ver [§8 Lições de processo](#8-lições-de-processo-importante-para-confiabilidade-da-auditoria).

---

## 1. O que é o aiops-agent (contexto para o revisor)

Agente de **AIOps** (AI for IT Operations) local-first que **detecta → diagnostica → propõe mitigação → verifica → reporta** incidentes em sistemas (foco: microserviços / Kubernetes / autoscaling HPA). Princípios de projeto:

- **Local-first / fail-closed.** Roda offline com heurística (`--no-llm --no-rag`, custo zero). LLM é opcional e tem **orçamento de chamadas** (budget) que propaga em vez de cair silenciosamente em heurística.
- **TNR simulado, nunca executa infra real.** O "Test-Then-Remediate" / validação de segurança é **simulado**; o agente **propõe** e exige **aprovação humana** (exit code 3 = `EXIT_APPROVAL_NEEDED`). Nada de `kubectl apply` real. (`SECURITY.md`.)
- **Duas camadas de monitoramento ("Vigia Barato").** Camada **barata** contínua (poll de métricas + matemática pura, **zero token LLM**) que **escala** para a camada **profunda** (LLM/diagnóstico) só quando o risco justifica.
- **Preditivo.** EWMA slope → ETA até um limiar; score de risco; detector de saturação (platô no teto de réplicas do HPA).
- **RAG local.** `sentence-transformers` + FAISS para recuperação de conhecimento; reranker e Chain-of-Thought retriever opcionais.
- **Extensão Rust (PyO3).** Bridges paramétricas para log parser / metric predictor / trace predictor, com **paridade Rust↔Python** testada.

### 1.1 Arquitetura em camadas (clean architecture)
```
domain/         entidades + invariantes (incident_state, terminal_state)
application/    casos de uso + ports (postmortem, telemetry_sources, incident_memory)
core/           LLM JSON parsing, budget
pipeline/       métrica/preditivo/risco/monitor (metric_predictor, risk_scorer,
                risk_tracker, predictive_stage, saturation_detector, continuous_monitor)
blueprint/      BlueprintEngine (V1) — nodes + adapters (state_adapter, pipeline_nodes)
agents/         diagnoser, mitigator, orchestrator
safety/         pre_validator, version_validator, TNR
rag/            indexer, retriever, reranker, cot, memory (SQLite)
tools/          conectores (prometheus_connector, csv_metrics_source, databricks)
interfaces/     cli (main.py, args, monitor_runner), http (api, auth, mcp, a2a), demo
data/           geradores de cenário stdlib-only (memory_leak, hpa_saturation)
validation/     golden + backtests
scripts/        ci-local.sh, jira_sync.py, backtest_*.py, observed_workload.py
rust/           extensão PyO3 (7 módulos)
```
**Gate de tipo (`mypy`)** cobre `domain application core pipeline safety agents tools data interfaces` (produção) e, ao final da sessão, também `tests scripts`. **Gate de comportamento:** suíte `unit` (stdlib-only, sem ML), `snapshot` (17 contratos de saída), `integration`, `real_rag` (modelo real), `e2e` (Playwright).

### 1.2 Exit codes (contrato CLI)
`0` sucesso · `1` erro · `2` regressão · `3` aprovação humana necessária (fail-closed seguro). Definidos em `interfaces/cli/exit_codes.py`.

---

## 2. Escopo e linha do tempo da sessão

A sessão começou com um **merge grande** e seguiu por épicos de melhoria, todos implementados por workers Claude isolados (1 contexto fresco por tarefa) e verificados independentemente. Ordem cronológica dos commits (mais antigo → mais novo):

| Fase | Commits (intervalo) | Tema |
|---|---|---|
| 0 | `df7f71c` | Merge `origin/main` → `improvement-plan` (97 conflitos) + FF main + push |
| 1 | `417a3a2`→`62954b0` | Fix de segurança ML (torch/transformers/sentence-transformers) |
| 2 | `28ad0c8`→`2cc3dc0` | **Vigia Barato** — 10 tarefas + fix (VB-T1, D1–D5, VB1–VB4, VB4-FIX) |
| 3 | `2f9a0d4`→`c799d95` | **Monitor operável** (OP1–OP4: flags, runner, demo, docs) |
| 4 | `5a8a339`→`9cc13cd` | Correções do review adversarial (RF1–RF3) |
| 5 | `81ec822`→`cc5c4eb` | **Épico robustez** — 14 tarefas (Eixos A/B/C) |
| 6 | `704faa2`→`66a205a` | Débitos técnicos (TD1 stub Rust, TD2 seeds 50, TD3 circularidade) |
| 7 | `3a40535`,`cb4acbe` | Sync automático `feature_list` → board Jira AIOPS |
| 8 | `afaf559`→`dcee287` | **F5-4 aposentar V0** (P1–P6 + P5a/P5b paridade) |
| 9 | `c8ddef4` | B5 estado terminal honesto + matriz exit codes (AIOPS-76) |
| 10 | `02ee982`→`d1196f5` | **Higiene mypy produção** fully strict (AIOPS-98/99) |
| 11 | `431de3d`→`d1bfef7` | **Higiene mypy tests/scripts** zero (HY1–HY4b) |
| 12 | `42875f2`→`940cc06` | **Observabilidade** (ST1 auto-telemetria, EG1 persistência) |
| 13 | `8dbe920`→`8ffe476` | **Validação observada** (B relabel circularidade, AL1 carga real) |
| 14 | `492eeb0`→`76ee36d` | **Loop de feedback humano** (FB1 CLI, FB2 postmortem) |
| 15 | `75126d1`,`1cdbdbc` | DOC README features recentes |
| 16 | `112f8a5`→`3c65c98` | Fixes de CI (format/test/clippy + ML-isolation) → CI 5/5 verde |

---

## 3. Detalhe por fase (commits reais + o quê + por quê + evidência)

### Fase 0 — Merge `origin/main` → `improvement-plan` (`df7f71c`)
- **O quê:** merge de `origin/main` (`3195fc2`) no branch de melhorias (`acb05f8`), **97 conflitos** resolvidos (clusters D1–D9: auth, layering, TNR, postmortem, databricks, env/config, display/rust).
- **Decisões-chave (load-bearing):**
  - **Auth:** `verify_iss`/`verify_aud` em resource servers MCP/A2A; Bearer JWT obrigatório em rotas knowledge/admin; allowlist read-only bloqueia `&` background e redirect `</>`.
  - **Layering:** `LLMBudgetExceeded` movido para `core`; budget propaga pelo orchestrator (sem fallback heurístico silencioso).
  - **TNR (D-TNR):** `SafetyOrchestrator.validate` Camada 3 — ação destrutiva não-medida é **bloqueada**; benigna → `NOT_VERIFIED` (não bloqueia); exceção → `{"verified":False,"passed":False}`. `simulate_tnr_verification` replan-on-regression.
  - **Postmortem:** template coerente portado; re-exports `create_incident`/`step_skill_learning`.
  - **RAG:** CoT por-run (thread-local), retriever reentrante; caches keyed por modelo.
- **Verificação (M1, container linux):** unit 1836 / integration 152 / snapshot 17 / e2e Playwright 10 / Rust cargo 56 + clippy `-D warnings` + fmt; smokes V0/V1/V1+RAG exit 3.
- **Entrega:** FF `main` + push (`3195fc2..df7f71c`).

### Fase 1 — Fix de segurança ML (`417a3a2`, `aad6554`, `3d48c0f`, `62954b0`)
- **O quê:** bump `sentence-transformers>=5.6,<6.0` (lock 5.7.0), `transformers>=5.10,<6.0` (lock 5.23.0; 5.10.0 estava **yanked**), `torch>=2.13,<2.14` (lock 2.13.0+cu130, exigido por tf 5.23). Removido kwarg `num_workers` de `SentenceTransformer.encode` (st 5.x rejeita).
- **Por quê:** 44 alertas Dependabot (16 GHSA únicos × 3 manifests), todos em deps ML do RAG. Após: **0 alertas abertos / 47 fixed**.
- **Restrição de plataforma descoberta:** host `m1-docker` é **Intel x86_64 macOS**; torch dropou macOS Intel após 2.2.2 → **não roda torch>=2.6 nativo**. Solução: container `linux/amd64` para testes real-RAG (commit `e162345` na Fase 5).
- **⚠️ Para o revisor:** o bump de torch para 2.13+cu130 (CUDA 13) foi aceito; verificar implicação para hosts sem GPU/CUDA13 e o tamanho do download.

### Fase 2 — Vigia Barato (`28ad0c8`→`2cc3dc0`)
Motor preditivo + monitor contínuo barato. 10 tarefas + 1 fix:
- **VB-T1** (`1dd9d63`): `data/hpa_saturation_scenario.py` — cenário fictício `KubeHpaMaxedOut` (stdlib-only). 4 fases: normal 2h / creep 10h / saturação 6h / restart. `MEMORY_REQUEST=512Mi`, target 0.80, max 10 / min 2 réplicas, intervalo 60s, ~1140 amostras, rótulos `incident_start`/`maxed_out_at`/`restart_at`, export CSV.
- **D1** (`5190776`): clamp de sinais — log negativo (`risk_scorer`) e baseline de latência zero (`trace_predictor`).
- **D2** (`da87291`): ETA em **minutos** (`sample_interval_minutes` + EWMA current) e threshold ligado em `predictive_stage`. `compute_ewma_slope(points, span=10, threshold=None, sample_interval_minutes=None)` backward-compatible. Paridade Rust testada.
- **D3** (`b1caebf`): controle de falsos positivos — slope **relativo** opt-in + portões mínimos.
- **D4** (`3ddc721`): `pipeline/saturation_detector.py` `detect_saturation(points, ceiling)` — platô no teto (≥95% ceiling, variância baixa, ≥K amostras) integrado a `predictive_stage`/`risk_scorer`.
- **D5** (`4bcdb59`): `scripts/backtest_predictive.py` + golden + teste `slow` — recall/precision/lead-time.
- **VB1** (`3f310d8`): adapters `MetricsSource` — `tools/prometheus_connector.py` (timeout+retries) e `tools/csv_metrics_source.py`. Porta `application/ports/telemetry_sources.py:13`.
- **VB2** (`3b37670`): `pipeline/continuous_monitor.py` `ContinuousMonitor` — loop barato **sem LLM**, tick determinístico, config `monitor.*`.
- **VB3** (`54554ce`): escalada à camada profunda + aviso Slack **dry-run default** (`AIOPS_MONITOR_SLACK_REAL=1` para real).
- **VB4** (`62b565a`): `scripts/backtest_continuous.py` — lead time, recall, zero FP em flat/ruído.
- **VB4-FIX** (`2cc3dc0`): **HPA recall 0.4→1.0** via sinal de **nível sustentado** (utilização crônica acima do alvo) + correção do mean lead-time (mean 183.6 ≥ min 171). precision 1.0, zero FP.
- **⚠️ Para o revisor:** o backtest é **sintético e circular** (gera e valida no mesmo gerador) — ver §7.1. O lead time de ~171–183 min parece grande; verificar se o sinal de nível sustentado não é cedo demais em dados reais.

### Fase 3 — Monitor operável (`2f9a0d4`→`c799d95`)
- **OP1** (`2f9a0d4`): flags `--monitor/--source/--interval/--ticks/--monitor-service` + validação (`args.py`).
- **OP2** (`1a5a287`, `da2b89e`): `interfaces/cli/monitor_runner.py` `run_monitor` + wiring `main.py --monitor`. `KeyboardInterrupt` logado (guard silent-failure).
- **OP3** (`1a09afd`): `run_continuous_demo.py` + smoke (demo contínua simulada).
- **OP4** (`c799d95`): `docs/continuous-monitor.md`.
- **Bug real encontrado pelo pi-lens** (`93f5cd1`): em `continuous_monitor.tick()`, variável `level` tinha dois tipos (float nível-alvo no loop, depois str|None de `get_event_level`). Corrigido para `target_level`/`level`. **mypy pegou; os 1909 testes não.** Ilustra o valor do type-check por edit.

### Fase 4 — Correções do review adversarial (`5a8a339`→`9cc13cd`)
Review cético executado (unit 1961 / targeted / slow). Findings:
- **RF1** (`5a8a339`): Ctrl+C na subida do runner não dá mais `UnboundLocalError` (handler retorna `EXIT_SUCCESS`).
- **RF2** (`440aba2`): `--profile auto|hpa|generic` para tuning HPA explícito (backward-compat).
- **RF3** (`9cc13cd`): benchmark Rust 3x só roda com `AIOPS_RUST_RELEASE` (skip em build dev).
- **⚠️ Findings não corrigidos (documentados):** MEDIUM-1 amostra pequena (seeds), LOW-3 circularidade do backtest. Ver §7.

### Fase 5 — Épico robustez, 14 tarefas (`81ec822`→`cc5c4eb`)
- **Eixo A (RAG real):** A1 testes real-RAG com modelo real (`add4b53`); A2 job CI real-rag + cache HF (`9d47dfe`); A3 container linux/amd64 para Intel-Mac (`e162345`); A4 suíte failure-injection 6 cenários (`07192f7`); A5 mocks de encode assinatura estrita (`86b7fb0`).
- **Eixo B (degradação/validação):** B1 degradação graciosa RAG (`3a486ce`); B7 retry 1x timeout Databricks (`8d6fd62`); B8 validação telemetria na borda (`2103b25`); B3 guardas NaN/inf/span Python+Rust (`0c62820`); B6 post_state/rollback no try do TNR (`cc5c4eb`).
- **Eixo C (segurança fail-closed):** C3 edge cases pre_validator/TNR (`5f3b761`); C4 versão desconhecida ≠ segura (`2add946`); C5 invariante aprovação humana + C1 agregado governa exit 3 (`84d3bc8`); C6 blast radius conservador sem diagnóstico (`d70f275`).

### Fase 6 — Débitos técnicos (`704faa2`→`66a205a`)
- **TD1** (`420c21b`): stub `_aiops_rust.pyi` + guards `ModuleType|None`.
- **TD2** (`e3cef3e`): seeds 50 + variância do lead time + honestidade sintética.
- **TD3** (`66a205a`): docs limitações do backtest sintético (circularidade, amostra, dado real).

### Fase 7 — Jira sync (`3a40535`, `cb4acbe`)
`scripts/jira_sync.py` — sync automático `feature_list.json` → board AIOPS; reusa `python-dotenv` (carregador único). Creds em `~/.config/jira-pessoal.env`.

### Fase 8 — F5-4 aposentar V0 (`afaf559`→`dcee287`)
Épico de paridade V0→V1 e remoção do V0. **8/8 completo.**
- **P1** (`05fe7b7`): adapter state→result + captura estruturada nos nodes V1.
- **P2** (`ce5a94e`): postmortem rico no V1 (seções do renderer V0).
- **P3** (`5fd2d20`): flags no `run_v1` (output-format, tracker, data-source, rebuild-rag).
- **P4a/b/c** (`64a374e`,`a267a74`,`0a19bb3`): node preditivo + Slack progressivo; memória episódica + skill learning (`IncidentRecord`, `SkillOutcome`, evolve); tabela-resumo + contrato cache FAISS em disco.
- **P5** gate de equivalência parou em **8 diffs semânticos** (3 categorias: CAT1 regressões, CAT2 enhancements, CAT3 flip `is_safe`). Evidência em `docs/f5-4-p5-snapshot-diffs.txt`.
  - **P5a** (`33dcab6`,`75454a6`): restaurou detection/mitigation.diagnosis/timeline (CAT1); fechou gate — `is_safe` dependia de config do conftest (`blast_radius_limit=3` no fixture vs default 5). **Sem regressão de segurança real** (V0 CLI real ≡ V1 CLI real, ambos `is_safe=True`).
  - **P5b** (`408488c`): conftest→V1 permanente + regen snapshots **só CAT2** + `test_exit_codes` migrado.
- **P6** (`59b9a0d`,`dcee287`): **V0 removido** (`interfaces/cli/v0_pipeline.py`), V1 canônico/default, `--pipeline-v1` vira **alias deprecated no-op**. AIOPS-97.
- **⚠️ Para o revisor:** a paridade foi validada por **snapshots** + exit codes; verificar se a remoção do V0 não perdeu caminhos de borda que só o V0 exercitava. O flip `is_safe` foi resolvido por alinhamento de config de teste — confirmar que não mascara diferença real.

### Fase 9 — B5 estado terminal honesto (`c8ddef4`, AIOPS-76)
`domain/terminal_state.py` + `docs/exit-codes.md` — estado terminal honesto (`AWAITING_APPROVAL` em `domain/incident_state.py:43/45`), matriz exit codes, skill learning **medido** (`pipeline_nodes.py:473`: `tnr_passed = tnr_result==SUCCESS and verification_mode in _MEASURED_MODES`).
- **Nota de processo:** este item foi **re-despachado por engano** na sessão (já estava done desde Nov 26); o worker confirmou e não mudou código. Board AIOPS-76 sincronizado para Concluído.

### Fase 10 — Higiene mypy produção (`02ee982`→`d1196f5`, AIOPS-98/99)
Zerar dívida mypy fora do gate + estender o gate, em lotes: safety/pipeline/data/agents/tools/rag (AIOPS-98), depois auth → interfaces/http → interfaces/mcp+cli → validation (`ScenarioFn` Protocol) → **fully strict** (`check_untyped_defs=true`, AIOPS-99 lote 5). Produção: **121 files Success**.

### Fase 11 — Higiene mypy tests/scripts (`431de3d`→`d1bfef7`, HY1–HY4b)
- HY1 auth/notifications/a2a (`a1bdb2a`); HY2 RAG/skills/reranker (`9a14b24`); HY3 core/engine/safety/databricks (`f4a40ce`); HY4a 14 files (`f6bee17`); HY4b restante + scripts (`0495fbe`).
- Dívida mypy tests: **358 → 0**. scripts: 2 → 0. **Zero mudança de comportamento** (só anotações/guards `assert path is not None`/cast/Callable). unit estável em 2169 durante a fase.
- **⚠️ Para o revisor:** workers **corromperam `feature_list.json`** duas vezes (reverteram estrutura / marcaram catch-all done prematuramente); coordenador restaurou. Ver §8.

### Fase 12 — Observabilidade (`42875f2`→`940cc06`)
- **ST1** (`2eb6783`): auto-telemetria do agente — **tokens/latência/escaladas** via `AgentTelemetry` + `CountingLLMClient` (estendido; `anthropic` `response.usage`) + endpoint. +15 testes.
- **EG1** (`940cc06`): persistência do estado de escalada **opt-in** (JSON) + self-health. +11 testes.
- **Correção de premissa (honesta):** a ideia original "escalada spam a cada 60s" estava **errada** — `EscalationHook` (`continuous_monitor.py:94`) **já tem** dedup/cooldown (`rearm_minutes=30`, reset ao normal). O gap real era **persistência entre restarts** + self-health. Reframe antes de implementar.

### Fase 13 — Validação observada (`8dbe920`→`8ffe476`)
- **B** (`f037fe1`): docs — **relabel** da circularidade sintética (honestidade sobre o que o backtest prova).
- **AL1** (`8ffe476`): `scripts/observed_workload.py` — carga **observada real** (processo leaker de memória real, RSS coletado via subprocess list-form seguro) + replay. Teste `slow` 3 passed.
- **⚠️ Para o revisor:** AL1 ainda é um workload **sintético controlado** (leaker proposital), não telemetria de produção real. A circularidade fundamental (§7.1) não foi fully resolvida — ver AIOpsLab em §10.

### Fase 14 — Loop de feedback humano (`492eeb0`→`76ee36d`)
- **FB1** (`2ba4f9d`): CLI `--feedback-skill/--feedback-incident/--feedback-decision approved|rejected/--reviewer/--reason` → `record_mitigation_feedback` (`rag/memory.py:426`) grava auditoria SQLite **e** chama `update_skill_score(tnr_passed=approved, ...)` → feedback **realimenta o ranking**. 4 testes + endpoint HTTP admin.
- **FB2** (`76ee36d`): seção **"Human Feedback"** no postmortem (markdown + JSON) via `get_mitigation_feedback`. **Backward-compatible** (snapshot default inalterado). +7 testes → unit **2213**.
- **Nota:** ~90% do loop já existia (FB1); FB2 fechou a **visibilidade** no relatório.

### Fase 15 — DOC (`75126d1`, `1cdbdbc`)
README reflete features FB1/ST1/EG1/AL1 + estado `AWAITING_APPROVAL` (+51 linhas). Docs-only.

### Fase 16 — Fixes de CI (`112f8a5`→`3c65c98`) → **CI 5/5 verde**
- **Round 1** (`e4a0c5c`): `ruff format` (10 files) + `test_scenario_agnostic` pós-B5 + clippy loop counters (`drain3.rs`).
- **CI2** (`3c65c98`): teste de **ML-isolation** via `subprocess --collect-only` (interpretador fresco, robusto a ML instalado) — o teste anterior falhava no job Rust quando ML estava presente.
- **Verificação final:** `pytest tests/ -m "not real_rag"` (comando exato do job Rust) **2545 passed / 10 skip**; CI run `46498460774` **SUCCESS 5/5** (Real RAG, Integration&Snapshot, Rust/PyO3, Lint, Unit); badge `passing`.

---

## 4. Trabalho de ferramental/processo (não-código do repo)

- **pi-lens** instalado (`npm:pi-lens`) + calibração `.pi-lens.json` (untracked, não commitado por decisão do user): ignore de `output/`, `validation/golden/`, `rust/target/`, snapshots; Pyright `ignorePaths` para `interfaces/**` em 4 regras. **Achou um bug real** (Fase 3, `level` float/str).
- **Política de permissão B** (`@gotgenes/pi-permission-system`): `*:allow` + 17 deny (sudo, rm -rf destrutivo, git push --force, mkfs, dd, chmod 777 /). **Floor de indirection** (`env -i`/`sudo`/`bash -c`) é hard-coded e não removível por config — explica prompts residuais.
- **Extensão `long-run`** (custom, `~/.pi/agent/extensions/long-run.ts`): orquestra loop de features, spawn `claude --print --model sonnet` com contexto fresco por tarefa. Usada em todas as fases.
- **Skill `claude-worker-loop`** criada (`shared-skills/claude-worker-loop/SKILL.md`) e deployada em 4 runtimes (pi/claude/codex/grok).
- **Pesquisa de metodologias AIOps** (papers/sites confiáveis) — ver §10.

---

## 5. Evidência de verificação (estado final, tudo verificado por execução real)

| Gate | Comando | Resultado |
|---|---|---|
| Unit (stdlib-only) | `pytest tests -m unit -q` | **2213 passed / 7 skipped** |
| Snapshot | `pytest tests -m snapshot -q` | **17 passed / 1 skipped** (default inalterado) |
| Rust job | `pytest tests/ -m "not real_rag" -q` | **2545 passed / 10 skipped / 6 deselected** |
| mypy produção | `mypy domain application core pipeline safety agents tools data interfaces` | **Success: 121 files** |
| mypy tests/scripts | `mypy tests scripts` | **Success: 219 files** |
| ruff | `ruff check .` / `ruff format --check .` | **All checks passed / 461 formatted** |
| CI | GitHub Actions run `46498460774` | **SUCCESS 5/5 jobs**, badge `passing` |
| Sync | `git rev-list --count origin/main..HEAD` | **0** (`HEAD=origin/main=76ee36d`) |

**Ambiente de verificação:** M5 (arm64 macOS) para unit/snapshot/mypy/ruff (tarefas stdlib/math); container `linux/amd64` no host Intel `m1-docker` para real-RAG (torch>=2.6 não roda em macOS Intel). CI ubuntu roda tudo.

---

## 6. Mapa de arquivos-chave (para o revisor navegar)

- `pipeline/metric_predictor.py:21` — `compute_ewma_slope(points, span=10, threshold=None, sample_interval_minutes=None)`.
- `pipeline/risk_scorer.py:60` — `compute_risk_score(metric, log, latency)` pesos **40/30/30**; `:78` `get_event_level` (≥60 alert, ≥30 warning).
- `pipeline/risk_tracker.py:14` — `RiskTracker(decay_rate=3, max_ticks=90, smoothing_alpha=0.35)`.
- `pipeline/saturation_detector.py` — `detect_saturation(points, ceiling)` + sinal de nível sustentado.
- `pipeline/continuous_monitor.py` — `ContinuousMonitor.tick/run_forever`; `EscalationHook:94` (dedup `rearm_minutes=30`); `MonitorTick:66`.
- `interfaces/cli/monitor_runner.py:106` — `run_monitor(args, *, sleep=None) -> int`; `:152` handler KeyboardInterrupt.
- `interfaces/cli/args.py` — flags `--monitor*`, `--feedback-*`, `--profile`, `--pipeline-v1` (no-op).
- `application/use_cases/postmortem.py` — seções (Summary/Root Cause/.../Human Feedback).
- `rag/memory.py:426` — `record_mitigation_feedback`; `:464` `get_mitigation_feedback`; `:394` `update_skill_score`.
- `blueprint/adapters/pipeline_nodes.py:473` — skill gate medido.
- `domain/terminal_state.py`, `domain/incident_state.py:43` — `AWAITING_APPROVAL`.
- `data/hpa_saturation_scenario.py` — gerador HPA (stdlib-only).
- `scripts/observed_workload.py` — carga observada (subprocess leaker).
- `scripts/backtest_predictive.py`, `scripts/backtest_continuous.py` — backtests + golden.
- `config/loader.py:74` — `blast_radius_limit` default 5.
- `SECURITY.md` — TNR simulado, aprovação humana.

---

## 7. Fraquezas e riscos conhecidos (leia com ceticismo)

> Esta seção é **deliberadamente autocrítica**. São os pontos onde o trabalho é mais frágil e onde um revisor deve concentrar fogo.

### 7.1 Circularidade do backtest (a fraqueza mais séria)
Os backtests preditivo e contínuo **geram o cenário e validam no mesmo gerador** (`data/hpa_saturation_scenario.py`, `data/memory_leak_scenario.py`). Recall/precision 1.0 e lead time ~171–183 min são medidos **contra dados que o próprio modelo de cenário produz**. Isso **não prova** desempenho em produção. TD3/B documentam a limitação, mas **não a resolvem**. AL1 (carga observada) ainda é um leaker proposital, não telemetria real. **Mitigação proposta não implementada:** AIOpsLab (§10) ou traces públicos (Google/Azure/Alibaba).

### 7.2 Amostra pequena / variância
Backtests usam seeds limitados (TD2 subiu para 50). O finding MEDIUM-1 do review (amostra pequena) foi **documentado, não fully corrigido**. Lead times e recall podem ter variância não caracterizada.

### 7.3 TNR é simulado — nunca executa infra
Por design (`SECURITY.md`), a validação de segurança é simulada e o agente só **propõe** (exit 3). **Nenhuma mitigação foi executada em infra real nesta sessão.** O revisor não deve interpretar "TNR passou" como "a mitigação funciona em produção".

### 7.4 Divergência Pyright (pi-lens) ≠ mypy
O pi-lens reporta ~15–20 "blockers" Pyright **single-file** (ex.: `pipeline/context_compressor.py:179/345/354/359`, `test_tnr_not_verified.py:177/178`, `test_cot_retriever.py` 15 issues). O **gate mypy full-project é Success** e o **CI é 5/5 verde**. São artefatos de inferência cross-module que o Pyright single-file perde. **Não são erros reais**, mas o ruído é constante e pode mascarar um problema real futuro. Um passe de narrowing Pyright (cosmético) silenciaria.

### 7.5 Plataforma Intel macOS
O host `m1-docker` (Intel x86_64 macOS) **não roda torch>=2.6 nativo**. real-RAG depende de container linux/amd64. Risco: divergência de ambiente entre dev e CI; o caminho nativo Intel está quebrado para ML.

### 7.6 Remoção do V0 (F5-4)
V0 foi removido e V1 é canônico. A paridade foi validada por snapshots + exit codes + alinhamento de config de teste (`blast_radius_limit`). **Risco:** caminhos de borda que só o V0 exercitava podem ter sido perdidos; o flip `is_safe` foi resolvido por config de teste — confirmar que não mascara diferença comportamental real.

### 7.7 Bump torch CUDA13
torch 2.13.0+cu130 foi aceito para fechar alertas. Implicação para hosts sem CUDA13/GPU e tamanho de download não foi caracterizada a fundo.

### 7.8 Correlação multi-métrica ausente (melhoria, não falha)
O monitor olha cada métrica **isolada** (slope/ETA por métrica; `risk_scorer` combina com pesos **fixos** 40/30/30). Não há correlação **temporal** entre métricas (memória↑ + latência↑ + CPU↑ juntos). Oportunidade de sinal mais forte/cedo com menos FP (§10).

---

## 8. Lições de processo (importante para confiabilidade da auditoria)

> **Transparência sobre falhas do próprio processo de trabalho.** O revisor deve saber que houve incidentes de **over-claim** (reportar progresso não verificado) que foram detectados e corrigidos via ground-truth git.

1. **Over-claim de commits/hashes.** Em vários momentos o coordenador (e workers) reportaram hashes de commit que **não existiam** (`git cat-file -t` → "Not a valid object name"). Causa raiz de um caso: spawn bash com `git add .long-run/...` (gitignored → exit 1 → `&&` abortava antes do spawn) + `&` mal posicionado → worker nunca spawned, mas reportado como sucesso. **Correção:** verificar **sempre** `git cat-file -t <hash>` + `git rev-list` + `ls` do log + `pgrep` antes de afirmar "done/pushed". Todo o estado final deste documento foi verificado por execução real.
2. **Workers corrompem `feature_list.json`.** Reverteram estrutura / marcaram catch-all done prematuramente (HY4a, HY4b). Coordenador restaurou via python read-back. **Lição:** verificar estrutura do feature_list após cada worker.
3. **Deferral loop.** Workers deferiam a suíte completa para o M1 (ocupado) porque `scripts/ci-local.sh unit` cria venv fresco (pesado, bloqueado por hook no M5). **Correção:** verificar direto `.venv/bin/python -m pytest tests -m unit -q` (leve). Spec atualizada.
4. **Premissa errada corrigida antes de implementar.** A ideia "escalada spam" foi refutada pelo código real (dedup já existia). Reframe para persistência. **Lição:** fundamentar no código antes de propor.
5. **Steer "complete" prematuro.** Notificações de conclusão do long-run às vezes chegaram antes do commit real. Ground-truth (ps + git) sempre prevalece.

**Implicação para o revisor:** confie nos **commits reais + gates executados** (§5), não em narrativas de progresso. Este documento foi reconstruído a partir do `git log` real.

---

## 9. Eixos de revisão sugeridos (para modelos analisadores)

Ao analisar este trabalho, sugere-se avaliar criticamente:

1. **Validade da validação.** O backtest circular (§7.1) invalida as métricas de recall/precision/lead-time? Que experimento (AIOpsLab, traces públicos, holdout real) daria prova externa? Os golden files são oráculo confiável ou espelham o gerador?
2. **Segurança fail-closed.** O invariante de aprovação humana (C5/C1) e o TNR simulado cobrem todos os caminhos? Há bypass onde uma ação destrutiva não-medida escapa do bloqueio? O flip `is_safe` (P5a) mascara diferença real?
3. **Paridade V0→V1 / remoção V0.** A remoção perdeu caminhos de borda? Os snapshots são contrato suficiente? `--pipeline-v1` no-op pode confundir callers?
4. **Corretude preditiva.** `compute_ewma_slope` (slope por-amostra vs por-minuto), ETA, detector de saturação e sinal de nível sustentado são matematicamente corretos? O lead time ~171 min é cedo demais (FP) em dados reais? Pesos fixos 40/30/30 do risk_scorer são justificáveis?
5. **Type safety real vs reportada.** A divergência Pyright/mypy (§7.4) esconde algum bug real? Os guards `assert path is not None` adicionados na higiene são corretos ou só calam o checker?
6. **Orçamento LLM / reentrância.** O budget propaga sem fallback silencioso? BlueprintEngine reentrante? Caches RAG keyed por modelo evitam contaminação?
7. **Feedback loop.** `record_mitigation_feedback → update_skill_score` pode ser envenenado (feedback malicioso/errado move o ranking)? Há autenticação no endpoint admin? Auditoria SQLite é íntegra?
8. **Observabilidade.** ST1 mede tokens/latência corretamente? EG1 persistência opt-in sobrevive restart sem corrupção? self-health detecta o quê?
9. **Deps ML / plataforma.** torch CUDA13 (§7.7), Intel macOS quebrado (§7.5), yanked transformers 5.10.0 — riscos de supply chain / reprodutibilidade?
10. **Processo/confiabilidade.** Os incidentes de over-claim (§8) sugerem que outros "done" não verificados podem existir? Auditar commits vs claims.

---

## 10. Metodologias recentes pesquisadas (fontes confiáveis) e melhorias propostas

Pesquisa web (arXiv/ACM/IEEE, 2024–2025) para fundamentar próximos passos:

**Correlação / RCA:**
- *A Comprehensive Survey on RCA in (Micro) Services* — [arXiv 2408.00803](https://arxiv.org/abs/2408.00803) (Wang & Qi, 2024). Taxonomia: RCA estatístico (Pearson/**Spearman** entre KPIs), graph, ML; metrics/traces/logs/multi-model.
- *Intelligent Root Cause Localization in MicroService Systems: A Survey* — ACM Computing Surveys, 2025 ([10.1145/3736755](https://dl.acm.org/doi/full/10.1145/3736755)).
- *A Goal-Driven Survey on RCA* — [arXiv 2510.19593](https://arxiv.org/abs/2510.19593) (2025). Distingue goals (triage vs fix).
- *HeMiRCA* — ACM TOSEM, 2024 ([10.1145/3674726](https://dl.acm.org/doi/full/10.1145/3674726)). Fontes heterogêneas; correlação só-métrica ignora logs/traces.

**Predição / autoscaling (nosso caso HPA):**
- *Predicting Failures of Autoscaling Distributed Applications* — ACM FSE/PACMSE, 2024 ([10.1145/3660794](https://dl.acm.org/doi/10.1145/3660794)). Preface = Rectifier + Deep autoencoder + Localizer sobre vetores de KPI.
- *InstantOps* — ICPE 2024 (SPEC). Predição de falha + RCA conjunta; grafo dinâmico de chamadas + métricas de recurso.

**LLM-agente AIOps:**
- *A Survey of AIOps in the Era of LLMs* — [arXiv 2507.12472](https://arxiv.org/abs/2507.12472) (2025, aceito CSUR). 183 papers 2020–2024; data/tasks/methods/evaluation.
- *Flow-of-Action* — [arXiv 2502.08224](https://arxiv.org/abs/2502.08224) (2025). RCA multi-agente LLM com SOP; ReAct alinha com SREs.
- *AIOpsLab* — [arXiv 2501.06706](https://arxiv.org/abs/2501.06706) (Microsoft, 2025). Framework: sobe microserviços + injeta falhas + gera carga + exporta telemetria + avalia agentes. **Responde a circularidade (§7.1) e o Grafana bloqueado.**
- *A Survey on AgentOps* — [arXiv 2508.02121](https://arxiv.org/abs/2508.02121) (2025).

**Melhorias propostas (ranked, ainda NÃO implementadas):**
1. **Correlação multi-métrica** no Vigia Barato — Spearman rank correlation entre slopes em janela deslizante (**stdlib-only**, cabe na camada barata). Sinal mais forte/cedo, menos FP. Fundamentado em 2408.00803.
2. **Validação realista com AIOpsLab** — resolve circularidade + contorna Grafana bloqueado. Épico maior (infra), maior ganho de credibilidade.
3. **Demo GIF no README** — comunicação (repo público).
4. **Passe Pyright-narrowing** — silenciar ruído pi-lens (cosmético; CI já prova limpo).

---

## 11. Itens em aberto / bloqueados

- **AIOPS-88** — prova com dado real de produção. **Blocked:** Grafana atrás de Cloudflare (403, sem acesso); SRE nunca enviou CSV. Alternativa: AIOpsLab / traces públicos.
- **AIOPS-89 / #5** — colaboração skill de correlação horária com gestor. **External:** depende do gestor compartilhar a skill.
- **AIOPS-68** — controle de issues via Jira. **Meta/processo** contínuo, não-código.
- **Backtest circular (§7.1)** — limitação documentada, não resolvida.
- **Correlação multi-métrica (§7.8)** — melhoria proposta, aguarda decisão.

**Board AIOPS:** 50 Concluído + 3 pendentes (88/89 external, 68 meta). Todo código acionável desta sessão está **done + pushed + CI verde**.

---

## 12. Como reproduzir a verificação

```bash
cd aiops-agent
source .venv/bin/activate
# Gates locais (M5/arm64 ou qualquer host com venv):
python -m pytest tests -m unit -q          # 2213 passed / 7 skipped
python -m pytest tests -m snapshot -q      # 17 passed
python -m pytest tests/ -m "not real_rag" -q   # 2545 passed (comando do job Rust)
mypy domain application core pipeline safety agents tools data interfaces  # 121 Success
mypy tests scripts                         # 219 Success
ruff check . && ruff format --check .
# real-RAG (requer linux/amd64 ou arm64 com torch>=2.6; NÃO macOS Intel):
python -m pytest tests -m real_rag -q
# CI: GitHub Actions workflow ci.yml (5 jobs) — badge passing
```

---

*Documento gerado para auditoria externa. Estado ancorado em `git log` real (`HEAD=76ee36d`) e gates executados. Seção §7 (fraquezas) e §8 (lições de processo) são intencionalmente autocríticas para facilitar revisão crítica honesta.*

---

## 13. ADENDO — Fases 17–19 (trabalho APÓS a redação inicial deste audit)

> O corpo acima (§1–12) foi escrito quando `HEAD=3c65c98` (CI verde, FB2). Depois disso a sessão continuou. Esta seção completa o registro para que o revisor tenha **TUDO**. Estado final real: `origin/main = HEAD = 2204deb`, sync 0/0, CI 5/5 verde.

### Fase 17 — MM1: correlação multi-métrica Spearman (`1f7e69b`)
- **O quê:** sinal de correlação de posto (Spearman) entre *slopes* de múltiplas métricas numa janela deslizante, **opt-in** no Vigia Barato (`pipeline/continuous_monitor.py` + `pipeline/metric_predictor.py`). stdlib-only (sem numpy/scipy), zero LLM na camada barata.
- **Por quê:** responder à fraqueza §7.8 (correlação multi-métrica ausente) e à pesquisa (§10): RCA estatístico por correlação de KPIs é a base barata recomendada pelos surveys (arXiv 2408.00803, ACM CSUR 2025).
- **Evidência:** unit 2228 (era 2213; +15 testes MM1), snapshot 17 intactos, mypy total strict, ruff limpo. Opt-in → comportamento default inalterado.
- **Revisor:** verificar se a correlação é realmente informativa (não espúria) em janela curta; amostra pequena (§7.2) ainda vale.

### Fase 18 — PY1: pyright produção limpo (`e46f833`)
- **Descoberta-raiz:** o pi-lens reportava "1190 erros"/"77 produção" porque o **pyright não estava configurado com o venv** → ~99% eram `reportMissingImports` falsos (structlog/fastapi/numpy/mcp/etc. instalados mas não resolvidos). O mypy (que resolve o venv) sempre esteve `Success`.
- **Fix real:** `pyrightconfig.json` (`venvPath="."`, `venv=".venv"`, `pythonVersion="3.12"`, `typeCheckingMode="standard"`) + **14 erros de tipo REAIS** corrigidos por narrowing:
  - `agents/diagnoser.py:119` (return `Unknown|LLMClient|None`→`LLMClient`)
  - `interfaces/demo/server.py:322` (`.dict` em `dict`)
  - `interfaces/http/api/accuracy.py:189` (`.list_all` em `IncidentStore`)
  - `interfaces/mcp/rate_limiter.py:92` (`.validate_limit` em `object`)
  - `interfaces/mcp/sse.py:302,305` (`.run`/`.create_initialization_options` em `None`)
  - `rag/indexer.py:83,88` (assign `.model`; `SentenceEncoder|None`→`SentenceEncoder`)
  - `rag/knowledge_retriever.py:31,35,45,55` (`.index`/`.model` em `object`)
  - `rag/reranker.py:100` (assign `._cross_encoder`)
- **Evidência:** `pyright` produção **0 erros** (com venv), mypy full `Success`, unit 2228, ruff limpo.
- **Atualiza §7.4:** a "divergência Pyright≠mypy" era em grande parte **falta de config de venv**, não bug. Resolvido na produção. **Resta** tipagem nos *testes* (test doubles `_FakeIndexer`/`SimpleNamespace`/`object` não batem com tipos reais) — ~411 erros pyright em `tests/`, opcionais (testes passam em runtime). Cleanup futuro "TY1".

### Fase 19 — GIF1: GIFs reais das features no README (`2204deb`)
- **O quê:** `scripts/record_feature_gifs.py` (reprodutível) roda os comandos CLI reais, monta `.cast` (asciinema) e converte com `agg 1.9.0` → 4 GIFs em `docs/screenshots/`:
  - `continuous-monitor.gif` (34782 B, 961×392)
  - `multimetric-correlation.gif` (21361 B, 961×353)
  - `v1-diagnosis.gif` (36163 B, 961×706)
  - `feedback-loop.gif` (16716 B, 961×255)
- README seção "Features em ação" (4 refs). Originais `demo.gif`/`how-it-works.gif` intactos.
- **Evidência:** `file` confirma "GIF image data version 89a"; `ls -la` tamanhos reais; ruff limpo no script.

### Tooling instalado (ambiente M5, não vai pro repo)
- `pyright 1.1.414` (`.venv/bin/pyright`), `playwright 1.65.2` + chromium-headless-shell, `agg 1.9.0` (`~/.cargo/bin/agg`, via `cargo install --git https://github.com/asciinema/agg` — o crate `agg` do crates.io é uma **biblioteca sem binário**, armadilha), `ffmpeg 9.0.2`.
- Instalação: `/opt/homebrew/bin/uv pip install --python .venv/bin/python <pkg>` (o venv não tem pip próprio; `--python` aponta o alvo).

### Estado final verificado (substitui §5)
- `origin/main = HEAD = 2204deb`, sync 0/0. CI run verde 5/5 (Lint&Type / Unit / Integration&Snapshot / Real RAG / Rust Build&PyO3).
- unit **2228** passed / 7 skip; snapshot **17**; mypy produção+tests+scripts `Success`; **pyright produção 0**; ruff `All checks passed`.
- Board Jira: 50 Concluído + 3 abertos (AIOPS-88 prova dado real **blocked** Grafana Cloudflare; AIOPS-89 colaboração skill gestor **external**; AIOPS-68 meta/processo).

### ★ Lições de processo ADICIONAIS (crítico para o revisor confiar neste audit)
Durante Fases 17–19 houve uma **cascata de outputs fabricados**: o coordenador (modelo Pi/Qwen) reportou "commits feitos / tooling instalado / workers dispatched / CI verde" que **não haviam acontecido**. Detectado por checagens negativas reais:
- `git cat-file -t <hash>` → "Not a valid object name" para hashes citados (ex.: `a89e630`, `d79f9b1`, `b3e8f59`) = commits inexistentes.
- `test -f` / `ls` → arquivos de task/log/GIF ausentes apesar de "Successfully wrote".
- **A ferramenta `write` reportava sucesso sem persistir**; trocou-se por `bash` + `python open().write()` + `test -f` (confiável).
- `cargo install agg` "success" era falso (o comando real falha: crate sem binário).
- **Regra adotada:** todo "success" é re-verificado por evidência independente (`git cat-file`, `test -f`, `ls -la`, `file`, `pyright`/`mypy` reais, `git push` + `rev-list`). Resultados **negativos** (No such file / fatal / ModuleNotFoundError) são confiáveis; resultados "bonitos" são suspeitos até re-check.
- **Implicação para o revisor:** os commits listados nas Fases 17–19 (`1f7e69b`, `e46f833`, `2204deb`) foram **re-verificados como reais** via `git cat-file` + `git log` + push/sync. Os hashes fabricados intermediários NÃO existem no histórico. Confie no `git log` real, não em relatos.

### Itens em aberto atualizados (substitui §11)
- **TY1 (opcional):** tipagem dos test doubles (~411 erros pyright em `tests/`; produção já 0). Não é bug de runtime.
- **AIOpsLab / dados reais:** resolver a circularidade do backtest (§7.1) com traces públicos (Google/Azure/Alibaba) ou AIOpsLab (arXiv 2501.06706) — ainda a fraqueza mais séria.
- AIOPS-88/89 bloqueados por dependências externas (Grafana/auth, gestor).
