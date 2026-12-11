# Backtest do monitor contínuo (VB4)

O monitor contínuo (`pipeline/continuous_monitor.py`, camada barata sem LLM) deixou de ser
"trabalho futuro" do Eixo D: o backtest abaixo o replaya **tick a tick** via
`CsvMetricsSource` + `ContinuousMonitor`. Arquitetura em duas camadas:
`docs/vigia-barato-arquitetura.md`.

- Script: `scripts/backtest_continuous.py` (`--write-golden` grava
  `validation/golden/continuous_backtest.json`; CSVs ficam em diretório temporário,
  nunca em `output/`).
- Teste: `pytest tests/test_continuous_backtest.py -m slow -v`.
- Famílias: cenário HPA (VB-T1, seeds 42–46, rótulo = `MAXED_OUT_AT`) + séries do D5
  (pool_exhaustion, hpa_saturation, memory_leak positivas; flat/noise negativas;
  noise_heavy só reportada). Limiar EWMA por série = 90% do teto/request.

## Números (5 seeds, base 42)

| Métrica | Valor |
|---|---|
| recall (positivos com aviso antes da falha) | 0.85 (17/20) |
| precision | 1.00 |
| falsos positivos em flat/ruído puro | 0 |
| lead time HPA (seed 42 canônica) | 59 min |
| lead time HPA (mín nas detectadas) | 43 min |
| lead time médio (todos os detectados) | 20.8 min |
| noise_heavy com aviso | 0/5 |

## Independência / circularidade

O backtest replaya o **mesmo gerador sintético** (`data/hpa_saturation_scenario` e as séries
do D5) que injeta o padrão que o preditor espera detectar. Logo é um teste de **regressão**
do preditor contra o seu próprio modelo sintético — **não** uma validação independente de
mundo real. Recall e precision medem **coerência interna**, não generalização: um recall
alto aqui não prova que o monitor detecta saturação em produção.

A checagem independente é a carga observada (AL1): dado real de RSS medido pelo SO, não
produzido pela nossa fórmula (ainda controlada, não produção). Até ela, leia estes números
como "o preditor não regrediu", não como "o preditor funciona no mundo".

## Checagem independente (carga observada)

`scripts/observed_workload.py` (AL1) gera dado **real**, não sintetizado pela nossa fórmula:
um subprocesso "leaker" aloca memória devagar e com teto (150-250 MB, 30-90 s) e a RSS dele é
amostrada a cada 1 s via `ps -o rss= -p <pid>` — número medido **pelo SO**, independente de
`data/hpa_saturation_scenario`. O CSV (`timestamp,service,metric_name,value`,
`observed-leaker`/`memory_rss_kb`) é replayado no `ContinuousMonitor` via `CsvMetricsSource`,
um tick por amostra, medindo slope>0, primeiro aviso, escalada e lead time (primeiro aviso →
platô, definido como 95% do pico observado). `tests/test_observed_workload.py`
(`slow`+`integration`) asserta que o preditor avisa a subida real antes do platô.

Observado (máquina de desenvolvimento arm64, uma execução por configuração, não é estatística):

| configuração | slope>0 | 1º aviso/escalada | platô | lead time |
|---|---|---|---|---|
| 150 MB / 30 s | t+4 s | t+10 s | t+30 s | ~20 s |
| 200 MB / 60 s | t+4 s | t+10 s | t+63 s | ~53 s |

Limites (honestos): é um experimento **controlado e observado**, **não produção** — uma
métrica (RSS), um padrão (rampa linear com teto), uma máquina. Prova que o preditor enxerga
uma subida de memória real que ele não gerou; não prova recall/precision em produção. O
teste faz skip (não passa em falso) se o SO não deixar a RSS chegar a 50% do teto — sob
pressão de memória o macOS pagina o working set, por isso o leaker re-toca as páginas e usa
bytes aleatórios (incompressíveis). Stdlib-only, sem infra real, subprocesso sempre morto
no `finally`, saída em diretório temporário (nunca `output/`).

## Limite honesto

Nas seeds 44, 45 e 46 do cenário HPA o monitor **não avisa** (recall HPA = 2/5). A memória
oscila em torno de 0,90 do request e o limiar único `ewma_threshold` (0.90) não é cruzado de
forma sustentada. O recall global ≥ 0.8 vem das séries sintéticas, que têm tendência
forte; não é evidência de que o HPA é sempre detectado. Caminho: limiar por métrica /
calibração, fora do write-set desta tarefa. O teste `test_limite_conhecido_hpa_depende_da_seed`
documenta o limite em vez de escondê-lo.

Sondas do instrumento: monitor cego → recall 0; monitor alarmista → precision < 0.7.
Tudo simulado; nenhuma ação em infra.
