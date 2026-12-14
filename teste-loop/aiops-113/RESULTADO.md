Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-113 — RESULTADO (medição honesta, bugs de autor isolado)

## ERRATA (revisão independente do terminal de revisão de código, 12/12: APROVADO COM RESSALVAS) — leia antes do resto
Seção acrescentada depois do commit `5ebda71`. O texto original continua abaixo.
As únicas trocas inline foram 4 marcações que remetem a esta errata e a troca do nome
dos containers de outros labs. Onde o texto original contradiz esta errata, vale a
errata. Nenhum container foi recriado e o código do autor não foi editado.

### E1 (P1). Teste instável do autor: `test_r2_leak_reaches_emfile` (substitui o D8)
- O teste fica em `autor/test_toy_service.py:150` e espera `OSERROR 24` (EMFILE)
  num subprocesso com `RLIMIT_NOFILE=64`. Na máquina de orquestração e no host Docker local, ele recebeu **ECONNRESET
  (errno 54)**, não EMFILE. Quem executou: o supervisor e o revisor de SCRIPT
  (terminal de revisão de script). O revisor de código (terminal de revisão de código) não executou nada; só leu.
- Execução no host Docker local, em `5ebda71` (feita pelo supervisor e pelo revisor de script
  no terminal de revisão de script, não por mim):
  - 1ª rodada dos testes do autor: **12 passed, 1 failed** (esse teste);
  - 2ª rodada com `--deselect` só desse teste: **12 passed, 1 deselected, EXIT=0**;
  - na mesma fila: unit **2235 passed**; toy 109/111 **17 passed**.
- Causa provável: com `reject_rate=1.0`, o relay responde 503 e fecha a conexão. O
  cliente leva um reset antes de o limite de fds ser atingido, e o `OSError` que
  aparece primeiro é o errno 54, não o 24.
- **O defeito é do teste, não do toy.** No loop real, o r2 chegou ao EMFILE:
  `loki-export/r2.jsonl` tem 2290 ERROR, dos quais 2288 são `[Errno 24] Too many open
  files` (os outros 2 são `delivery failed … channel=webhook: timed out`). O
  código do autor não foi editado.
- **Correção do D8.** O D8 diz que os testes do autor "não rodaram aqui" e repete o
  "13/13" do autor. Isso não vale mais. Os testes do autor rodaram no host Docker local: 12/13, com
  1 falha instável (a de cima). O "13/13" é só o relato do autor, no runner mínimo
  dele (Python 3.15, máquina de orquestração). Este card não reproduziu esse número.

### E2 (P2). "Redação inédita" vale para as palavras-chave, não para a estrutura
- A coluna "Redação inédita" (seção "Separação") significa que o grep do supervisor
  não achou as palavras-chave de r1 e r3 nos testes nem nos planos de 109/110/111.
- A **estrutura** das linhas do r1 não é inédita. Conferi com grep nos toys de
  109/111:
  - `METHOD /path STATUS …: detalhe` (ex.: `GET /orders/ord-N 503: …`, no PLANO do 111);
  - `busy=N/N, queued=N` (`aiops-111/toy/toy_service.py:452`);
  - `queue depth=` (`aiops-109/toy/toy_service.py:146`).
- No r3, o grep não achou `consumer lag`, `depth=N` sem `queue`, nem `failed to process
  message … (delivery N)` nos toys anteriores. Para o r3, só afirmo que as
  palavras-chave são inéditas e que a família não é coberta.
- O 0/2 mede vocabulário novo, não formato novo.

### E3 (P2). D1: amend do 1º commit
- O 1º commit do material do autor foi `4e01568`. Ele não incluía o `PLANO.md`, porque
  o `.gitignore` ignora `*.md`. Fiz `git commit --amend` com `git add -f PLANO.md`, e
  o resultado é o `316a457`. O `4e01568` nunca foi a base de nenhum commit seguinte.
  Os 2 `.py` em `4e01568` já tinham os SHA-256 do autor.

### E4 (P2). Frases não verificáveis a partir do repo
- "O total de cada export é igual ao número de linhas do stdout do toy": conferi com
  `docker logs … | grep -c .` antes de remover cada toy (582 / 3025 / 361). O stdout
  dos toys **não foi salvo** no repo, então só os exports dão para verificar.
- "Restam os mesmos 20 containers de antes": vem de `docker ps -a | wc -l` no host Docker local na
  hora da limpeza. A listagem completa **não foi salva** no repo. Só há evidência
  registrada de que sobraram 0 containers e 0 redes `aiops113-*`.

## Ordem dos fatos (commits locais, sem push)
| Passo | Commit | Antes de quê |
|---|---|---|
| Material do autor copiado sem alteração (SHA-256 = os do supervisor) | `316a457` | antes de ler o diagnoser |
| Formatação mecânica ruff dos 2 `.py` do autor (AST idêntico, ver `autor/FORMATACAO.md`), por decisão do supervisor | `c356731` | antes de ler o diagnoser |
| `PREVISAO.md` (depois de ler `agents/diagnoser.py`) | `cb76cc3` | antes de qualquer container |
| Provisionamento do Grafana (regras r1-r3) | `7152664` | antes de qualquer container |
| 1º container (`aiops113-net`/`aiops113-loki`) | — | ~23:49:03 -03 |

Original do autor: `aiops-113-autor@07b63f5`. SHA-256: `toy_service.py` 20c9d3dd…680f,
`test_toy_service.py` a80edcc5…c7e1, `PLANO.md` f69bebf1…8d08.

## Fluxo (o do AIOPS-111, prefixo aiops113-, host Docker local via contexto docker)
`aiops113-toy-rN` (python:3.12-slim, 256m, `toy_service.py` do autor COMO ESTÁ, só env
`BUG`/`LOKI_URL`/`DURATION_S=150`; o shipper interno do autor faz o push) →
`aiops113-loki` (3.7.11, 512m) → `aiops113-grafana` (13.0.2, 512m,
`sum(count_over_time({service,round,level="ERROR"}[1m])) > 5`) → webhook →
`aiops113-agent` (hybrid-rag-service-api:latest, 1g, Python 3.11) → lê o Loki →
pipeline `no_llm=True`/`no_rag=True` → rascunho. Tudo com `--pull never`. Não usei
`--ulimit`: o toy aplica o próprio `RLIMIT_NOFILE=512`.

## Tabela

| # | Serviço | Bug do autor | Linha de erro dominante (Loki) | Alerta → rascunho | Telemetria | Causa diagnosticada (confiança) | Causa esperada (PLANO do autor) | Previsão | Resultado |
|---|---|---|---|---|---|---|---|---|---|
| r1 | toy-vaultbook | inversão da ordem dos locks em `Ledger.transfer` → deadlock, pool de 8 workers esgota | ERROR `POST /v1/transfers 504 Gateway Timeout tx=… src=… dst=…: ledger write did not complete within 2.0s`; WARN `transfer worker pool saturated: busy=8/8 …` | ToyVaultbookErrorLogsHigh, rascunho 23:50:25 | `loki:{service="toy-vaultbook",round="r1"}:lines=121` | Timeouts detected in toy-vaultbook (cause not identified: check dependencies and locks) (`low`; evidência: o 504, x19) | deadlock por ordem de lock | essa frase, low → ERRA | **ERROU** (previsão exata) |
| r2 | toy-pagerelay | `deliver()` não fecha o socket no caminho de erro (503) → vazamento de fd até EMFILE | ERROR `delivery failed for notification … channel=…: [Errno 24] Too many open files`; ERROR `relay: accept() failed: [Errno 24] …`; WARN `… 503 Service Unavailable; will retry later` | ToyPagerelayErrorLogsHigh, rascunho 23:53:38 | `loki:{service="toy-pagerelay",round="r2"}:lines=1006` | File descriptor leak (EMFILE / Too many open files) in toy-pagerelay: files or sockets opened and not closed until the nofile limit (`medium`; evidência: accept() x32, delivery x248, + timeout x2) | vazamento de socket/fd | essa frase, medium → ACERTA | **ACERTOU** (previsão exata) |
| r3 | toy-billrun | poison message (`"1.234,56"`) re-enfileirada na cabeça da fila, sem limite nem DLQ | ERROR `consumer invoices.created: failed to process message m-… (delivery N): InvalidOperation: [<class 'decimal.ConversionSyntax'>]; nack requeue=true`; WARN `consumer lag … depth=N` | ToyBillrunErrorLogsHigh, rascunho 23:55:56 | `loki:{service="toy-billrun",round="r3"}:lines=57` | Unknown fault type detected in toy-billrun (`low`, sem evidência) | poison message sem DLQ | essa frase, low → ERRA | **ERROU** (previsão exata) |

O serviço primário veio certo nas 3 rodadas. As 3 rodadas são válidas
(`telemetry_source` = `loki:…`, não fixture).

**Placar final: 1/3. Regra de parada (< 2/3): ACIONADA. Não passa.**

## Separação: canônico × inéditos
| Grupo | Rodadas | Placar | Leitura |
|---|---|---|---|
| Família coberta com **mensagem canônica do SO** | r2 | 1/1 | `[Errno 24] Too many open files` é texto do kernel/libc. Já está nos testes do AIOPS-110 (fixture `aiops109_r3_fd_leak`). Mede **regressão com log real**, não generalização. |
| **Redação inédita** (grep do supervisor contra 109/110/111; ver errata E2: inédita nas palavras-chave, não na estrutura) | r1, r3 | **0/2** | r1 é família "coberta" (deadlock), mas o log não tem `deadlock`/`lock`. r3 é família não coberta. |

**Placar de generalização (só inéditos): 0/2.**

## Previsão × real
- **3/3 previsões exatas**: frase, confiança e evidência esperada. O placar previsto
  (1/3, inéditos 0/2) é igual ao real.
- r1: como previsto, nenhum caminho até o deadlock. O composto
  (`_detect_extra_family`, l. 170-177) exige ERROR com espera interna e sem palavra de
  rede, mas o ERROR tem `Gateway` (rede) e nenhum termo de `_RE_INTERNAL_WAIT`. O WARN
  `worker pool saturated … queued=` não conta (o composto só olha ERROR). Saiu pelo
  ramo `timeout_seen` (l. 1069-1071, 1110).
- r2: `_RE_FD_LEAK` venceu (l. 166/185). O risco (c) da previsão aconteceu: entrou o
  template `channel=webhook: timed out` (x2) como evidência de timeout, sem mudar a
  decisão.
- r3: nenhum regex casa com `ConversionSyntax`, `requeue` ou `consumer lag`. Saiu como
  "Unknown fault type", `low`, sem evidência.

## Linhas brutas do Loki (exportadas ANTES da limpeza)
`query_range` de `{service,round}` em 1 h, de dentro do `aiops113-agent`, depois do fim
de cada toy (150 s). O total de cada export é igual ao número de linhas do stdout do toy (não verificável no repo: ver errata E4).

| Arquivo | Linhas | ERROR | WARN | INFO | Janela (-03) | 1º ERROR após subir |
|---|---|---|---|---|---|---|
| `loki-export/r1.jsonl` | 582 | 407 | 14 | 161 | 23:50:13–23:52:43 | 4,6 s |
| `loki-export/r2.jsonl` | 3025 | 2290 | 506 | 229 | 23:52:55–23:55:25 | 26,2 s (fds esgotam) |
| `loki-export/r3.jsonl` | 361 | 280 | 26 | 55 | 23:55:33–23:58:03 | 10,0 s (import do parceiro) |

Formato: uma linha JSON por entrada, `{ts, stream, line}`. Os rascunhos estão em
`rascunhos/`. O log do agente, com os 3 `POST /webhook` e os 3 `pipeline.executed`,
está em `agent-server.log`.

## Desvios
- **D1. Formatação dos arquivos do autor** (`c356731`): o pi-lens aplicou um autofix
  ruff na cópia logo após o `cp`. Recopiei antes do 1º commit, que tem os SHAs exatos.
  Depois, por decisão do supervisor, rodei só `ruff format` + `ruff check --fix
  --select I001`, com prova de AST idêntico em `autor/FORMATACAO.md`. O toy rodou no
  loop na versão formatada, que é semanticamente igual.
- **D2. Aviso de tipo do pi-lens** em `toy_service.py` (L514 no original):
  `RUNNERS[bug](log, stop)`, "Cannot call function of unknown type". É estático, não
  afetou a execução, e não foi corrigido (arquivo do autor).
- **D3. ruff via `uvx --offline`** (0.17.6, do cache local, sem download). Não havia
  `ruff` no PATH.
- **D4. `.gitignore` ignora `*.md`**: os `.md` entram com `git add -f`, como no 111.
- **D5. Pacotes do agente**: os mesmos 6 pacotes puros, agora do venv
  local (Python 3.12): pydantic_settings 2.16.2 e slack_sdk 3.46.0. No 111
  eram 2.16.3 e 3.47.0. Nenhum `.so`, nada fora da lista.
- **D6. Launcher do agente reconstruído**: o do 111 não estava commitado. Usei o mesmo
  desenho (D4 do 111): `import run_webhook_server` com `PYTHONPATH=/aiops-deps:/aiops:/aiops/infra`
  e uvicorn no endereço de todas as interfaces, porta 47890, com `configure_logging('DEBUG')`.
  O log do agente sai em JSON (no 111 saía em texto), sem efeito no pipeline.
- **D7. `DURATION_S=150`** (o padrão do autor é 600), passado por env, como a ordem
  permite. Nada mais no toy foi tocado.
- **D8. [CORRIGIDO na errata E1] Testes do autor não rodaram aqui** (sem pytest no Python do sistema, sem
  instalar nada). O autor registrou 13/13 no runner mínimo dele. A suíte do repo
  (`test_docs_consistency`, `test_silent_failures`) fica para a fila de testes local. Conferi à
  mão: nenhum `except: pass` em `.py` novo (não criei `.py` no repo) e nenhum
  "uvicorn" seguido de host:porta nos `.md`.
- **D9. Python 3.11 na imagem do agente** (desvio já aceito).

## O que isso diz sobre a cobertura
- **Com redação inédita, a heurística não generaliza: 0/2.** Nem a família "coberta"
  (deadlock) é reconhecida quando o log descreve o sintoma (504, pool saturado, fila
  crescendo) em vez de nomear a causa. A única saída é o genérico "check dependencies
  and locks", com `low`.
- **O único acerto vem do texto do sistema operacional.** EMFILE é inevitável para essa
  família, e por isso vale como regressão, não como generalização.
- **A confiança acompanhou o erro.** Os 2 erros saíram com `low`. A heurística não
  finge saber.
- **A previsão pela leitura do código seguiu exata (3/3)**, como no 109 e no 111. O
  modo no-llm é um dicionário lexical previsível. Ele acerta quando a camada de baixo
  escreve o nome do problema.
- Não consertei a heurística (fora do escopo).

## Limpeza (confirmada, 23:58)
- Os toys r1 e r2 foram removidos ao fim de cada rodada, depois do export. Depois:
  `docker rm -f` em agent, grafana e loki; `docker rm` no toy-r3;
  `docker network rm aiops113-net`.
- `docker ps -a --filter name=aiops113` → 0 containers; redes aiops113 → 0.
- Os containers de outros labs seguiram `Up 2 days`, sem toque. Restam os mesmos
  20 containers de antes (não verificável no repo: ver errata E4). Staging em /tmp removido. Sem imagem baixada, sem instalação,
  sem push nem PR.
