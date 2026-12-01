"""Correlação multi-métrica (MM1) — stdlib-only, determinística, zero LLM.

Sinal de que ≥2 métricas sobem juntas e correlacionadas na mesma janela
(ex.: memória↑ + latência↑ + CPU↑): mais forte e mais cedo do que qualquer
métrica isolada. Fundamento: RCA estatístico por correlação de KPIs
(Spearman) — arXiv 2408.00803.

Alinhamento das séries (escolha documentada): interseção de timestamps entre
as métricas co-rising; se a interseção tiver menos de ``min_points`` pontos
(timestamps que não casam), reamostragem simples por índice — as últimas
``n`` amostras de cada série, ``n`` = menor comprimento.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations

from data.models import MetricPoint

# Tendência mínima (Spearman valor×tempo) para considerar a métrica "subindo".
_MIN_RISING_TREND = 0.7


@dataclass(frozen=True)
class CorrelationSignal:
    """Métricas co-rising correlacionadas na janela."""

    co_rising: bool
    strength: float  # 0..1, correlação média par-a-par (só positivas)
    n_metrics: int
    pairs: int


def _ranks(values: list[float]) -> list[float]:
    """Ranks 1-based; empates recebem o rank médio."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman_rank_correlation(xs: list[float], ys: list[float]) -> float:
    """Spearman = Pearson sobre ranks (ties → rank médio).

    0.0 se len<3, comprimentos diferentes, NaN/inf ou variância zero.
    Resultado em [-1, 1].
    """
    if len(xs) != len(ys) or len(xs) < 3:
        return 0.0
    if not all(math.isfinite(v) for v in xs) or not all(math.isfinite(v) for v in ys):
        return 0.0
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if sxx == 0.0 or syy == 0.0:
        return 0.0
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    rho = sxy / math.sqrt(sxx * syy)
    if not math.isfinite(rho):
        return 0.0
    return max(-1.0, min(1.0, rho))


def _is_rising(values: list[float]) -> bool:
    """Tendência de alta: Spearman(valor, índice) alto e último > primeiro."""
    trend = spearman_rank_correlation(values, [float(i) for i in range(len(values))])
    return trend >= _MIN_RISING_TREND and values[-1] > values[0]


def _align(series: list[list[MetricPoint]], min_points: int) -> list[list[float]]:
    """Alinha por interseção de timestamps; fallback por índice (cauda)."""
    common: set[datetime] = set.intersection(
        *(set(p.timestamp for p in pts) for pts in series)
    )
    if len(common) >= min_points:
        keys = sorted(common)
        return [
            [by_ts[k] for k in keys]
            for by_ts in ({p.timestamp: p.value for p in pts} for pts in series)
        ]
    n = min(len(pts) for pts in series)
    return [[p.value for p in pts[-n:]] for pts in series]


def compute_metric_correlation(
    by_name: dict[str, list[MetricPoint]],
    *,
    min_points: int = 5,
    min_strength: float = 0.6,
    min_metrics: int = 2,
) -> CorrelationSignal | None:
    """Sinal se ≥``min_metrics`` métricas sobem juntas com strength≥limiar.

    ``None`` se poucas métricas sobem, pontos insuficientes ou correlação
    fraca (uma métrica ruidosa sozinha não gera sinal).
    """
    rising: list[list[MetricPoint]] = []
    for pts in by_name.values():
        if len(pts) < min_points:
            continue
        ordered = sorted(pts, key=lambda p: p.timestamp)
        if _is_rising([p.value for p in ordered]):
            rising.append(ordered)
    if len(rising) < max(2, min_metrics):
        return None
    aligned = _align(rising, min_points)
    if len(aligned[0]) < min_points:
        return None
    rhos = [spearman_rank_correlation(a, b) for a, b in combinations(aligned, 2)]
    positive = [r for r in rhos if r > 0]
    if not positive:
        return None
    strength = sum(positive) / len(positive)
    if strength < min_strength:
        return None
    return CorrelationSignal(
        co_rising=True,
        strength=min(1.0, strength),
        n_metrics=len(rising),
        pairs=len(rhos),
    )
