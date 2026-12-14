# AIOPS-VIT — demo curta com Loki local (13/12/2026)

> **Limitação:** família conhecida; com bug novo a heurística erra (ver [README](../../README.pt-BR.md#loop-de-alerta-resultados-medidos)).

Execução única do [`run-demo.sh`](run-demo.sh) no commit `c5bedda`, num host Docker local, dentro de uma vaga da fila de testes local, com saída `rc=0`. Os arquivos brutos estão em [`gravacao/`](gravacao/).

## O que a demo mostra
O mesmo loop do AIOPS-108, com um bug só:
1. Sobe o serviço de brinquedo `toy-orders`, com o bug r1 do AIOPS-108 (a conexão não volta ao pool no erro de validação). O código é [`../aiops-108/toy/toy_service.py`](../aiops-108/toy/toy_service.py), sem alteração.
2. O serviço manda os logs ao Loki.
3. O Grafana avalia a regra LogQL do r1 do AIOPS-108 e alerta.
4. O webhook do aiops-agent recebe o alerta, puxa os logs do Loki e diagnostica em `--no-llm`.
5. Sai o rascunho de card.

Slack em dry-run, Jira não chamado, rede Docker `--internal`, nenhuma porta publicada.

| Horário (-03) | Evento | Fonte |
|---|---|---|
| 09:12:03 | toy-orders começa a mandar logs | `eventos.txt` |
| 09:12:05 | 1ª linha no Loki | `eventos.txt` (export) |
| 09:12:07 | 1º ERROR no Loki | `eventos.txt` (export) |
| 09:12:10 | `startsAt` do alerta `ToyOrdersErrorLogsHigh` | rascunho |
| 09:12:46.66 | webhook aceito pelo agente | `eventos.txt` (`webhook.accepted`) |
| 09:12:46.69 | agente lê 212 linhas do Loki | `eventos.txt` (`pipeline.telemetry_fixture`) |
| 09:12:46.81 | diagnóstico e rascunho escritos | `eventos.txt` (`pipeline.executed`, `pipeline.card_draft_written`) |

São 44 s entre o início dos logs (09:12:03) e o rascunho (09:12:47 no relógio da demo). A partir da 1ª linha gravada no Loki, são cerca de 42 s. O pipeline em si levou 119,7 ms (rascunho).

Resultado do rascunho ([`gravacao/rascunhos/`](gravacao/rascunhos/)):
- causa: "Connection pool exhaustion in toy-orders due to config change (max_connections reduced)";
- confiança `medium`;
- safety verdict `NEEDS_REVIEW`;
- evidência: `connection pool exhausted (0/5 available)` (x197).

Export bruto do Loki depois do rascunho ([`gravacao/loki-export/r1.jsonl`](gravacao/loki-export/r1.jsonl)): 242 linhas, sendo 227 ERROR, 5 WARN e 10 INFO.

## A causa veio com explicação errada
A família e o serviço estão certos: é pool exhaustion no `toy-orders`. **O "due to config change (max_connections reduced)" está errado.** Não houve mudança de config; o pool esgota por vazamento de conexão (falta o `finally`). Esse trecho é texto fixo da heurística, herdado do cenário do AIOPS-100. É o mesmo desvio D1 já registrado em [`../aiops-108/RESULTADO.md`](../aiops-108/RESULTADO.md).

## O que a demo NÃO prova
- Que o agente diagnostica falha nova. O bug é de uma família que a heurística já conhecia. Com bug novo, ela erra: 0/3 no AIOPS-109 e 0/2 nos bugs de redação inédita nas palavras-chave no AIOPS-113 ([README](../../README.pt-BR.md#loop-de-alerta-resultados-medidos)).
- Nada sobre o modo LLM, que não rodou.
- Nada sobre produção: é um serviço de brinquedo num host Docker local.
- Que alguma ação foi executada. A ação é só proposta e precisa de revisão humana.

Os números do README foram medidos antes do AIOPS-101, e aquele loop não foi refeito. Esta demo roda no código atual (com o AIOPS-101), mas é uma execução só, de demonstração, não uma medição.

## Desvios
- **Imagem do serviço de brinquedo:** roda na `hybrid-rag-service-api:latest` (Python 3.11), porque a `python:3.12-slim` não existe mais no host Docker. Desvio aprovado pelo coordenador em 13/12 07:23. O agente usa a mesma imagem, como no 108–113.
- **1ª tentativa falhou** antes de qualquer alerta: o tar do macOS levava atributos estendidos ao `docker cp`. A limpeza funcionou. A gravação dessa tentativa foi apagada e o script foi corrigido em `c5bedda`.

## Gravação
- [`gravacao/terminal.log`](gravacao/terminal.log): saída do terminal, filtrada.
- [`gravacao/eventos.txt`](gravacao/eventos.txt): eventos com horário.
- [`gravacao/agent-server.log`](gravacao/agent-server.log): log do agente.
- [`gravacao/rascunhos/`](gravacao/rascunhos/): rascunho de card.
- [`gravacao/loki-export/r1.jsonl`](gravacao/loki-export/r1.jsonl): export bruto do Loki.
- [`gravacao/meta.txt`](gravacao/meta.txt): SHA, IDs das imagens, versões dos pacotes e SHA-256 do serviço de brinquedo.

Limpeza no fim: 0 containers `aiopsvit-*`, rede removida, nenhum túnel, vaga liberada e checagem de vazamento limpa (`terminal.log`).
