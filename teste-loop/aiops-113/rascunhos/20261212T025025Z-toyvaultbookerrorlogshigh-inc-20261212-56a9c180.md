# [DRAFT] ToyVaultbookErrorLogsHigh — toy-vaultbook

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-vaultbook",round="r1"}:lines=121`).

## Alerta
- correlation_id: `inc-20261212-56a9c180`
- fonte: `grafana` / source_id `7162b769ae22d323`
- severidade: `critical`
- startsAt: `2026-12-12T02:50:20+00:00`
- recebido (UTC): `2026-12-12T02:50:25.190685+00:00`
- descricao: AIOPS-113 sum(count_over_time( {service="toy-vaultbook",round="r1",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r1`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyVaultbookErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-113`
  - `service`: `toy-vaultbook`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Timeouts detected in toy-vaultbook (cause not identified: check dependencies and locks)**

- confianca: `low`
- servicos afetados: toy-vaultbook
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `141.0 ms`

## Evidencias
- Timeouts: POST /v1/transfers 504 Gateway Timeout <*> <*> <*> ledger write did not complete within 2.0s (x19)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-vaultbook",round="r1"}:lines=121`
   (escolhido por: label aiops_telemetry=loki (http://aiops113-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyVaultbookErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
