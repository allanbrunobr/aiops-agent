# Spec — Correlação Multi-Métrica no Vigia Barato (MM1)

> Worker Claude (sonnet), contexto fresco. Repo `/Users/allanbrunom5/Projetos/pessoais/aiops-agent`, branch `main`. Leia PRIMEIRO este arquivo, `claude-progress.txt`, `docs/session-work-audit.md` (§7.8 e §10), e `git log --oneline -6`. Confirme cada `file:line` antes de editar.

## Contexto (grounded no código real)
O monitor contínuo barato (`pipeline/continuous_monitor.py`) hoje olha cada métrica **isolada**: em `tick()` (linha ~422) itera `by_name` (dict `metric_name -> list[MetricPoint]`), calcula `compute_ewma_slope` por métrica, escolhe a `best` (maior slope) e chama `compute_risk_score(best, None, None, use_relative_slope=True, saturation_signal=saturation)`. **Não há correlação temporal entre métricas.**

`pipeline/risk_scorer.py`:
- `compute_risk_score(metric_signal, log_signal, latency_signal, use_relative_slope=False, saturation_signal=None) -> float` (linha ~131). Pesos base `(0.4,0.3,0.3,0.0)`; com saturação renormaliza `(0.25,0.15,0.30,0.30)`. **Padrão a seguir:** sinal opcional default `None` → comportamento EXATO atual (snapshots intactos).
- `MetricTrendSignal` dataclass (linha ~35): `slope, eta_minutes, change_point_detected, relative_slope`.
- `get_event_level(score)` (linha ~157): ≥60 alert, ≥30 warning.

`data/models.py`: `MetricPoint(timestamp, service, metric_name, value)`.
`config/loader.py` + `config/defaults.yaml`: config `monitor.*` (ewma_threshold, escalate_eta_minutes, window_minutes, etc.).

## Objetivo
Quando **≥2 métricas sobem juntas e correlacionadas** (ex.: memória↑ + latência↑ + CPU↑ na mesma janela), isso é um sinal **mais forte e mais cedo** do que qualquer métrica isolada, e **reduz falsos positivos** (uma métrica ruidosa sozinha não deve escalar forte). Implementar correlação multi-métrica **stdlib-only** (sem numpy/scipy), **opt-in** (default OFF → zero mudança de comportamento/snapshots/goldens).

Fundamento: RCA estatístico por correlação de KPIs (Spearman) — survey arXiv 2408.00803 (§10 do audit). Cabe na camada barata (math pura, zero token LLM).

## Tarefa MM1 (uma feature coesa; sub-passos na ordem)

### 1. Novo módulo `pipeline/metric_correlation.py` (stdlib-only)
- `@dataclass(frozen=True) CorrelationSignal`: `co_rising: bool`, `strength: float` (0..1, correlação média par-a-par), `n_metrics: int`, `pairs: int`.
- `spearman_rank_correlation(xs: list[float], ys: list[float]) -> float`:
  - Pearson sobre os **ranks** (ties → rank médio). Stdlib puro (`math`, `statistics`).
  - Retorna `0.0` se `len < 3`, comprimentos diferentes, ou variância zero em qualquer série (sem correlação definida). Clamp em `[-1, 1]`. Guards NaN/inf → `0.0`.
- `compute_metric_correlation(by_name: dict[str, list[MetricPoint]], *, min_points: int = 5, min_strength: float = 0.6, min_metrics: int = 2) -> CorrelationSignal | None`:
  - Alinha as séries por timestamp (grade comum: interseção de timestamps, ou reamostragem simples por índice se timestamps não casam — documente a escolha). Considera só métricas com `>= min_points` pontos.
  - Exige `>= min_metrics` métricas **co-rising** (slope EWMA ou tendência linear simples > 0 na janela). Se só 1 métrica sobe → `None`.
  - Calcula Spearman par-a-par sobre os **valores alinhados** das métricas co-rising; `strength` = média das correlações positivas.
  - Retorna `CorrelationSignal(co_rising=True, strength=..., n_metrics=..., pairs=...)` se `strength >= min_strength` E `>= min_metrics` co-rising; senão `None`.
  - **Zero deps novas.** Determinístico. Sem estado global.

### 2. `pipeline/risk_scorer.py` — param opcional (backward-compatible)
- Adicionar `correlation_signal: CorrelationSignal | None = None` a `compute_risk_score` (após `saturation_signal`).
- Quando `correlation_signal is None` → **EXATO comportamento atual** (não tocar pesos base/saturação; snapshots intactos).
- Quando presente: adicionar componente de correlação **limitado**. Sugestão: bônus aditivo capped `+ min(20.0, 20.0 * strength)` aplicado ao score final (clamp 0..100), OU renormalização de pesos com weight correlação — escolha UMA, documente, e garanta que **nunca reduz** o score vs sem correlação (correlação só reforça). Importar `CorrelationSignal` de `pipeline.metric_correlation` (sem ciclo: metric_correlation NÃO importa risk_scorer).
- Atualizar docstring.

### 3. `pipeline/continuous_monitor.py` + config — wiring opt-in
- `ContinuousMonitor.__init__`: novos params `correlation_enabled: bool = False`, `correlation_min_strength: float = 0.6`, `correlation_min_metrics: int = 2` (lidos de config `monitor.correlation_*`).
- Em `tick()`: se `self.correlation_enabled`, calcular `corr = compute_metric_correlation(by_name, min_strength=..., min_metrics=...)` e passar `correlation_signal=corr` a `compute_risk_score`. Default OFF → caminho atual inalterado.
- `config/defaults.yaml` + `config/loader.py`: adicionar `monitor.correlation_enabled: false`, `monitor.correlation_min_strength: 0.6`, `monitor.correlation_min_metrics: 2` (com defaults no loader). NÃO quebrar config existente.
- (Opcional, se natural) expor `corr` no `MonitorTick`/health para observabilidade — só se não quebrar snapshot.

### 4. Testes (stdlib-only, marker unit)
- `tests/test_metric_correlation.py`:
  - Spearman: correlação perfeita +1 / -1; ties (rank médio); variância zero → 0.0; len<3 → 0.0; NaN/inf → 0.0.
  - `compute_metric_correlation`: 2+ métricas co-rising correlacionadas → sinal com strength≥limiar; métricas não-correlacionadas → None; 1 métrica só → None; flat/ruído → None (zero FP); pontos insuficientes → None.
  - `compute_risk_score` com `correlation_signal`: score ≥ score sem correlação (só reforça); default None → score idêntico ao atual (regressão).
- `tests/test_continuous_monitor.py` (estender): `correlation_enabled=True` com cenário multi-métrico correlacionado → score/escala mais forte; `correlation_enabled=False` (default) → comportamento idêntico ao atual.
- **Backtest (marker slow, opcional mas recomendado):** estender `scripts/backtest_continuous.py` ou novo `tests/test_multimetric_backtest.py` comparando single-metric vs multi-metric no cenário HPA + um cenário multi-métrico — mostrar lead time menor ou FP menor com correlação. Golden novo só se estável.

## Regras (não negociáveis)
- **stdlib-only** na camada barata (sem numpy/scipy/pandas). Sem deps novas.
- **Backward-compatible:** default OFF → **17 snapshots INALTERADOS**, goldens existentes inalterados, exit codes 0/1/2/3 intactos, V1 canônico. NÃO regenerar snapshots existentes.
- Teste falha antes do fix quando aplicável. Guards `assert x is not None` para Optional (padrão da higiene mypy). Sem `Any`/`# type: ignore` genérico.
- Nada gravar em `output/` do repo (use `tmp_path`). TNR simulado, nunca infra real.
- **mypy TOTAL Success** (produção + tests + scripts — tudo strict agora). `ruff check` + `ruff format` limpos.
- Confirme `file:line` antes de editar. NÃO sobrescrever a estrutura de `feature_list.json` (marque só `passes`).
- **NÃO usar `scripts/ci-local.sh unit`** (cria venv fresco, pesado, bloqueado no M5). **NÃO usar M1/m1-docker.** Verificar DIRETO no M5.

## Verificação LOCAL M5 (obrigatória, TUDO verde antes de commit)
```bash
.venv/bin/python -m pytest tests -m unit -q          # tudo verde (contagem cresce)
.venv/bin/python -m pytest tests -m snapshot -q      # 17 passed INALTERADOS
.venv/bin/mypy domain application core pipeline safety agents tools data interfaces  # Success
.venv/bin/mypy tests scripts                         # Success
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python main.py --no-llm --no-rag --output-dir /tmp/mm1-smoke ; echo exit=$?   # 3
```

## Ao terminar
- Commit com mensagem incluindo `MM1` (ex.: `feat(pipeline): MM1 correlação multi-métrica Spearman opt-in no Vigia Barato`).
- Setar `feature_list.json[0].passes=true` (python json, preservar estrutura).
- Reportar: o que criou/mudou (file:line), números da verificação (unit count, snapshot 17, mypy, ruff, exit 3), e a escolha de design (bônus aditivo vs renormalização; alinhamento de séries).