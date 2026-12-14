# [DRAFT] ToyOrdersErrorLogsHigh — toy-orders

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **REAL (logs do Loki local)** (`loki:{service="toy-orders",round="r1"}:lines=212`).

## Alerta
- correlation_id: `inc-20261213-0105f6ed`
- fonte: `grafana` / source_id `4fe9a12abc3da04b`
- severidade: `critical`
- startsAt: `2026-12-13T12:12:10+00:00`
- recebido (UTC): `2026-12-13T12:12:46.810640+00:00`
- descricao: AIOPS-VIT demo \(regra do AIOPS-108 r1\) sum\(count\_over\_time\( {service="toy-orders",round="r1",level="ERROR"}\[1m\]\)\) &gt; 5
- labels:
  - `aiops_round`: `r1`
  - `aiops_telemetry`: `loki`
  - `alertname`: `ToyOrdersErrorLogsHigh`
  - `environment`: `poc-local`
  - `grafana_folder`: `AIOPS-VIT`
  - `service`: `toy-orders`
  - `severity`: `critical`

## Causa raiz diagnosticada
**Connection pool exhaustion in toy-orders due to config change \(max\_connections reduced\)**

- confianca: `medium`
- servicos afetados: toy-orders
- versao deployada detectada: `n/a`
- safety verdict: `NEEDS_REVIEW`
- duracao do pipeline: `119.7 ms`

## Evidencias
- Pool exhaustion: POST /orders request &lt;\*&gt; 500: connection pool exhausted \(0/5 available\) \(x197\)

## Passos de reproducao (PoC local)
1. Telemetria do incidente: logs reais puxados do Loki `loki:{service="toy-orders",round="r1"}:lines=212`
   (escolhido por: label aiops\_telemetry=loki \(http\[:\]//aiopsvit-loki:3100\)). Metricas/traces: nenhum.
   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor.
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `ToyOrdersErrorLogsHigh` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL.
- o alerta em si (labels/horario) vem do webhook recebido.
