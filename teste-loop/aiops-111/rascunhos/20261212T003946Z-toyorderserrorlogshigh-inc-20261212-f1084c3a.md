# [DRAFT] ToyOrdersErrorLogsHigh — toy-orders

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-orders",round="r3"}:lines=149`).

## Alerta
- correlation_id: `inc-20261212-f1084c3a`
- fonte: `grafana` / source_id `7f32a7cd8ceb3f23`
- severidade: `critical`
- startsAt: `2026-12-12T00:39:40+00:00`
- recebido (UTC): `2026-12-12T00:39:46.711886+00:00`
- descricao: AIOPS-111 sum(count_over_time( {service="toy-orders",round="r3",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r3`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyOrdersErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-111`
  - `service`: `toy-orders`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Unknown fault type detected in toy-orders**

- confianca: `low`
- servicos afetados: toy-orders
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `10.0 ms`

## Evidencias
- (no evidence returned)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-orders",round="r3"}:lines=149`
   (escolhido por: label aiops_telemetry=loki (http://aiops111-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyOrdersErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
