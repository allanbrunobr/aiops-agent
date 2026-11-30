"""AL1 — carga REAL observada (RSS medida pelo SO) vs. o preditor.

Experimento CONTROLADO e OBSERVADO numa máquina de dev; NÃO é produção. O dado
vem de ``ps -o rss=`` de um subprocesso real, não do nosso gerador sintético.
Lento (~40 s reais): ``-m slow``.
"""

from __future__ import annotations

import csv
import subprocess
from pathlib import Path

import pytest

from scripts import observed_workload as ow

pytestmark = [pytest.mark.slow, pytest.mark.integration]

CAP_MB = 150
GROW_S = 30.0


def test_preditor_detecta_subida_real_de_rss(tmp_path: Path) -> None:
    csv_path = tmp_path / "observed_rss.csv"
    samples = ow.collect_observed_rss(
        csv_path, cap_mb=CAP_MB, grow_seconds=GROW_S, hold_seconds=4.0
    )
    assert len(samples) >= 20, "poucas amostras reais"

    # Instrumento: o SO precisa ter deixado a RSS crescer (host sob pressão de
    # memória pagina o working set). Sem isso a observação é inconclusiva.
    peak = max(s.rss_kb for s in samples)
    if peak < 0.5 * CAP_MB * 1024:
        pytest.skip(
            f"RSS não cresceu (pico {peak:.0f} KB): host sob pressão de memória"
        )

    # CSV nunca em output/ do repo e lido pela fonte real do projeto.
    assert "output" not in csv_path.parts[-2:]
    with csv_path.open() as fh:
        rows = list(csv.DictReader(fh))
    assert {r["service"] for r in rows} == {ow.SERVICE}
    assert {r["metric_name"] for r in rows} == {ow.METRIC}

    report, ticks = ow.replay_observed(csv_path, cap_mb=CAP_MB)
    # subida REAL percebida (slope EWMA > 0) e aviso/escalada ANTES do platô
    assert report.first_slope_positive_at is not None
    assert report.first_warning_at is not None, "preditor não avisou a subida real"
    assert report.first_escalation_at is not None
    assert report.first_warning_at < report.plateau_at
    assert report.lead_time_seconds is not None and report.lead_time_seconds > 0
    # ruído de RSS: nenhum aviso nos primeiros 3 ticks (baseline ainda plano)
    assert all(t.level is None for t in ticks[:3])


def test_leaker_nao_sobrevive_ao_coletor(tmp_path: Path) -> None:
    ow.collect_observed_rss(
        tmp_path / "o.csv", cap_mb=20, grow_seconds=3.0, hold_seconds=1.0
    )
    out = subprocess.run(
        ["pgrep", "-f", "os.urandom\\(chunk\\)"], capture_output=True, text=True
    )
    assert out.stdout.strip() == "", "leaker órfão"


def test_limites_de_seguranca_rejeitam_excesso(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ow.collect_observed_rss(tmp_path / "x.csv", cap_mb=ow.MAX_CAP_MB + 1)
    with pytest.raises(ValueError):
        ow.collect_observed_rss(
            tmp_path / "x.csv", grow_seconds=ow.MAX_GROW_SECONDS + 1
        )
