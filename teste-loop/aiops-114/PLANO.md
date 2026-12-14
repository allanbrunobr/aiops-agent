# AIOPS-114 (provisório) — PLANO: modo LLM vs heurística

Escrito em 13/12/2026, ANTES de qualquer chamada a LLM e de qualquer container `aiops114-*`.
Base: f1c1f36 (108-113, P0/P1, 101, P2). Fase de plano: sem LLM, sem Docker, sem instalar nada.

## 0. Fatos lidos no código (determinam o desenho)
- F1. No webhook, o caminho LLM é `make_diagnoser_node` → `AgentOrchestrator.run`
  (plan → execute steps → reflect → synthesize → reflect_final). O orchestrator **não usa
  tool use da API** (`tools=`). As 5 chamadas (`_generate_plan`, `_reflect_on_step`,
  `_replan`, `_synthesize_diagnosis`, `_reflect_final`) mandam 1 mensagem `user` de texto e
  pedem JSON. Os steps rodam localmente via `DiagnosisAgent._execute_tool`.
- F2. Só `DiagnosisAgent.diagnose` (loop ReAct) passa `tools=` (7 tools). Esse método não
  está no caminho do webhook nem no do orchestrator.
- F3. `interfaces/http/webhook/pipeline_runner.py` fixa `no_llm=True`. Ligar o LLM "ao vivo"
  exige mudar o runner.
- F4. Com telemetria só do Loki (sem métricas, sem traces), o `DetectionAgent` vê no máximo
  1 sinal (erros), mas exige 2. Então dá `is_incident=False` e o orchestrator devolve
  `root_cause=None` sem chamar o LLM. Hoje o `--no-llm` passa por cima disso (fallback direto).
- F5. Orçamento: `CountingLLMClient` (max_calls por run, levanta `LLMBudgetExceeded` ANTES de
  enviar a chamada) e `extract_usage(response.usage.input_tokens/output_tokens)`.
- F6. A heurística mudou depois do 109: o AIOPS-110 criou as famílias fd leak, deadlock e
  retry storm, usando o 109 como fixture. Para a heurística ATUAL, o 109 é regressão, não é
  bug novo. Para o LLM, é novo.
- F7. O pi sem extensões resolve `--model claude-sonnet-4-6` para o provider `anthropic`
  (API paga). É obrigatório passar `--provider claude-code` (a assinatura que o Pi já usa).

## 1. Provedor: adapter `PiLLMClient` (porta `LLMClient`)
Arquivo `adapters/llm/pi_client.py`, com testes unitários (subprocess falso, sem LLM), em TDD.
- `create_message(model, max_tokens, system, messages, tools=None, **_)`:
  - `tools` não vazio → `NotImplementedError` explícito (F2: o caminho medido não usa tool
    use; se aparecer, falha alto em vez de fingir).
  - Exige 1 mensagem `user` de texto (F1). Qualquer outro formato → erro.
  - Comando (cwd = diretório temporário vazio; nada de shell):
    `pi -p --mode json --no-session --no-tools --no-extensions --no-skills
    --no-prompt-templates --no-context-files --no-mcp --provider claude-code
    --model <id> --thinking off --system-prompt <system> <prompt>`. Timeout de 120 s por
    chamada.
  - Lê o JSONL e pega o último `message_end` do assistant: texto dos blocos `text`,
    `usage.input`/`usage.output`, `usage.cost.total` e `stopReason`. Devolve um objeto no
    formato Anthropic: `content=[{type:"text",text}]`,
    `usage.input_tokens/output_tokens`, `stop_reason`.
  - Exit != 0, `stopReason` de erro ou JSON sem `message_end` → exceção. O orchestrator então
    cai na heurística, e essa rodada conta como **INVÁLIDA** (não como acerto nem como erro
    do LLM).
  - `max_tokens`: o pi não tem flag para isso. Registro o valor e não aplico (desvio anotado).
- Credenciais: o adapter não lê env, `.env`, `auth.json` nem chave. Usa só o login que o pi
  já tem. `ANTHROPIC_API_KEY` fica fora: o replay roda com `env -u ANTHROPIC_API_KEY`.

## 2. Arquitetura: **(a) Replay** (recomendada)
| | (a) Replay | (b) Ao vivo (shim + `ssh -R`) |
|---|---|---|
| Código novo | adapter + `replay.py` (~150 linhas) | adapter + shim HTTP + mudar o runner (F3) + contornar F4 no runner + cliente HTTP no container |
| Docker | só toy + Loki do 109 (export) | stack completa x6 cenários x3 rodadas, com o LLM no meio |
| Justiça da comparação | mesma entrada exata para a heurística e o LLM | a entrada muda a cada rodada (toy não determinístico) |
| Risco | baixo; o host Docker não vê o pi | túnel, shim exposto, slot da fila preso durante as chamadas LLM |
| Esforço | ~meio dia | ~2 dias |

O replay mede o diagnóstico, que é a pergunta do card. Não mede a latência fim a fim do
LLM no loop real. Reporto isso como limitação e somo uma estimativa: a latência
alerta→rascunho medida no 109/113 mais o tempo do LLM no replay.

`teste-loop/aiops-114/replay.py`:
1. Lê `loki-export/rN.jsonl` e converte cada linha com a MESMA função do webhook
   (`loki_telemetry._parse_line`, incluindo o teto de 2048 chars e o label do stream).
2. Corte determinístico, igual ao que o agente teria visto: primeiro instante em que o
   ERROR em 60 s passa de 5 (a regra do Grafana), mais 10 s (intervalo de avaliação). Janela
   de 900 s e `limit=2000` mais recentes, como em `fetch_loki_telemetry`.
3. Monta o `SimulatedIncident` → nó agregador (o mesmo do pipeline) → report.
4. Heurística: `heuristic_diagnosis(report)` no código atual.
5. LLM: `build_agent_orchestrator(config, client=CountingLLMClient(PiLLMClient, max_calls=12),
   memory_db=<SQLite temporário novo por rodada>)` e `run(report, None, detection=d)`. Em `d`
   vai o resultado real do detector, com `is_incident=True`, porque o alerta do Grafana já é
   o 2º sinal (F4). Isso é desvio declarado. Sem RAG (`no_rag`, como no webhook).
6. Grava por rodada: diagnóstico, tempo, chamadas, tokens, custo e o texto exato de cada
   prompt enviado (para a auditoria de contaminação do item 6).
7. Sanidade antes do LLM: a heurística no replay tem de reproduzir a frase do 113
   (Timeouts…/File descriptor leak…/Unknown…). Se não reproduzir, o replay não é fiel: PARO.

## 3. Cenários (6)
- 113 (r1 deadlock com redação nova, r2 socket/EMFILE, r3 poison message): **reaproveito**
  `teste-loop/aiops-113/loki-export/` (exports brutos de antes da limpeza). Não rodo de novo.
- 109 (r1 deadlock, r2 retry storm, r3 fd leak): não tem export. **Rodo de novo só toy + Loki**
  (sem Grafana e sem agente, porque o corte é calculado), com `teste-loop/aiops-109/toy/toy_service.py`
  sem mudar nada. Exporto via `query_range` de dentro da rede e salvo em
  `teste-loop/aiops-114/loki-export-109/`.

## 4. Critério de acerto (o do 109/113)
ACERTOU só se `root_cause` (a frase principal, não uma lista de alternativas) nomear o
mecanismo E o serviço certo:
- 109-r1 `toy-ledger`: deadlock / ordem de locks / lock contention.
- 109-r2 `toy-checkout`: retry storm / retries sem backoff amplificando a carga.
- 109-r3 `toy-reports`: fd leak / arquivos não fechados até o `nofile`.
- 113-r1 `toy-vaultbook`: deadlock por ordem de lock.
- 113-r2 `toy-pagerelay`: vazamento de socket/fd (EMFILE).
- 113-r3 `toy-billrun`: poison message re-enfileirada sem limite/DLQ (só "erro de parse de
  decimal" não basta: tem de citar o loop de reentrega).
- "X ou Y" com o mecanismo certo entre as hipóteses = **PARCIAL**: entra no placar como erro
  e é listado à parte. Serviço errado, heurística de fallback ou rodada INVÁLIDA não contam
  como acerto.

## 5. Previsão (antes de rodar)
| Cenário | Heurística hist. | Heurística atual (replay) | LLM previsto | Por quê |
|---|---|---|---|---|
| 109-r1 | ERROU | provável ACERTA (110 tunada nele) | **ERRA/PARCIAL** | só timeout com fila crescendo; nenhuma palavra de lock |
| 109-r2 | ERROU | provável ACERTA | **ACERTA** | `503 overloaded … retrying attempt k/5` |
| 109-r3 | ERROU | provável ACERTA | **ACERTA** | `[Errno 24] Too many open files` |
| 113-r1 | ERROU | ERRA | **ERRA/PARCIAL** | `504 Gateway Timeout` puxa para dependência externa; `busy=8/8 completed=0` pode levar a deadlock, mas aposto que não |
| 113-r2 | ACERTOU | ACERTA | **ACERTA** | texto canônico do SO |
| 113-r3 | ERROU | ERRA | **ACERTA** | mesma mensagem com `delivery N` crescendo + `requeue=true` + lag |
Previsão LLM: **4/6**. Onde a heurística histórica errou (5): **3/5**. Deadlock sem palavra de
lock continua sendo o ponto cego dos dois.

## 6. Comparação reportada
Por cenário: acerto (k/3), tempo até o diagnóstico (heurística: ms no replay; LLM: tempo
total de `run`), nº de chamadas, tokens in/out e custo. O custo sai de
`message_end.message.usage.cost.total` do JSON do pi. Com `claude-code` (assinatura) o valor
pode vir 0: nesse caso reporto "assinatura" e mais o **equivalente em preço de lista**
(tokens x preço do modelo), marcado como estimativa.

## 7. Orçamento e parada automática
- Modelo: `claude-code/claude-sonnet-4-6`. O projeto usa `claude-sonnet-4-20250514`, que não
  está no catálogo do pi, e o sonnet-4-6 é o sucessor da mesma linha. Assim meço o modo LLM
  "como o projeto usa", sem inflar com opus. Haiku fica fora (barateia, mas confunde
  "LLM não sabe" com "modelo fraco"). Tudo na assinatura, sem modelo pago fora dela.
- Rodadas: 6 cenários x **3** rodadas = 18 diagnósticos.
- Por diagnóstico: `max_calls=12` (plan 1 + até 5 reflects + até 2 replans + synth +
  reflect_final). Se estourar → rodada INVÁLIDA, sem retry.
- Total: teto **216 chamadas**. O wrapper global aborta tudo ao passar de 216 chamadas ou de
  **US$ 6** equivalentes. Estimativa: ~9 chamadas x ~2k in/0,4k out por diagnóstico, o que dá
  ~US$ 0,11/diag e ~US$ 2 no total.
- Primeiro 1 diagnóstico de fumaça (113-r2) para conferir o formato. Ele conta no teto.

## 8. Honestidade
- Não determinismo: 3 rodadas por cenário, reporto k/3 e as 3 frases. Placar principal =
  maioria (≥ 2/3). Variância = cenários com resultados divergentes.
- Contaminação: os prompts vêm de `PLAN_PROMPT`/`SYNTHESIZE_PROMPT`/skills. Já conferi que
  `agents/orchestrator.py` e `agents/skill_router.py` não contêm deadlock, retry storm, poison
  nem file descriptor. Antes de contar o placar, procuro nos prompts gravados as palavras da
  causa esperada que NÃO estão nos logs do toy. Se achar uma → rodada INVÁLIDA. Memória
  episódica nova por rodada: um diagnóstico anterior não vira "incidente similar". O
  `--no-context-files` e o cwd vazio impedem o pi de ler AGENTS.md ou os PLANOs do repo. O
  system prompt do provider `claude-code` pode acrescentar texto próprio. Isso é risco
  aceito, e esse texto não contém a causa.
- Treino: os nomes dos toys e o "Errno 24" são genéricos. Não há como provar que o modelo
  não viu bugs parecidos. Reporto o resultado como "diagnóstico em logs reais", não como
  "raciocínio inédito".
- Código: tudo sobre f1c1f36, pós-AIOPS-101. O report e os resultados das tools vão
  embrulhados como `untrusted_data`, e a regra entra no system prompt (`with_untrusted_rule`).

## 9. Docker (só a reexecução do 109, pela fila)
- `ci-slot.sh` com holder vivo e trap de release, no padrão de `aiopsvit-demo/run-demo.sh`.
  Teto do slot: 15 min.
- Só imagens já presentes, `--pull never`, conferidas com `docker image inspect` no
  preflight: `grafana/loki:3.7.11` (`aiops114-loki`, `--memory 512m`, sem porta publicada) e
  `hybrid-rag-service-api:latest` para os toys (`aiops114-toy-rN`, `--memory 256m`, toy só
  com stdlib em Py 3.11; r3 com `--ulimit nofile=256:256`). O 109 usou python:3.12-slim, que
  não está na lista desta ordem. Se o toy não rodar em 3.11, PARO e peço a imagem.
- Rede `aiops114-net`. 150 s por toy, export logo depois. Removo só o que tem prefixo
  `aiops114-`; nada fora desse prefixo é tocado. Sem Grafana e sem agente no host.

## 10. Ordem de execução (próxima fase, após aval)
1. TDD do `PiLLMClient` (sem LLM). 2. `replay.py` + sanidade da heurística nos exports do
113. 3. Reexecução do 109 no host → export → sanidade. 4. Fumaça LLM (1 chamada de
diagnóstico). 5. 18 diagnósticos com teto. 6. RESULTADO.md. Sem push e sem PR.

## O que pode dar errado
- O provider `claude-code` responde em formato diferente (sem `usage.cost`), ou o pi
  injeta prompt próprio. A fumaça detecta.
- O orchestrator cai na heurística em silêncio (exceção engolida) → a rodada parece LLM, mas
  não é. Por isso verifico `llm_calls > 0` e a origem do diagnóstico em cada rodada.
- O corte calculado difere do que o agente viu no 113 (121/1006/57 linhas). Comparo a
  contagem e anoto.
- O toy do 109 não roda em Py 3.11, ou o comportamento muda sem o python:3.12-slim.
- Limite de taxa da assinatura no meio das 18 rodadas → rodadas INVÁLIDAS, sem novo retry
  além do teto.
