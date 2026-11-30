# Prompt — Validação honesta: relabel sintético (B) + carga observada real (AL1)

Repo: /Users/allanbrunom5/Projetos/pessoais/aiops-agent (branch main).
Baseline: origin/main 940cc06. mypy TOTAL strict (produção 121 + tests/scripts 215 Success). unit 2195 passed/7 skip, snapshot 17 passed/1 skip, ruff clean. Todo código novo E testes novos mypy-Success.

## Contexto honesto (NÃO overclaim)
NÃO temos dados de produção reais (Grafana bloqueado AIOPS-88; SRE nunca mandou CSV). O backtest atual (scripts/backtest_continuous.py:43 importa data.hpa_saturation_scenario) valida o preditor CONTRA O MESMO GERADOR que define o comportamento esperado = CIRCULARIDADE (review LOW-3). É um teste de regressão útil, NÃO prova independente de mundo real. README:219 e docs/vigia-barato-backtest.md já dizem "sintético/simulado" e documentam o limite de recall HPA. FALTA: (B) explicitar a circularidade/falta de independência; (AL1) prover UM dado real independente observado.

## Tarefa B — Relabel honesto da circularidade (documentação, zero comportamento)
1. docs/vigia-barato-backtest.md: adicionar seção curta "Independência / circularidade": o backtest replaya o MESMO gerador sintético (data/hpa_saturation_scenario) que injeta o padrão esperado → é teste de REGRESSÃO do preditor contra seu próprio modelo sintético, NÃO validação independente de mundo real. Recall/precision medem coerência interna, não generalização. Apontar AL1 (carga observada) como a checagem independente.
2. scripts/backtest_continuous.py + scripts/backtest_predictive.py docstrings: uma linha "Validação SINTÉTICA (gerador-vs-preditor); não é dado independente de produção."
3. NÃO mudar números/goldens/comportamento. NÃO regen snapshots. Só texto/docstring.
Verificação: unit 2195 + snapshot 17 idênticos; ruff clean; mypy total Success.

## Tarefa AL1 — Carga real OBSERVADA (dado independente do gerador)
Objetivo: gerar dado REAL observado (não sintetizado pela nossa fórmula) e mostrar que o preditor o detecta — quebrando a circularidade PARA ESTA checagem.
1. scripts/observed_workload.py (stdlib-only, SEM psutil — não está instalado):
   - Spawna um subprocesso "leaker" que aloca memória DEVAGAR e de forma LIMITADA (cap ex. 150-250 MB; duração limitada ex. 60-90 s; depois mantém/encerra). Pode ser `sys.executable -c "<script que cresce um bytearray em passos>"`.
   - Amostra a RSS REAL do processo via `subprocess.check_output(["ps","-o","rss=","-p",str(pid)])` (KB) em intervalo regular (ex. 1 s). RSS vem do SO, NÃO da nossa fórmula → independente.
   - Grava CSV `timestamp,service,metric_name,value` (timestamp ISO UTC; service ex. "observed-leaker"; metric_name ex. "memory_rss_kb"; value RSS) compatível com tools/csv_metrics_source.py CsvMetricsSource. Diretório temporário/output-dir, NUNCA output/ do repo.
   - Segurança: cap de memória + duração, `try/finally` matando o subprocesso (kill/wait), sem infra real, sem deps novas.
2. Replay: ler o CSV observado via CsvMetricsSource + ContinuousMonitor (pipeline/continuous_monitor.py) tick a tick; medir se o preditor detecta a subida REAL (slope>0 / risco elevado / escalada). lead time = primeiro aviso antes do platô.
3. tests/test_observed_workload.py (@pytest.mark.slow): roda leaker+scraper+replay; ASSERE que o preditor detecta a tendência de subida observada (com tolerância p/ ruído de RSS). Rotular honestamente: experimento controlado OBSERVADO, não produção. mypy-Success.
4. docs/vigia-barato-backtest.md: seção "Checagem independente (carga observada)" descrevendo AL1 + que é dado real do SO (independente do gerador), controlado, não produção.
REGRAS: zero mudança dos fluxos existentes (2195 unit + 17 snapshot idênticos); sem deps novas (ps NÃO psutil); nada gravar em output/ (tmp_path); subprocesso sempre morto no finally; memória/duração limitadas; mypy-Success; não regen snapshots; não toque B/ST1/EG1.

## Verificação LOCAL M5 (cada tarefa, antes de commit)
- .venv/bin/python -m pytest tests -m unit -q → ≥2195 passed, 0 failed
- .venv/bin/python -m pytest tests -m snapshot -q → 17 passed, inalterados
- .venv/bin/python -m pytest tests/test_observed_workload.py -m slow -q → verde (AL1)
- .venv/bin/mypy domain application core pipeline safety agents tools data interfaces → Success
- .venv/bin/mypy tests scripts → Success
- .venv/bin/ruff check . → All checks passed
- NÃO use scripts/ci-local.sh unit nem M1.

## Regras gerais
Confirme file:line antes de editar. NÃO sobrescreva a estrutura do feature_list (mantenha as entradas; só mude .passes da tarefa concluída). Commit por tarefa ('docs(obs): B relabel circularidade sintética' / 'feat(obs): AL1 carga observada real + replay'). Setar feature_list.json[i].passes=true SOMENTE quando mypy total+unit+snapshot+ruff verdes. Reporte números + o que mudou.