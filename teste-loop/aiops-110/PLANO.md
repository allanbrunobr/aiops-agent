# AIOPS-110 — PLANO (escrito antes de mexer no código)

Card: AIOPS-110. Continua o AIOPS-109 (0/3 no modo `--no-llm`).
Branch `feat/aiops-110-heuristica`, base `473dd6e`. Só commits locais, sem push nem PR.

## Escopo
Mudo só `agents/diagnoser.py::heuristic_diagnosis` e helpers privados novos no
mesmo módulo. Não mexo no LLM, no mitigator, no pipeline nem nos logs/resultados
do 108 e do 109.

## Desvio D1 (registrado antes): os logs brutos do Loki não existem no repo
O 109 limpou o Loki e não exportou as linhas. No repo sobrou:
- o rascunho do r1, com o template Drain `POST /transfers <*> <*> 504: transfer
  timed out after 2.0s waiting for result (queue <*>` (x36);
- a mensagem exata de cada linha, no `toy_service.py` e no PLANO do 109;
- as contagens por nível no RESULTADO (ledger 60 ERROR/3 INFO; checkout 265
  ERROR/1063 WARN/1594 INFO; reports 149 ERROR/253 INFO).
As fixtures em `tests/fixtures/aiops_110/` são **reconstruídas** dessas fontes:
mesmas strings, mesmos níveis, mesma ordem de grandeza. Uso amostras menores
(dezenas de linhas). Cada fixture diz a fonte no cabeçalho. Os originais
do 108 e do 109 ficam intactos. Os logs do 108 seguem a mesma regra: as
mensagens vêm do `toy/toy_service.py` e as evidências vêm dos rascunhos.

## Sinais por família (genéricos; nada de `toy-`, `tx-`, `rp-`, `co-`, `ledger`)
Comparo em minúsculas, no template e nas `sample_messages`. Para as regras de
"nunca casa", olho só ERROR/FATAL/WARN. O serviço continua vindo da contagem de ERROR.

### F1. Deadlock / lock wait / travamento sem progresso
Sinal forte (basta um):
- `deadlock` (ex.: "Deadlock found when trying to get lock", "deadlock detected");
- `lock wait timeout` / `lock timeout` / `could not obtain lock` /
  `could not acquire lock` / `waiting for lock` / `lock not available`.
Sinal composto (os 3 juntos, no mesmo template ERROR):
- timeout (`timed out` / `timeout`);
- espera interna: `waiting for result|lock|worker|completion|response from worker`,
  ou fila (`queue depth`, `queue size`, `backlog`, `pending=`);
- nenhum sinal de rede no template: `connect`, `connection`, `host`, `socket`,
  `upstream`, `dns`, `read timeout`, `gateway`, `tcp`, `tls`, `handshake`.
Causa: "Deadlock or lock contention in X (requests time out waiting on a lock/queue
with no progress)".

### F2. Retry storm
Os 2 juntos, no mesmo incidente:
- sobrecarga da dependência: `503`, `429`, `overloaded`, `too many requests`,
  `service unavailable`, `rate limit`, `throttl`;
- retries repetidos: `retrying` / `retry` / `attempt k/N` / `after N attempts|retries`,
  com N ≥ 3, ou soma ≥ 10 nos templates de retry.
"Sem backoff" não aparece no log. Por isso o sinal de exclusão é a presença de
backoff: `backoff`, `retrying in Ns|ms`, `sleeping`, `jitter`, `delay`. Com
backoff, uma só tentativa e volume baixo (soma < 10), não é storm.
Causa: "Retry storm in X: retries without backoff amplify load on an overloaded
dependency (503/429)".

### F3. FD leak / EMFILE
Sinal (basta um): `too many open files`, `emfile`, `errno 24`, `enfile`,
`file descriptor` + (`exhaust`|`limit`|`leak`), `ulimit`/`nofile` em ERROR.
Causa: "File descriptor leak (EMFILE / Too many open files) in X: files or
sockets opened and not closed until the nofile limit".

## Prioridade
Mantenho as regras atuais (pool > memória > timeout > deploy/config;
serialização no fim). As famílias novas entram assim:
1. F3 e F2 antes de memória, porque "open files" e "503" não colidem com pool,
   memória ou schema. Não mudo o resultado dos casos atuais: nenhum sinal F2/F3
   aparece nos templates do 108 nem nos cenários de `data/`. Confiro isso por teste.
2. F1 forte antes do ramo de timeout genérico. F1 composto substitui o ramo de
   timeout só quando casa. Timeout de rede continua no ramo antigo.
3. Pool e memória continuam vencendo se coexistirem. Ex.: "connection pool
   exhausted ... timeout" segue como pool.

## Confiança (ponto do 109)
- `medium` só se a causa final for específica (pool, memória, F1, F2, F3).
- Timeout sozinho continua como evidência, mas **não** sobe a confiança. A causa
  vira "Timeouts detected in X (cause not identified: check dependencies/locks)"
  e a confiança fica `low`.
- Causa genérica ("Multiple errors…", "Unknown fault…", "Timeouts…") ⇒ `low`.
- Serialização continua `low`, como hoje.
Risco: hoje o mitigator escolhe o padrão `timeout` pela causa/evidência. Confiro
`agents/mitigator.py` e os testes para ver se `low` + "timeout" ainda escolhe um
padrão aceitável. Se a suíte depender de `medium` em timeout, registro isso e
decido junto (sem mexer no mitigator neste card).

## Casos de teste (tests/, `@pytest.mark.unit`, sem rede)
Monto o `AggregatedReport` pelo `LogParser` real quando o drain3 estiver no
venv. Se não estiver, monto `LogTemplate` direto e registro isso.

Positivos (causa da família + serviço certo):
- P1 r1 do 109 (504 timed out waiting for result, queue depth): F1, serviço do log;
- P2 r2 do 109 (WARN 503 overloaded retrying attempt k/5 + ERROR after 5 attempts): F2;
- P3 r3 do 109 (`[Errno 24] Too many open files`): F3;
- P1b redação alternativa: "Lock wait timeout exceeded; try restarting transaction"
  (MySQL) em outro serviço → F1;
- P1c "ERROR: deadlock detected" (Postgres) → F1;
- P2b "HTTP 429 Too Many Requests from inventory-api, retry 4 of 6" → F2;
- P3b "accept: too many open files" (Go) / "EMFILE: too many open files" (Node) → F3.
Negativos (não pode dar a família):
- N1 timeout de rede: "upstream request timeout connecting to db-host:5432" /
  "read timeout after 30s from payments-gw" → não F1 (cai no ramo de timeout, `low`);
- N2 um único retry com backoff: "503 from search, retrying in 2s (attempt 1/3,
  backoff)" seguido de sucesso → não F2;
- N3 "file not found" / "permission denied" ao abrir arquivo → não F3;
- N1b "lock" sem espera: "acquired lock for job 42" em INFO → não F1.
Regressão:
- R1-R3 casos do AIOPS-108 (pool, memória, schema): mesma causa de hoje
  (texto atual) e mesma confiança (`medium`, `medium`, `low`);
- suíte atual verde (inclui `test_unknown_fault.py`, snapshots, `test_confidence.py`);
- confiança: causa genérica nunca vem com `medium` (r1 do 109 e um caso com
  "timeout" isolado).

Fluxo TDD: escrevo os testes, rodo e vejo falhar (com M5_LEVE=1, só os
arquivos novos, se o venv tiver pytest), implemento e vejo passar. A suíte
inteira fica para o M1 (supervisor).

## Critério de pronto
- P1-P3 e as variantes passam: causa da família e serviço certo.
- N1-N3 não caem na família.
- R1-R3 iguais ao comportamento atual.
- Nenhum regex com `toy`, `tx-`, `rp-`, `co-` ou o nome do serviço.
- Confiança `low` quando a causa for genérica.

## O que NÃO vai cobrir
- Detectar "sem backoff" pelo tempo entre retries. A heurística não vê
  timestamps por linha, só templates.
- Starvation de thread pool e dependência lenta: produzem o mesmo log que o F1
  composto, então podem virar falso positivo de deadlock. O risco fica registrado.
- Socket leak sem EMFILE (CLOSE_WAIT crescendo), deadlock sem timeout
  (processo mudo), retry storm sem 503/429 (só latência).
- Métricas (fd count, retry rate) e traces.
- Mudanças no LLM, no mitigator ou no pipeline. Também não reexecuto o loop Loki/Grafana.
- Validar contra bugs novos que não vi. Os casos do 109 serviram de treino aqui;
  a medição honesta exige uma rodada nova com bugs inéditos (outro card).

## Errata (AIOPS-112, 12/12/2026) — acrescentada depois; o texto acima não foi alterado
- **Veto de backoff valia para o incidente inteiro.** Na seção F2, "com backoff
  … não é storm" foi implementado com uma flag única: uma linha de retry com
  backoff em qualquer serviço vetava o storm de todos. Além disso, casavam como
  backoff: `retry after 30s` (o Retry-After do 429, que o cliente do storm ignora),
  `retrying in 0ms` e `sleeping 0ms` (retry imediato). A palavra `sleeping` sozinha,
  listada acima, também é fraca. Corrigido no AIOPS-112: o veto vale por serviço
  emissor, o delay explícito tem de ser > 0 e Retry-After não conta como backoff do
  cliente. A regra "N ≥ 3" também usava o máximo configurado (`attempt 1/5` contava 5);
  agora conta as tentativas feitas (numerador ou maior k).
- **Deadlock composto em `low` caía no padrão `unknown` do mitigator.** O risco
  registrado em "Confiança" só olhou o ramo de timeout. A causa composta diz
  "time out" (não casa com a chave `timeout`) e, em `low`, ia para `unknown`, que sugere
  "verify schema/data compatibility". O deadlock forte, o retry storm e o fd leak iam
  para `default` (rollback). Corrigido no AIOPS-112 com as chaves `deadlock`,
  `retry storm` e `file descriptor` no mitigator.
- **O r1 do 109 termina em `low`, não em `medium`.** A seção "Confiança" diz que
  `medium` vale para causa específica, incluindo F1, e o critério de pronto pede causa
  da família. Mas o r1 casa o F1 **composto**, que, depois da revisão do 110
  (7ad5fd9), sai com confiança `low` de propósito: starvation e fila lenta dão o
  mesmo log. O teste `test_r1_deadlock` já espera `low`. Vale o teste, não a frase
  acima.
