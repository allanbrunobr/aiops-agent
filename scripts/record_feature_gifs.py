#!/usr/bin/env python3
"""Gera os GIFs de features do README (docs/screenshots/*.gif) a partir de saídas REAIS.

Cada cenário roda o comando real do projeto, captura o stdout, monta um arquivo
asciinema ``.cast`` (v2) com tempo sintético por linha e converte em GIF com ``agg``.
Nada é gravado no repo além dos GIFs: CSV, cópia do banco de memória, ``output/`` e
os ``.cast`` ficam em diretório temporário.

Uso:
    .venv/bin/python scripts/record_feature_gifs.py [--out docs/screenshots]
        [--workdir <dir>] [--only nome[,nome]] [--agg <caminho>]

Requer ``agg`` (https://github.com/asciinema/agg). Reprodutível: seed fixo do cenário
HPA; o diagnóstico V1 usa ``--no-llm --no-rag`` (heurístico, determinístico). O
timestamp do postmortem (data de hoje) é a única parte que varia entre execuções.

Escopo honesto: os trechos exibidos são recortes (``[... omitidos ...]`` marca o corte);
o GIF de correlação usa a classe ``ContinuousMonitor`` diretamente porque a CLI
``--monitor`` ainda não expõe ``monitor.correlation_enabled``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
COLS = 112
DEFAULT_AGG = (
    os.environ.get("AGG_BIN")
    or shutil.which("agg")
    or str(Path.home() / ".cargo" / "bin" / "agg")
)
SEED_INCIDENT = "011f6e7c-2010-4fa8-ae15-91803b44579b"
SEED_SKILL = "seed-connection-pool"
OMIT = "[... {n} linhas omitidas ...]"
CORR_FLAG = "--_corr-demo"


# --------------------------------------------------------------------------- #
# Modo interno: demo da correlação multi-métrica (roda como subprocesso real)
# --------------------------------------------------------------------------- #
def _corr_demo(csv_path: str) -> int:
    """Imprime score OFF vs ON (MM1) e o sinal Spearman, em torno da 1ª divergência."""
    sys.path.insert(0, str(REPO_ROOT))
    from interfaces.cli.monitor_runner import _build_source, _replay_times
    from pipeline.continuous_monitor import ContinuousMonitor
    from pipeline.metric_correlation import compute_metric_correlation

    src = _build_source(f"csv://{csv_path}")
    times = _replay_times(src, 60)

    def make(on: bool) -> ContinuousMonitor:
        it = iter(times)
        return ContinuousMonitor(
            src,
            clock=lambda: next(it),
            sleep=lambda _s: None,
            correlation_enabled=on,
        )

    off, on = make(False), make(True)
    rows = []
    for t in times:
        a, b = off.tick(t), on.tick(t)
        sig = compute_metric_correlation(on._points(t))
        rows.append((t, a, b, sig))
    first = next(i for i, r in enumerate(rows) if abs(r[1].score - r[2].score) > 1e-9)
    n_diff = sum(1 for r in rows if abs(r[1].score - r[2].score) > 1e-9)
    print(f"{len(rows)} ticks reproduzidos; correlação alterou o score em {n_diff}.")
    print("tick (UTC)   score OFF  score ON   delta  spearman  metricas")
    for t, a, b, sig in rows[max(0, first - 2) : first + 9]:
        strength = f"{sig.strength:.2f}" if sig else "  - "
        n = sig.n_metrics if sig else 0
        print(
            f"{t:%H:%M}        {a.score:8.2f} {b.score:9.2f} {b.score - a.score:+7.2f}"
            f"  {strength:>8}  {n:>8}  "
        )
    return 0


# --------------------------------------------------------------------------- #
# Infra de gravação
# --------------------------------------------------------------------------- #
def _run(argv: list[str], *, cwd: Path, env: dict[str, str]) -> tuple[int, str]:
    proc = subprocess.run(  # noqa: S603 - argv fixo, sem shell
        argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=300
    )
    return proc.returncode, proc.stdout


def _cast(title: str, command: str, lines: list[str], path: Path) -> int:
    """Escreve um .cast v2: prompt digitado + saída linha a linha. Retorna nº de linhas."""
    height = min(max(len(lines) + 4, 12), 40)
    header = {
        "version": 2,
        "width": COLS,
        "height": height,
        "timestamp": int(time.time()),
        "title": title,
    }
    events: list[tuple[float, str, str]] = []
    t = 0.3
    events.append((t, "o", "\x1b[1;32m$\x1b[0m "))
    for ch in command:  # efeito de digitação
        t += 0.02
        events.append((t, "o", ch))
    t += 0.5
    events.append((t, "o", "\r\n"))
    for line in lines:
        t += 0.22
        events.append((t, "o", line.rstrip() + "\r\n"))
    t += 4.0  # segura o último quadro
    events.append((t, "o", ""))
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header) + "\n")
        for ts, kind, data in events:
            fh.write(json.dumps([round(ts, 3), kind, data], ensure_ascii=False) + "\n")
    return height


def _to_gif(agg: str, cast: Path, gif: Path) -> None:
    subprocess.run(  # noqa: S603
        [agg, "--font-size", "14", "--theme", "asciinema", str(cast), str(gif)],
        check=True,
        capture_output=True,
    )


# --------------------------------------------------------------------------- #
# Cenários
# --------------------------------------------------------------------------- #
@dataclass
class Ctx:
    work: Path
    csv: Path
    env: dict[str, str]
    fb_dir: Path


@dataclass
class Scenario:
    name: str
    title: str
    command: str  # texto exibido no prompt
    run: Callable[[Ctx], tuple[int, list[str]]]
    ok_codes: tuple[int, ...]


def _clip(lines: list[str], head: int, tail: int = 0) -> list[str]:
    if len(lines) <= head + tail:
        return lines
    cut = len(lines) - head - tail
    return lines[:head] + [OMIT.format(n=cut)] + (lines[-tail:] if tail else [])


def _monitor(ctx: Ctx) -> tuple[int, list[str]]:
    code, out = _run(
        [PY, "main.py", "--monitor", "--source", f"csv://{ctx.csv}", "--no-llm",
         "--output-dir", str(ctx.work / "out")],
        cwd=REPO_ROOT, env=ctx.env,
    )  # fmt: skip
    lines = out.splitlines()
    first = next((i for i, ln in enumerate(lines) if "escalar=SIM" in ln), None)
    if first is None:
        return code, lines[:16] + lines[-1:]
    start = max(0, first - 6)
    body = lines[start : first + 6]
    last_start = next(
        (i for i, ln in enumerate(lines) if ln.startswith("Escaladas:")), len(lines) - 1
    )
    return code, [
        OMIT.format(n=start),
        *body,
        OMIT.format(n=last_start - first - 6),
        *lines[last_start:],
    ]


def _correlation(ctx: Ctx) -> tuple[int, list[str]]:
    code, out = _run([PY, str(Path(__file__).resolve()), CORR_FLAG, str(ctx.csv)],
                     cwd=REPO_ROOT, env=ctx.env)  # fmt: skip
    return code, out.splitlines()


def _v1(ctx: Ctx) -> tuple[int, list[str]]:
    code, out = _run(
        [PY, "main.py", "--no-llm", "--no-rag", "--output-format", "json",
         "--output-dir", str(ctx.work / "out")],
        cwd=REPO_ROOT, env=ctx.env,
    )  # fmt: skip
    return code, _clip(out.splitlines(), 30)


def _feedback(ctx: Ctx) -> tuple[int, list[str]]:
    """Roda em cwd temporário com CÓPIA do banco: o data/ do repo não é tocado."""
    (ctx.fb_dir / "data").mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO_ROOT / "data" / "incident_memory.db", ctx.fb_dir / "data")
    env = {**ctx.env, "PYTHONPATH": str(REPO_ROOT)}
    lines: list[str] = []
    code = 0
    for decision, reason in (("approved", None), ("rejected", "fix nao resolveu")):
        argv = [PY, str(REPO_ROOT / "main.py"), "--feedback-skill", SEED_SKILL,
                "--feedback-incident", SEED_INCIDENT,
                "--feedback-decision", decision, "--reviewer", "demo"]  # fmt: skip
        if reason:
            argv += ["--reason", reason]
        c, out = _run(argv, cwd=ctx.fb_dir, env=env)
        code = code or c
        lines += [
            f"$ ... --feedback-decision {decision} --reviewer demo",
            *out.splitlines(),
        ]
    return code, lines


SCENARIOS = [
    Scenario(
        "continuous-monitor",
        "Vigia Barato: monitor continuo (zero token)",
        "python main.py --monitor --source csv://hpa.csv --no-llm",
        _monitor,
        (3,),
    ),
    Scenario(
        "multimetric-correlation",
        "MM1: correlacao multi-metrica Spearman (opt-in)",
        "python scripts/record_feature_gifs.py --_corr-demo hpa.csv   # correlation_enabled=False|True",
        _correlation,
        (0,),
    ),
    Scenario(
        "v1-diagnosis",
        "Diagnostico V1 canonico (sem LLM, sem RAG)",
        "python main.py --no-llm --no-rag --output-format json",
        _v1,
        (3,),
    ),
    Scenario(
        "feedback-loop",
        "Human feedback sobre a mitigacao ajusta o score da skill",
        f"python main.py --feedback-skill {SEED_SKILL} --feedback-incident <id> ...",
        _feedback,
        (0,),
    ),
]


def main() -> int:
    if CORR_FLAG in sys.argv[1:2]:
        return _corr_demo(sys.argv[2])
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(REPO_ROOT / "docs" / "screenshots"))
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--only", default=None, help="lista separada por vírgula")
    ap.add_argument("--agg", default=DEFAULT_AGG)
    args = ap.parse_args()

    if not Path(args.agg).exists():
        print(f"agg não encontrado: {args.agg}", file=sys.stderr)
        return 1
    work = Path(args.workdir or tempfile.mkdtemp(prefix="gif-out-"))
    work.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(REPO_ROOT))
    from data import hpa_saturation_scenario as hpa

    csv = hpa.export_csv(work / "hpa.csv", seed=42)
    env = {**os.environ, "COLUMNS": str(COLS), "NO_COLOR": "1", "M5_LEVE": "1"}
    ctx = Ctx(work=work, csv=Path(csv), env=env, fb_dir=work / "feedback")
    only = set(args.only.split(",")) if args.only else None

    rc = 0
    for sc in SCENARIOS:
        if only and sc.name not in only:
            continue
        code, lines = sc.run(ctx)
        if code not in sc.ok_codes or not lines:
            print(
                f"[{sc.name}] FALHOU: exit={code}, linhas={len(lines)}", file=sys.stderr
            )
            rc = 1
            continue
        cast = work / f"{sc.name}.cast"
        gif = out_dir / f"{sc.name}.gif"
        _cast(sc.title, sc.command, lines, cast)
        _to_gif(args.agg, cast, gif)
        print(f"[{sc.name}] exit={code} -> {gif} ({gif.stat().st_size} bytes)")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
