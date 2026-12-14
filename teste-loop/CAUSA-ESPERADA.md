# AIOPS-100 — Causa esperada (escrita ANTES de qualquer disparo)

Escrito em: 2026-12-11 14:47 -03, antes de subir o servidor e antes de qualquer alerta.

## Bug injetado
Cenario ja existente no repo: `payment-pool-exhaustion` (data/sample_incident.py).
Telemetria SIMULADA (logs/metricas/traces gerados por seed), nao e dado real.

Historia injetada: deploy `payment:v2.3.1` com config que reduziu
`max_connections` de 200 para 50 no payment-svc -> pool de conexoes com o banco
esgota -> timeouts/erros 5xx no payment-svc e cascata no gateway/order-svc.

## Causa raiz esperada (criterio de ACERTO)
Esgotamento do connection pool do **payment-svc**, causado pela mudanca de
config no deploy (max_connections reduzido de 200 para 50).

Conta como ACERTOU somente se o diagnostico apontar:
1. connection pool exhaustion (ou equivalente explicito), E
2. servico primario = payment-svc.
Mencionar a mudanca de config/max_connections e desejavel, mas 1+2 sao obrigatorios.
Qualquer outra causa (memory leak, unknown fault, "multiple errors", servico
errado) = ERROU.

## Os 3 disparos planejados (mesmo bug, alertas distintos)
1. `PaymentSvcHighErrorRate`   — taxa de erro alta no payment-svc
2. `PaymentSvcLatencyP95High`  — latencia p95 alta no payment-svc
3. `PaymentSvcDBPoolSaturation` — saturacao do pool de conexoes do payment-svc
Cada um com alertname diferente (fingerprint de dedup diferente) e seed de
telemetria diferente (variacao dos dados simulados).
