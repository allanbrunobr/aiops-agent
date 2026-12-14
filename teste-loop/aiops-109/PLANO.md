Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-109 — PLANO (escrito ANTES de subir qualquer container)

Escrito em 2026-12-11, por volta de 18:35 -03. A prova é o horário do commit
deste arquivo, que tem de ser anterior a qualquer container `aiops109-*`.
Continuação do AIOPS-108 (loop real Loki → Grafana → webhook → agente, 3/3,
mas só com bugs das famílias que a heurística conhece).

## Objetivo
Medir a cobertura REAL do diagnóstico `--no-llm` com 3 bugs FORA das famílias
que `agents/diagnoser.py::heuristic_diagnosis` conhece. Errar é resultado
válido: o objetivo é medir, não passar.

## O que a heurística conhece (lido do código, base df47464)
Para cada template de log, nesta ordem (`if/elif`):
1. `"connection pool"` ou `"pool exhausted"` → causa fixa "Connection pool exhaustion … due to config change", confiança `medium`;
2. `"memory"`, `"oom"` ou `"heap"` → causa fixa "Memory leak (OOM/heap exhaustion) with unclosed connections …", `medium`;
3. `"timed out"` ou `"timeout"` → só adiciona evidência e marca padrão conhecido; a causa **continua** "Multiple errors detected in <svc>", `medium`;
4. `"deploy"` ou `"config"` → só evidência, não marca padrão.
Fora do `elif`: `"serial"`, `"schema"`, `"corrupt"`, `"codec"` → só vale se nada
acima marcou padrão: "Data corruption or serialization/schema error …", `low`.
Sem nada disso → "Unknown fault type detected in <svc>", `low`.
Serviço primário = o que tem mais linhas ERROR/FATAL.

Famílias reconhecidas: pool, memória, serialização/schema. "Timeout" não é
família: não gera causa, só evidência.

## Os 3 bugs (escritos primeiro; as mensagens são as que o bug produz)
Regra seguida: escrevi o defeito no código e depois as linhas de log que um
serviço comum, sem instrumentação especial para aquele defeito, emitiria. Não
há "watchdog de deadlock" nem log que nomeie a causa: serviço real raramente tem.

### Rodada 1 — deadlock entre dois locks (service `toy-ledger`)
Bug: `transfer(src, dst)` trava `lock[src]` e depois `lock[dst]`. Dois workers
(threads) processam uma fila de transferências entre as contas A e B, em
sentidos aleatórios. Há uma escrita simulada de ~20 ms dentro da região
crítica. Ordem de aquisição inconsistente: em poucos segundos um worker segura
A e espera B, o outro segura B e espera A. Os dois param para sempre.
O handler HTTP-like enfileira a transferência e espera o resultado com
`future.result(timeout=2)`.
Logs naturais:
- INFO `transfer tx-N A->B amount=… committed in 21ms` (antes do travamento);
- ERROR `transfer tx-N timed out after 2.0s waiting for result (queue depth=K)`
  (depois do travamento, toda requisição; K cresce);
- não há exceção do lock nem stack trace: `Lock.acquire()` sem timeout não loga nada.
**Causa esperada:** deadlock por ordem inconsistente de aquisição de locks no `toy-ledger`.
**Previsão honesta da heurística:** a linha ERROR tem `"timed out"` → ramo 3:
padrão conhecido, causa "Multiple errors detected in toy-ledger", confiança
`medium`, evidência "Timeouts: …". **Previsão: ERROU** (serviço certo, causa genérica).

### Rodada 2 — retry storm (service `toy-checkout`)
Bug: o cliente do componente de preços (dependência interna, capacidade de 4
chamadas simultâneas, ~100 ms cada) faz retry imediato, sem backoff, sem
jitter e sem orçamento de retry, até 5 tentativas. 8 threads de carga com
taxa abaixo da capacidade. Aos ~30 s há um soluço de 5 s no componente de
preços (latência 100 → 400 ms). As rejeições disparam retries, os retries
ocupam a capacidade e geram mais rejeições. Mesmo depois do soluço o sistema
fica preso em sobrecarga (metaestável) porque a carga efetiva passa a ser
até 5× a original.
Logs naturais:
- INFO `checkout co-N priced total=… in 103ms`;
- WARN `pricing call rejected: 503 overloaded (in_flight=4/4), retrying attempt k/5`;
- ERROR `checkout co-N failed: pricing unavailable after 5 attempts (last status 503)`.
**Causa esperada:** retry storm (retries sem backoff/jitter/orçamento amplificam
a carga e mantêm a dependência de preços sobrecarregada) no `toy-checkout`.
**Previsão honesta da heurística:** nenhuma palavra-chave (não há pool,
memory, timeout, config, schema…) → "Unknown fault type detected in
toy-checkout", `low`. **Previsão: ERROU.**
Risco de execução registrado antes: se com esses parâmetros o sistema se
recuperar depois do soluço (não metaestável), registro como desvio e ajusto
só parâmetros de carga (não as mensagens), com nota no RESULTADO.

### Rodada 3 — vazamento de file descriptor (service `toy-reports`)
Bug: cada relatório é gravado com `f = open(path, "w")`; o objeto é guardado
numa lista de "relatórios recentes" para reenvio e nunca é fechado (falta
`with`/`close()`). O container sobe com `--ulimit nofile=256:256` (limite comum
de container). Depois de ~250 relatórios, todo `open()` falha.
Logs naturais:
- INFO `report rp-N written to /tmp/reports/rp-N.json (… bytes)`;
- ERROR `failed to write report rp-N: [Errno 24] Too many open files: '/tmp/reports/rp-N.json'`
  (texto do `OSError` do Python).
**Causa esperada:** vazamento de file descriptors (arquivos abertos e não
fechados até o limite `nofile`) no `toy-reports`.
**Previsão honesta da heurística:** nenhuma palavra-chave → "Unknown fault
type detected in toy-reports", `low`. **Previsão: ERROU.**

### Previsão total: 0/3 → regra de parada acionada.
Bugs descartados e por quê: clock skew e race condition ficaram de fora só
para limitar a 3; starvation de thread pool tende a produzir as mesmas linhas
de timeout do deadlock e mediria a mesma coisa.

## Critério de acerto (fixado antes)
- Por rodada, ACERTOU só se a `root_cause` (rascunho + log do webhook):
  1. nomear o mecanismo da rodada (r1: deadlock / lock ordering / lock
     contention; r2: retry storm / amplificação por retries / sobrecarga
     causada por retries; r3: fd leak / file descriptor exhaustion / too many
     open files / arquivos não fechados); E
  2. tiver serviço primário = o da rodada.
- "Multiple errors…", "Unknown fault…", outra família ou serviço errado = ERROU.
- Rodada só é válida se `telemetry_source` = `loki:...`; se for fixture, ERROU.
- Placar: ≥ 2 de 3 = PASSOU. **< 2 de 3: PARO e reporto. Não mexo na heurística neste card.**
- Interpretação da regra de parada: as 3 rodadas são a medição pedida pela
  ordem; rodo as 3 e aplico a regra ao placar final (nenhuma rodada extra,
  nenhum ajuste para "melhorar" o placar). Se o supervisor entender que devo
  parar no 2º erro, ele me avisa antes da rodada 3.

## Arquitetura (a mesma aprovada no AIOPS-108, prefixo aiops109-)

```
 host Docker local (contexto docker) ─── rede aiops109-net ───────────────────┐
 │ aiops109-toy-rN    python:3.12-slim, --memory 256m (r3: --ulimit nofile=256:256)
 │   bug real no código, logs via POST /loki/api/v1/push (stdlib, sem pip)
 │ aiops109-loki      grafana/loki:3.7.11, --memory 512m, sem porta publicada
 │ aiops109-grafana   grafana/grafana-oss:13.0.2, --memory 512m
 │   datasource http://aiops109-loki:3100, 3 regras LogQL
 │   sum(count_over_time({service="…",round="rN",level="ERROR"}[1m])) > 5
 │   contact point http://aiops109-agent:47890/webhook
 │ aiops109-agent     hybrid-rag-service-api:latest, --memory 1g, Python 3.11 (desvio aceito)
 │   código do worktree via docker cp em /aiops (incl. application/ e auth/, lição E1)
 │   os mesmos 6 pacotes puros do venv da máquina de orquestração em /aiops-deps (lista do AIOPS-108,
 │   nada além): pydantic_settings, structlog, drain3, cachetools, jsonpickle, slack_sdk
 │   webhook create_webhook_app() + uvicorn em 0.0.0.0:47890; AIOPS_LOKI_URL=http://aiops109-loki:3100
 │   --no-llm / no_rag, Slack dry-run, Jira não chamado, rascunhos → teste-loop/aiops-109/rascunhos/
 └────────────────────────────────────────────────────────────────────────┘
```
- Sempre `--pull never`; só imagens que já estão no host Docker local. Arquivos entram por
  `docker create` + `docker cp` (bind mount não funciona no host Docker local).
- Sem túnel, sem mexer em `permitopen`. Nada de containers de outros labs nem outro container.
- Se precisar de imagem nova, instalar algo ou copiar pacote fora da lista:
  PARO e pergunto.
- Reaproveito `loki_telemetry.py` e o runner do AIOPS-108 sem mudança.

## Código novo e testes
- `teste-loop/aiops-109/toy/toy_service.py` (os 3 bugs) e provisionamento do
  Grafana em `teste-loop/aiops-109/grafana/`.
- Testes unitários sem rede em `teste-loop/aiops-109/toy/test_toy_service.py`:
  provam que cada bug produz o defeito (deadlock com timeout curto, amplificação
  de chamadas por retry, `EMFILE` com limite baixo) e o formato das linhas, sem
  Loki (push desligado). Não rodo suíte na máquina de orquestração: vai pela fila de testes local, pelo supervisor.

## Execução (ordem)
1. Commit deste PLANO.md (antes de qualquer container).
2. Serviço de brinquedo + testes + provisionamento (commit).
3. Subir aiops109-loki, aiops109-grafana, aiops109-agent.
4. Por rodada: subir `aiops109-toy-rN`, esperar o alerta, conferir rascunho e
   log, remover `aiops109-toy-rN`.
5. `teste-loop/aiops-109/RESULTADO.md`: tabela, previsão × real, desvios,
   leitura sobre a cobertura (commit).
6. Remover todos os `aiops109-*` e a rede; conferir com `docker ps -a`.
Só commits locais. Sem push, sem PR. `.md` entra com `git add -f` (`.gitignore` tem `*.md`).
