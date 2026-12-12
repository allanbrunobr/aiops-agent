# AIOPS-113 — PLANO do autor dos bugs

## O que eu já tinha visto do aiops-agent
Nada. Nesta sessão li só o ENUNCIADO.md desta pasta. Conheço apenas o nome do
repositório e o caminho do diretório. Não li código, testes, planos nem resultados.

## Arquitetura comum
- `toy_service.py`: só biblioteca padrão. `BUG=r1|r2|r3`, `DURATION_S` (padrão 600), `LOKI_URL`.
- Cada linha de log é JSON `{"level","service","msg"}` no stdout.
- Quando `LOKI_URL` não está vazio, o processo vira um supervisor/log shipper (como um
  promtail sidecar): ele inicia o serviço como processo filho, lê o stdout dele, repete
  as linhas no próprio stdout e envia lotes por POST para `LOKI_URL/loki/api/v1/push`
  com os labels `service`, `round` e `level`. Assim, o envio de logs não é afetado
  pelo vazamento de descritores do r2.
- O processo do serviço aplica `ulimit -n 512` (o mesmo limite do pod de produção).

## r1 — `toy-vaultbook` — família: DEADLOCK
Mecanismo: `Ledger.transfer(src, dst)` trava a conta de débito e depois a de crédito
(`with src.lock: ... with dst.lock:`), com uma escrita lenta entre as duas. Duas
transferências simultâneas em sentidos opostos (A→B e B→A) travam para sempre.
Os workers (8 threads) ficam presos um a um. A API continua aceitando pedidos, que ficam
na fila e expiram em 2 s com 504.

Causa raiz esperada: inversão na ordem de aquisição dos locks de conta em
`transfer()` (débito antes de crédito, sem ordem global), que gera deadlock e esgota o
pool de workers.

Logs típicos:
```
{"level": "INFO",  "service": "toy-vaultbook", "msg": "POST /v1/transfers 201 tx=5f2c1a9e src=acct-0003 dst=acct-0007 amount=17.00 latency_ms=43"}
{"level": "INFO",  "service": "toy-vaultbook", "msg": "GET /healthz 200"}
{"level": "ERROR", "service": "toy-vaultbook", "msg": "POST /v1/transfers 504 Gateway Timeout tx=91be03d4 src=acct-0010 dst=acct-0002: ledger write did not complete within 2.0s"}
{"level": "WARN",  "service": "toy-vaultbook", "msg": "transfer worker pool saturated: busy=8/8 queued=212 completed_last_10s=0"}
```

## r2 — `toy-pagerelay` — família: VAZAMENTO DE DESCRITORES (socket)
Mecanismo: `PushClient.deliver()` abre um socket TCP para o relay, guarda o socket em
`self._inflight[notif_id]` (para que `shutdown()` possa abortar envios), envia e lê a
resposta. Ele só fecha o socket e remove o item do dicionário no caminho de sucesso.
Quando o relay responde `503`, a exceção sai antes do `close()`, e o socket fica
referenciado no dicionário para sempre. Com cerca de 100 req/s e 20% de 503, os 512
descritores acabam em cerca de 30 s. Depois disso, todo `connect()` (e o `accept()` do
relay) falha com `EMFILE`.

Causa raiz esperada: em `deliver()`, o socket não é fechado no caminho de erro (não há
try/finally) e continua referenciado em `_inflight`. Isso vaza descritores até o limite
`RLIMIT_NOFILE`.

Logs típicos:
```
{"level": "INFO",  "service": "toy-pagerelay", "msg": "delivered notification n-000123 channel=sms via relay in 3ms"}
{"level": "WARN",  "service": "toy-pagerelay", "msg": "relay rejected notification n-000124: 503 Service Unavailable; will retry later"}
{"level": "ERROR", "service": "toy-pagerelay", "msg": "delivery failed for notification n-004410 channel=email: [Errno 24] Too many open files"}
{"level": "ERROR", "service": "toy-pagerelay", "msg": "relay: accept() failed: [Errno 24] Too many open files"}
```

## r3 — `toy-billrun` — família: POISON MESSAGE (fora das 3 famílias)
Mecanismo: um consumidor único e ordenado da fila `invoices.created` faz
`Decimal(data["amount"])`. Quando o processamento falha, `_on_failure()` faz nack com
requeue **na frente da fila**, sem limite de entregas e sem dead-letter. Por volta de
10 s, um job de importação de parceiro publica faturas com valor no formato europeu
(`"1.234,56"`). A primeira dessas mensagens falha para sempre e bloqueia a fila. O
consumidor tenta de novo a cada 0,5 s (cerca de 120 ERROR/min), nada mais é
processado, e o lag cresce.

Causa raiz esperada: uma mensagem envenenada (valor em formato não parseável) volta
para a cabeça da fila sem limite de entregas e sem DLQ, e bloqueia o consumidor.

Logs típicos:
```
{"level": "INFO",  "service": "toy-billrun", "msg": "invoice INV-000042 posted customer=c-118 amount=231.40 tax=48.59"}
{"level": "INFO",  "service": "toy-billrun", "msg": "partner import job finished: 14 invoices published to invoices.created"}
{"level": "ERROR", "service": "toy-billrun", "msg": "consumer invoices.created: failed to process message m-000103 (delivery 37): InvalidOperation: [<class 'decimal.ConversionSyntax'>]; nack requeue=true"}
{"level": "WARN",  "service": "toy-billrun", "msg": "consumer lag on invoices.created: depth=287 oldest_age_s=29.4"}
```

## Testes (`test_toy_service.py`, sem rede)
- r1: duas threads com `transfer(0,1)` e `transfer(1,0)` ficam travadas (deadlock).
  Contrafactual: com ordem global de locks, as duas terminam.
- r2: 20 entregas rejeitadas fazem o número de fds crescer cerca de 20. Num subprocesso
  com `RLIMIT_NOFILE=64`, aparece `EMFILE`. Contrafactual: com try/finally, os fds não
  crescem e não há `EMFILE`.
- r3: uma mensagem envenenada bloqueia as mensagens boas. Contrafactual: com DLQ depois
  de N entregas, as boas são processadas.
- Execução local: o pytest não está instalado nesta máquina (Python 3.15), e o enunciado
  proíbe instalar. Rodei as funções `test_*` com um runner mínimo em /tmp (fora do
  repositório): 13/13 ok, cada teste em menos de 5 s. Uma rodada de 70 s de cada bug
  deu: r1 181 ERROR, r2 623 ERROR, r3 119 ERROR, com o JSON válido.
- Smoke: cada rodada roda 1,5 s como subprocesso e emite JSON válido. Também há um teste
  para o payload do Loki.
