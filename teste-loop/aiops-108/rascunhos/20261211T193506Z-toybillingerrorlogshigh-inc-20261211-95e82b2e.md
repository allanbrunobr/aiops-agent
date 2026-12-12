# [DRAFT] ToyBillingErrorLogsHigh — toy-billing

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-billing",round="r3"}:lines=82`).

## Alerta
- correlation_id: `inc-20261211-95e82b2e`
- fonte: `grafana` / source_id `9bcb68a89ea8a597`
- severidade: `critical`
- startsAt: `2026-12-11T19:35:00+00:00`
- recebido (UTC): `2026-12-11T19:35:06.705197+00:00`
- descricao: AIOPS-108 sum(count_over_time( {service="toy-billing",round="r3",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r3`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyBillingErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-108`
  - `service`: `toy-billing`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Data corruption or serialization/schema error detected in toy-billing**

- confianca: `low`
- servicos afetados: toy-billing
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `8.4 ms`

## Evidencias
- (no evidence returned)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-billing",round="r3"}:lines=82`
   (escolhido por: label aiops_telemetry=loki (http://aiops108-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyBillingErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
