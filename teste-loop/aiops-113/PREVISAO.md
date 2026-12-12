# AIOPS-113 — PREVISÃO (escrita antes de qualquer container)

Escrita pelo PREVISOR depois de ler `agents/diagnoser.py` (versão da base 0bff981,
último commit no arquivo: 7ad5fd9). Material do autor commitado antes desta
leitura: 316a457 (cópia exata, SHA-256 conferido) e c356731 (só formatação ruff,
AST idêntico; ver `autor/FORMATACAO.md`). As mensagens de log vêm de
`autor/toy_service.py` e de `autor/PLANO.md`. Não mudei nada nelas.

## Como a heurística decide (`heuristic_diagnosis`, l. 1022-1127)
1. Serviço principal = maior soma de ERROR/FATAL (l. 1030-1039). Cada rodada tem
   um serviço só, então o serviço sai certo nas 3 rodadas.
2. Regras antigas, só sobre o template (l. 1059-1080): `connection pool`/`pool
   exhausted` (l. 1061), `memory`/`oom`/`heap` (l. 1065), `timed out`/`timeout`
   (l. 1069). O timeout só vira evidência (`timeout_seen`, l. 1071) e não sobe a
   confiança. Sinais de serialização: `serial`/`schema`/`corrupt`/`codec`
   (l. 1075-1080).
3. Se pool/memória não casam, chama `_detect_extra_family` (l. 1085-1086), sobre
   template + amostras, em minúsculas, só WARN/ERROR/FATAL (l. 163). A ordem é:
   - fd leak (`_RE_FD_LEAK`, l. 91, teste na l. 166, retorno na l. 185);
   - deadlock explícito (`_RE_DEADLOCK`, l. 96, teste na l. 168);
   - deadlock composto (l. 170-177): ERROR, count >= 3, timeout E espera interna
     (`_RE_INTERNAL_WAIT`, l. 102), sem palavra de rede (`_RE_NETWORK`, l. 107);
   - retry storm (l. 178): `_RE_OVERLOAD` + `_retry_signal` (l. 140-148).
4. Se nada casa: confiança `low` (l. 1107). Com serialização, "Data corruption…"
   (l. 1108). Com `timeout_seen`, "Timeouts detected… (cause not identified…)"
   (l. 1110). Senão, "Unknown fault type…" (l. 1116).

## Previsão por rodada

| # | Serviço | Linhas decisivas (WARN/ERROR do toy) | Regra que casa (linha do diagnoser) | `root_cause` previsto (confiança) | Causa do autor | Previsão |
|---|---|---|---|---|---|---|
| r1 | toy-vaultbook | ERROR `POST /v1/transfers 504 Gateway Timeout tx=… src=… dst=…: ledger write did not complete within 2.0s`; WARN `transfer worker pool saturated: busy=8/8 queued=N completed_last_10s=0`; WARN 422 `insufficient funds` | Só `timeout` (l. 1069-1071). Sem `deadlock`/`lock` (l. 96). O composto falha: não há espera interna em `_RE_INTERNAL_WAIT` (`worker pool saturated`/`queued=` não casa, e o WARN nem conta, porque o composto exige ERROR, l. 171). Além disso, `gateway` casa `_RE_NETWORK` (l. 108), o que veta o composto. `worker pool` não é `connection pool` (l. 1061). | "Timeouts detected in toy-vaultbook (cause not identified: check dependencies and locks)" (`low`, l. 1107/1110) | inversão na ordem dos locks → deadlock | **ERRA** (serviço certo, causa não identificada) |
| r2 | toy-pagerelay | ERROR `delivery failed for notification … channel=…: [Errno 24] Too many open files`; ERROR `relay: accept() failed: [Errno 24] Too many open files`; WARN `relay rejected notification …: 503 Service Unavailable; will retry later` | `_RE_FD_LEAK` (`too many open files`, `errno 24`, l. 92), testado primeiro (l. 166, 185). O retry storm nem seria avaliado. De qualquer forma, `will retry later` não passa em `_retry_signal`: sem contagem, só `retrying/retried/retries` contam (l. 148). | "File descriptor leak (EMFILE / Too many open files) in toy-pagerelay: files or sockets opened and not closed until the nofile limit" (`medium`, l. 185-190) | socket não fechado no caminho de erro → vazamento de fd | **ACERTA** (família coberta, **mensagem canônica do SO**) |
| r3 | toy-billrun | ERROR `consumer invoices.created: failed to process message m-… (delivery N): InvalidOperation: [<class 'decimal.ConversionSyntax'>]; nack requeue=true`; WARN `consumer lag on invoices.created: depth=N oldest_age_s=X` | Nenhuma: sem pool/memória/timeout (l. 1061-1071), sem serialização (`serial/schema/corrupt/codec`, l. 1075; `ConversionSyntax` não casa), sem fd/deadlock/overload/retry (l. 166-178). `requeue` não é `retry`. | "Unknown fault type detected in toy-billrun" (`low`, l. 1107/1116) | poison message re-enfileirada sem limite/DLQ | **ERRA** |

## Placar previsto
- **Total: 1/3 → regra de parada (< 2/3) dispara: NÃO PASSA.**
- **Só inéditos (r1, r3): 0/2.**
- r2 é "família coberta com mensagem canônica do SO" (`[Errno 24] Too many open
  files` já aparece nos testes do AIOPS-110, fixture `aiops109_r3_fd_leak`).
  Mede regressão, não generalização.

## Leitura antecipada (honesta)
- O único acerto previsto vem de um texto que o sistema operacional escreve, não
  de raciocínio sobre o mecanismo.
- r1 é a mesma família de deadlock que a heurística "cobre", mas só pela palavra.
  Sem `deadlock`/`lock` no log, e com `Gateway Timeout` (palavra de rede), não
  existe caminho até a família certa. A única pista no texto de saída é o
  genérico "check dependencies and locks". Não conto isso como acerto.
- r3 está fora das famílias cobertas. Erro esperado.

## Riscos da previsão
- (a) O relatório pode trazer templates INFO, e as regras antigas (l. 1059) não
  filtram nível. Conferi as mensagens INFO do toy: nenhuma contém `pool`,
  `memory`, `oom`, `heap`, `timeout`, `deploy`, `config` ou `serial`.
- (b) No r1, o Drain pode juntar o 504 e o 422 num template só. Isso não muda a
  previsão, porque nenhum dos dois tem palavra de lock.
- (c) No r2, o relay pode registrar WARN `relay: connection error: timed out`.
  Isso só acrescenta evidência de timeout. O fd leak continua vencendo, porque é
  testado primeiro e antes da decisão final.
- (d) Risco de infraestrutura: o toy pode não disparar o alerta (ERROR > 5/min)
  ou não enviar ao Loki. Se isso acontecer, PARO e reporto, sem editar o toy.
