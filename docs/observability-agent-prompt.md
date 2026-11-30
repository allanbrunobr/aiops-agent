# Batch Observabilidade: auto-telemetria do agente + governança de escalada (persistência/self-health)

Worker Claude: implemente no repo `/Users/allanbrunom5/Projetos/pessoais/aiops-agent` (branch main). Leia PRIMEIRO `claude-progress.txt`, `pyproject.toml` ([tool.mypy]), `git log --oneline -6`.

## Contexto e correção de premissa
A produção + tests + scripts estão **fully strict mypy** (gate `domain application core pipeline safety agents tools data interfaces` Success; `mypy tests` Success 207 files; `mypy scripts` Success). **Todo código novo E testes novos devem ser mypy-Success** — o gate agora cobre tudo. unit baseline **2169 passed**, snapshot 17, ruff clean.

**CORREÇÃO IMPORTANTE:** o `EscalationHook` (`pipeline/continuous_monitor.py:94`) **JÁ TEM dedup/cooldown**: `rearm_minutes` (default `DEFAULT_REARM_MINUTES=30.0`, :77), `self._last` (:118), `reset()` (:121), e em `__call__` (:124) retorna `None` se `tick.timestamp - self._last < self.rearm`; `reset()` quando `not should_escalate`. **NÃO reimplemente dedup/cooldown** — já existe e funciona. O gap real é **persistência do estado entre restarts** + **self-health**.

## Tarefa ST1 — Auto-telemetria do agente (custo/latência/escaladas)
Gap: `CountingLLMClient` (`adapters/llm/counting_client.py`) conta **chamadas** (`self.calls`) e aplica orçamento por nº de chamadas, mas **não captura tokens nem latência**. `AnthropicLLMClient.create_message` (`adapters/llm/anthropic_client.py:42`) retorna `self._client.messages.create(**kwargs)` — a resposta do SDK Anthropic tem `.usage.input_tokens` / `.usage.output_tokens`. O `PipelineMetricsCollector` (`interfaces/http/metrics/pipeline.py:35`) já agrega latência/contagens por `correlation_id` via `on_event(LifecycleEvent)` e expõe `get_pipeline_counts` (:70), `get_latency_distribution` (:78), `get_stage_durations` (:96); endpoint `interfaces/http/api/metrics.py:17` (`/api/v1/metrics/pipeline`).

Implemente:
1. Estenda o wrapper de LLM (pode estender `CountingLLMClient` ou criar `TelemetryLLMClient` que o compõe) para capturar **tokens** (input/output de `response.usage`, com guard para resposta sem `.usage`) e **latência** por chamada (monotonic clock). Mantenha `is_budget_wrapper=True` e o comportamento de orçamento por chamadas **idêntico** (não quebre `LLMBudgetExceeded`).
2. Adicione métricas do agente ao coletor (estenda `PipelineMetricsCollector` ou crie `AgentMetricsCollector` paralelo): `agent_llm_calls_total`, `agent_llm_tokens_total{type=input|output}`, `agent_llm_latency_seconds` (distribuição), `agent_escalations_total`. **Reutilize o mecanismo existente** (dicts/texto Prometheus como `infra/metrics-exporter/exporter.py:_metrics`); **sem deps novas** (não adicione `prometheus_client` se não estiver presente).
3. Exponha via o endpoint de métricas existente (novo campo/seção ou rota `/api/v1/metrics/agent` seguindo o padrão de `metrics.py`).
4. Testes: token capture com resposta mockada (com e sem `.usage`), latência, orçamento por chamadas inalterado, agregação de métricas, endpoint. **mypy-Success** nos arquivos novos/alterados.

## Tarefa EG1 — Governança de escalada: persistência de estado + self-health
Gap: `EscalationHook._last` e `ContinuousMonitor.escalations` (`pipeline/continuous_monitor.py:287`) são **in-memory** — num restart o cooldown/rearm se perde e o monitor pode re-escalar imediatamente. Não há self-health do monitor.

Implemente:
1. **Persistência opcional** do estado de escalada (o `_last`/rearm por serviço) entre restarts: um arquivo de estado JSON (caminho configurável; em testes use `tmp_path`, NUNCA `output/` do repo). Carregar no init, salvar após escalada/reset. **Opt-in** (default mantém comportamento in-memory atual — não quebre os 2169 testes). Quando habilitado, o cooldown sobrevive a restart.
2. **Self-health** do monitor: ticks processados, última escalada (timestamp), estado da fonte (OK/falha), exposto como métrica (liga com ST1) e/ou log estruturado.
3. Testes: persistência round-trip (salvar→recarregar→cooldown respeitado), default in-memory inalterado, self-health. **mypy-Success**.

## Regras INVIOLÁVEIS
- **ZERO mudança de comportamento** dos fluxos existentes (2169 unit + 17 snapshot idênticos). Dedup/cooldown existente NÃO muda. Persistência é opt-in.
- **mypy-Success** em tudo que tocar (gate agora cobre produção+tests+scripts). Sem `Any` indiscriminado nem `# type: ignore` genérico; guards `None` para `.usage`/`Optional`.
- Sem deps novas. Nada gravar em `output/` (tmp_path). TNR simulado, nunca infra real. Confirme `file:line` antes de editar. Não regen snapshots.
- Faça UMA tarefa por sessão (ST1 primeiro, depois EG1). Commit por tarefa.

## Verificação LOCAL M5 (obrigatória antes de CADA commit, tudo verde)
- `.venv/bin/python -m pytest tests -m unit -q` → ≥2169 passed, 0 failed
- `.venv/bin/python -m pytest tests -m snapshot -q` → 17 passed, inalterados
- `.venv/bin/mypy domain application core pipeline safety agents tools data interfaces` → Success
- `.venv/bin/mypy tests scripts` → Success
- `.venv/bin/ruff check .` → All checks passed
- NÃO use `scripts/ci-local.sh unit` nem M1.

Ao terminar a tarefa: commit com mensagem incluindo `ST1` ou `EG1` (ex: `feat(obs): ST1 auto-telemetria do agente (tokens/latência/escaladas)`). Setar `feature_list.json` entrada `.passes=true` via python json **SOMENTE** quando mypy total + unit + snapshot + ruff verdes. **NÃO sobrescreva a estrutura do feature_list** (mantenha as 2 entradas ST1/EG1; só mude `.passes` da sua). Reporte: o que adicionou, números da verificação, ignores específicos (se houver).