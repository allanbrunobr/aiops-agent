# AIOPS-111 — RESULTADO

- PLANO parte 1 (bugs, logs, causas, critério, arquitetura): `75c886f` (21:29:55 -03),
  commitada antes de ler `agents/diagnoser.py`.
- PLANO parte 2 (previsão, depois da leitura): `44ec6b8` (21:30:57 -03).
- Serviço, 8 testes sem rede e provisionamento: `f4b1f39` (21:35:57 -03).
- Primeiro container (`aiops111-net`/`aiops111-loki`): ~21:36:3x -03, depois dos 3 commits.
- Rodadas: 21:38:03 a 21:39:51 -03. Limpeza: 21:40:08.
- Modo `no_llm=True`, `no_rag=True`, heurística da base `7ad5fd9` (AIOPS-110) sem
  mudança. Tudo local no M1 (`m1-docker`). Slack em dry-run, Jira não chamado.

## Fluxo (igual ao 109, prefixo aiops111-)
`aiops111-toy-rN` (python:3.12-slim) → push → `aiops111-loki` (3.7.11) →
`aiops111-grafana` (13.0.2, `sum(count_over_time({service,round,level="ERROR"}[1m])) > 5`)
→ webhook → `aiops111-agent` (hybrid-rag-service-api:latest, Py 3.11) → o agente lê
o Loki → pipeline no-llm → rascunho.

## Tabela

| # | Bug real (código) | Linha de erro que o bug produziu | Alerta | Telemetria | Causa diagnosticada (confiança) | Causa esperada | Previsão | Resultado |
|---|---|---|---|---|---|---|---|---|
| 1 | `reserve()` faz FOR UPDATE em orders→stock; `restock()` em stock→orders; banco simulado com detector de deadlock tipo Postgres | `POST /reservations ord-N 500: psycopg.errors.DeadlockDetected: deadlock detected DETAIL: Process P waits for ShareLock on transaction T; blocked by process Q. …` (+ `restock sku-K failed: …` com o mesmo texto) | ToyInventoryErrorLogsHigh, 21:38:25 | `loki:{service="toy-inventory",round="r1"}:lines=369` | Deadlock or lock contention in toy-inventory (lock waits / deadlock reported by the lock manager) (`medium`) | deadlock de banco por ordem de lock de linha | essa frase, medium → ACERTA | **ACERTOU** (previsão exata) |
| 2 | cliente faz retry imediato em 429, ignora `Retry-After: 1`, até 4 tentativas; rate limit de 10 req/s que conta rejeitadas | WARN `geo-api GET /v1/geocode -> 429 Too Many Requests, retry k of 4`; ERROR `GET /geocode addr-N 502: geo-api 429 Too Many Requests (gave up after 4 tries)` | ToyGeoErrorLogsHigh, 21:39:08 | `loki:{service="toy-geo",round="r2"}:lines=397` | Retry storm in toy-geo: retries without backoff amplify load on an overloaded dependency (503/429) (`medium`; evidência: o WARN, x285) | retry storm por 429 com Retry-After ignorado | essa frase, medium → ACERTA | **ACERTOU** (previsão exata) |
| 3 | pool fixo de 8 handlers; chamada síncrona sem timeout ao `audit-svc`, que fica com 3 s aos 10 s | ERROR `GET /orders/ord-N 503: no worker available within 2.0s (busy=8/8, queued=K)`; WARN `audit-svc write for ord-N took 30xxms` | ToyOrdersErrorLogsHigh, 21:39:46 | `loki:{service="toy-orders",round="r3"}:lines=149` | Unknown fault type detected in toy-orders (`low`, sem evidência) | starvation do thread pool | "Unknown fault…", low → ERRA | **ERROU** (previsão exata) |

**Placar: 2/3.** Critério (≥ 2 de 3): **PASSOU.** Regra de parada aplicada ao
placar final: não aciona. As 3 rodadas são válidas (`telemetry_source` = `loki:…`)
e o serviço primário veio certo nas 3.

**Previsão contra o real: 3 de 3 previsões exatas** (frase, confiança e evidência
esperada). Os riscos registrados no PLANO não aconteceram: o WARN do r2 chegou ao
relatório e o Drain manteve `of 4` no template (`retry <*> of 4`).

## Linhas brutas do Loki (exportadas ANTES da limpeza)
`query_range` de `{service,round}` em 1 h, de dentro do `aiops111-agent`:

| Arquivo | Linhas | ERROR | WARN | INFO | 1º ERROR após subir |
|---|---|---|---|---|---|
| `loki-export/r1.jsonl` | 661 | 23 | 0 | 638 | 1,0 s (8 dos 23 ERROR são do `restock`) |
| `loki-export/r2.jsonl` | 582 | 137 | 411 | 34 | 1,7 s |
| `loki-export/r3.jsonl` | 316 | 138 | 55 | 123 | 13,3 s (audit lento a partir dos 10 s) |

Formato: uma linha JSON por entrada, `{ts, stream, line}`. Os rascunhos estão em
`rascunhos/` e o log do agente, com os 3 `POST /webhook` e os 3 `pipeline.executed`,
em `agent-server.log`.

## Desvios
- **D1. Contexto que vi antes de escolher os bugs** (registrado no PLANO antes do
  1º commit): os títulos dos commits do 110 e as ~30 primeiras linhas do PLANO do
  110 (o `deadlock` como sinal forte). Eu já sabia, então, que "deadlock" e
  "429 + retry" eram palavras da heurística. As mensagens do r1 e do r2 são o
  texto real do Postgres/psycopg e o de um cliente HTTP comum, mas o leitor deve
  descontar: os dois acertos vieram de bugs cujo log natural traz a palavra da
  família.
- **D2. Ajuste de carga no r1 antes de qualquer container:** passo de 10 → 20 ms
  dentro da transação (`R1_STEP_S`, padrão 0.02), porque a simulação local dava
  ~12 ERROR/min, perto do limiar de 5. O texto das linhas não mudou. Está no commit
  `f4b1f39`.
- **D3. r2 começou antes das rajadas planejadas.** O 1º 429 veio a 1,7 s, antes da
  1ª rajada (5 s): a carga Poisson de 8 req/s às vezes passa de 10 no mesmo
  segundo, e como o rate limit conta as rejeitadas, os retries imediatos
  realimentam o 429. O mecanismo é o planejado; só o gatilho foi mais cedo.
- **D4. Launcher do agente:** a 1ª tentativa (`exec` do script inteiro) falhou com
  `NameError: __file__` e o container não subiu. Recriei com
  `import run_webhook_server` (`PYTHONPATH` com `/aiops/infra`) + uvicorn em
  0.0.0.0:47890. App e código sem mudança.
- **D5. Versões dos pacotes:** os mesmos 6 pacotes do venv do M5, mas o venv mudou
  desde o 108: pydantic_settings 2.16.3 (era 2.16.2) e slack_sdk 3.47.0 (era
  3.46.0). Nenhum pacote fora da lista e nenhum `.so`.
- **D6. Testes:** os 8 testes rodaram no M5 chamando as funções `test_*` direto
  (sem pytest no python do sistema; não instalei nada). 8/8 PASS, ~2 s. A suíte do
  repo (`test_docs_consistency`, `test_silent_failures`) não rodou: fica para a
  fila do M1. Conferi à mão: sem `except …: pass` e sem uvicorn seguido de
  host:porta nos `.md`. `ruff format --check` (0.17.5) e `ruff check` limpos.
- **D7. Python 3.11 na imagem do agente** (desvio já aceito).

## O que isso diz sobre a cobertura
- **As famílias novas do 110 generalizam para mecanismos diferentes, quando o log
  traz o vocabulário da família.** Um deadlock de banco (não de `threading.Lock`)
  e um retry storm por 429/rate limit (não por 503/concorrência) foram reconhecidos
  com o texto natural do driver e do cliente. Os testes do 110 não viram nenhuma
  dessas linhas.
- **O acerto é lexical, não causal.** O r1 acerta porque o Postgres escreve
  "deadlock detected". Um deadlock sem detector (o do 109) só cai no ramo
  "composto" quando o log tem timeout + fila. O r2 acerta porque o cliente escreve
  "429" e "retry k of n"; um cliente que só logasse o ERROR final ("gave up after
  4 tries") não casaria: `tries` não está em `_RE_RETRY`.
- **Família não coberta continua sem diagnóstico.** Starvation do pool sai como
  "Unknown fault type", `low`, sem evidência, embora o log diga `busy=8/8` e
  `audit-svc … took 3004ms`. Ao menos a confiança é `low` (não finge saber). Se a
  linha dissesse "timed out waiting for a worker", a heurística cairia no deadlock
  composto (`low`), com o mecanismo errado; isso não foi medido aqui.
- **A previsão pela leitura do código seguiu exata (3/3, como no 109).** O modo
  no-llm continua um dicionário: agora de 6 famílias, que acerta quando a camada de
  baixo escreve o nome do problema.
- Fora do escopo (decisão do Allan): medir uma família não coberta com redação
  de timeout; medir as mesmas rodadas com LLM.

## Limpeza (confirmada)
- `docker rm -f` em aiops111-toy-r3, aiops111-agent, aiops111-grafana e
  aiops111-loki; toy-r1 e toy-r2 removidos ao fim de cada rodada, depois do export.
  `docker network rm aiops111-net`.
- `docker ps -a --filter name=aiops111-` → 0; redes aiops111 → 0.
- lab-afya-grafana e lab-afya-loki seguiram `Up 46 hours`, sem toque. Nenhum outro
  container tocado. Staging em /tmp removido. Sem imagem baixada, sem instalação,
  sem push nem PR.
