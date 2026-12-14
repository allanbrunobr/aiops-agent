# [DRAFT] ToyLedgerErrorLogsHigh — toy-ledger

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-ledger",round="r1"}:lines=39`).

## Alerta
- correlation_id: `inc-20261211-2eb0dac5`
- fonte: `grafana` / source_id `6e706b9b63127681`
- severidade: `critical`
- startsAt: `2026-12-11T21:40:40+00:00`
- recebido (UTC): `2026-12-11T21:40:45.633508+00:00`
- descricao: AIOPS-109 sum(count_over_time( {service="toy-ledger",round="r1",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r1`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyLedgerErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-109`
  - `service`: `toy-ledger`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Multiple errors detected in toy-ledger**

- confianca: `medium`
- servicos afetados: toy-ledger
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `141.3 ms`

## Evidencias
- Timeouts: POST /transfers <*> <*> 504: transfer timed out after 2.0s waiting for result (queue <*> (x36)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-ledger",round="r1"}:lines=39`
   (escolhido por: label aiops_telemetry=loki (http://aiops109-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyLedgerErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
