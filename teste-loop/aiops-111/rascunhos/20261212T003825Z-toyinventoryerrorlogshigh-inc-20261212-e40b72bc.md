# [DRAFT] ToyInventoryErrorLogsHigh — toy-inventory

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-inventory",round="r1"}:lines=369`).

## Alerta
- correlation_id: `inc-20261212-e40b72bc`
- fonte: `grafana` / source_id `e3dd356464d37dcf`
- severidade: `critical`
- startsAt: `2026-12-12T00:38:20+00:00`
- recebido (UTC): `2026-12-12T00:38:25.190268+00:00`
- descricao: AIOPS-111 sum(count_over_time( {service="toy-inventory",round="r1",level="ERROR"}[1m])) > 5
- labels:
  - `aiops_round`: `r1`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyInventoryErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-111`
  - `service`: `toy-inventory`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Deadlock or lock contention in toy-inventory (lock waits / deadlock reported by the lock manager)**

- confianca: `medium`
- servicos afetados: toy-inventory
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `145.2 ms`

## Evidencias
- Lock wait: POST /reservations <*> 500: psycopg.errors.DeadlockDetected: deadlock detected DETAIL: Process <*> waits for ShareLock on transaction <*> blocked by process <*> Process <*> waits for ShareLock on transaction <*> blocked by process <*> (x7)
- Lock wait: restock <*> failed: psycopg.errors.DeadlockDetected: deadlock detected DETAIL: Process <*> waits for ShareLock on transaction <*> blocked by process <*> Process <*> waits for ShareLock on transaction <*> blocked by process <*> (x5)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-inventory",round="r1"}:lines=369`
   (escolhido por: label aiops_telemetry=loki (http://aiops111-loki:3100)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyInventoryErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
