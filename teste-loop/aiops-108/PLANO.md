Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-108 — PLANO (escrito ANTES de subir qualquer container)

Escrito em: 2026-12-11 ~15:45 -03, antes de subir Loki, Grafana, serviço,
webhook ou túnel. A prova é o SHA deste commit ser anterior aos resultados.
Continuação do AIOPS-100 (que usou telemetria SIMULADA de fixture).

## Objetivo
Provar o loop com logs REAIS: um serviço de brinquedo com bug de verdade no
código emite logs para um Loki local; o Grafana local alerta por LogQL; o
webhook do aiops-agent (modo `--no-llm`, `no_rag`) recebe o alerta, puxa os
logs desse Loki (não de fixture) e diagnostica.

## Arquitetura

```
 host Docker local (contexto docker)                         máquina de orquestração
 ┌───────────────────────── rede aiops108-net ─────┐
 │ aiops108-toy-rN  (python:3.12-slim, 256m)       │
 │   serviço HTTP stdlib + gerador de carga interno│
 │   bug real no código (BUG=rN)                   │
 │   logs -> POST /loki/api/v1/push ───────┐       │
 │                                         v       │
 │ aiops108-loki (grafana/loki:3.7.11, 512m)       │
 │   publicado só em 127.0.0.1:3108 do host Docker local ─────────┼── túnel ssh -L 3108 ──> agente (máquina de orquestração)
 │                                         ^       │
 │ aiops108-grafana (grafana-oss:13.0.2, 512m)     │
 │   datasource Loki (http://aiops108-loki:3100)   │
 │   3 regras LogQL (uma por rodada)               │
 │   contact point webhook -> host.docker.internal:47890 ── túnel ssh -R 47890 ──> webhook (máquina de orquestração)
 └─────────────────────────────────────────────────┘
```

- Imagens: só as que já existem no host Docker local (`grafana/loki:3.7.11`,
  `grafana/grafana-oss:13.0.2`, `python:3.12-slim`; `alpine:3.20` se preciso).
  Sempre `--pull never` e `--memory`. Nomes `aiops108-*`.
- Sem promtail: o serviço usa só a stdlib (urllib) e manda os próprios logs
  pela API de push do Loki. Nada de pip.
- Bind mount não funciona no host Docker local (visto no AIOPS-100): arquivos entram por
  `docker create` + `docker cp`.
- Webhook: `infra/run_webhook_server.py` na máquina de orquestração (venv local já existente), porta 47890, Bearer de teste local, `AIOPS_DRAFT_DIR`
  apontando para `teste-loop/aiops-108/rascunhos/`. Slack em dry-run, Jira não é chamado.
- Código novo no agente: `interfaces/http/webhook/loki_telemetry.py`. Se o
  alerta tiver label `aiops_telemetry=loki`, o runner consulta
  `GET /loki/api/v1/query_range` (URL de `AIOPS_LOKI_URL`, seletor montado a
  partir dos labels `service` e `aiops_round`, janela dos últimos 15 min),
  converte cada linha em `LogEntry` e monta o incidente só com esses logs
  (métricas e traces vazios). `telemetry_source = loki:<seletor>:<n linhas>`.
  Sem o label, o comportamento antigo (fixture) não muda.
- Isolamento das rodadas: cada rodada usa um `service` diferente e label
  `round=rN` no stream; a regra do Grafana e a consulta do agente filtram por eles.

## Os 3 bugs (cada um é código real errado no serviço de brinquedo)

### Rodada 1 — vazamento de conexão (service `toy-orders`)
Bug: o handler de pedido pega uma conexão de um pool de tamanho fixo (5) e só
devolve no caminho feliz; no caminho de erro de validação (um pedido em cada
~3 tem quantidade inválida) o `release()` não roda (falta `finally`). Depois de
poucas requisições o pool zera e toda requisição falha com
`connection pool exhausted (0/5 available)`.
**Causa esperada:** esgotamento do connection pool no `toy-orders` por
vazamento de conexões (conexão não devolvida no caminho de erro).
**ACERTO** se o diagnóstico apontar connection pool exhaustion E serviço
primário = `toy-orders`.

### Rodada 2 — vazamento de memória (service `toy-catalog`)
Bug: um "cache" de respostas usa como chave o request id (único por
requisição) e nunca expira, então cresce sem limite. O serviço mede o próprio
tamanho do cache/RSS de verdade e, passando do limite, recusa requisições com
`MemoryError` / `heap usage above limit`.
**Causa esperada:** vazamento de memória (cache sem limite) no `toy-catalog`.
**ACERTO** se o diagnóstico apontar memory leak / OOM / heap exhaustion E
serviço primário = `toy-catalog`.

### Rodada 3 — erro de serialização/schema (service `toy-billing`)
Bug: o produtor serializa a fatura com o campo `amount` como string formatada
(`"12,50"`) e o consumidor, no mesmo serviço, valida contra o schema que exige
número; o `json`/validação falha com `schema validation failed: amount ...`
e `failed to deserialize invoice payload`.
**Causa esperada:** erro de serialização/schema (payload incompatível com o
schema) no `toy-billing`.
**ACERTO** se o diagnóstico apontar serialization/schema/data corruption E
serviço primário = `toy-billing`.

## Critério de acerto
- Por rodada: ACERTOU só se as duas condições da rodada forem verdadeiras na
  `root_cause` do diagnóstico (rascunho + log do webhook). Qualquer outra causa,
  "Multiple errors", "Unknown fault" ou serviço errado = ERROU.
- Partes extras erradas na frase (ex.: a heurística acrescentar "due to config
  change") não invalidam o acerto, mas serão registradas como desvio.
- Também precisa: o `telemetry_source` do run ser `loki:...` (se for fixture, a
  rodada é inválida = ERROU).
- Placar final: **≥ 2 de 3 = PASSOU**. Menos de 2 de 3: PARO e reporto.

## Execução (ordem)
1. Commit deste PLANO.md.
2. Implementar `loki_telemetry.py` + ajuste no runner + serviço de brinquedo +
   provisionamento do Grafana (commit).
3. Subir aiops108-loki, aiops108-grafana, túneis, webhook.
4. Para cada rodada: subir `aiops108-toy-rN`, esperar o alerta disparar, conferir
   rascunho/log, derrubar o `aiops108-toy-rN`.
5. Escrever `teste-loop/aiops-108/RESULTADO.md` (tabela + desvios) e commitar.
6. Remover todos os `aiops108-*`, encerrar túneis e servidor; conferir com `docker ps -a`.

## Limitações conhecidas desde já (honestidade)
- A heurística `--no-llm` (`agents/diagnoser.py::heuristic_diagnosis`) casa
  palavras-chave nos templates de log. Os bugs foram escolhidos para emitir as
  mensagens que um serviço real com esses bugs emitiria, mas sei de antemão que
  elas caem nas famílias que a heurística conhece (pool / memória /
  serialização). O teste prova: logs reais, gerados por código com bug real,
  passam por Loki -> Grafana -> webhook -> agente e a causa sai deles. Não prova
  diagnóstico de um tipo de falha desconhecido para a heurística.
- Os logs também terão ruído normal (INFO de requisições OK) para não serem só
  a linha do erro.
- Sem testes unitários na máquina de orquestração. Se precisar de suíte, vai pela fila de testes local e o
  script do job será mostrado antes, para aprovação.

## ADENDO 1 — mudança de arquitetura (16:3x -03, ANTES de qualquer disparo)
Motivo: o host Docker local recusa `ssh -L` (`permitopen` no authorized_keys, "administratively
prohibited"). Decisão do Allan (16:02 e 16:27): o agente roda **dentro do host Docker local**,
num container na mesma rede do Loki. Não contornar a trava do SSH.

- `aiops108-agent`: imagem já presente `hybrid-rag-service-api:latest`
  (`--pull never`, `--memory 1g`, rede `aiops108-net`, sem porta publicada).
  Código do worktree copiado com `docker cp` para `/aiops`; os 6 pacotes Python
  puros que faltam na imagem (pydantic_settings, structlog, drain3, cachetools,
  jsonpickle, slack_sdk) copiados do venv local da máquina de orquestração para `/aiops-deps`
  (`PYTHONPATH`). Nada de pip nem download.
- **Desvio: Python 3.11** (a imagem), e o projeto declara `>=3.12,<3.13`.
- O webhook sobe com `create_webhook_app()` + uvicorn em `0.0.0.0:47890`, por
  um launcher de uma linha (o script `infra/run_webhook_server.py` fixa 127.0.0.1).
- O agente lê o Loki pelo nome: `AIOPS_LOKI_URL=http://aiops108-loki:3100`.
- O contact point do Grafana passa a ser `http://aiops108-agent:47890/webhook`.
- Túnel -R e webhook da máquina de orquestração encerrados (não são mais necessários).
- **Inalterados:** os 3 bugs, as causas esperadas, o critério (≥ 2 de 3) e a regra
  de parada.
