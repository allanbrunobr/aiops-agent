"""Testes da correlação multi-métrica (MM1): stdlib-only, determinísticos."""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta

import pytest

from data.models import MetricPoint
from pipeline.metric_correlation import (
    CorrelationSignal,
    compute_metric_correlation,
    spearman_rank_correlation,
)
from pipeline.risk_scorer import MetricTrendSignal, compute_risk_score

pytestmark = pytest.mark.unit

T0 = datetime(2026, 11, 22, 8, 0)


def _pts(name: str, values: list[float], offset_s: int = 0) -> list[MetricPoint]:
    return [
        MetricPoint(T0 + timedelta(minutes=i, seconds=offset_s), "svc", name, v)
        for i, v in enumerate(values)
    ]


def test_spearman_perfect_positive_and_negative() -> None:
    xs = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert spearman_rank_correlation(xs, [10.0, 20.0, 35.0, 90.0, 100.0]) == (
        pytest.approx(1.0)
    )
    assert spearman_rank_correlation(xs, [9.0, 7.0, 5.0, 3.0, 1.0]) == (
        pytest.approx(-1.0)
    )


def test_spearman_ties_use_average_rank() -> None:
    rho = spearman_rank_correlation([1.0, 2.0, 2.0, 3.0], [1.0, 2.0, 3.0, 4.0])
    assert rho == pytest.approx(0.948683, abs=1e-5)


def test_spearman_guards() -> None:
    assert spearman_rank_correlation([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) == 0.0
    assert spearman_rank_correlation([1.0, 2.0], [1.0, 2.0]) == 0.0
    assert spearman_rank_correlation([1.0, 2.0, 3.0], [1.0, 2.0]) == 0.0
    nan, inf = float("nan"), float("inf")
    assert spearman_rank_correlation([1.0, nan, 3.0], [1.0, 2.0, 3.0]) == 0.0
    assert spearman_rank_correlation([1.0, 2.0, 3.0], [1.0, inf, 3.0]) == 0.0


def test_two_co_rising_metrics_yield_signal() -> None:
    by_name = {
        "mem": _pts("mem", [1.0, 2.0, 3.0, 4.5, 6.0, 8.0]),
        "lat": _pts("lat", [10.0, 12.0, 15.0, 19.0, 26.0, 40.0]),
    }
    sig = compute_metric_correlation(by_name)
    assert sig is not None
    assert sig.co_rising and sig.n_metrics == 2 and sig.pairs == 1
    assert sig.strength >= 0.6


def test_single_rising_metric_is_none() -> None:
    by_name = {
        "mem": _pts("mem", [1.0, 2.0, 3.0, 4.5, 6.0, 8.0]),
        "cpu": _pts("cpu", [5.0, 5.0, 5.0, 5.0, 5.0, 5.0]),
    }
    assert compute_metric_correlation(by_name) is None


def test_opposite_trends_is_none() -> None:
    by_name = {
        "up": _pts("up", [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]),
        "down": _pts("down", [6.0, 5.0, 4.0, 3.0, 2.0, 1.0]),
    }
    assert compute_metric_correlation(by_name) is None


def test_noise_never_signals() -> None:
    rng = random.Random(7)
    for _ in range(50):
        by_name = {
            n: _pts(n, [100 + rng.gauss(0, 5) for _ in range(12)]) for n in "abc"
        }
        sig = compute_metric_correlation(by_name)
        assert sig is None  # medido: 0/2000 sinais em ruído independente


def test_flat_and_insufficient_points_are_none() -> None:
    flat = {n: _pts(n, [3.0] * 8) for n in ("a", "b")}
    assert compute_metric_correlation(flat) is None
    short = {n: _pts(n, [1.0, 2.0, 3.0, 4.0]) for n in ("a", "b")}
    assert compute_metric_correlation(short) is None


def test_misaligned_timestamps_fall_back_to_index() -> None:
    by_name = {
        "mem": _pts("mem", [1.0, 2.0, 3.0, 4.5, 6.0, 8.0]),
        "lat": _pts("lat", [10.0, 12.0, 15.0, 19.0, 26.0, 40.0], offset_s=30),
    }
    sig = compute_metric_correlation(by_name)
    assert sig is not None and sig.strength >= 0.6


def test_deterministic() -> None:
    by_name = {
        "mem": _pts("mem", [1.0, 2.0, 3.0, 4.5, 6.0, 8.0]),
        "lat": _pts("lat", [10.0, 12.0, 15.0, 19.0, 26.0, 40.0]),
    }
    assert compute_metric_correlation(by_name) == compute_metric_correlation(by_name)


def test_risk_score_correlation_only_reinforces() -> None:
    metric = MetricTrendSignal(slope=0.3, change_point_detected=False)
    base = compute_risk_score(metric, None, None)
    assert compute_risk_score(metric, None, None, correlation_signal=None) == base
    sig = CorrelationSignal(co_rising=True, strength=0.9, n_metrics=2, pairs=1)
    boosted = compute_risk_score(metric, None, None, correlation_signal=sig)
    assert boosted >= base
    assert boosted - base == pytest.approx(18.0)
    capped = compute_risk_score(
        MetricTrendSignal(slope=9.0, change_point_detected=True),
        None,
        None,
        correlation_signal=sig,
    )
    assert capped <= 100.0


def test_risk_score_ignores_non_finite_strength() -> None:
    metric = MetricTrendSignal(slope=0.3)
    sig = CorrelationSignal(co_rising=True, strength=math.nan, n_metrics=2, pairs=1)
    assert compute_risk_score(metric, None, None, correlation_signal=sig) == (
        compute_risk_score(metric, None, None)
    )
