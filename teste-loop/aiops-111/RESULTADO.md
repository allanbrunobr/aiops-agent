Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-111 — RESULTADO

## ERRATA (revisão independente, 11/12) — leia antes do resto
Seção acrescentada depois do commit `51c0d6f`. O texto original, abaixo, **não
foi apagado**. Onde ele contradiz esta errata, vale a errata. Nada foi
reexecutado: nenhum container, nenhum teste.

### E1. r1 e r2 medem regressão, não generalização (P1)
A redação de r1 e r2 já estava nos testes e no PLANO do AIOPS-110. Eu não
conferi isso antes de afirmar que eram inéditos:

| Rodada | Linha do AIOPS-111 | Já visto no AIOPS-110 |
|---|---|---|
| r1 | `psycopg.errors.DeadlockDetected: deadlock detected DETAIL: Process P waits for ShareLock on transaction T; blocked by process Q. …` | `tests/test_heuristic_aiops110.py` (~l. 160-171): `ERROR: deadlock detected DETAIL: Process N waits for ShareLock on transaction T`; PLANO do 110, P1c "ERROR: deadlock detected" (Postgres) |
| r2 | WARN `geo-api GET /v1/geocode -> 429 Too Many Requests, retry k of 4`; ERROR `… 429 Too Many Requests (gave up after 4 tries)` | `tests/test_heuristic_aiops110.py:172-186` (`test_http_429_retries`): `HTTP 429 Too Many Requests from inventory-api, retry k of 6` e `gave up after 6 retries (status 429)`; PLANO do 110, P2b |

O mecanismo no código do brinquedo é outro: lock de linha em banco simulado, e
rate limit com `Retry-After` ignorado. Mas a heurística é lexical e só vê o
texto. O texto é, na prática, o mesmo dos testes do 110: só mudam o prefixo e
os números.

Reclassificação:

| Rodada | Classificação corrigida | Resultado |
|---|---|---|
| r1 | **regressão com log real** (redação já vista nos testes do 110) | acertou (vale como regressão) |
| r2 | **regressão com log real** (redação já vista nos testes do 110) | acertou (vale como regressão) |
| r3 | **único bug inédito** (thread pool starvation, família não coberta) | **errou** |

- **Placar de generalização: 0/1.** O "2/3 PASSOU" do texto original mistura
  regressão com generalização e **não vale** como medição de bugs inéditos.
- **O objetivo do card (medir a heurística com 3 bugs inéditos) NÃO foi atingido
  para r1 e r2.** A ordem pedia pelo menos 1 bug de família coberta com OUTRA
  redação de log. Nenhum dos dois cumpre isso.
- **Retiro a conclusão** de "O que isso diz sobre a cobertura", 1º item ("As
  famílias novas do 110 generalizam para mecanismos diferentes…" e "Os testes do
  110 não viram nenhuma dessas linhas"). Essa conclusão é falsa. Este card não dá
  evidência de generalização das famílias novas.
- **O valor real de r1 e r2:** os exports `loki-export/r1.jsonl` e `r2.jsonl` são
  logs reais, produzidos por código com o bug e passados por Loki → Grafana →
  webhook → agente. Eles confirmam, fora dos testes unitários, que as regras do 110
  disparam com essa redação. Os testes do 110 usavam fixtures reconstruídas. O
  único dado de generalização do card é o r3. Nele, a heurística devolveu
  "Unknown fault type", `low`, sem evidência.
- Por que aconteceu: escolhi o r1 e o r2 a partir dos exemplos da própria ordem
  ("SELECT ... FOR UPDATE", "429 e Retry-After ignorado"). Para cada um, escrevi
  o texto mais comum do driver e do cliente. É justamente o texto que o 110 tinha
  usado como exemplo genérico. Para medir generalização, eu deveria ter conferido
  o PLANO e os testes do 110 DEPOIS de fixar os bugs e ANTES de rodar. Assim teria
  trocado a redação por uma não vista, ou declarado r1 e r2 como regressão já no
  PLANO.

### E2. Horários e o que eu tinha visto antes da parte 1
- O cabeçalho da parte 2 no PLANO diz "~21:32". **Está errado.** Escrevi uma
  estimativa sem olhar o relógio. O commit da parte 2 (`44ec6b8`) é de
  **21:30:57**, 62 s depois da parte 1 (`75c886f`, 21:29:55). Não mudei o PLANO,
  para preservar o registro: a correção fica aqui.
- Os 62 s são curtos e cobrem tudo entre os dois commits: um `grep` das funções
  e das regex, a leitura de dois trechos do `agents/diagnoser.py` (l. 85-219,
  com as regex do 110 e `_detect_extra_family`, e l. 1018-1127, com
  `heuristic_diagnosis`), um `grep` de nível WARN em `pipeline/`, a redação da
  previsão e o commit. Não li o diagnoser inteiro, só os dois trechos que decidem
  o modo no-llm. A previsão bateu 3/3, mas a leitura foi rápida e focada. O leitor
  deve saber disso.
- **O que eu tinha visto antes da parte 1** (o que foi exibido nas minhas
  chamadas, sem omissão):
  1. `git log --oneline -5`: títulos dos commits do 110, com "fd leak (EMFILE)",
     "deadlock/lock wait", "retry storm (503/429 without backoff)", "N>=3",
     "'no retry'/'1 attempt'", "any backoff in incident vetoes";
  2. as ~30 primeiras linhas de `teste-loop/aiops-110/PLANO.md` (`head -30`), até
     o começo de F1. Ali aparece `deadlock` como sinal forte, com os exemplos
     "Deadlock found when trying to get lock" e "deadlock detected";
  3. PLANO, RESULTADO, `toy_service.py` e Grafana do 109, para reaproveitar.
  **Não** tinha lido `tests/test_heuristic_aiops110.py`, as fixtures de
  `tests/fixtures/aiops_110/` nem o PLANO do 110 além da linha ~30. Portanto não
  vi P1c, P2b nem `test_http_429_retries`. Mesmo assim, o item 2 já mostrava
  "deadlock detected" como sinal, e o item 1 mostrava "429" + retry. Eu sabia
  que essas palavras eram da heurística quando escrevi o r1 e o r2, e registrei
  isso no PLANO ("O que eu já sabia"). O erro foi não tirar a consequência:
  com esse conhecimento, r1 e r2 não podiam ser chamados de inéditos.

### E3. P2: desvios menores
- **r2: janela deslizante, não token bucket.** O PLANO (parte 1) diz "token
  bucket de 10 req/s (rajada 10)". O código (`GeoAPI`, commit `f4b1f39`) usa
  outro mecanismo: uma janela deslizante de 1 s com limite de 10, em que **toda**
  requisição conta, inclusive as rejeitadas. É um desvio do plano. Com a regra
  "rejeitadas contam", o retry imediato realimenta o 429. Isso ajuda a explicar
  por que o 429 começou antes das rajadas (D3). O texto do log é o mesmo nos dois
  mecanismos. A heurística não muda o resultado por causa disso.
- **Fim das rodadas: 21:39:56**, não 21:39:51. 21:39:51 era o horário do meu loop
  de espera, logo depois do rascunho do r3 (21:39:46). A última linha no Loki
  (`loki-export/r3.jsonl`) é de 21:39:56. Janelas reais pelos exports: r1
  21:38:03–21:38:39, r2 21:38:54–21:39:14, r3 21:39:24–21:39:56.

- PLANO parte 1 (bugs, logs, causas, critério, arquitetura): `75c886f` (21:29:55 -03),
  commitada antes de ler `agents/diagnoser.py`.
- PLANO parte 2 (previsão, depois da leitura): `44ec6b8` (21:30:57 -03).
- Serviço, 8 testes sem rede e provisionamento: `f4b1f39` (21:35:57 -03).
- Primeiro container (`aiops111-net`/`aiops111-loki`): ~21:36:3x -03, depois dos 3 commits.
- Rodadas: 21:38:03 a 21:39:51 -03. Limpeza: 21:40:08.
- Modo `no_llm=True`, `no_rag=True`, heurística da base `7ad5fd9` (AIOPS-110) sem
  mudança. Tudo no host Docker local (contexto docker). Slack em dry-run, Jira não chamado.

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
- **D5. Versões dos pacotes:** os mesmos 6 pacotes do venv da máquina de orquestração, mas o venv mudou
  desde o 108: pydantic_settings 2.16.3 (era 2.16.2) e slack_sdk 3.47.0 (era
  3.46.0). Nenhum pacote fora da lista e nenhum `.so`.
- **D6. Testes:** os 8 testes rodaram na máquina de orquestração chamando as funções `test_*` direto
  (sem pytest no python do sistema; não instalei nada). 8/8 PASS, ~2 s. A suíte do
  repo (`test_docs_consistency`, `test_silent_failures`) não rodou: fica para a
  fila de testes local. Conferi à mão: sem `except …: pass` e sem uvicorn seguido de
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
- Os containers de outros labs seguiram `Up 46 hours`, sem toque. Nenhum outro
  container tocado. Staging em /tmp removido. Sem imagem baixada, sem instalação,
  sem push nem PR.
