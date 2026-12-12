# [DRAFT] ToyReportsErrorLogsHigh — toy-reports

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-reports",round="r3"}:lines=332`).

## Alerta
- correlation_id: `inc-20261211-9babbed2`
- fonte: `grafana` / source_id `5b667224ffa29cff`
- severidade: `critical`
- startsAt: `2026-12-11T21:43:40+00:00`
- recebido (UTC): `2026-12-11T21:43:46.724325+00:00`
- descricao: AIOPS-109 sum(count_over_time( {service="toy-reports",round="r3",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r3`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyReportsErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-109`
  - `service`: `toy-reports`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Unknown fault type detected in toy-reports**

- confianca: `low`
- servicos afetados: toy-reports
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `17.8 ms`

## Evidencias
- (no evidence returned)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-reports",round="r3"}:lines=332`
   (escolhido por: label aiops_telemetry=loki (http://aiops109-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyReportsErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
