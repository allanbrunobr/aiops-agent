# AIOPS-112 — PLANO (escrito antes de mexer no código)

Card: AIOPS-112. Trata os P2 da re-revisão do AIOPS-110.
Branch `feat/aiops-112-backoff`, base `0bff981` (heurística do 110 + exports Loki do 111).
Só commits locais, sem push nem PR. Não li `teste-loop/aiops-113/`.

## O que muda

### 1. Veto de backoff (`agents/diagnoser.py::_detect_extra_family`)
Hoje: qualquer linha 503/429 + retry com `_RE_BACKOFF` liga `backoff_seen`, e isso
veta o retry storm do **incidente inteiro**. Casam como backoff:
`retry after 30s` (o Retry-After do 429), `retrying in 0ms` e `sleeping 0ms`.

Depois:
- **Delay > 0.** Para `retrying in|after N`, `sleep(ing) (for) N`, `delay(ed) (of|for|by) N`,
  `backoff|jitter|retry delay (=|:) N`, o número precisa ser > 0 (ms, s, sec, m).
  Se todos os números explícitos forem 0, não há backoff, mesmo com a palavra "backoff".
  Sem número, valem as palavras `backoff`, `back-off`, `jitter` e `retry delay`,
  exceto quando negadas: `no|without|zero|disabled backoff/jitter/delay`,
  `backoff off|disabled|none`.
- **Retry-After não é backoff do cliente.** `retry-after` / `retry after` (forma não
  gerúndio, a do header e da mensagem do servidor) sai do texto antes do teste.
  Também deixa de contar como palavra de retry. `retrying after 2s` (gerúndio, redação
  de cliente) continua valendo como delay do cliente.
- **Veto por fonte.** A fonte é o serviço emissor (`tpl.services`). Cada fonte tem
  seu próprio veto e sua própria contagem (≥ 10 linhas de storm). O backoff de uma
  fonte não apaga o storm de outra. O backoff conta em qualquer linha 503/429 com
  palavra de retry, sem exigir N ≥ 3. Assim o "attempt 1/3, backoff" continua vetando
  a própria fonte.
- **Serviço da causa.** Se o storm vem de uma fonte que não é o `primary_service`
  (mais ERRORs), a causa cita a fonte do storm, e ela vai para o topo de
  `affected_services`. É o alvo certo para o mitigator. Quando a fonte é o primary,
  a saída fica igual à de hoje. Se duas fontes dão storm, ganha a de maior contagem
  e, no empate, o primary.

### 2. N ≥ 3 conta tentativas feitas
`_RE_RETRY_COUNT` hoje pega o máximo de todos os grupos: em `attempt 1/5`, o 5 entra.
Depois:
- `attempt|retry k/N` e `k of N` contam **k** (o numerador);
- `after N attempts|retries|tries` conta N, porque são tentativas já feitas.
Vale o maior k observado no template e nas amostras (até 3 por template).

### 3. Mitigator (`agents/mitigator.py`)
Hoje:
- "Deadlock or lock contention … (requests time out …)" em `low` não casa com
  nenhuma chave ("time out" ≠ "timeout") e cai em `unknown`, que sugere
  "verify schema/data compatibility";
- deadlock forte, retry storm e fd leak caem em `default`, que sugere rollback.

Chaves novas, inseridas **depois** de `timeout`. Assim, toda causa que já casava
uma chave antiga continua com a mesma ação (ordem de prioridade mantida):
- `deadlock`: reiniciar os pods (`kubectl rollout restart deployment/X`, MEDIUM)
  libera locks e workers presos. Depois: achar a transação bloqueante e corrigir a
  ordem dos locks. A ação diz que não é para fazer rollback às cegas. A chave casa
  com a causa mesmo em `low` (composto), porque a checagem de chave vem antes do
  `unknown`.
- `retry storm`: comando só de leitura (`kubectl logs deployment/X --since=15m`,
  LOW, sem rollback). A ação é corrigir o cliente: respeitar Retry-After, usar
  backoff exponencial com jitter, limitar retries e pôr circuit breaker. A ação
  diz explicitamente que **não** é para escalar nem reiniciar o cliente, porque mais
  réplicas geram mais retries contra a dependência sobrecarregada.
- `file descriptor`: reiniciar os pods (`rollout restart`, MEDIUM) devolve os FDs
  vazados. Depois: achar o arquivo ou socket aberto e não fechado e alertar sobre o
  uso de nofile.

### 4. Errata no PLANO do 110
Acrescento uma seção "Errata (AIOPS-112)" no fim de `teste-loop/aiops-110/PLANO.md`,
sem reescrever o texto original. Ela cobre: o veto que valia para o incidente
inteiro e as palavras de backoff sem delay > 0; o deadlock composto em `low` e a
ação `unknown` no mitigator; e o r1 do 109, que termina em `low`, contra o
"medium se F1" da seção de confiança.

## Casos (tests/test_heuristic_aiops112.py, `@pytest.mark.unit`, sem rede)
Os casos genéricos usam serviços e redações novos, sem `toy-`, `tx-`, `rp-` nem
nome de serviço nas regras.

Positivos (retry storm):
- P1 429 com Retry-After ignorado: "429 Too Many Requests (retry after 30s);
  retrying attempt k/6" + "failed after 6 attempts … Retry-After: 30" → storm;
- P2 "retrying in 0ms" ×10 (com contagem k ≥ 3) → storm;
- P3 "sleeping 0ms before retry" / "backoff=0ms" → storm;
- P4 dois clientes no mesmo incidente: o cliente A tem backoff real e mais ERRORs
  (é o primary), o cliente B não tem backoff → storm em B, e B em
  `affected_services[0]`;
- P5 export real do Loki do 111 (r2, 429 com Retry-After ignorado, "retry k of 4",
  "gave up after 4 tries") → storm, `medium`.
Negativos:
- N1 "attempt 1/5" sozinho (×12, 503, sem backoff) → não é storm (k = 1 < 3);
- N2 backoff real, delay > 0 ("retrying in 400ms … backoff") → veta;
- N3 cliente que respeita Retry-After ("honoring Retry-After, retrying in 30s") → veta;
- N4 "retry after 30s" sozinho (dica do servidor, nenhuma retentativa do cliente)
  → não é storm;
- N5 o backoff de B não salva A, e o de A não apaga B (coberto em P4).
Unitários dos helpers: `_retry_signal("attempt 1/5")` é False;
`_retry_signal("attempt 3/5")` é True; `_has_backoff("retrying in 0ms")` é False;
`_has_backoff("retry after 30s")` é False; `_has_backoff("retrying in 2s")` é True.
Mitigator:
- M1 causa do deadlock composto (`low`) → `deadlock`, sem "schema", com comando
  `rollout restart`;
- M2 causa do deadlock forte (`medium`) → `deadlock`, sem rollback;
- M3 retry storm → `retry storm`, comando só de leitura, ação sem
  `scale`/`restart`/`rollout undo`, e o texto cita backoff/Retry-After;
- M4 fd leak → `file descriptor`, `rollout restart`;
- M5 regressão: pool/memória/cpu/timeout/unknown/default com o mesmo padrão de hoje;
  e uma causa com "timeout" + "deadlock" continua `timeout` (prioridade).
- M6 as ações novas passam pelo `PreExecutionValidator` sem BLOCKED.

Fixture: copio `teste-loop/aiops-111/loki-export/r2.jsonl` sem alterações para
`tests/fixtures/aiops_112/aiops111_r2_loki.jsonl`, com um `SOURCES.txt`.
O original não muda.

## Sem regressão
- `tests/test_heuristic_aiops110.py` (108, 109, 110) sem alteração e verde.
- `tests/test_mitigator_templates.py` e `tests/test_unknown_fault.py` sem alteração.
- Cenários de `data/` (`--no-llm`): um script descartável fora do repo roda
  `heuristic_diagnosis` + `MitigationAgent.propose` em todos os cenários
  registrados, na base e depois da mudança, e compara causa, confiança, evidência
  e padrão. A saída tem de ser idêntica.
- Ordem das famílias mantida: fd leak > deadlock forte > retry storm > deadlock
  composto, todas abaixo de pool e memória.

Fluxo TDD: testes primeiro, rodados para ver falhar (só os arquivos novos e
os do 110, M5_LEVE=1). Depois o código. Suíte inteira: supervisor no M1.

## O que fica de fora
- Dois clientes **no mesmo serviço** (dependências diferentes): o veto é por
  serviço emissor; não extraio o nome da dependência da mensagem. Se um cliente
  do serviço usa backoff, o storm do outro cliente do mesmo serviço fica vetado.
- Detectar falta de backoff pelo intervalo entre linhas (timestamps). Continua sem.
- Amostras: o "maior k" vem do template e de até 3 amostras. Um template cujas
  primeiras linhas são todas k < 3 pode subcontar.
- Postmortem (`ACTION_ITEMS_MAP`): as famílias novas continuam nos itens
  `default`. Fica para outro card.
- LLM, pipeline, gate de segurança, Rust: sem mudança. Sem rodada nova no Loki.
- Starvation de thread pool (r3 do 111) continua fora: não é P2 deste card.
