Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-100 — RESULTADO

- Inicio: 2026-12-11 14:46:45 -03
- Fim: 2026-12-11 14:54:42 -03
- Tempo gasto: ~9 min (bem abaixo do limite de 1 dia de adaptacao)
- Modo: `no_llm=True`, `no_rag=True` (sem LLM, sem chamadas externas)
- Fonte do alerta: **Grafana REAL local** (`grafana/grafana-oss:13.0.2`, container
  `aiops100-grafana`, 127.0.0.1:3045). **Nao** usei o fallback `infra/test-webhook.sh`.

## Causa esperada (escrita antes dos disparos)
Ver `teste-loop/CAUSA-ESPERADA.md` (escrito as 14:47, antes de subir servidor e Grafana):
esgotamento do connection pool do **payment-svc** pela mudanca de config
(max_connections 200 -> 50). ACERTO = "connection pool exhaustion" + servico payment-svc.

## Disparos (Grafana -> webhook -> aiops-agent no-llm -> rascunho)
Os 3 alertas entraram no webhook as 17:52:44Z (14:52:44 -03), todos `202 Accepted`,
cada um com fingerprint proprio (alertname diferente): o dedup nao descartou nenhum
(0 eventos de duplicata no log).

| # | Horario (recebido) | Alerta Grafana | Seed da telemetria | Causa diagnosticada | Causa esperada | Resultado |
|---|---|---|---|---|---|---|
| 1 | 14:52:44 -03 | PaymentSvcHighErrorRate | 101 | Connection pool exhaustion in payment-svc due to config change (max_connections reduced) | pool exhaustion no payment-svc (config max_connections 200->50) | **ACERTOU** |
| 2 | 14:52:44 -03 | PaymentSvcLatencyP95High | 202 | Connection pool exhaustion in payment-svc due to config change (max_connections reduced) | idem | **ACERTOU** |
| 3 | 14:52:44 -03 | PaymentSvcDBPoolSaturation | 303 | Connection pool exhaustion in payment-svc due to config change (max_connections reduced) | idem | **ACERTOU** |

Rascunhos (um por disparo) em `teste-loop/rascunhos/`:
- `20261211T175244Z-paymentsvchigherrorrate-inc-20261211-6353c06a.md`
- `20261211T175244Z-paymentsvclatencyp95high-inc-20261211-048fdca4.md`
- `20261211T175244Z-paymentsvcdbpoolsaturation-inc-20261211-5e58828b.md`

Log do servidor webhook: `teste-loop/webhook-server.log`.

**Placar: 3/3.** Pelo criterio (>= 2 de 3 e adaptacao < 1 dia) o teste PASSOU.

## Veredito
**aiops-agent APROVADO como motor do loop no PoC local** (3/3, ~9 min de adaptacao).
Com a ressalva forte abaixo: o acerto mede a heuristica no-llm em cima de
telemetria SIMULADA ja conhecida do repo, e nao a capacidade de diagnosticar
telemetria real.

## Leitura honesta / limitacoes (importante)
- **A telemetria e simulada.** O Grafana manda so metadados do alerta. Logs,
  metricas e traces vem do cenario `payment-pool-exhaustion` do repo
  (`data/sample_incident.py`), escolhido pelo label `aiops_scenario` da regra do
  Grafana. A variacao entre os disparos e so o seed (101/202/303).
- **A heuristica no-llm faz casamento de palavra-chave** (`agents/diagnoser.py::heuristic_diagnosis`):
  qualquer template de log com "connection pool"/"pool exhausted" gera exatamente
  essa frase de causa raiz. Entao, uma vez que a telemetria certa chega, o acerto e
  quase garantido. O que o teste prova: o encanamento ponta a ponta funciona
  (Grafana real -> webhook com auth -> dedup -> pipeline de 9 nodes -> rascunho) e
  o diagnostico depende da telemetria, nao fica preso a um valor fixo.
- **Controle negativo** (fora dos 3 disparos, rodado direto no runner, sem Grafana):
  o mesmo alerta com `aiops_scenario=memory-leak` deu "Memory leak (OOM/heap
  exhaustion) ... in api-server"; com `unknown-fault` deu "Data corruption or
  serialization/schema error ... in data-processor". Ou seja, a causa muda com a
  telemetria e nao vem hardcoded.
- Safety verdict `NEEDS_REVIEW` (rollback proposto `kubectl rollout undo deployment/payment-svc`
  ficou `pending_approval`). TNR pulado (`no_health_snapshots`). Nada foi executado.
- Slack em dry-run (sem token, `AIOPS_WEBHOOK_SLACK_REAL` != 1). Nenhuma chamada ao Jira.

## O que foi adaptado (codigo)
- `interfaces/http/webhook/telemetry_fixtures.py` (novo): escolhe o cenario
  **simulado** por alerta (label `aiops_scenario` -> mapa por servico -> fallback
  antigo `payment-pool-exhaustion` seed 42). Seed vem do label `aiops_fixture_seed`
  ou de um hash do titulo. Docstring marca que e SIMULADO.
- `interfaces/http/webhook/pipeline_runner.py`: troca `create_incident()` fixo por
  `resolve_telemetry(alert)`; `telemetry_source` agora diz
  `simulated-fixture:<cenario>:seed=<n>`; parametro opcional `draft_dir` grava o rascunho.
- `interfaces/http/webhook/card_draft.py` (novo): grava o markdown local
  (causa, evidencias, passos de reproducao, o que e simulado).
- `infra/run_webhook_server.py`: `draft_dir` vem de `AIOPS_DRAFT_DIR` (sem a env,
  o comportamento antigo e o mesmo).
- `teste-loop/grafana/provisioning/`: datasource TestData, contact point webhook
  (Bearer `test-grafana-token-local`) e 3 regras CSV deterministicas (38>10, 4800>1000, 100>90).

## Infra / ambiente (o que de fato aconteceu)
- Antes de subir: `docker stats` sem nada pesado. o Grafana de outro lab (containers de outros labs) em 165MiB/512MiB,
  memoria livre do sistema em 44%. Container com `--memory 512m --pull never`.
- O `docker` deste shell usa um contexto docker via ssh, ou seja,
  o container rodou no **host Docker local**, nao na máquina de orquestração. Consequencias:
  - bind mount falhou (`mkdir /host_mnt/<caminho do host>/...: permission denied`), entao usei
    `docker create` + `docker cp` dos YAMLs de provisionamento;
  - `host.docker.internal:47890` dentro do container aponta para o host Docker local, onde nada
    escutava. Abri um tunel reverso temporario `ssh -N -R 127.0.0.1:47890:127.0.0.1:47890 <host Docker local>`
    (escutando so no loopback do host Docker local) para o webhook da máquina de orquestração. O tunel foi encerrado no fim.
  - A primeira rodada de notificacoes do Grafana (17:50:50Z) se perdeu por isso;
    os alertas chegaram no reenvio do grupo seguinte (17:52:44Z).
- Python: reusei o venv local existente (Python 3.12). Nada instalado.
  Esse venv nao tem pytest, entao **nao rodei testes unitarios**. A validacao foi um
  smoke test do `PipelineRunner` + a execucao real ponta a ponta.
- Limpeza: `docker rm -f aiops100-grafana` (so ele). Os containers de outros labs seguiram `Up`.
  Servidor webhook e tunel encerrados.
- Nenhuma imagem baixada, nenhum push, nenhuma mensagem enviada.

## Perguntas para o Allan (nao bloqueiam este resultado)
1. Proximo passo para o resultado valer de verdade: telemetria real em vez de fixture.
   Opcoes: (a) puxar logs do Loki local (o Loki dos containers de outros labs) pelo `service` do alerta;
   (b) bug injetado de verdade num servico de brinquedo que emita logs no Loki;
   (c) parar aqui (o PoC so prova o encanamento).
   **Recomendada: (b)**, porque prova diagnostico de telemetria nunca vista, e nao
   so casamento de palavra-chave num cenario conhecido.
2. Testes unitarios dos arquivos tocados: rodar pela fila de testes local (`ci-slot.sh`) ou
   instalar pytest no venv local? **Recomendada: fila de testes local**, quando voce pedir.
