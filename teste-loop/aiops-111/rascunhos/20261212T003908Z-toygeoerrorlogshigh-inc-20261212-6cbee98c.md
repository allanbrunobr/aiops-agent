# [DRAFT] ToyGeoErrorLogsHigh — toy-geo

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-geo",round="r2"}:lines=397`).

## Alerta
- correlation_id: `inc-20261212-6cbee98c`
- fonte: `grafana` / source_id `43caf5a096008565`
- severidade: `critical`
- startsAt: `2026-12-12T00:39:00+00:00`
- recebido (UTC): `2026-12-12T00:39:08.391240+00:00`
- descricao: AIOPS-111 sum(count_over_time( {service="toy-geo",round="r2",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r2`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyGeoErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-111`
  - `service`: `toy-geo`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Retry storm in toy-geo: retries without backoff amplify load on an overloaded dependency (503/429)**

- confianca: `medium`
- servicos afetados: toy-geo
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `17.0 ms`

## Evidencias
- Retries vs overloaded dependency: geo-api GET /v1/geocode -> 429 Too Many Requests, retry <*> of 4 (x285)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-geo",round="r2"}:lines=397`
   (escolhido por: label aiops_telemetry=loki (http://aiops111-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyGeoErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
