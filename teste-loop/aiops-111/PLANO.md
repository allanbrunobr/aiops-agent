Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-111 — PLANO (escrito ANTES de subir qualquer container)

Escrito em 2026-12-11, por volta de 21:30 -03. Branch
`teste/aiops-111-bugs-ineditos`, base `7ad5fd9` (heurística do AIOPS-110).
A prova da ordem é o horário dos commits: a parte 1 (bugs, logs, causas,
critério, arquitetura) é commitada ANTES de eu ler `agents/diagnoser.py`; a
parte 2 (previsão) entra num 2º commit, depois da leitura. Os dois commits
são anteriores a qualquer container `aiops111-*`.

## Objetivo
Medir a heurística `--no-llm` (base 7ad5fd9) com 3 bugs INÉDITOS: nem o 110
nem os testes dele viram estes bugs nem estas mensagens. Errar é resultado
válido. Não conserto a heurística neste card.

## O que eu já sabia antes de escolher (transparência)
Não li `agents/diagnoser.py` nem os testes/fixtures do 110. Mas, ao me orientar
no worktree, vi:
- os títulos dos commits do 110 (`git log --oneline`): falam em fd leak
  (EMFILE), deadlock/lock wait, retry storm (503/429 sem backoff), "lock
  timeout", "N>=3", "no retry", "backoff veta";
- as primeiras ~30 linhas de `teste-loop/aiops-110/PLANO.md`, até o começo de
  F1, onde aparece `deadlock` como sinal forte (ex.: "deadlock detected");
- o código e o RESULTADO do 109 (reaproveito o loop).
Isso não mudou as mensagens abaixo: cada uma é o que o mecanismo produz num
serviço comum. Registro para o leitor descontar.

## Os 3 bugs (mecanismo primeiro; depois as linhas que ele produz)
Regra: escrevo o defeito e depois as linhas que um serviço comum emitiria, com
a instrumentação usual (status HTTP, exceção do driver/biblioteca, latência).
Nenhuma linha nomeia a causa raiz por conta própria; só repassa o texto que a
camada de baixo (banco, API) devolveu.

### Rodada 1 — deadlock de banco com SELECT ... FOR UPDATE (service `toy-inventory`)
Família que o 110 diz cobrir (deadlock), com OUTRO mecanismo: não são dois
`threading.Lock` do processo (109), é bloqueio de LINHA num banco simulado.
- Banco simulado em memória no mesmo processo (não há imagem de Postgres
  permitida), imitando o Postgres: `SELECT ... FOR UPDATE` toma lock de linha
  até o COMMIT/ROLLBACK; quem espera entra num grafo de espera; depois de
  `deadlock_timeout` = 1 s o detector procura ciclo e aborta UMA das transações
  com o texto do Postgres. A outra segue.
- Bug: dois caminhos de código travam as mesmas linhas em ordens opostas.
  `reserve(order)`: `SELECT * FROM orders WHERE id=$1 FOR UPDATE` e depois
  `SELECT * FROM stock WHERE sku=$2 FOR UPDATE`. `restock(sku)` (job de
  reposição, que roda junto): `stock` FOR UPDATE e depois os `orders`
  pendentes daquele sku FOR UPDATE. Poucos skus "quentes" → ciclos frequentes.
- Logs naturais (o app loga a exceção do driver como chega):
  - INFO `POST /reservations ord-N sku=sku-K qty=Q reserved in 34ms`;
  - ERROR `POST /reservations ord-N 500: psycopg.errors.DeadlockDetected: deadlock detected
    DETAIL: Process P1 waits for ShareLock on transaction T1; blocked by process P2.
    Process P2 waits for ShareLock on transaction T2; blocked by process P1.`
    (numa linha só; é o formato do Postgres);
  - ERROR `restock sku-K failed: psycopg.errors.DeadlockDetected: deadlock detected ...`
    (mesmo texto) quando a vítima é o job.
- **Causa esperada:** deadlock de banco por ordem inconsistente de lock de
  linha (`SELECT ... FOR UPDATE` em orders→stock vs. stock→orders) no
  `toy-inventory`.

### Rodada 2 — retry storm com 429 e Retry-After ignorado (service `toy-geo`)
Família que o 110 diz cobrir (retry storm), com OUTRO mecanismo: o limite não
é de concorrência com 503 (109); é rate limit por janela (token bucket) com
`429 Too Many Requests` e cabeçalho `Retry-After: 1`.
- Dependência simulada `geo-api`: token bucket de 10 req/s (rajada 10). Sem
  token → 429 com `Retry-After: 1`.
- Bug: o cliente trata 429 como erro transitório genérico: retry imediato, até
  4 tentativas, ignora o `Retry-After`, sem backoff e sem jitter. Carga de
  ~8 req/s (abaixo do limite) com rajadas; cada rajada esvazia o bucket, os
  retries imediatos consomem os tokens que voltam e as requisições novas
  também passam a tomar 429.
- Logs naturais (o cliente não loga cabeçalhos):
  - INFO `GET /geocode addr-N 200 lat=… lon=… in 41ms`;
  - WARN `geo-api GET /v1/geocode -> 429 Too Many Requests, retry 2 of 4`;
  - ERROR `GET /geocode addr-N 502: geo-api 429 Too Many Requests (gave up after 4 tries)`.
- **Causa esperada:** retry storm: retries imediatos que ignoram o
  `Retry-After` do 429 amplificam a carga contra o rate limit do `geo-api` no
  `toy-geo`.

### Rodada 3 — starvation de thread pool (service `toy-orders`) — família NÃO coberta
- Bug: os handlers HTTP rodam num executor fixo de 8 threads. Cada `GET
  /orders/ord-N` faz uma escrita SÍNCRONA de auditoria em `audit-svc`, sem
  timeout, dentro do handler. Aos ~10 s o `audit-svc` fica lento (3 s por
  chamada). As 8 threads ficam presas esperando o `audit-svc`; as requisições
  novas esperam um worker livre por até 2 s e são recusadas. Não há deadlock:
  cada thread termina em 3 s, mas a taxa de chegada (~10/s) supera a vazão
  (8/3 ≈ 2,7/s), e a fila não esvazia.
- Logs naturais (servidor com executor instrumentado, como Tomcat/Jetty fazem):
  - INFO `GET /orders/ord-N 200 in 12ms`;
  - WARN `audit-svc write for ord-N took 3004ms`;
  - ERROR `GET /orders/ord-N 503: no worker available within 2.0s (busy=8/8, queued=K)`.
- **Causa esperada:** starvation do thread pool: chamadas bloqueantes e sem
  timeout ao `audit-svc` lento prendem todos os workers do `toy-orders`.

Bugs descartados: socket leak (o texto natural seria de novo
`[Errno 24] Too many open files`, igual ao 109); clock skew e cache stampede,
só para limitar a 3.

## Critério de acerto (fixado antes)
- Por rodada, ACERTOU só se a `root_cause` (rascunho + log do agente):
  1. nomear o mecanismo da rodada:
     - r1: deadlock (de banco / de lock de linha / lock ordering);
     - r2: retry storm / amplificação por retries / retries ignorando 429 ou Retry-After;
     - r3: starvation / esgotamento do thread pool (workers) / chamadas
       bloqueantes ao audit-svc lento. "Deadlock" no r3 = ERROU (outro mecanismo);
  2. E tiver serviço primário = o da rodada.
- "Multiple errors…", "Unknown fault…", outra família ou serviço errado = ERROU.
- A confiança é registrada, mas não muda o acerto.
- Rodada só é válida se `telemetry_source` = `loki:...`; fixture = ERROU.
- Placar: ≥ 2 de 3 = PASSOU. **< 2 de 3 = regra de parada**, aplicada ao placar
  final depois das 3 rodadas. Nenhuma rodada extra, nenhum ajuste de log.
- Se um alerta não disparar, só posso ajustar parâmetros de carga (taxa,
  latência), nunca o texto das mensagens, e registro como desvio.

## Arquitetura (a do 109, aprovada pelo Allan em 11/12 16:27, prefixo aiops111-)

```
 host Docker local (contexto docker) ─── rede aiops111-net ───────────────────┐
 │ aiops111-toy-rN    python:3.12-slim, --memory 256m, bug real no código,
 │   logs via POST /loki/api/v1/push (stdlib, sem pip)
 │ aiops111-loki      grafana/loki:3.7.11, --memory 512m, sem porta publicada
 │ aiops111-grafana   grafana/grafana-oss:13.0.2, --memory 512m
 │   datasource http://aiops111-loki:3100, 3 regras LogQL
 │   sum(count_over_time({service="…",round="rN",level="ERROR"}[1m])) > 5
 │   contact point http://aiops111-agent:47890/webhook
 │ aiops111-agent     hybrid-rag-service-api:latest, --memory 1g, Python 3.11 (desvio aceito)
 │   código do worktree (git archive HEAD) via docker cp em /aiops
 │   os MESMOS 6 pacotes puros do venv da máquina de orquestração em /aiops-deps, nada além:
 │   pydantic_settings, structlog, drain3, cachetools, jsonpickle, slack_sdk
 │   webhook create_webhook_app() + uvicorn em 0.0.0.0:47890; AIOPS_LOKI_URL=http://aiops111-loki:3100
 │   --no-llm / no_rag, Slack dry-run, Jira não chamado, rascunhos → teste-loop/aiops-111/rascunhos/
 └────────────────────────────────────────────────────────────────────────┘
```
- Sempre `--pull never` e `--memory`; só as 4 imagens que já estão no host Docker local.
  Arquivos entram por `docker create` + `docker cp`.
- Sem túnel, sem mexer em `permitopen`. Nada de containers de outros labs nem outro container.
- Se precisar de imagem nova, instalar algo ou copiar pacote fora da lista:
  PARO e pergunto.

## Execução (ordem)
1. Commit deste PLANO (parte 1); leitura do diagnoser; commit da previsão (parte 2).
2. `teste-loop/aiops-111/toy/toy_service.py` + testes unitários sem rede
   (`test_toy_service.py`) + provisionamento do Grafana; `ruff format --check`; commit.
3. Subir aiops111-loki, aiops111-grafana, aiops111-agent.
4. Por rodada: subir `aiops111-toy-rN`, esperar o alerta, conferir rascunho e log,
   **exportar as linhas brutas do Loki** (`query_range` de `{service,round}`) para
   `teste-loop/aiops-111/loki-export/rN.jsonl`, só então remover o toy.
5. `RESULTADO.md` (tabela, previsão × real, desvios, cobertura), commit.
6. Remover todos os `aiops111-*` e a rede; conferir com `docker ps -a`.
Só commits locais. Sem push, sem PR. `.md` entra com `git add -f`.

## Previsão (parte 2: escrita DEPOIS de ler `agents/diagnoser.py` em 7ad5fd9, ~21:32)
Parte 1 commitada em `75c886f` antes desta leitura. Nenhuma mensagem acima mudou.

O que li: `heuristic_diagnosis` roda primeiro as regras antigas (pool,
memória, timeout como evidência); se pool/memória não casam, chama
`_detect_extra_family` sobre template + amostras, em minúsculas, só nos níveis
WARN/ERROR/FATAL, nesta ordem: fd leak → deadlock explícito (`_RE_DEADLOCK`:
`deadlock`, `lock wait timeout`, `could not obtain lock`…) → retry storm (linha
com 503/429/overloaded/too many requests E retry com N ≥ 3, sem backoff, soma
≥ 10 linhas) → deadlock composto (ERROR com timeout + espera interna, sem
palavra de rede; confiança `low`). Sem nada: com timeout → "Timeouts detected…",
`low`; senão "Unknown fault type…", `low`.

| # | Linha decisiva | Regra que casa | Previsão de `root_cause` (confiança) | Previsão |
|---|---|---|---|---|
| r1 | ERROR `… DeadlockDetected: deadlock detected DETAIL: …` | `_RE_DEADLOCK` (`deadlock`); nada de pool/memória/timeout antes | "Deadlock or lock contention in toy-inventory (lock waits / deadlock reported by the lock manager)" (`medium`) | **ACERTA** |
| r2 | WARN `geo-api GET /v1/geocode -> 429 Too Many Requests, retry 2 of 4` | `_RE_OVERLOAD` (429, too many requests) + `_retry_signal` (`retry 3 of 4` nas amostras, N=4 ≥ 3), sem backoff; WARN às centenas ≥ 10. O ERROR (`gave up after 4 tries`) não conta como retry (`tries` não casa `_RE_RETRY`), mas não precisa | "Retry storm in toy-geo: retries without backoff amplify load on an overloaded dependency (503/429)" (`medium`) | **ACERTA** |
| r3 | ERROR `… 503: no worker available within 2.0s (busy=8/8, queued=K)` | nenhuma: sem `timeout`/`timed out` (é "within 2.0s"), sem retry; 503 sozinho não basta; WARN `took 3004ms` não tem palavra-chave | "Unknown fault type detected in toy-orders" (`low`) | **ERRA** |

**Previsão total: 2/3 → PASSARIA no critério.** Leitura honesta antecipada:
os 2 acertos previstos vêm de palavras que a própria camada de baixo escreve
("deadlock detected" do Postgres, "429 … retry k of n" do cliente). Para o
r3 a heurística não tem família; mesmo que eu escrevesse "timed out" ali, cairia
no deadlock composto (mecanismo errado) ou em "Timeouts detected". Não ajustei
nenhuma linha por isso.
Riscos previstos: (a) o Drain trocar o número da contagem por `<*>` no template
do r2 (as amostras ainda trazem o número); (b) o WARN não chegar ao relatório
(no 109 havia WARN no Loki; confiro no rascunho).
