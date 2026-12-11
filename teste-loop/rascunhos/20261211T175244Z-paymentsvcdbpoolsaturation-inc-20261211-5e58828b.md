# [DRAFT] PaymentSvcDBPoolSaturation — payment-svc

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **SIMULADA** (`simulated-fixture:payment-pool-exhaustion:seed=303`).

## Alerta
- correlation_id: `inc-20261211-5e58828b`
- fonte: `grafana` / source_id `d56ca2f505eef7ef`
- severidade: `critical`
- startsAt: `2026-12-11T17:50:50+00:00`
- recebido (UTC): `2026-12-11T17:52:44.529383+00:00`
- descricao: AIOPS-100 PoC, TestData CSV 100,100,100 > 90
- labels:
  - `aiops_fixture_seed`: `303`
  - `aiops_scenario`: `payment-pool-exhaustion`
  - `alertname`: `PaymentSvcDBPoolSaturation`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-100`
  - `service`: `payment-svc`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Connection pool exhaustion in payment-svc due to config change (max_connections reduced)**

- confianca: `medium`
- servicos afetados: payment-svc, gateway, order-svc, auth-svc
- versao deployada detectada: `v2.3.1`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `217.1 ms`

## Evidencias
- Timeouts: Transaction aborted: connection timeout after <*> (x39)
- Timeouts: Connection to <*> timed out after 30s (x46)
- Pool exhaustion: Connection pool exhausted, max=50, <*> (x36)
- Timeouts: Payment confirmation timeout for order <*> (x9)
- Timeouts: Configuration reloaded: max_connections=50, timeout=30s, pool_min_idle=5 (x1)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: cenario simulado `simulated-fixture:payment-pool-exhaustion:seed=303`
   (escolhido por: label aiops_scenario).
   Reproduzir offline: `python -c "import data.sample_incident; from data.registry import get_scenario; get_scenario('<cenario>')(<seed>)"`.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `PaymentSvcDBPoolSaturation` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- logs/metricas/traces: gerados pelo cenario `simulated-fixture:payment-pool-exhaustion:seed=303` (nao vem do Grafana).
- o alerta em si (labels/horario) vem do webhook recebido.
