Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-109 — RESULTADO

- Plano: `teste-loop/aiops-109/PLANO.md`, commit `8c87f93` (18:35:01 -03).
- Serviço, testes e provisionamento: commit `1c91d6e` (18:38:50 -03).
- Primeiro container (`aiops109-loki`): ~18:39:3x -03, depois dos dois commits.
- Rodadas: 18:40:24 a 18:43:46 -03, em sequência. Limpeza: 18:44:13.
- Modo: `no_llm=True`, `no_rag=True`. Tudo no host Docker local (contexto docker). Slack em
  dry-run, Jira não chamado, sem dados de produção, sem mensagens externas.
- Opção 1 aprovada pelo supervisor: rodar as 3 rodadas e aplicar a regra de
  parada ao placar final.

## Fluxo que rodou (igual ao AIOPS-108, com o prefixo aiops109-)
`aiops109-toy-rN` (python:3.12-slim) → push → `aiops109-loki` (loki:3.7.11) →
`aiops109-grafana` (grafana-oss:13.0.2, LogQL
`sum(count_over_time({service,round,level="ERROR"}[1m])) > 5`) → webhook →
`aiops109-agent` (hybrid-rag-service-api:latest, Py 3.11) → o agente consulta o
Loki (`{service,round}`, 15 min) → pipeline no-llm → rascunho. Tudo na rede
`aiops109-net`. Sem porta publicada e sem túnel.

## Tabela

| # | Bug real (código) | Linha de erro que o bug produziu | Alerta (recebido) | Telemetria | Causa diagnosticada (confiança) | Causa esperada | Previsão (PLANO) | Resultado |
|---|---|---|---|---|---|---|---|---|
| 1 | `transfer()` trava `lock[src]` e depois `lock[dst]`; A→B e B→A em paralelo travam (deadlock) | `POST /transfers tx-N B->A 504: transfer timed out after 2.0s waiting for result (queue depth=K)` | ToyLedgerErrorLogsHigh, 18:40:45 | `loki:{service="toy-ledger",round="r1"}:lines=39` | Multiple errors detected in toy-ledger (`medium`; evidência "Timeouts: … x36") | deadlock por ordem de locks no toy-ledger | "Multiple errors…", medium → ERROU | **ERROU** (previsão exata) |
| 2 | retry imediato sem backoff, jitter ou orçamento, até 5 tentativas, contra uma dependência com capacidade 4 | WARN `pricing call rejected: 503 overloaded (in_flight=4/4), retrying attempt k/5`; ERROR `checkout co-N failed: pricing unavailable after 5 attempts (last status 503)` | ToyCheckoutErrorLogsHigh, 18:41:18 | `loki:{service="toy-checkout",round="r2"}:lines=407` | Unknown fault type detected in toy-checkout (`low`, sem evidência) | retry storm no toy-checkout | "Unknown fault…", low → ERROU | **ERROU** (previsão exata) |
| 3 | `open()` sem `close`; arquivo guardado em `RECENT`; `--ulimit nofile=256` | `POST /reports rp-N 500: failed to write report rp-N: [Errno 24] Too many open files: '/tmp/reports/rp-N.json'` | ToyReportsErrorLogsHigh, 18:43:46 | `loki:{service="toy-reports",round="r3"}:lines=332` | Unknown fault type detected in toy-reports (`low`, sem evidência) | fd leak no toy-reports | "Unknown fault…", low → ERROU | **ERROU** (previsão exata) |

**Placar: 0/3.** Critério: ≥ 2 de 3 → **NÃO PASSOU. Regra de parada acionada:
parei depois da 3ª rodada, limpei tudo e não mexi na heurística.**
As 3 rodadas são válidas: `telemetry_source` = `loki:...`. Serviço primário
certo nas 3.

**Previsão contra o real: 3 de 3 previsões exatas**, inclusive na frase e na
confiança. Isso confirma que a leitura do código basta para prever o modo no-llm.

Provas:
- rascunhos em `teste-loop/aiops-109/rascunhos/`, um por disparo, todos marcados
  "Telemetria: REAL (logs do Loki local)";
- `teste-loop/aiops-109/agent-server.log`, com 3× `POST /webhook` e o
  `pipeline.executed` de cada rodada.

Conteúdo do Loki em 1 h, conferido antes da limpeza:

| Serviço | ERROR | WARN | INFO |
|---|---|---|---|
| toy-ledger | 60 | 0 | 3 |
| toy-checkout | 265 | 1063 | 1594 |
| toy-reports | 149 | 0 | 253 |

No toy-reports, o 1º erro foi `rp-253`. Conta: 256 fds menos stdin, stdout,
stderr e o socket do Loki dá 252 arquivos abertos, e o 253º falhou. Bate com o
bug.

## Desvios
- **D1. r1 com pouquíssimo ruído.** O deadlock aconteceu na 3ª transferência,
  cerca de 2 s depois de subir. Por isso há só 3 linhas INFO, e o Loki tinha 60
  ERROR. Não afeta a heurística, que só olha palavras-chave.
- **D2. r2: o alerta disparou antes do "soluço" planejado.** O PLANO previa um
  soluço de latência aos 30 s como gatilho. Os erros começaram no 1º segundo:
  rajadas da carga (Poisson, 20/s) passam da capacidade 4, e o retry imediato
  queima as 5 tentativas enquanto a dependência continua cheia. O alerta chegou
  aos 18 s, antes do soluço (18:41:31). O pico de ERROR veio no soluço (118 em
  10 s). Depois dele a taxa caiu de volta para 5–18 a cada 10 s, sem um
  "travamento" metaestável claro. O mecanismo continua sendo amplificação por
  retry. Por exemplo, um WARN de rejeição a cada 1,5 INFO. Não ajustei
  parâmetros: o PLANO só permitia ajuste se o alerta não disparasse, e o ajuste
  não mudaria as palavras dos logs.
- **D3. Código do r3 mudou um pouco antes do commit.** O lint do editor pediu
  `try/except` em volta do `open()`. `write_report` passou a devolver
  `(bytes, OSError|None)`. O bug é o mesmo: o arquivo nunca é fechado, e o texto
  do erro é o `str(OSError)` do Python.
- **D4. Testes unitários escritos, mas não executados por mim.** São 9 testes,
  sem rede, em `teste-loop/aiops-109/toy/test_toy_service.py`. Só fiz
  `py_compile` na máquina de orquestração. A suíte fica para a fila de testes local, pelo supervisor (ordem:
  "não rode você").
- **D5. Mesmos desvios aceitos do AIOPS-108:**
  - Python 3.11 na imagem;
  - os 6 pacotes puros do venv da máquina de orquestração (sem `.so`), nenhum fora da lista;
  - launcher `python -c` com `create_webhook_app()` + uvicorn em 0.0.0.0:47890.
  - Sem pip, sem download, sem imagem nova.
- **D6. O staging do código foi via `git archive HEAD`.** Assim entraram
  `application/` e `auth/` (lição E1 do 108). O agente subiu na 1ª tentativa.
- **D7. `.md` commitados com `git add -f`** (`.gitignore` tem `*.md`).

## O que isso diz sobre a cobertura
- **Fora de pool, memória e serialização, o modo no-llm não diagnostica.**
  Cobertura medida: 0 de 3 bugs comuns de produção (deadlock, retry storm, fd
  leak). Ele acerta só o serviço afetado, por contagem de ERROR.
- **"Timeout" é pior do que "desconhecido".** No r1, a palavra "timed out" marca
  "padrão conhecido" e sobe a confiança para `medium`, mas a causa sai genérica
  ("Multiple errors"). O operador vê confiança maior para um diagnóstico vazio.
  Deadlock, starvation, dependência lenta e rede tendem a cair aí.
- **Sinais claros nos logs foram ignorados.** `[Errno 24] Too many open files`
  e `503 overloaded … retrying attempt k/5` são quase autoexplicativos, mas a
  heurística não tem regra para eles. Nenhum log foi escolhido para fugir das
  palavras-chave (PLANO: bug primeiro, mensagens depois).
- **Com o AIOPS-108:** o 3/3 de lá media o encanamento e as famílias
  conhecidas. Não media a capacidade de diagnóstico. O modo no-llm é um
  dicionário de 3 famílias.
- **Próximos passos possíveis (decisão do Allan, fora deste card):**
  1. repetir as mesmas 3 rodadas com LLM ligado, para medir o ganho real;
  2. ampliar a heurística (ex.: EMFILE/fd, 503 com retry, timeout sem progresso
     → deadlock/starvation) e reexecutar com bugs novos, para não treinar no
     teste;
  3. aceitar o no-llm como triagem de serviço e não como diagnóstico, e dizer
     isso no rascunho.

## Limpeza (confirmada)
- `docker rm -f` em aiops109-toy-r3, aiops109-agent, aiops109-grafana e
  aiops109-loki. toy-r1 e toy-r2 foram removidos ao fim de cada rodada.
  `docker network rm aiops109-net`.
- `docker ps -a --filter name=aiops109-` → 0. Redes aiops109 → 0.
- Os containers de outros labs seguiram `Up 43 hours`, sem toque. Nenhum
  outro container tocado.
- Staging em /tmp removido. Nenhuma imagem baixada, nada instalado, nenhum push
  ou PR.

## Errata pós-execução (job da fila de testes local em `f797d84`)
Seção acrescentada depois do commit `ea76165`. O texto acima **não foi reescrito**.

### E1. PLANO.md: mudança só de forma (original em `8c87f93`)
`tests/test_docs_consistency.py::test_uvicorn_targets_exist` usa a regex
`uvicorn\s+([\w.]+):(\w+)` e leu a palavra uvicorn seguida do endereço
`0.0.0.0:47890` como alvo de módulo. Mudei uma palavra, na linha do
`aiops109-agent` no diagrama de arquitetura. Na tabela abaixo, `·` marca o
espaço depois de uvicorn, para a própria errata não casar com a regex:

| | Texto |
|---|---|
| original (`8c87f93`) | `webhook create_webhook_app() + uvicorn·0.0.0.0:47890;` |
| corrigido | `webhook create_webhook_app() + uvicorn·em 0.0.0.0:47890;` |

O sentido não mudou: os bugs, as causas, as previsões e os critérios são os
mesmos. O PLANO original, anterior aos disparos, segue íntegro no commit
`8c87f93`. Confira com `git show 8c87f93:teste-loop/aiops-109/PLANO.md`.

### E2. toy_service.py: `except OSError: pass` virou log
`tests/test_silent_failures.py` reprovou o `except OSError: pass` em
`Shipper.flush`, ao fechar a conexão com o Loki depois de um push que falhou.
Agora o erro vai para o stderr (`loki connection close failed: …`). O
comportamento não muda: o caminho só existe no envio de logs ao Loki, fora dos
3 bugs, e nas rodadas não houve nenhum `loki push failed`. As rodadas rodaram
com o código de `1c91d6e`. **Não reexecutei** o loop.
