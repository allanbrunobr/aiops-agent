# AIOps Agent

[English](README.md) · **Português**

[![CI](https://github.com/allanbrunobr/aiops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/allanbrunobr/aiops-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Rust](https://img.shields.io/badge/rust-PyO3%20(opcional)-orange)
![Status](https://img.shields.io/badge/status-proof--of--concept-yellow)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Prova de conceito de resposta a incidentes** que combina LLM, RAG e uma máquina de estados multiagente para diagnosticar e propor mitigações a partir de dados de observabilidade (logs, métricas e traces).

O pipeline cobre o ciclo completo de um incidente: sanitização da telemetria, pré-processamento, compressão de contexto, busca semântica em incidentes históricos, diagnóstico ReAct, proposta de mitigação, verificação de segurança e geração de postmortem.

A implementação é fundamentada em sete artigos acadêmicos de AIOps (2024–2025). Consulte [Referências acadêmicas](#referências-acadêmicas).

![Como o AIOps Agent funciona: o agente prevê o incidente, avisa no canal, roda o diagnóstico, propõe a correção e aguarda aprovação humana](docs/screenshots/how-it-works.gif)

<sub>Visão geral animada, ilustrativa, montada a partir de saídas reais do projeto. Abaixo, o dashboard de demonstração real.</sub>

![Dashboard de demonstração: incidente de esgotamento do pool de conexões, da operação normal até o alerta, em velocidade acelerada](docs/screenshots/demo.gif)

<sub>Dashboard de demonstração (`python interfaces/demo/server.py`) em velocidade acelerada: score de risco, previsão de deriva da latência e logs enquanto o incidente evolui.</sub>

## Recursos em ação

Saída real de terminal de recursos recentes, gravada por [`scripts/record_feature_gifs.py`](scripts/record_feature_gifs.py) (reproduzível: `.venv/bin/python scripts/record_feature_gifs.py`; precisa do [`agg`](https://github.com/asciinema/agg)). Saídas longas são trechos; `[... omitted ...]` marca cada corte.

![Monitor contínuo: ticks com score, ETA e saturação até a primeira escalada](docs/screenshots/continuous-monitor.gif)

<sub>**Monitor contínuo** (`python main.py --monitor --source csv://… --no-llm`): ticks sem tokens (score, ETA, saturação) até a primeira escalada. A proposta é simulada e exige aprovação humana (exit 3).</sub>

![Correlação multimétrica: score de risco com e sem o sinal de Spearman](docs/screenshots/multimetric-correlation.gif)

<sub>**Correlação multimétrica** (MM1, opt-in via `monitor.correlation_enabled`): score com o recurso desligado e ligado, mais a força de Spearman das métricas que sobem juntas. Executado direto pelo `ContinuousMonitor` com o perfil padrão; a CLI `--monitor` ainda não expõe essa flag.</sub>

![Diagnóstico V1: causa raiz, verificação de segurança e postmortem](docs/screenshots/v1-diagnosis.gif)

<sub>**Diagnóstico V1** (`python main.py --no-llm --no-rag --output-format json`): causa raiz, veredito de segurança (precisa de revisão) e postmortem, sem LLM.</sub>

![Feedback humano: aprovar ou rejeitar uma mitigação muda o score da habilidade](docs/screenshots/feedback-loop.gif)

<sub>**Feedback humano** (`--feedback-skill … --feedback-decision approved|rejected`): a decisão do revisor move o score de utilidade da habilidade (executado contra uma cópia do banco de memória).</sub>

> A documentação está em inglês. Comentários de código, docstrings e o modo narrativo da demo (`/demo/story`) estão em português.

---

## Sumário

- [Principais recursos](#principais-recursos)
- [Loop de alerta: resultados medidos](#loop-de-alerta-resultados-medidos)
- [Arquitetura](#arquitetura)
- [Início rápido](#início-rápido)
- [Uso da CLI](#uso-da-cli)
- [Vigia Barato — monitoramento contínuo](#vigia-barato--monitoramento-contínuo)
- [Dashboard de demonstração](#dashboard-de-demonstração)
- [Notificações no Slack](#notificações-no-slack)
- [Configuração](#configuração)
- [Integrações](#integrações)
- [Extensão Rust (opcional)](#extensão-rust-opcional)
- [Testes e CI](#testes-e-ci)
- [Ambiente local com Docker](#ambiente-local-com-docker)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Referências acadêmicas](#referências-acadêmicas)
- [Limitações conhecidas](#limitações-conhecidas)
- [Documentação adicional](#documentação-adicional)
- [Licença](#licença)

---

## Principais recursos

- **Orquestração por máquina de estados** (`IDLE → DETECTING → DIAGNOSING → MITIGATING → VERIFYING → RESOLVED`), com rollback.
- **Diagnóstico ReAct com Claude**: o agente consulta logs, métricas, traces e a base de conhecimento de forma iterativa.
- **Modo heurístico** (`--no-llm`): executa o pipeline completo sem chamadas ao LLM e sem custo.
- **Pré-processamento de telemetria**: Drain3 para logs, detecção 3-sigma para métricas e filtragem p95 para traces.
- **Compressão de contexto** por prioridade, dentro de um orçamento de tokens.
- **RAG** com FAISS e `sentence-transformers` (`all-MiniLM-L6-v2`, 384 dimensões) sobre incidentes históricos.
- **Camadas de segurança**: sanitização contra payloads adversariais, cálculo de *blast radius*, checagem de versão/CVE e *Transactional No-Regression* (TNR). A verificação TNR é **simulada** neste protótipo — nenhuma ação é executada em infraestrutura real (ver `SECURITY.md`): o snapshot pré-ação é derivado da telemetria do incidente, o pós-ação é uma projeção determinística declarada do efeito da ação, e relatórios/eventos de auditoria carregam `verification_mode: "simulated"` para que simulação nunca seja apresentada como validação real.
- **Detecção preditiva**: score de risco e ETA de degradação antes do incidente.
- **Interfaces**: CLI, dashboard web em tempo real (WebSocket), servidor MCP (stdio/SSE), API A2A e normalizadores de webhook (Grafana, PagerDuty, Databricks).
- **Estado terminal honesto**: `RESOLVED` com `success=true` só quando o TNR foi *medido* ou a ação é somente leitura e aprovada automaticamente pela política; caso contrário, a execução termina em `AWAITING_APPROVAL` com exit `3` (ver [Estado terminal](#estado-terminal-resolved-vs-awaiting_approval)).
- **Feedback humano**: o veredito aprovado/rejeitado de um operador sobre uma mitigação volta para o ranking das habilidades (ver [Feedback humano sobre mitigações](#feedback-humano-sobre-mitigações)).
- **Autotelemetria do agente**: chamadas ao LLM, tokens, latência e escaladas são contados pelo próprio agente (ver [Autotelemetria do agente](#autotelemetria-do-agente)).
- **Notificações** progressivas no Slack (Block Kit) e criação opcional de issues no Jira.
- **Aceleração opcional em Rust** (PyO3) para os estágios críticos, com fallback automático para Python.

---

## Loop de alerta: resultados medidos

O que o agente faz hoje neste loop: uma regra de alerta do Grafana dispara → webhook (`infra/run_webhook_server.py`) → quando o alerta traz o label `aiops_telemetry=loki`, o agente busca as linhas de log reais no Loki ([`interfaces/http/webhook/loki_telemetry.py`](interfaces/http/webhook/loki_telemetry.py)) → pipeline Blueprint no modo `--no-llm`, em que o diagnóstico vem de uma heurística por palavras-chave (`agents/diagnoser.py`) → rascunho local de card em markdown quando `AIOPS_DRAFT_DIR` está definido ([`interfaces/http/webhook/card_draft.py`](interfaces/http/webhook/card_draft.py)). O Slack rodou em dry-run e o Jira não foi chamado. Todas as rodadas usaram serviços de brinquedo com bugs reais, num host Docker local.

| Card | O que mediu | Resultado | Fonte |
|---|---|---|---|
| AIOPS-108 | 3 bugs reais em famílias que a heurística já conhecia (pool de conexões, memória, schema), com logs de um Loki local | **3/3**. Prova o caminho de ponta a ponta, não a cobertura. | [`teste-loop/aiops-108/RESULTADO.md`](teste-loop/aiops-108/RESULTADO.md) |
| AIOPS-109 | 3 bugs fora das famílias conhecidas (deadlock, retry storm, fd leak) | **0/3** | [`teste-loop/aiops-109/RESULTADO.md`](teste-loop/aiops-109/RESULTADO.md) |
| AIOPS-110 | A heurística ganhou regras para essas 3 famílias, com os casos do 109 como treino | Só testes de regressão; não é medição | [`teste-loop/aiops-110/PLANO.md`](teste-loop/aiops-110/PLANO.md) |
| AIOPS-111 | Tentativa de medir com bugs "inéditos" | **0/1 em generalização**. O r1 e o r2 repetiam a redação dos testes do 110 e contam como regressão; só o r3 era inédito, e errou. | [`teste-loop/aiops-111/RESULTADO.md`](teste-loop/aiops-111/RESULTADO.md) (errata) |
| AIOPS-113 | Bugs escritos por um autor isolado, que nunca leu a heurística | **1/3 no total, 0/2 nos bugs de redação inédita nas palavras-chave**. O único acerto veio da mensagem padrão do SO (`[Errno 24] Too many open files`). | [`teste-loop/aiops-113/RESULTADO.md`](teste-loop/aiops-113/RESULTADO.md) |

**Lição:** a heurística `--no-llm` só reconhece o que já viu. Serve para triagem (serviço afetado, regressão de casos conhecidos), não para diagnosticar um tipo novo de falha. Desde o AIOPS-110, quando erra, devolve confiança `low` e causa genérica (no AIOPS-109, o r1 errou com `medium`). Resumo: [`docs/loop-alerta-aprendizados-108-113.md`](docs/loop-alerta-aprendizados-108-113.md).

Estes números foram medidos antes do AIOPS-101 (o diagnoser, o sanitizer e a leitura do Loki mudaram depois), e o loop não foi refeito.

**Método:**
- O plano e as causas esperadas (e, a partir do AIOPS-109, a previsão) foram commitados antes do primeiro disparo (ver o `PLANO.md` de cada card; no AIOPS-113, [`teste-loop/aiops-113/autor/PLANO.md`](teste-loop/aiops-113/autor/PLANO.md) e [`teste-loop/aiops-113/PREVISAO.md`](teste-loop/aiops-113/PREVISAO.md)).
- No AIOPS-113 os bugs vieram de um autor isolado; os arquivos dele foram registrados com SHA-256 e conferidos por grep contra os testes anteriores antes da rodada.
- Os exports brutos do Loki estão versionados (`teste-loop/aiops-111/loki-export/`, `teste-loop/aiops-113/loki-export/`).
- Regra de parada: abaixo de 2/3, parar depois da última rodada e não mexer na heurística durante a medição.

**Segurança (AIOPS-101, plano em [`teste-loop/aiops-101/PLANO.md`](teste-loop/aiops-101/PLANO.md)):**
- Texto de alerta, linhas de log e respostas de API/ferramentas são tratados como dados não confiáveis. Nos prompts do LLM, entram dentro de blocos `<untrusted_data>`, com uma regra de sistema e marcadores neutralizados ([`core/untrusted.py`](core/untrusted.py)).
- Os campos de alerta e de log são escapados no rascunho de card, no Slack e no Jira; no Loki, o label do stream prevalece sobre um campo `service` escrito no corpo do log.
- O nome do serviço não escolhe a ação do mitigator: a heurística define uma família de falha e o mitigator a mapeia por uma tabela fixa ([`tests/test_mitigator_fault_family.py`](tests/test_mitigator_fault_family.py)).

**Limites destes números:** prova de conceito; as ações são propostas, nunca executadas; o modo LLM não foi medido neste loop; serviços de brinquedo num host Docker local, não produção.

---

## Arquitetura

### Fluxo do pipeline

```
 Alerta / dados de observabilidade (simulados ou Databricks)
        │
        ▼
 TelemetrySanitizer ─── bloqueia payloads adversariais (reward hacking)
        │
        ▼
 Aggregator ─────────── Drain3 (logs) · 3-sigma (métricas) · p95 (traces)
        │
        ▼
 ContextCompressor ──── compressão por prioridade dentro do orçamento de tokens
        │
        ▼
 RAG Retriever ──────── FAISS + sentence-transformers (384d)
        │
        ▼
 Orchestrator (máquina de estados)
   IDLE → DETECTING → DIAGNOSING → MITIGATING → VERIFYING → RESOLVED
        ├─ Diagnoser ──────── loop ReAct com Claude (logs, métricas, traces, busca)
        ├─ PreValidator ───── blast radius e score de risco
        ├─ VersionValidator ─ checagem de versão e CVE
        └─ TNR ────────────── rollback se a saúde do serviço piorar
        │
        ▼
 Postmortem (Markdown/JSON) · Slack · Jira
```

O projeto tem um único motor de execução, o Blueprint Engine (V1): grafo tipado em `blueprint/`, montado por `app/builders.py`. `python main.py` o executa por padrão. O motor sequencial V0 foi aposentado no F5-4; `--pipeline-v1` continua aceita como no-op deprecated.

### Camadas

O código segue uma arquitetura em camadas (portas e adaptadores). As decisões estão registradas em [`docs/adr/`](docs/adr/).

| Camada | Diretório | Responsabilidade |
|--------|-----------|------------------|
| Domínio | `domain/` | Entidades imutáveis (`IncidentState`, `NormalizedAlert`, `MitigationAction`) sem dependências externas |
| Aplicação | `application/ports/` | Portas (`LLMClient`, `IncidentStore`, `CredentialProvider`, `Reporter`) |
| Adaptadores | `adapters/` | Implementações das portas (Anthropic, armazenamento em memória, credenciais via env, reporters) |
| Interfaces | `interfaces/` | Pontos de entrada: HTTP, MCP e demo |
| Composição | `app/builders.py` | Raiz de composição: monta e conecta as dependências |

---

## Início rápido

### Pré-requisitos

- Python 3.12 ou superior
- (Opcional) `ANTHROPIC_API_KEY` para o modo LLM
- (Opcional) Toolchain Rust estável para compilar a extensão nativa

### Instalação

```bash
git clone https://github.com/allanbrunobr/aiops-agent.git
cd aiops-agent

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

O `requirements.txt` inclui PyTorch, FAISS e `sentence-transformers`. Por isso, a primeira instalação baixa algumas centenas de MB.

### Configuração mínima

```bash
cp .env.example .env.local
# Edite .env.local e defina ANTHROPIC_API_KEY (necessária apenas no modo LLM)
```

### Primeira execução

```bash
# Demo offline após a instalação: sem API nem download de modelo
python main.py --no-llm --no-rag

# Pipeline completo com Claude
python main.py
```

O cenário padrão (`payment-pool-exhaustion`) simula o esgotamento do pool de conexões do `payment-svc` após um deploy defeituoso. O resultado é exibido no terminal com `rich`, e o postmortem é gravado em `output/`.

- Na primeira execução **com RAG habilitado**, o modelo de embeddings (`all-MiniLM-L6-v2`) é baixado do Hugging Face. Use `--no-rag` para pular essa etapa ou para rodar sem internet.
- No cenário padrão, a CLI termina com **código de saída `3`**. Isso é esperado: a mitigação proposta tem risco médio e fica aguardando aprovação humana. Consulte [Códigos de saída](#uso-da-cli).

---

## Uso da CLI

```bash
python main.py [opções]
```

| Opção | Descrição | Padrão |
|-------|-----------|--------|
| `--no-llm` | Modo heurístico, sem chamadas ao Claude | desativado |
| `--no-rag` | Não indexa a base RAG (inicialização mais rápida) | desativado |
| `--rebuild-rag` | Reconstrói o índice RAG e ignora o cache | desativado |
| `--compact` | Saída compacta no terminal | desativado |
| `--scenario NAME` | `payment-pool-exhaustion`, `memory-leak` ou `unknown-fault` | `payment-pool-exhaustion` |
| `--data-source SOURCE` | `simulated` ou `databricks` | `simulated` |
| `--pipeline-v1` | **No-op deprecated**: o Blueprint Engine (V1) é o único pipeline | — |
| `--config FILE` | Arquivo YAML com limiares de análise | `config/defaults.yaml` |
| `--output-dir DIR` | Diretório dos postmortems | `output/` |
| `--output-format FORMAT` | `markdown`, `json` ou `both` | `markdown` |
| `--tracker TRACKER` | Cria issue após o diagnóstico (`jira` ou `none`) | sem tracker |

> `--data-source databricks` não pode ser combinado com `--scenario`.

**Códigos de saída**

| Código | Significado |
|--------|-------------|
| `0` | Pipeline concluído sem regressão e sem ação aguardando aprovação. Sem medição de saúde pós-ação, o TNR fica `not_verified`, não sucesso |
| `1` | Argumento inválido, ou erro irrecuperável em algum estágio |
| `2` | TNR `regression`, `rollback_complete` ou `error` (saúde pós-ação pior, rollback feito ou medição não confiável) |
| `3` | Ação aguardando aprovação humana: bloqueada/`NEEDS_REVIEW` pela camada de segurança, ou proposta mas não verificada |

Precedência: **2 > 3 > 0** (regressão vence aprovação). Matriz completa: [`docs/exit-codes.md`](docs/exit-codes.md).

### Estado terminal: `RESOLVED` vs `AWAITING_APPROVAL`

O estado final da execução é classificado por uma função pura (`domain/terminal_state.py::classify_terminal`, rótulos em `interfaces/cli/exit_codes.py`):

| Estado | `success` | Quando |
|--------|-----------|--------|
| `RESOLVED` | `true` | O TNR foi **medido** (`verification_mode` `real`/`measured`) e teve sucesso; ou a ação proposta é somente leitura e aprovada automaticamente pela política (`APPROVED`: sem aprovação humana exigida + risco LOW + allowlist); ou nenhuma ação foi proposta |
| `AWAITING_APPROVAL` | `false` | Uma ação foi proposta mas não verificada por medição (`not_verified`, ou TNR `simulated`), ou o veredito de segurança é `NEEDS_REVIEW` → exit `3` |
| `FAILED` | `false` | TNR `regression`, `rollback_complete` ou `error` → exit `2` |

Nunca há `RESOLVED` + `success=true` com TNR não verificado e ação pendente. Como o TNR é simulado neste protótipo, o cenário padrão termina em `AWAITING_APPROVAL` com exit `3` — esse é o resultado honesto, não uma falha da execução. Matriz e justificativa: [`docs/exit-codes.md`](docs/exit-codes.md).

### Feedback humano sobre mitigações

Um operador pode registrar se uma mitigação (uma habilidade) foi útil. O veredito (`approved`/`rejected`) é gravado numa tabela `mitigation_feedback` e entra no score dessa habilidade (`rag/memory.py::record_mitigation_feedback`, EMA com α=0.3), de modo que influencia o ranking ao longo do tempo.

```bash
python main.py --feedback-skill seed-connection-pool \
               --feedback-incident INC-123 \
               --feedback-decision rejected \
               --reviewer alice --reason "did not help"   # --reviewer tem padrão 'operator'; --reason é opcional
```

As três flags `--feedback-*` andam juntas (senão, exit `1`). Esse modo não executa o pipeline; imprime o novo score e sai com `0` (habilidade desconhecida: exit `1`). **Escopo honesto:** o feedback é um sinal de *utilidade percebida*. Ele não substitui o TNR medido, um único veredito desloca um score sem fixá-lo, e `--reason` é só texto de auditoria (não validado). Detalhes: [`docs/human-feedback-loop.md`](docs/human-feedback-loop.md).

---

## Vigia Barato — monitoramento contínuo

Modo `--monitor`: uma camada **barata** (zero token, sem LLM) vigia séries de métricas tick a tick (EWMA + tendência + ETA até saturação). Só quando prevê saturação ela **escala** para a camada **profunda** (diagnóstico V1, o mesmo Blueprint Engine). Guia completo: [`docs/continuous-monitor.md`](docs/continuous-monitor.md).

```bash
# Replay de um CSV (relógio simulado, sem espera real); 5 ticks
python main.py --monitor --source csv://path/to/metrics.csv --ticks 5 --no-llm

# Prometheus (relógio e sleep reais; roda até Ctrl+C se não houver --ticks)
python main.py --monitor --source prometheus://localhost:9090 --interval 60 --no-llm

# Demo ponta a ponta sobre o cenário HPA (gera o CSV em diretório temporário)
python scripts/run_continuous_demo.py
```

| Flag | Descrição | Padrão |
|------|-----------|--------|
| `--monitor` | Ativa o modo (exclusivo: não combina com `--scenario`, `--data-source databricks`, `--tracker`) | off |
| `--source URL` | Obrigatória: `csv://<arquivo>` ou `prometheus://<url>` | — |
| `--interval SEGUNDOS` | Intervalo entre ticks (> 0) | `60` |
| `--ticks N` | Roda N ticks e sai | sem limite |
| `--monitor-service NOME` | Serviço informado na escalada | `hpa-demo` |

**Exit codes do `--monitor`:** `0` sem escalada · `1` argumentos/fonte inválidos ou falha · `3` houve escalada (aprovação humana obrigatória).

**Governança da escalada (EG1).** A deduplicação "um incidente aberto → um diagnóstico" do `EscalationHook` pode ser **persistida entre restarts**, mas é *opt-in*: só com `state_path` (`EscalationHook(..., state_path=...)`); sem ele tudo segue em memória. Não há flag de CLI para isso. O monitor expõe ainda um *self-health* (`ContinuousMonitor.health`: ticks processados, escaladas, última escalada, estado da fonte `OK`/`FAIL` e falhas consecutivas), registrado em log. É governança do próprio vigia, não alta disponibilidade. Código: `pipeline/continuous_monitor.py`.

**Checagem com carga observada (AL1).** O backtest sintético é circular (calibrado e medido no mesmo gerador). Para *esta* checagem a circularidade foi quebrada: `scripts/observed_workload.py` sobe um subprocesso "leaker" com teto (≤ 250 MB, ≤ 90 s), mede a RSS **real** dele via `ps -o rss=` (número do SO, não da nossa fórmula) e reproduz o CSV no `ContinuousMonitor`.

```bash
python -m scripts.observed_workload --output-dir /tmp/obs
```

**Rótulo honesto:** é um *experimento controlado observado* — 1 métrica (RSS), 1 rampa, 1 máquina de dev — e **não** é recall/precision de produção nem valida o monitor em carga real de serviços. Lead times observados nas medições registradas: ≈ 20 s (150 MB em 30 s) e ≈ 53 s (200 MB em 60 s); variam por máquina. Detalhes e limites: [`docs/vigia-barato-backtest.md`](docs/vigia-barato-backtest.md#checagem-independente-carga-observada).

**Escopo honesto.** É uma prova de conceito: os dados são simulados, o fluxo é fail-closed, o monitor **nunca executa infraestrutura** — só propõe (verificação TNR sempre `simulated`) e toda ação exige aprovação humana. Não há alegação de operação em produção 24/7. Recall/precision/lead time medidos estão em [`docs/vigia-barato-backtest.md`](docs/vigia-barato-backtest.md), com os limites (ex.: o HPA não é detectado em todas as seeds).

---

## Dashboard de demonstração

Dashboard web com simulação de incidentes em tempo real. Backend (FastAPI + WebSocket) e frontend estático são servidos pelo mesmo processo.

```bash
source .venv/bin/activate
python interfaces/demo/server.py            # porta padrão: 47891
python interfaces/demo/server.py --port 8080
```

Acesse em **http://localhost:47891/demo/**.

> Use o interpretador do virtualenv (`.venv/bin/python`). Se o Python do sistema for usado, dependências como `structlog` podem faltar. Nesse caso, o log exibe `SlackNotifier init falhou` e o pipeline da demo pode ficar incompleto.

**Padrões de segurança:** a demo escuta em `127.0.0.1`. Os endpoints de mutação
(`start`/`stop`/`reset`/`compare`/`speed`) ficam abertos no modo dev; defina
`AIOPS_DEMO_TOKEN` para exigir o header `X-Demo-Token` neles (recomendado
antes de expor o servidor além do localhost). As notificações Slack são
**dry-run por padrão** — o envio real exige `SLACK_BOT_TOKEN` e o opt-in
explícito `AIOPS_DEMO_SLACK_REAL=1`. O servidor de webhook segue o mesmo
padrão de opt-in via `AIOPS_WEBHOOK_SLACK_REAL=1`.

### Cenários

| Cenário | Duração simulada | Comportamento |
|---------|------------------|---------------|
| Payment Pool Exhaustion | 32 min | `connection_pool_active` sobe de 5% a 86% em curva logística |
| Pool Exhaustion + Recovery | 40 min | Esgotamento do pool; no minuto 25 o time de Ops aumenta `max_connections` e o sistema se recupera |
| JVM Memory Leak | 60 min | `memory_used_mb` cresce linearmente de 2048 MB a 7987 MB |
| Unknown Fault Mode | 40 min | Templates de log inéditos surgem no minuto 5; a latência dispara no minuto 10 |

Cada tick de logs, métricas e traces é transmitido via WebSocket. Quando o score de risco ultrapassa o limiar, o agente executa o diagnóstico e propõe a correção.

### Modo narrativo (`/demo/story`)

Página voltada a apresentações. Ela consome o mesmo WebSocket e sobrepõe uma narrativa em português a cada fase (`PLAYING → DEGRADING → WARNING → ALERT → INCIDENT → RESOLVED`), com mensagem Slack simulada, impacto financeiro projetado e linha do tempo animada.

```
http://localhost:47891/demo/story?scenario=payment-pool-exhaustion
http://localhost:47891/demo/story?scenario=payment-pool-recovery
```

Apenas esses dois cenários têm narrativa. Os demais exibem somente os painéis técnicos. O conteúdo narrativo está disponível em `GET /demo/api/narrative/{scenario}`.

### Janela nativa (macOS, opcional)

```bash
.venv/bin/pip install pywebview
.venv/bin/python interfaces/demo/desktop_app.py
```

O launcher inicia o servidor em um subprocesso, aguarda `/demo/` responder e abre uma janela WebKit. O servidor é encerrado quando a janela é fechada.

### Recursos opcionais da demo

- **Diagnóstico via LLM**: defina `ANTHROPIC_API_KEY` em `.env.local`. Sem a chave, a demo usa heurísticas.
- **Notificações Slack**: defina `SLACK_BOT_TOKEN` e `SLACK_CHANNEL`. A demo publica os eventos `prediction.warning`, `prediction.critical`, `diagnosis.completed` e `incident.resolved`.

---

## Notificações no Slack

O `SlackNotifier` publica o incidente no canal assim que o pipeline começa, acompanha o progresso de cada etapa e, ao final, publica o diagnóstico. O diagnóstico traz causa raiz, evidências, confiança, nível de risco, *blast radius* e a correção proposta. As capturas abaixo vêm de um workspace de teste.

<img src="docs/screenshots/slack-connection-pool.png" alt="Mensagens do AIOps Agent Bot no canal #aiops-alerts: abertura do incidente e diagnóstico completo de esgotamento do pool de conexões" width="760">

<details>
<summary>Outros diagnósticos (certificado TLS expirado, vazamento de memória, RBAC)</summary>

<br>

<img src="docs/screenshots/slack-circuit-breaker.png" alt="Diagnóstico: certificado mTLS expirado abre o circuit breaker do payment-gateway" width="760">

<img src="docs/screenshots/slack-oom-tls.png" alt="Diagnósticos: vazamento de memória com OOMKilled e certificado TLS expirado" width="760">

<img src="docs/screenshots/slack-rbac-403.png" alt="Diagnóstico: mapeamento RBAC incorreto causa HTTP 403 em operações de escrita" width="760">

</details>

Para configurar um Slack App real, consulte [`infra/SLACK-SETUP.md`](infra/SLACK-SETUP.md). Para testar sem workspace, use o mock descrito em [Ambiente local com Docker](#ambiente-local-com-docker).

---

## Configuração

### Variáveis de ambiente

A CLI, a demo e o servidor de webhook local carregam `.env.local` e depois `.env` da raiz do repositório (`config/env.py`). Variáveis já definidas no processo prevalecem, e `.env.local` prevalece sobre `.env`. Copie [`.env.example`](.env.example). O segredo HMAC do OAuth, quando definido, é `AIOPS_MCP__OAUTH__JWT_SECRET` e precisa ter pelo menos 32 bytes.

Autenticação do MCP e do A2A (`mcp.auth_method` em `config/defaults.yaml`):

- `oauth21`: Bearer JWT emitido pelo servidor de autorização embutido via fluxo authorization-code com PKCE — `POST /auth/authorize` (client id, scopes, `code_challenge`, `audience`) devolve um code de uso único; `POST /auth/token` (code + `code_verifier`) devolve o token. Os tokens carregam `iss` e `aud` igual a `mcp` ou `a2a`; a outra superfície os rejeita. Assinatura HS256, ou RS256 quando `private_key_path`/`public_key_path` estão configurados (o endpoint JWKS publica a chave em uso).
- `header` (padrão): `X-Client-Id` **e** `X-Client-Secret` são obrigatórios e comparados em tempo constante. Os clientes de fábrica têm `secret` vazio, então nada autentica até você definir um (YAML ou `AIOPS_MCP__OAUTH__ALLOWED_CLIENTS`).
- `federated`: Bearer JWT dos emissores OIDC listados em `trusted_issuers`; `kid` desconhecido é rejeitado após um único refresh do JWKS.

No transporte SSE, `POST /mcp/messages` só aceita mensagens do principal que abriu a sessão; outro cliente autenticado recebe `404`, como se a sessão não existisse.

Compile a extensão Rust opcional com o mesmo interpretador usado para rodar os testes:

```bash
maturin build --release --interpreter .venv/bin/python --manifest-path rust/Cargo.toml
```

`tests/rust` é pulado quando `_aiops_rust` não está instalado. O `uv.lock` registra as dependências resolvidas; use `uv sync --frozen` para reproduzi-las.

| Variável | Uso | Obrigatória |
|----------|-----|-------------|
| `ANTHROPIC_API_KEY` | Diagnóstico via Claude | Apenas no modo LLM |
| `AIOPS_LLM_MODEL` | Modelo Claude (padrão: `claude-sonnet-4-20250514`) | Não |
| `SLACK_BOT_TOKEN` / `SLACK_CHANNEL` | Notificações Slack | Não |
| `SLACK_API_BASE_URL` | URL alternativa da API do Slack (por exemplo, o mock de `infra/`) | Não |
| `GRAFANA_WEBHOOK_TOKEN` | Autenticação do webhook Grafana | Não |
| `DATABRICKS_HOST` / `DATABRICKS_TOKEN` / `DATABRICKS_WAREHOUSE_ID` | `--data-source databricks` | Apenas com Databricks |
| `JIRA_URL` / `JIRA_EMAIL` / `JIRA_API_TOKEN` / `JIRA_PROJECT_KEY` | `--tracker jira` | Apenas com Jira |

> Nunca versione arquivos `.env*` com credenciais reais. O `.gitignore` já exclui esses arquivos.

### Arquivos de configuração

- [`config/defaults.yaml`](config/defaults.yaml): limiares de análise, Blueprint Engine, webhook, Slack e MCP. Valores podem ser sobrescritos por variáveis de ambiente no formato `AIOPS_<SECAO>__<CAMPO>` (prefixo `AIOPS_`, aninhamento com `__`; por exemplo, `AIOPS_MCP__OAUTH__JWT_SECRET`).
- Bloco `rag` em `config/defaults.yaml`: reranker por sinais de domínio (`reranker_enabled`, Tier 1), cross-encoder opcional (`cross_encoder_enabled`, baixa um modelo Hugging Face), retriever Chain-of-Thought (`cot_enabled`) e o `service_criticality_map` por serviço consumido pelo reranker.

---

## Integrações

| Integração | Local | Observações |
|------------|-------|-------------|
| Slack | `interfaces/http/notifications/slack.py` | Block Kit progressivo, retry exponencial e fallback local em `output/`. Guia: [`infra/SLACK-SETUP.md`](infra/SLACK-SETUP.md) |
| Jira | `tools/jira_tracker.py` | Ativada com `--tracker jira` |
| Databricks | `tools/databricks_connector.py` | Fonte de dados real via `--data-source databricks` |
| MCP | `interfaces/mcp/` | Ferramentas `diagnose_incident`, `validate_action` e `search_incidents`. Transportes stdio e SSE, com rate limiting, OAuth 2.1 (PKCE) e vínculo de sessão |
| A2A | `interfaces/http/routes/a2a.py` | API agent-to-agent montada pela aplicação HTTP |
| Webhooks | `interfaces/http/webhook/` | Normalizadores para Grafana, PagerDuty e Databricks, com deduplicação |

Servidor MCP via stdio (Claude Desktop e uso local):

```bash
python -m interfaces.mcp.server
```

App HTTP (health, A2A, servidor OAuth e, com `mcp.enabled: true` e `transport: sse`, o MCP via SSE), em `127.0.0.1:47893` por padrão:

```bash
python -m interfaces.http                      # --host, --port, --config
```

O A2A exige Bearer JWT, e o servidor OAuth só é montado com chave de assinatura configurada (veja o [`SECURITY.md`](SECURITY.md)). O MCP via SSE vem desligado; quando ligado, o `auth_method` padrão é `header`. As rotas de conhecimento exigem o escopo `aiops:knowledge`, e as de administração e as métricas do agente, `aiops:admin`. As rotas de accuracy e histórico de pipelines não são montadas.

### Autotelemetria do agente

O `AgentTelemetry` (`core/agent_telemetry.py`) conta a atividade do próprio agente: chamadas ao LLM, tokens de entrada/saída, latência (p50/p90/p99) e escaladas. O app HTTP compartilha um único coletor com os pipelines de diagnóstico do A2A e do MCP. `GET /metrics` retorna texto Prometheus; `GET /api/v1/metrics/agent` retorna JSON. Os dois exigem um bearer JWT com `aiops:admin`.

> **Escopo honesto:** são contadores em memória de um processo (zerados ao reiniciar), úteis para ver quanto o agente custa — não um backend de monitoramento. Execuções da CLI, workers de webhook separados e escaladas do monitor em outros processos não entram nesses contadores. A contagem de tokens depende de a resposta trazer `usage`; chamadas sem usage ainda contam em chamadas e latência.

---

## Extensão Rust (opcional)

Os estágios críticos de desempenho (`log_parser`, `metric_filter`, `trace_filter`, `context_compressor`, `telemetry_sanitizer`, `cusum_ewma`, `trace_predictor`) têm implementação em Rust exposta via PyO3 como o módulo `_aiops_rust`. Sem a extensão, o pipeline usa automaticamente as implementações em Python.

```bash
scripts/build_rust.sh            # build de desenvolvimento no .venv
scripts/build_rust.sh --release  # build otimizado (necessário para benchmarks)
cargo test --manifest-path rust/Cargo.toml
```

---

## Testes e CI

As ferramentas de teste não fazem parte das dependências de runtime. Na raiz do repositório:

```bash
uv sync --frozen --no-install-project --group test
source .venv/bin/activate
python -m pytest tests/                                # suíte completa
python -m pytest tests/ -m unit                        # unitários (sem ML, sem API)
python -m pytest tests/ -m "integration or snapshot"   # integração e snapshot
```

Marcadores disponíveis: `unit`, `integration`, `snapshot` e `slow`, definidos em `pyproject.toml`.

Os testes em `tests/rust/` exigem a [extensão Rust](#extensão-rust-opcional) compilada. Sem ela, rode `python -m pytest tests/ --ignore=tests/rust`. O benchmark de desempenho só passa com o build `--release`.

O workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) verifica lint e tipos, testes unitários, integração e snapshots, RAG real e a extensão Rust (formatação, Clippy, testes e paridade com Python). O job de segurança verifica dependências com pip-audit e cargo audit e analisa o Python com Bandit. O job de RAG real baixa e armazena os modelos de embeddings em cache; não precisa de chave de LLM.

Para reproduzir o CI localmente:

```bash
scripts/ci-local.sh              # todos os jobs
scripts/ci-local.sh unit         # apenas um job: unit | integration | rust
```

---

## Ambiente local com Docker

O diretório [`infra/`](infra/) sobe um ambiente de ponta a ponta para testar o recebimento de alertas: um exportador simula as métricas do `payment-svc`, o Prometheus as coleta, o Grafana avalia as regras de alerta e envia um webhook ao AIOps Agent. Um mock da API do Slack está incluído.

```bash
docker compose -f infra/docker-compose.yaml up -d --build   # Prometheus, Grafana, exporter e Slack mock
GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local python infra/run_webhook_server.py   # porta 47890
bash infra/test-webhook.sh                                  # envia um alerta Grafana simulado
```

| Serviço | Endereço |
|---------|----------|
| Grafana | http://localhost:3001 (`admin` / `aiops123`) |
| Prometheus | http://localhost:9090 |
| Metrics exporter | http://localhost:9101/metrics |
| Slack mock | http://localhost:47892/_mock/messages |
| Webhook server | http://localhost:47890/health |

Para enviar as notificações ao mock em vez do Slack real, defina `SLACK_API_BASE_URL=http://localhost:47892/api/` e `SLACK_BOT_TOKEN=xoxb-mock-token`. O passo a passo completo está em [`infra/README.md`](infra/README.md).

---

## Estrutura do repositório

```
aiops-agent/
├── main.py              # CLI e orquestração do pipeline
├── agents/              # Orchestrator, Diagnoser, Detector, Mitigator, skill router/evolver, cliente A2A
├── pipeline/            # Sanitizer, parsers, filtros, aggregator, compressor, preditores e risk scoring
├── rag/                 # Indexação FAISS, retrievers, reranker, expansão de consulta e memória
├── safety/              # PreValidator, TNR, VersionValidator e auditoria
├── blueprint/           # Blueprint Engine (pipeline como grafo tipado)
├── domain/              # Entidades de domínio imutáveis
├── application/ports/   # Portas da camada de aplicação
├── adapters/            # Implementações das portas (LLM, persistência, credenciais, reporters)
├── app/                 # Raiz de composição
├── interfaces/
│   ├── demo/            # Dashboard web (FastAPI + WebSocket) e modo narrativo
│   ├── http/            # App FastAPI: health, webhooks, notificações, A2A, admin
│   └── mcp/             # Servidor MCP (stdio/SSE) e rate limiter
├── auth/                # OAuth 2.1, PKCE, validação JWT/OIDC
├── core/                # Logging, ciclo de vida e protocolos compartilhados
├── config/              # Configuração YAML e loader (pydantic-settings)
├── data/                # Cenários simulados, modelos, base de conhecimento e golden sets
├── tools/               # Conectores (Databricks, Jira, Slack, FAISS)
├── validation/          # Runner e cenários de validação (RAG, knowledge)
├── rust/                # Extensão nativa `_aiops_rust` (PyO3)
├── infra/               # Ambiente Docker (Prometheus, Grafana) para testes locais
├── scripts/             # Build Rust, CI local e gerador de cenários
├── tests/               # Testes unitários, de integração e snapshot
└── docs/                # Arquitetura, ADRs, guias e artigos de referência
```

Para criar um novo cenário de incidente, use `scripts/new_scenario.py` e o modelo em [`docs/contributing/scenario-template.md`](docs/contributing/scenario-template.md).

---

## Referências acadêmicas

| Técnica | Artigo | Aplicação no projeto |
|---------|--------|----------------------|
| Orquestração por máquina de estados com rollback | STRATUS (NeurIPS 2025) | `agents/orchestrator.py`, `safety/tnr.py` |
| Diagnóstico iterativo ReAct com ferramentas | OpsAgent (2025) | `agents/diagnoser.py` |
| Correlação multissinal (logs, métricas, traces) | RCACopilot (Microsoft, 2024) | `pipeline/aggregator.py` |
| Compressão de contexto por prioridade | Acon (2025) | `pipeline/context_compressor.py` |
| Alocação de orçamento de tokens para observabilidade | AOI (2025) | `pipeline/context_compressor.py` |
| RAG assistido por ferramentas para RCA | TAMO (2025) | `rag/` |
| Defesa contra telemetria adversarial (AIOpsShield) | When AIOps Become "AI Oops" (2025) | `pipeline/telemetry_sanitizer.py`, `safety/` |

Os papers são citados pelo título em [`docs/index.md`](docs/index.md). Os PDFs não estão no repositório.

---

## Limitações conhecidas

- **O diagnóstico por webhook roda sem LLM nem RAG.** Por padrão, o `PipelineRunner` usa telemetria simulada (amostra fixa de logs, métricas e traces); só os alertas com o label `aiops_telemetry=loki` usam linhas de log reais do Loki. Os metadados vêm do alerta; com telemetria simulada, o diagnóstico não comprova a causa no serviço de origem.
- **A heurística `--no-llm` não diagnostica tipos novos de falha.** 0/3 em famílias desconhecidas (AIOPS-109) e 0/2 em bugs de redação inédita nas palavras-chave (AIOPS-113); ver [Loop de alerta: resultados medidos](#loop-de-alerta-resultados-medidos). O modo LLM não foi medido nesse loop.
- **Estado terminal ≠ correção validada.** Com o TNR simulado, uma ação proposta termina em `AWAITING_APPROVAL` (exit `3`); `RESOLVED` fica reservado para TNR medido ou para ações somente leitura aprovadas automaticamente.
- **Os números de detecção não são números de produção.** O backtest do Vigia é sintético (circular); a checagem com carga observada (AL1) é uma rampa controlada de RSS numa única máquina. Nenhum dos dois é recall/precision em serviços reais, e o monitor não rodou 24/7 em produção.
- A persistência do estado de escalada (EG1) é opt-in, só pela API (sem flag de CLI); a autotelemetria do agente é local ao processo.
- O projeto é uma **prova de conceito**. As ações de mitigação são propostas e validadas, mas não são executadas em infraestrutura real.

---

## Documentação adicional

| Documento | Conteúdo |
|-----------|----------|
| [`docs/index.md`](docs/index.md) | Índice geral da documentação |
| [`docs/architecture.md`](docs/architecture.md) | Decisões de arquitetura, máquina de estados e camadas de segurança |
| [`docs/development-guide.md`](docs/development-guide.md) | Ambiente de desenvolvimento e convenções |
| [`docs/exit-codes.md`](docs/exit-codes.md) | Estado terminal (`RESOLVED`/`AWAITING_APPROVAL`/`FAILED`) e matriz TNR × código de saída |
| [`docs/human-feedback-loop.md`](docs/human-feedback-loop.md) | Feedback humano sobre mitigações (FB1) |
| [`docs/continuous-monitor.md`](docs/continuous-monitor.md) | Guia do Vigia Barato |
| [`docs/vigia-barato-backtest.md`](docs/vigia-barato-backtest.md) | Backtest sintético e checagem independente com carga observada (AL1) |
| [`docs/adr/`](docs/adr/) | Architecture Decision Records |
| [`infra/README.md`](infra/README.md) | Ambiente local com Docker (Grafana, Prometheus, Slack mock) |
| [`infra/SLACK-SETUP.md`](infra/SLACK-SETUP.md) | Configuração de um Slack App real |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Guia de contribuição |

---

## Licença

Distribuído sob a licença MIT. Consulte [`LICENSE`](LICENSE) para mais detalhes.
