# [DRAFT] ToyPagerelayErrorLogsHigh — toy-pagerelay

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-pagerelay",round="r2"}:lines=1006`).

## Alerta
- correlation_id: `inc-20261212-420b5b99`
- fonte: `grafana` / source_id `573b188a5c20f045`
- severidade: `critical`
- startsAt: `2026-12-12T02:53:30+00:00`
- recebido (UTC): `2026-12-12T02:53:38.420487+00:00`
- descricao: AIOPS-113 sum(count_over_time( {service="toy-pagerelay",round="r2",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r2`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyPagerelayErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-113`
  - `service`: `toy-pagerelay`
  - `severity`: `critical`

## Causa raiz diagnosticada
**File descriptor leak (EMFILE / Too many open files) in toy-pagerelay: files or sockets opened and not closed until the nofile limit**

- confianca: `medium`
- servicos afetados: toy-pagerelay
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `40.9 ms`

## Evidencias
- FD exhaustion: relay: accept() failed: [Errno 24] Too many open files (x32)
- FD exhaustion: delivery failed for notification <*> <*> [Errno 24] Too many open files (x248)
- Timeouts: delivery failed for notification <*> channel=webhook: timed out (x2)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-pagerelay",round="r2"}:lines=1006`
   (escolhido por: label aiops_telemetry=loki (http://aiops113-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyPagerelayErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
