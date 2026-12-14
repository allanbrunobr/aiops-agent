Nota de higiene (AIOPS-VIT, 13/12/2026): nomes de máquinas, terminais e containers de outros projetos trocados por termos genéricos; conteúdo técnico inalterado; versão original no histórico do git.

# AIOPS-108 — RESULTADO

- Plano e causas esperadas: `teste-loop/aiops-108/PLANO.md`
  - commit `3d09363` (15:43 -03), antes de qualquer container;
  - adendo de arquitetura no commit `9bff454` (16:28 -03), antes do 1º disparo
    (16:29:47). O adendo não muda os bugs, as causas nem o critério.
- Disparos: 16:29:47 – 16:35:06 -03, em sequência.
- Modo: `no_llm=True`, `no_rag=True`. Tudo no host Docker local (contexto docker).
  Slack em dry-run, Jira não chamado, nenhum dado de produção.

## Fluxo que de fato rodou
`aiops108-toy-rN` (bug real no código, python:3.12-slim) → push de logs →
`aiops108-loki` (grafana/loki:3.7.11) → `aiops108-grafana` (grafana-oss:13.0.2;
regra LogQL `sum(count_over_time({service,round,level="ERROR"}[1m])) > 5`) →
webhook → `aiops108-agent` (aiops-agent do worktree) → o agente consulta o Loki
pelo nome (`http://aiops108-loki:3100/loki/api/v1/query_range`, seletor
`{service,round}`, janela de 15 min) → pipeline no-llm → rascunho.
Tudo dentro da rede `aiops108-net`. Nenhuma porta precisou ser exposta para a máquina de orquestração.

## Tabela de acertos

| # | Bug real (código) | Alerta Grafana (LogQL) | Telemetria do agente | Causa diagnosticada | Causa esperada (PLANO) | Resultado |
|---|---|---|---|---|---|---|
| 1 | `release()` só no caminho feliz → conexão vaza no erro de validação | ToyOrdersErrorLogsHigh, recebido 16:30:28 | `loki:{service="toy-orders",round="r1"}:lines=202` | Connection pool exhaustion in toy-orders due to config change (max_connections reduced) | pool exhaustion no toy-orders por vazamento de conexão | **ACERTOU** (com desvio na explicação, ver D1) |
| 2 | cache com chave = request id, sem expiração | ToyCatalogErrorLogsHigh, recebido 16:33:38 | `loki:{service="toy-catalog",round="r2"}:lines=592` | Memory leak (OOM/heap exhaustion) with unclosed connections detected in toy-catalog | memory leak (cache sem limite) no toy-catalog | **ACERTOU** (com desvio, ver D2) |
| 3 | `amount` serializado como string pt-BR; consumidor exige número | ToyBillingErrorLogsHigh, recebido 16:35:06 | `loki:{service="toy-billing",round="r3"}:lines=82` | Data corruption or serialization/schema error detected in toy-billing | erro de serialização/schema no toy-billing | **ACERTOU** (confiança `low`, ver D3) |

**Placar: 3/3.** Critério: ≥ 2 de 3 → **PASSOU**.
Nas 3 rodadas o `telemetry_source` foi `loki:...`, condição de validade do plano.

Provas:
- rascunhos em `teste-loop/aiops-108/rascunhos/` (3, um por disparo, marcados
  "Telemetria: REAL (logs do Loki local)");
- log completo do agente em `teste-loop/aiops-108/agent-server.log` (3× `POST /webhook 202`).

Conteúdo do Loki por serviço, conferido antes da limpeza (consulta de 1 h):
- toy-orders: 506 ERROR, 21 INFO, 5 WARN. Erro: `connection pool exhausted (0/5 available)`.
- toy-catalog: 428 ERROR, 514 INFO. Erro: `heap usage above limit (8208 KiB > 8192 KiB), cache entries=513`.
- toy-billing: 188 ERROR, 284 INFO. Erro: `failed to deserialize invoice payload: schema validation failed: field amount expected number, got string '…'`.

## Desvios
- **D1. Rodada 1, explicação errada colada na causa.** A heurística no-llm sempre
  acrescenta "due to config change (max_connections reduced)", que é texto fixo
  herdado do cenário do AIOPS-100. Aqui não houve mudança de config: a causa real
  é vazamento (falta `finally`). Família e serviço certos, mecanismo errado.
  Pelo critério escrito antes ("partes extras erradas não invalidam, mas
  registrar"), conta como acerto.
- **D2. Rodada 2, "with unclosed connections" também é texto fixo.** O
  vazamento real é de um cache, não de conexões.
- **D3. Rodada 3, acerto pelo ramo de "padrão desconhecido".** O diagnóstico saiu
  com confiança `low` e sem evidências: o ramo de serialização da heurística só
  roda quando nenhum padrão conhecido casa. Funcionou porque a mensagem do bug
  não contém "timeout", "memory" etc. Bastaria uma mensagem com uma dessas
  palavras para desviar o diagnóstico.
- **D4. Arquitetura mudou em relação ao plano original.** O host Docker local recusa `ssh -L`
  (`permitopen`, "administratively prohibited"), então o agente não alcançava
  o Loki a partir da máquina de orquestração. Por decisão do Allan, sem contornar a trava, o agente
  passou a rodar no host Docker local em `aiops108-agent`. Registrado no adendo do PLANO antes
  de disparar.
- **D5. Python 3.11.** O `aiops108-agent` usou a imagem já presente
  `hybrid-rag-service-api:latest` (Python 3.11.18), mas o projeto declara
  `>=3.12,<3.13`. Nenhuma imagem do host Docker local tinha todas as dependências em 3.12.
- **D6. Pacotes copiados.** Seis pacotes puros, sem `.so`, foram copiados com
  `docker cp` do venv da máquina de orquestração para `/aiops-deps` (`PYTHONPATH`), com aprovação do
  Allan: pydantic_settings 2.16.2, structlog 26.1.0, drain3 0.9.11,
  cachetools 4.2.1, jsonpickle 1.5.1, slack_sdk 3.46.0. Sem pip, sem download.
  Fora disso, as versões das bibliotecas vieram da imagem (pydantic 2.14.4,
  fastapi 0.165.2, numpy 2.4.6), diferentes das do venv da máquina de orquestração.
- **D7. Launcher do webhook.** O webhook subiu com `create_webhook_app()` +
  uvicorn em `0.0.0.0:47890` por um `python -c` de três linhas, porque
  `infra/run_webhook_server.py` fixa 127.0.0.1. Código do app inalterado.
- **D8. Rodada 2 demora a disparar, por construção.** O bug só aparece depois de
  ~513 requisições (cache > 8 MiB), cerca de 1m45s após subir o serviço.
- **D9. Sem testes unitários.** Os arquivos novos (`loki_telemetry.py` e os
  ajustes em `pipeline_runner.py`/`card_draft.py`) não passaram pela suíte. A
  validação foi a execução ponta a ponta. A suíte, quando pedida, vai pela fila
  do host Docker local, com o script mostrado antes.
- **D10. Arquivos .md ignorados pelo `.gitignore` (`*.md`).** Commitados com
  `git add -f`, como os do AIOPS-100.

## Leitura honesta
- **O que mudou em relação ao AIOPS-100:** a telemetria agora é real. Logs
  emitidos por código com bug de verdade passam pelo Loki, o alerta vem de
  LogQL e o agente puxa as linhas do Loki. O encanamento real está provado ponta
  a ponta.
- **O que não foi provado:** que o agente diagnostica falhas que não conhece. O
  modo no-llm é casamento de palavra-chave, e os 3 bugs caem nas famílias que a
  heurística conhece (pool, memória, serialização), como o PLANO já admitia antes.
  D1 e D2 mostram o limite: a família sai certa, mas o mecanismo descrito é texto
  fixo. D3 mostra fragilidade: o acerto veio por exclusão, com confiança baixa.
- **Próximo teste útil:** um bug fora dessas famílias (ex.: deadlock, ou retry
  com backoff errado), para medir a cobertura real, ou o mesmo loop com LLM
  ligado. As duas opções ficam para decisão do Allan.

## Limpeza (confirmada)
- `docker rm -f` em aiops108-toy-r3, aiops108-agent, aiops108-grafana e
  aiops108-loki (toy-r1 e toy-r2 já tinham sido removidos ao fim de cada rodada);
  `docker network rm aiops108-net`.
- `docker ps -a --filter name=aiops108-` → 0 containers; rede aiops108 → 0.
- Os containers de outros labs seguiram `Up 41 hours`, sem nenhum toque.
- Túnel `ssh -R` e webhook da máquina de orquestração encerrados às 16:28. Diretório de staging em
  /tmp removido.
- Nenhuma imagem baixada, nada instalado, nenhum push ou PR, nenhuma mensagem externa.

## Errata e adendo pós-revisão (2026-12-11, após a revisão do terminal de revisão)
Seção acrescentada depois do commit `7da1462`. O texto acima e o PLANO.md
**não foram reescritos**: as correções ficam só aqui.

### E1. 1ª tentativa de subir o `aiops108-agent` falhou (omitida acima)
A primeira subida do agente no host Docker local quebrou no import. Eu não tinha copiado o
pacote `application/` para dentro do container. Trecho do início de
`teste-loop/aiops-108/agent-server.log`:

```
Traceback (most recent call last):
  File "<string>", line 3, in <module>
  File "/aiops/infra/run_webhook_server.py", line 28, in <module>
    import interfaces.http.webhook.normalizers.databricks  # noqa: F401
  File "/aiops/interfaces/http/webhook/normalizers/databricks.py", line 9, in <module>
    from application.ports.credential_provider import CredentialProvider
ModuleNotFoundError: No module named 'application'
```

Correção: copiei `application/` e `auth/` com `docker cp` e reiniciei o mesmo
container. A 2ª subida foi às 16:29:02 -03 (`webhook_server.started` 19:29:03Z),
antes de subir o 1º serviço de brinquedo (16:29:47). A falha aconteceu entre o
commit `9bff454` (16:28:34) e 16:29:02. Nenhum alerta chegou durante a falha,
porque nenhum serviço de brinquedo estava no ar. O placar não muda.

### E2. Horários corrigidos (fonte: `git log`, horário do commit)
| Onde | Texto original | Correto |
|---|---|---|
| PLANO.md, linha 3 | "Escrito em: 2026-12-11 ~15:45 -03" | escrito antes do commit `3d09363` às **15:43:34 -03** (o "~15:45" ficou adiantado) |
| PLANO.md, título do ADENDO 1 | "(16:3x -03, ANTES de qualquer disparo)" | commit `9bff454` às **16:28:34 -03**; o 1º disparo (subida do toy-r1) foi às 16:29:47, então "antes de qualquer disparo" vale |
| RESULTADO.md, Limpeza | "Túnel `ssh -R` e webhook da máquina de orquestração encerrados às 16:28" | encerrados logo antes do commit `fc743c1` (**16:27:47 -03**) |

Observação: os containers `aiops108-loki` e `aiops108-grafana` já estavam no ar
quando o ADENDO 1 foi escrito (subiram depois de `78b6a54`). O ADENDO garante
"antes de qualquer disparo", não "antes de qualquer container". A condição
original do PLANO (escrito antes de subir qualquer coisa) vale só para o
commit `3d09363`.

### E3. Código mudou depois das rodadas
As 3 rodadas rodaram com `loki_telemetry.py` como estava em `fc743c1`
(`direction=forward`, sem validação de esquema na URL). Depois da revisão
entraram: só http/https em `AIOPS_LOKI_URL`, aviso ao usar o padrão
127.0.0.1:3108, `LokiFetchError` também para payload inesperado, aviso com zero
linhas, `direction=backward` com ordenação depois, e a remoção do `except`
morto. Testes em `tests/webhook_ingest/test_loki_telemetry.py`.
Efeito esperado nos resultados: nenhum. As rodadas trouxeram 202, 592 e 82
linhas, todas abaixo do `limit` de 2000, então forward e backward devolvem o
mesmo conjunto. **Não reexecutei** o loop com o código novo.
