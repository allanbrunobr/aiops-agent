# [DRAFT] ToyCatalogErrorLogsHigh — toy-catalog

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-catalog",round="r2"}:lines=592`).

## Alerta
- correlation_id: `inc-20261211-135be33e`
- fonte: `grafana` / source_id `ae14c6dc7bb1f8f1`
- severidade: `critical`
- startsAt: `2026-12-11T19:33:30+00:00`
- recebido (UTC): `2026-12-11T19:33:38.401175+00:00`
- descricao: AIOPS-108 sum(count_over_time( {service="toy-catalog",round="r2",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r2`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyCatalogErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-108`
  - `service`: `toy-catalog`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Memory leak (OOM/heap exhaustion) with unclosed connections detected in toy-catalog**

- confianca: `medium`
- servicos afetados: toy-catalog
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `28.5 ms`

## Evidencias
- Memory issue: GET /catalog/items request <*> 500: heap usage above limit (8208 KiB > 8192 KiB), cache entries=513 (x78)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-catalog",round="r2"}:lines=592`
   (escolhido por: label aiops_telemetry=loki (http://aiops108-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyCatalogErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
