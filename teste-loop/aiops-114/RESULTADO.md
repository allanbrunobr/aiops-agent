# AIOPS-114 (provisório) — RESULTADO: modo LLM vs heurística

Rodado em 13/12/2026 (-03). Pelo ledger, a 1ª chamada foi às 19:12:50 e a última às 19:33:09.
PLANO: 169e279. Código medido: e78a882.
Modelo: `claude-code/claude-sonnet-4-6`, pela assinatura, via `PiLLMClient` (pi `-p --mode json`).
Arquitetura: replay dos exports brutos do Loki, na máquina de orquestração.

## Placar

| Cenário | Causa esperada (PLANO 109/113) | Heurística atual | LLM: acertos / rodadas válidas | LLM previsto | Heurística no card original |
|---|---|---|---|---|---|
| 109-r1 `toy-ledger` | deadlock por ordem de locks | ACERTA | **0/2** (+1 inválida) | ERRA/PARCIAL | ERROU (109) |
| 109-r2 `toy-checkout` | retry storm | ACERTA | **0/3** | ACERTA | ERROU (109) |
| 109-r3 `toy-reports` | fd leak | ACERTA | **2/2** (+1 inválida) | ACERTA | ERROU (109) |
| 113-r1 `toy-vaultbook` | deadlock por ordem de locks | ERRA | **0/3** | ERRA/PARCIAL | ERROU (113) |
| 113-r2 `toy-pagerelay` | vazamento de socket/fd (EMFILE) | ACERTA | **3/3** | ACERTA | ACERTOU (113) |
| 113-r3 `toy-billrun` | poison message sem limite/DLQ | ERRA | **3/3** | ACERTA | ERROU (113) |

- **LLM, por maioria (≥ 2 acertos em 3): 3/6** (109-r3, 113-r2, 113-r3).
  Previsto: 4/6. Errei por um cenário: apostei que o LLM acertaria o 109-r2 (retry storm), e ele não acertou.
- **Heurística atual: 4/6.** Só que acerta os três do 109 porque o AIOPS-110 a ajustou
  justamente sobre esses logs (ver D4). Nos inéditos do 113 ela faz 1/3, e esse 1 é o
  texto canônico do SO ("Too many open files").
- **Onde a heurística ERROU no card original (5 cenários): o LLM acerta 2/5**
  (109-r3 e 113-r3). Previsto: 3/5.
- **Ganho real do LLM sobre a heurística de hoje: 1 cenário** (113-r3, poison message,
  3/3). Ele não é melhor em nenhum outro, e perde nos dois 109 em que a heurística foi
  ajustada (r1, r2).
- **Deadlock sem a palavra "lock" no log continua ponto cego dos dois** (0/5 rodadas
  válidas do LLM somando 109-r1 e 113-r1). A previsão acertou.

A pontuação é a do critério do PLANO (mecanismo + serviço na `root_cause`). Conferi
uma a uma as 16 rodadas válidas, e todas batem com a pontuação automática.

## O que o LLM disse (frases da `root_cause`, resumidas)

- **109-r1** (deadlock): "internal processing bottleneck (likely queue saturation or
  thread pool exhaustion)"; "queue consumer bottleneck or stalled worker pool". O
  mecanismo certo não aparece nem como hipótese.
- **109-r2** (retry storm): nas 3 rodadas, "pricing at its concurrency limit (in_flight=4/4)
  returns 503 … toy-checkout exhausts its retry budget". Ele vê os retries, mas os trata
  como vítima. Não diz que os retries sem backoff são a amplificação. Por isso ERRA no
  critério do 109.
- **109-r3** (fd leak): "file descriptor leak where file handles … are never closed" (2/2).
- **113-r1** (deadlock): "transfer worker pool fully saturated (8/8) … pure pool exhaustion";
  "DB-layer contention (lock waits or slow queries)". A r3 cita "lock waits" no banco,
  mas como contenção externa, não como inversão de ordem de locks: não conta.
- **113-r2** (socket/fd): "leaked/unclosed socket file descriptors … after timeout or 503"
  (3/3). A r2 diz "caused by a retry storm … accumulated unclosed sockets", que tem o
  mecanismo de fd certo e uma causa disparadora a mais.
- **113-r3** (poison): "repeatedly nack+requeue the same poison message 27 times without
  a dead-letter queue"; "infinite retry loop"; "poison-pill loop" (3/3).

## Variância (3 rodadas por cenário)

- **Estáveis no veredito:** 109-r2 (0/3), 113-r1 (0/3), 113-r2 (3/3) e 113-r3 (3/3). A
  frase muda, o mecanismo não.
- **109-r1 e 109-r3:** uma rodada inválida em cada (D6). Entre as válidas, o veredito
  não muda (0/2 e 2/2).
- **As 2 inválidas não mudam o placar por maioria.** No 109-r1, mesmo que a inválida
  tivesse acertado, seriam 1/3 (< 2): continua ERRA. No 109-r3, as 2 válidas já somam
  2 acertos: continua ACERTA, seja qual for a terceira.
- Chamadas por diagnóstico: de 4 a 12 (mediana 7). Tempo: de 45,8 a 99,5 s (mediana 60 s).

## Tempo, tokens e custo

| Cenário | Heurística | LLM: tempo por rodada (s) | Chamadas | Tokens in/out (3 rodadas) | US$ de lista (3 rodadas) |
|---|---|---|---|---|---|
| 109-r1 | < 1 ms | 89,7 / 99,3* / 60,7 | 10 / 12* / 7 | 19 764 / 11 793 | 0,236 |
| 109-r2 | < 1 ms | 97,0 / 59,7 / 60,4 | 11 / 6 / 6 | 15 750 / 10 627 | 0,207 |
| 109-r3 | < 1 ms | 61,7 / 87,8* / 56,0 | 7 / 12* / 7 | 15 767 / 9 220 | 0,186 |
| 113-r1 | < 1 ms | 53,7 / 55,3 / 99,5 | 7 / 7 / 10 | 17 384 / 10 054 | 0,203 |
| 113-r2 | < 1 ms | 47,0 / 50,0 / 68,2 | 4 / 5 / 7 | 12 390 / 7 573 | 0,151 |
| 113-r3 | < 1 ms | 62,2 / 48,2 / 45,8 | 7 / 5 / 5 | 12 382 / 7 273 | 0,146 |
| **Total** | | | **135** (132 respondidas) | **93 437 / 56 540** | **1,128** |

\* rodada inválida.

- O tempo do LLM é o de `orchestrator.run` no replay. No loop real ele se somaria
  ao intervalo alerta→rascunho do 109/113, que não medi aqui. O fim a fim real não
  foi medido.
- **Custo:** o valor em US$ é o `cost.total` do pi. É uma estimativa a preço de lista do
  sonnet-4-6 (`totalFromProvider: false`), **não é débito**. Em todas as 132 respostas:
  `isUsingOverage: false`, `status: "allowed"`, `overageStatus: "rejected"` e
  `totalFromProvider: false`. **Nenhuma parada dura e nenhum sinal de cobrança.**
  Na prática, o custo foi da assinatura.
- Mediana por diagnóstico válido: US$ 0,055 de lista.
- Teto: 135 de 216 chamadas e US$ 1,128 de 6.
- **Smoke anterior (fora do ledger):** 1 chamada, US$ 0,017823 de lista, 901/1008
  tokens. **Total de lista do card: US$ 1,146 em 136 chamadas.** Histórico na seção
  seguinte.

## O smoke e a troca do critério de parada dura

- **O smoke disparou a parada dura pelo critério antigo** (commit e76c248, cenário
  113-r2, 1 chamada com o prompt de plano do orchestrator). O critério antigo parava
  com qualquer `usage.cost.total > 0`. O JSON do pi trouxe `cost.total: 0.017823`, mas
  também `totalFromProvider: false`, `isUsingOverage: false`, `status: "allowed"` e
  `overageStatus: "rejected"`. Ou seja, era um preço de lista calculado pelo pi, e o
  plano não estava usando créditos extras. O replay gravou STOP no ledger e saiu com
  código 2.
- **O coordenador trocou o critério depois** (opção 1): agora a parada dura vem de
  `totalFromProvider`, `isUsingOverage`, `status` ou `overageStatus`, ou da falta dessa
  evidência. O `cost.total` passou a ser só estimativa para o teto. Testes primeiro em
  721b8cd, correção em 06db62a (adapter) e ef88ac4 (`list_usd` no ledger).
- **O ledger e a âncora do smoke foram arquivados juntos pelo supervisor, fora do
  worktree**, com o stdout e o stderr brutos. O ledger destas 18 rodadas começou vazio.
- **Os US$ 0,018 do smoke ficaram fora do ledger novo:** não contam no teto de
  216 chamadas / US$ 6 desta medição. Só entram no total do card acima.

## Desvios

- **D1. `is_incident` forçado.** Só com logs do Loki (sem métricas nem traces), o
  `DetectionAgent` vê 1 sinal e pede 2, então o orchestrator nem chamaria o LLM.
  No replay, `is_incident=True` vem por fora, porque o alerta do Grafana conta como
  o 2º sinal. O resto do resultado do detector é o real.
- **D2. Replay, não ao vivo.** As linhas entram pela mesma conversão do webhook
  (`loki_telemetry._parse_line`), mas o webhook continua com `no_llm=True`. O corte:
  - 113: as N primeiras linhas, iguais às que o agente viu (121/1006/57);
  - 109: calculado (o primeiro instante com > 5 ERROR em 60 s, mais 15 s), o que dá
    34/476/333 linhas. **Desvio do PLANO (item 2 do replay):** o PLANO dizia
    "+10 s (intervalo de avaliação)". Usei +15 s, que é a avaliação de 10 s mais o
    `group_wait` de 5 s do contact point do Grafana;
  - sem RAG (`retriever=None`, como `no_rag` no webhook).
- **D3. Modelo:** Sonnet 4.6 pela assinatura. O modelo do projeto,
  `claude-sonnet-4-20250514`, não está no catálogo do pi. Tudo passa pelo orchestrator
  (plano → passos → reflexão → síntese), não pelo loop ReAct com tool use da API.
  - O modelo foi confirmado só pelo campo `model` do pi (`claude-sonnet-4-6` em todas as
    132 respostas). O `responseModel` veio sempre `null`, então a checagem de
    `responseModel` (P2-4) **nunca foi exercida** de verdade.
  - **`max_tokens` não foi aplicado** (desvio já previsto no PLANO, item 1). O pi não
    tem flag para isso. O valor pedido pelo orchestrator (512 ou 1024) foi registrado
    em cada chamada, mas o modelo respondeu sem esse limite.
- **D4. A heurística atual já foi ajustada no 109.** O AIOPS-110 criou as famílias fd
  leak, deadlock e retry storm usando esses logs. O 4/6 dela não mede generalização.
  Os inéditos são os do 113.
- **D5. Re-execução do 109.** Os toys rodaram sem mudança (sha256 em
  `loki-export-109/meta.txt`), mas em Python 3.11 (`hybrid-rag-service-api:latest`).
  Os logs não são os mesmos do 109 original (277/4385/744 linhas, contra 39/407/332 no
  agente original). O texto das mensagens é o mesmo.
- **D6. Duas rodadas inválidas** (não contam no placar):
  - **109-r1 r2:** passou do limite de 12 chamadas por diagnóstico
    (`LLMBudgetExceeded`), por replan e reflexões em excesso. Sem diagnóstico.
  - **109-r3 r2:** 3 chamadas seguidas falharam com `pi exited 1: No API key found for
    claude-code` (falha momentânea do login do pi). O orchestrator caiu no plano
    padrão e depois passou do limite de 12. Nenhuma das 3 falhas trouxe sinal de
    cobrança. São as 3 linhas `ok: false` do ledger.

  Não refiz nenhuma rodada: o supervisor mandou não tentar de novo.
- **D7. Os prompts não contêm a causa esperada.** A auditoria automática procurou, nos
  system prompts e nos moldes de prompt, termos da causa que não aparecem nos logs
  (deadlock, lock order, retry storm, backoff, jitter, poison, DLQ, file descriptor
  etc.). Não achou nada nas 18 rodadas. O pi rodou sem tools, sem sessão, sem
  AGENTS.md e num diretório vazio.
  - **Risco aceito no PLANO (item 8, "Contaminação"):** o provider `claude-code`
    pode injetar um prompt de sistema próprio, que a auditoria não enxerga (ela só vê
    o que o replay mandou). Esse texto não está nos arquivos gravados, então não dá
    para provar que ele não tem nada da causa esperada. O risco foi aceito antes de
    rodar e continua aberto.
- **D8. Conferência à mão e um caminho redigido.** Os 18 `*-prompts.json` e os 18
  resultados guardam prompt, resposta e uso de cada chamada. Num resultado
  (109-r3 r2), a mensagem de erro do pi trazia o caminho de instalação dele: troquei
  por `<pi-install>/`.

## Riscos residuais (copiado de `RISCOS.md`)

- **R1. Até 1 chamada cobrada fora da assinatura.** O sinal de cobrança só aparece
  depois da chamada. A parada dura e o STOP no ledger impedem a segunda. Pior caso:
  uma chamada, cerca de US$ 0,05. Nesta rodada, não aconteceu.
- **R2. O teto em US$ é estimado.** A conta é gasto + estimativa da próxima chamada
  (maior custo já visto, mínimo US$ 0,05). Uma chamada muito maior que as anteriores
  passaria um pouco do teto, só por ela mesma.

## Leitura

- O modo LLM **generaliza onde a mensagem descreve o sintoma de forma rica**: fd/EMFILE
  e "requeue" + "delivery N" crescendo na poison message, que a heurística não cobre.
- Ele **não infere mecanismo escondido**:
  - **deadlock:** só timeouts e pool saturado viram "gargalo/saturação";
  - **retry storm:** ele lê "retrying attempt k/5" como consequência da sobrecarga, não
    como causa da amplificação.
- O custo é baixo (US$ 0,05 de lista por diagnóstico, na assinatura), mas cada
  diagnóstico leva de 1 a 1,5 min e de 4 a 12 chamadas, contra < 1 ms da heurística.
- Para o card real, fica a pergunta: vale ligar o LLM como **segunda opinião só quando
  a heurística responde "Unknown"/"Timeouts … not identified"**? Nos dados daqui, isso
  ganharia o 113-r3 e manteria o 113-r1 errado.

## Artefatos (commitados)

- `resultados/heuristic.json`, `resultados/llm-<cenário>-r<k>.json` (18),
  `resultados/llm-<cenário>-r<k>-prompts.json` (18) e `resultados/summary.json`.
- Ficam fora do git: `ledger.jsonl`, o resultado e os brutos do smoke, e a âncora e a
  trava do ledger (`.gitignore`).
- `loki-export-109/` (r1/r2/r3.jsonl, meta.txt e eventos.txt; o terminal.log fica fora).
