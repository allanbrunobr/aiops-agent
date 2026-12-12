# [DRAFT] ToyBillrunErrorLogsHigh — toy-billrun

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-billrun",round="r3"}:lines=57`).

## Alerta
- correlation_id: `inc-20261212-ca600681`
- fonte: `grafana` / source_id `8bffb9e1f9ba8a4b`
- severidade: `critical`
- startsAt: `2026-12-12T02:55:50+00:00`
- recebido (UTC): `2026-12-12T02:55:56.711633+00:00`
- descricao: AIOPS-113 sum(count_over_time( {service="toy-billrun",round="r3",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r3`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyBillrunErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-113`
  - `service`: `toy-billrun`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Unknown fault type detected in toy-billrun**

- confianca: `low`
- servicos afetados: toy-billrun
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `9.2 ms`

## Evidencias
- (no evidence returned)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-billrun",round="r3"}:lines=57`
   (escolhido por: label aiops_telemetry=loki (http://aiops113-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyBillrunErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
