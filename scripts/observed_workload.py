"""AL1 — carga REAL OBSERVADA (checagem independente do gerador sintético).

Spawna um subprocesso "leaker" que aloca memória devagar e com teto, amostra a
RSS REAL dele via ``ps -o rss= -p <pid>`` (KB, medida pelo SO — NÃO pela nossa
fórmula/gerador), grava CSV compatível com ``tools.csv_metrics_source`` e
reproduz o CSV no ``ContinuousMonitor`` tick a tick.

Honestidade: experimento CONTROLADO e OBSERVADO numa máquina de dev; NÃO é
produção. Só quebra a circularidade desta checagem (o dado não vem do gerador).
Stdlib-only (sem psutil), memória e duração limitadas, subprocesso sempre morto
no ``finally``, nada de infra real.

Uso: ``python -m scripts.observed_workload --output-dir /tmp/obs``
"""

from __future__ import annotations

import argparse
import csv
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from data.models import MetricPoint
from pipeline.continuous_monitor import ContinuousMonitor, MonitorTick
from pipeline.metric_predictor import compute_ewma_slope
from tools.csv_metrics_source import CsvMetricsSource

SERVICE = "observed-leaker"
METRIC = "memory_rss_kb"

MAX_CAP_MB = 250  # teto duro de memória do leaker
MAX_GROW_SECONDS = 90.0  # teto duro de duração da fase de crescimento
HOLD_SECONDS = 8.0  # platô após atingir o teto, antes de o leaker sair
STEP_SECONDS = 0.5  # passo de alocação do leaker

# O leaker aloca ``cap_mb`` em passos iguais ao longo de ``grow`` segundos e
# TOCA as páginas com bytes aleatórios (incompressíveis: no macOS páginas de
# fill constante são comprimidas e a RSS não cresce). Depois segura
# o platô por ``hold`` segundos e sai sozinho.
_LEAKER_CODE = """
import os, sys, time
cap_mb, grow, hold, step = int(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
n = max(1, int(grow / step))
chunk = (cap_mb * 1024 * 1024) // n
keep = []
for _ in range(n):
    keep.append(os.urandom(chunk))
    for c in keep:  # re-toca cada página p/ o SO não paginar o working set
        c[::4096]
    time.sleep(step)
t_end = time.time() + hold
while time.time() < t_end:
    for c in keep:
        c[::4096]
    time.sleep(step)
"""


@dataclass(frozen=True)
class ObservedSample:
    timestamp: datetime
    rss_kb: float


@dataclass(frozen=True)
class ReplayReport:
    ticks: int
    first_slope_positive_at: datetime | None
    first_warning_at: datetime | None
    first_escalation_at: datetime | None
    plateau_at: datetime
    lead_time_seconds: float | None  # primeiro aviso -> platô (None = sem aviso)
    baseline_kb: float
    peak_kb: float


def _read_rss_kb(pid: int) -> float | None:
    """RSS (KB) do SO via ``ps``; ``None`` se o processo já saiu."""
    try:
        out = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(pid)], text=True, stderr=subprocess.DEVNULL
        )
    except (subprocess.CalledProcessError, OSError):
        return None
    out = out.strip()
    return float(out) if out else None


def collect_observed_rss(
    csv_path: Path,
    *,
    cap_mb: int = 200,
    grow_seconds: float = 60.0,
    hold_seconds: float = HOLD_SECONDS,
    interval_seconds: float = 1.0,
) -> list[ObservedSample]:
    """Roda o leaker, amostra a RSS real e grava o CSV. Sempre mata o filho."""
    if not 0 < cap_mb <= MAX_CAP_MB:
        raise ValueError(f"cap_mb deve estar em (0, {MAX_CAP_MB}]")
    if not 0 < grow_seconds <= MAX_GROW_SECONDS:
        raise ValueError(f"grow_seconds deve estar em (0, {MAX_GROW_SECONDS}]")
    if interval_seconds <= 0:
        raise ValueError("interval_seconds deve ser > 0")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + grow_seconds + hold_seconds + 15.0  # margem
    samples: list[ObservedSample] = []
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _LEAKER_CODE,
            str(cap_mb),
            str(grow_seconds),
            str(hold_seconds),
            str(STEP_SECONDS),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        while proc.poll() is None and time.monotonic() < deadline:
            rss = _read_rss_kb(proc.pid)
            if rss is None:
                break
            samples.append(ObservedSample(datetime.now(timezone.utc), rss))
            time.sleep(interval_seconds)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    with csv_path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp", "service", "metric_name", "value"])
        for s in samples:
            w.writerow([s.timestamp.isoformat(), SERVICE, METRIC, s.rss_kb])
    return samples


def replay_observed(
    csv_path: Path, *, cap_mb: int, window_minutes: float = 2.0
) -> tuple[ReplayReport, list[MonitorTick]]:
    """Replaya o CSV observado no ``ContinuousMonitor``, um tick por amostra."""
    source = CsvMetricsSource(csv_path)
    rows = source.query(METRIC, datetime.min, datetime.max)
    if len(rows) < 2:
        raise ValueError("CSV observado com menos de 2 amostras")
    times = [datetime.fromisoformat(r["timestamp"]) for r in rows]
    values = [float(r["value"]) for r in rows]
    peak, baseline = max(values), values[0]
    # platô = primeira amostra a atingir 95% do pico observado
    plateau_at = next(t for t, v in zip(times, values) if v >= 0.95 * peak)

    mon = ContinuousMonitor(
        source,
        metrics=[METRIC],
        ewma_threshold=0.9 * cap_mb * 1024,  # 90% do teto configurado (KB)
        escalate_eta_minutes=window_minutes,
        window_minutes=window_minutes,
    )
    ticks = [mon.tick(t) for t in times]

    first_slope: datetime | None = None
    points: list[MetricPoint] = []
    for t, v in zip(times, values):
        points.append(MetricPoint(t, SERVICE, METRIC, v))
        if len(points) >= 5:
            slope, _ = compute_ewma_slope(points[-120:], span=10)
            if slope > 0:
                first_slope = t
                break
    first_warn = next((k.timestamp for k in ticks if k.level is not None), None)
    first_esc = next((k.timestamp for k in ticks if k.should_escalate), None)
    lead = (plateau_at - first_warn).total_seconds() if first_warn else None
    report = ReplayReport(
        ticks=len(ticks),
        first_slope_positive_at=first_slope,
        first_warning_at=first_warn,
        first_escalation_at=first_esc,
        plateau_at=plateau_at,
        lead_time_seconds=lead,
        baseline_kb=baseline,
        peak_kb=peak,
    )
    return report, ticks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--cap-mb", type=int, default=200)
    ap.add_argument("--grow-seconds", type=float, default=60.0)
    args = ap.parse_args(argv)
    csv_path = args.output_dir / "observed_rss.csv"
    samples = collect_observed_rss(
        csv_path, cap_mb=args.cap_mb, grow_seconds=args.grow_seconds
    )
    report, _ = replay_observed(csv_path, cap_mb=args.cap_mb)
    print(f"amostras={len(samples)} csv={csv_path}")
    print(f"RSS base={report.baseline_kb:.0f}KB pico={report.peak_kb:.0f}KB")
    t0 = samples[0].timestamp

    def rel(ts: datetime | None) -> str:
        return "-" if ts is None else f"t+{(ts - t0).total_seconds():.0f}s"

    print(
        f"slope>0 em {rel(report.first_slope_positive_at)}; "
        f"1o aviso {rel(report.first_warning_at)}; "
        f"escalada {rel(report.first_escalation_at)}; "
        f"platô {rel(report.plateau_at)}; "
        f"lead time = {report.lead_time_seconds}s"
    )
    return 0 if report.first_warning_at is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
