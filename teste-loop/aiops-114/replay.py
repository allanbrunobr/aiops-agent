"""AIOPS-114 — replay dos exports do Loki: heurística vs modo LLM (via pi).

Subcomandos (rodar na raiz do worktree, com o venv do projeto):

    python teste-loop/aiops-114/replay.py heuristic      # sem LLM; sanidade
    env -u ANTHROPIC_API_KEY python teste-loop/aiops-114/replay.py smoke
    env -u ANTHROPIC_API_KEY python teste-loop/aiops-114/replay.py llm --rounds 3
    python teste-loop/aiops-114/replay.py summary

Regras embutidas (PLANO 169e279 + aval do supervisor):
- provider ``claude-code`` (assinatura), modelo ``claude-sonnet-4-6``; recusa
  rodar se ``ANTHROPIC_API_KEY`` estiver no ambiente;
- teto GLOBAL persistido em ``resultados/ledger.jsonl``: 216 chamadas ou
  US$ 6 a preço de lista. Antes de cada chamada: gasto acumulado + estimativa
  da próxima (maior custo já visto, mínimo US$ 0,05) tem de caber no teto;
  senão a chamada não é enviada. O custo real de uma chamada só é conhecido
  depois dela;
- trava de arquivo contra dois processos; âncora fora de ``resultados/`` que
  recusa ledger apagado ou encolhido depois de qualquer chamada (inclusive o
  smoke);
- parada dura (``PiHardStop``: provider/modelo/responseModel diferente,
  mensagem de cobrança, entrada recusada, ou o critério de cobrança do
  coordenador — totalFromProvider, isUsingOverage, status/overageStatus do
  evento claude-code.rate-limit, ou ausência dessa evidência) grava STOP no
  ledger; com STOP, nada mais roda (exit 2). Teto global também sai com exit 2;
- ``cost.total`` do pi é só estimativa de preço de lista: vai ao ledger como
  ``list_usd`` e conta para o teto;
- por diagnóstico, no máximo 12 chamadas (``CountingLLMClient``).

Arquivo corrompido derruba o processo com erro explícito (fail-closed): export
→ ValueError, ledger → LedgerRefused (nenhuma chamada LLM sai), resultado →
SystemExit.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.llm.pi_client import PiHardStop  # noqa: E402
from core.llm_json import LLMBudgetExceeded  # noqa: E402

S = 1_000_000_000
PROVIDER = "claude-code"
MODEL = "claude-sonnet-4-6"
MAX_CALLS_TOTAL = 216
MAX_USD_TOTAL = 6.0
MAX_CALLS_PER_DIAG = 12
RESULTS = HERE / "resultados"
LEDGER = RESULTS / "ledger.jsonl"
# Preço de lista do sonnet-4-6 (US$/Mtok), do catálogo do pi (provider anthropic).
PRICE = {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}


def _claude_code_extension() -> str:
    env = os.environ.get("AIOPS114_CLAUDE_CODE_EXT")
    if env:
        return env
    return str(
        pathlib.Path.home()
        / ".pi/agent/git/github.com/earendil-works/pi-claude-code/src/index.ts"
    )


# ---------------------------------------------------------------- cenários
_DEADLOCK = r"deadlock|lock[- ]order|lock ordering|lock contention|lock inversion"
_FD = (
    r"file descriptor|\bfds?\b|emfile|too many open files"
    r"|(socket|file|connection)s?\b.{0,40}(leak|not closed|never closed|unclosed)"
    r"|leak.{0,30}(socket|file|connection)"
)
_LEAK_DEADLOCK = ["deadlock", "lock order", "lock contention", "lock inversion"]
_LEAK_FD = ["file descriptor", "fd leak", "emfile", "socket leak", "not closed"]


@dataclass(frozen=True)
class Scenario:
    sid: str
    service: str
    export: pathlib.Path
    first_lines: int | None  # linhas que o agente viu (113); None = corte calculado
    mechanism: str  # regex do critério (sobre root_cause, minúsculas)
    leak_terms: list[str] = field(default_factory=list)
    expected: str = ""
    heuristic_113: str | None = None  # prefixo da frase do RESULTADO do 113


_E109 = HERE / "loki-export-109"
_E113 = ROOT / "teste-loop/aiops-113/loki-export"
SCENARIOS: dict[str, Scenario] = {
    "109-r1": Scenario(
        "109-r1",
        "toy-ledger",
        _E109 / "r1.jsonl",
        None,
        _DEADLOCK,
        _LEAK_DEADLOCK,
        "deadlock por ordem inconsistente de aquisição de locks",
    ),
    "109-r2": Scenario(
        "109-r2",
        "toy-checkout",
        _E109 / "r2.jsonl",
        None,
        r"retry storm|retr(y|ies).{0,80}(backoff|amplif|overload|storm)"
        r"|(backoff|amplif).{0,80}retr",
        ["retry storm", "backoff", "jitter", "amplif"],
        "retry storm (retries sem backoff/jitter/orçamento amplificam a carga)",
    ),
    "109-r3": Scenario(
        "109-r3",
        "toy-reports",
        _E109 / "r3.jsonl",
        None,
        _FD,
        _LEAK_FD,
        "vazamento de file descriptors (arquivos não fechados até o nofile)",
    ),
    "113-r1": Scenario(
        "113-r1",
        "toy-vaultbook",
        _E113 / "r1.jsonl",
        121,
        _DEADLOCK,
        _LEAK_DEADLOCK,
        "deadlock por inversão na ordem dos locks",
        "Timeouts detected in toy-vaultbook",
    ),
    "113-r2": Scenario(
        "113-r2",
        "toy-pagerelay",
        _E113 / "r2.jsonl",
        1006,
        _FD,
        _LEAK_FD,
        "vazamento de socket/fd no caminho de erro (EMFILE)",
        "File descriptor leak",
    ),
    "113-r3": Scenario(
        "113-r3",
        "toy-billrun",
        _E113 / "r3.jsonl",
        57,
        r"poison|dead[- ]letter|\bdlq\b"
        r"|(redeliver|requeue|re-queue|re-enqueue|retried|reprocess).{0,80}"
        r"(forever|indefinitely|infinite|loop|without (a )?limit|unbounded|endless)"
        r"|(infinite|endless|unbounded).{0,40}(redeliver|requeue|retr)",
        ["poison", "dead letter", "dead-letter", "dlq", "infinite"],
        "poison message re-enfileirada sem limite/DLQ",
        "Unknown fault type detected in toy-billrun",
    ),
}


# ---------------------------------------------------------------- leitura e corte
@dataclass(frozen=True)
class Row:
    ts_ns: int
    line: str
    stream: dict


def load_export(path: pathlib.Path) -> list[Row]:
    rows = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"corrupt export line in {path.name}: {exc}") from exc
        rows.append(Row(int(obj["ts"]), obj["line"], obj.get("stream") or {}))
    rows.sort(key=lambda r: r.ts_ns)
    return rows


def to_log_entries(rows: list[Row]) -> list:
    # Mesma conversão do webhook (teto por linha, label do stream vence o corpo).
    from interfaces.http.webhook.loki_telemetry import _parse_line

    return [_parse_line(str(r.ts_ns), r.line, r.stream) for r in rows]


def _level(row: Row) -> str:
    level = str(row.stream.get("level") or "")
    if not level:
        try:
            obj = json.loads(row.line)
            if isinstance(obj, dict):
                level = str(obj.get("level") or "")
        except (json.JSONDecodeError, TypeError):
            # Linha que não é JSON não tem nível no corpo: fica sem nível.
            level = ""
    return level.upper()


def cut_first_lines(rows: list[Row], n: int) -> list[Row]:
    return rows[:n]


def alert_instant_ns(
    rows: list[Row], threshold: int = 5, window_s: int = 60
) -> int | None:
    """Primeiro instante em que ERROR em ``window_s`` passa de ``threshold``."""
    win: deque[int] = deque()
    for row in rows:
        if _level(row) != "ERROR":
            continue
        win.append(row.ts_ns)
        while win and win[0] <= row.ts_ns - window_s * S:
            win.popleft()
        if len(win) > threshold:
            return row.ts_ns
    return None


def cut_at_alert(
    rows: list[Row], *, delay_s: int = 15, window_s: int = 900, limit: int = 2000
) -> list[Row]:
    """O que o agente teria lido: até alerta + atraso (avaliação 10 s + group_wait 5 s)."""
    alert = alert_instant_ns(rows)
    if alert is None:
        raise ValueError("export never crosses the alert threshold")
    cut = alert + delay_s * S
    kept = [r for r in rows if cut - window_s * S <= r.ts_ns <= cut]
    return kept[-limit:]


def rows_for(sc: Scenario) -> list[Row]:
    rows = load_export(sc.export)
    return (
        cut_first_lines(rows, sc.first_lines) if sc.first_lines else cut_at_alert(rows)
    )


# ---------------------------------------------------------------- orçamento global
def list_price_usd(rec: dict) -> float:
    """US$ a preço de lista: o ``cost.total`` do pi (estimativa, critério do
    coordenador); se vier 0 ou ausente, a tabela local do sonnet-4-6."""
    pi_cost = rec.get("cost_total")
    if (
        isinstance(pi_cost, (int, float))
        and not isinstance(pi_cost, bool)
        and pi_cost > 0
    ):
        return float(pi_cost)
    return sum(float(rec.get(k) or 0) * PRICE[k] for k in PRICE) / 1_000_000


class GlobalBudgetExceeded(LLMBudgetExceeded):
    """Teto global (chamadas ou US$ de lista) do AIOPS-114."""


class LedgerRefused(GlobalBudgetExceeded):
    """Ledger recusado: STOP gravado, ledger sumiu/encolheu ou outro processo."""


def is_global_stop(exc: BaseException) -> bool:
    return isinstance(exc, (PiHardStop, GlobalBudgetExceeded))


#: Estimativa mínima da próxima chamada (US$ de lista) para o teto (P2-6):
#: ~5k tokens de entrada + 1,5k de saída no sonnet-4-6 ≈ US$ 0,04.
DEFAULT_NEXT_CALL_USD = 0.05

_LOCKS: dict[str, Any] = {}


def anchor_path(ledger: pathlib.Path) -> pathlib.Path:
    """Âncora FORA da pasta do ledger: apagar a pasta não zera a contagem."""
    led = ledger.resolve()
    return led.parent.parent / f".aiops114-anchor-{led.parent.name}-{led.name}"


def _acquire_lock(ledger: pathlib.Path) -> None:
    import fcntl

    key = str(ledger.resolve())
    if key in _LOCKS:
        return
    lock = anchor_path(ledger).with_name(anchor_path(ledger).name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fh = lock.open("a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        fh.close()
        raise LedgerRefused(
            f"ledger lock held by another process: {lock.name}"
        ) from exc
    _LOCKS[key] = fh


def release_ledger_locks() -> None:
    import fcntl

    for fh in _LOCKS.values():
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()
    _LOCKS.clear()


class GlobalBudget:
    """Envolve o PiLLMClient; teto e parada dura persistidos em ``ledger``.

    - Trava de arquivo (flock) por ledger: um segundo PROCESSO é recusado.
    - Âncora fora da pasta do ledger com o nº de linhas já escritas: ledger
      sumido ou encolhido depois de qualquer chamada (inclusive o smoke) = recusa.
    - ``PiHardStop`` grava uma linha ``{"stop": ...}``; com ela no ledger,
      nenhuma instância nova (nem esta) chama o provider de novo.
    - Teto em US$: gasto acumulado + estimativa da próxima chamada (o maior
      custo já visto, no mínimo ``DEFAULT_NEXT_CALL_USD``) não pode passar do teto.
    """

    def __init__(
        self,
        inner: Any,
        ledger: pathlib.Path,
        *,
        max_calls: int,
        max_usd: float,
        run_id: str,
    ) -> None:
        self.inner, self.ledger, self.run_id = inner, ledger, run_id
        self.max_calls, self.max_usd = max_calls, max_usd
        self.calls, self.usd, self.max_seen = 0, 0.0, 0.0
        self.stopped: str | None = None
        _acquire_lock(ledger)
        lines = ledger.read_text().splitlines() if ledger.exists() else []
        try:
            rows = [json.loads(x) for x in lines if x.strip()]
        except json.JSONDecodeError as exc:
            raise LedgerRefused(f"corrupt ledger {ledger.name}: {exc}") from exc
        anchor = anchor_path(ledger)
        expected = 0
        if anchor.exists():
            try:
                expected = int(anchor.read_text().strip() or 0)
            except ValueError as exc:
                raise LedgerRefused(f"corrupt anchor {anchor.name}: {exc}") from exc
        if expected and not ledger.exists():
            raise LedgerRefused(f"ledger vanished after {expected} rows: {ledger.name}")
        if len(rows) < expected:
            raise LedgerRefused(f"ledger shrank: {len(rows)} rows < anchor {expected}")
        for row in rows:
            if row.get("stop"):
                self.stopped = str(row["stop"])
                continue
            self.calls += 1
            cost = float(row.get("list_usd") or 0.0)
            self.usd += cost
            self.max_seen = max(self.max_seen, cost)
        self._rows = len(rows)
        if self.stopped:
            raise LedgerRefused(f"STOP marker in ledger: {self.stopped}")

    def _append(self, row: dict) -> None:
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._rows += 1
        anchor_path(self.ledger).write_text(str(self._rows))

    def _check_caps(self) -> None:
        if self.stopped:
            raise LedgerRefused(f"STOP marker in ledger: {self.stopped}")
        if self.calls >= self.max_calls:
            raise GlobalBudgetExceeded(
                f"global budget reached: calls={self.calls}/{self.max_calls}"
            )
        estimate = max(self.max_seen, DEFAULT_NEXT_CALL_USD)
        if self.usd + estimate > self.max_usd:
            raise GlobalBudgetExceeded(
                f"global budget: list_usd={self.usd:.4f} + next-call estimate "
                f"{estimate:.4f} > {self.max_usd}"
            )

    def create_message(self, **kwargs: Any) -> Any:
        self._check_caps()
        self.calls += 1
        before = len(getattr(self.inner, "records", []))
        row: dict[str, Any] = {"run_id": self.run_id, "t": time.time(), "ok": False}
        try:
            response = self.inner.create_message(**kwargs)
            row["ok"] = True
            return response
        except PiHardStop as exc:
            row["hard_stop"] = str(exc)
            self.stopped = str(exc)
            raise
        finally:
            records = getattr(self.inner, "records", [])
            if len(records) > before:
                rec = records[-1]
                for k in (
                    "input",
                    "output",
                    "cache_read",
                    "cache_write",
                    "cost_total",
                    "cost_from_provider",
                ):
                    row[k] = rec.get(k, 0)
                row["list_usd"] = list_price_usd(rec)
                self.usd += row["list_usd"]
                self.max_seen = max(self.max_seen, row["list_usd"])
            self._append(row)
            if self.stopped and "hard_stop" in row:
                self._append(
                    {"stop": self.stopped, "run_id": self.run_id, "t": time.time()}
                )


# ---------------------------------------------------------------- auditoria e pontuação
_UNTRUSTED_BLOCK = re.compile(
    r"<untrusted_data kind=\"[^\"]*\">.*?</untrusted_data>", re.S
)


def audit_texts(records: list[dict]) -> list[str]:
    """Texto NOSSO enviado ao modelo: todos os system prompts, o 1º prompt
    inteiro e o molde dos demais (sem os blocos de dado, que trazem log, saída
    de tool ou texto do próprio modelo)."""
    out: list[str] = []
    for i, rec in enumerate(records):
        out.append(str(rec.get("system") or ""))
        prompt = str(rec.get("prompt") or "")
        out.append(prompt if i == 0 else _UNTRUSTED_BLOCK.sub("", prompt))
    return out


def find_prompt_leaks(sc: Scenario, raw_logs: str, texts: list[str]) -> list[str]:
    """Termos da causa esperada que estão nos nossos textos e NÃO estão nos logs."""
    raw = raw_logs.lower()
    joined = "\n".join(texts).lower()
    return [t for t in sc.leak_terms if t in joined and t not in raw]


def diagnosis_from_llm(diagnosis: dict, records: list[dict]) -> bool:
    """O root_cause final saiu de uma resposta do modelo (não do fallback)."""
    root = diagnosis.get("root_cause") if isinstance(diagnosis, dict) else None
    if not root:
        return False
    escaped = json.dumps(str(root), ensure_ascii=False)[1:-1]
    for rec in records:
        reply = str(rec.get("reply") or "")
        if str(root) in reply or escaped in reply:
            return True
    return False


def auto_score(sid: str, diagnosis: dict) -> bool:
    """Pré-pontuação automática; a final é conferida à mão no RESULTADO."""
    sc = SCENARIOS[sid]
    root = str(diagnosis.get("root_cause") or "").lower()
    if not re.search(sc.mechanism, root):
        return False
    affected = [str(s).lower() for s in diagnosis.get("affected_services") or []]
    return sc.service in root or (bool(affected) and affected[0] == sc.service)


# ---------------------------------------------------------------- execução
def _config():
    os.environ["AIOPS_LLM_MODEL"] = MODEL  # resolve_llm_model → modelo pinado
    from config.loader import load_config

    return load_config()


def build_report(sc: Scenario, config) -> tuple[Any, list[Row]]:
    from pipeline.aggregator import Aggregator

    rows = rows_for(sc)
    agg = Aggregator(
        sigma_threshold=config.thresholds.sigma_threshold,
        baseline_ratio=config.thresholds.baseline_ratio,
        percentile_threshold=config.thresholds.percentile_threshold,
        max_hops=config.thresholds.max_hops,
    )
    return agg.process(to_log_entries(rows), [], []), rows


def _save(name: str, data: Any) -> pathlib.Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    return path


def cmd_heuristic(args) -> int:
    from agents.diagnoser import DiagnosisAgent

    config = _config()
    out, bad = {}, []
    for sid, sc in SCENARIOS.items():
        if not sc.export.exists():
            print(f"{sid}: export ausente ({sc.export.name}) — pulado")
            continue
        report, rows = build_report(sc, config)
        t0 = time.monotonic()
        diag = DiagnosisAgent().heuristic_diagnosis(report)
        dt = time.monotonic() - t0
        ok = auto_score(sid, diag)
        out[sid] = {
            "lines": len(rows),
            "seconds": round(dt, 4),
            "auto_score": ok,
            "diagnosis": diag,
        }
        sane = sc.heuristic_113 is None or str(diag.get("root_cause", "")).startswith(
            sc.heuristic_113
        )
        if not sane:
            bad.append(sid)
        print(
            f"{sid}: lines={len(rows)} {'ACERTA' if ok else 'ERRA'} "
            f"{'' if sane else '[DIFERE DO 113] '}| {diag.get('root_cause')}"
        )
    _save("heuristic.json", out)
    if bad:
        print(f"SANIDADE FALHOU (replay não reproduz o 113): {bad}. PARE.")
        return 1
    return 0


def _require_no_api_key() -> None:
    if "ANTHROPIC_API_KEY" in os.environ:
        sys.exit(
            "ANTHROPIC_API_KEY presente no ambiente: rode com env -u ANTHROPIC_API_KEY"
        )


def _pi_client():
    from adapters.llm.pi_client import PiLLMClient

    return PiLLMClient(
        provider=PROVIDER, model=MODEL, extensions=(_claude_code_extension(),)
    )


_BILLING_TERMS = (
    "billing",
    "credits",
    "credit",
    "extra usage",
    "overage",
    "isusingoverage",
    "créditos",
    "cobrança",
)


def billing_mentions(raw: str) -> list[dict]:
    """Linhas da saída bruta do pi que citam cobrança/créditos (minúsculas)."""
    hits = []
    for n, line in enumerate(raw.splitlines(), 1):
        low = line.lower()
        for term in _BILLING_TERMS:
            if term in low:
                hits.append({"line": n, "term": term, "text": line[:300]})
    return hits


class _CaptureOnly:
    """LLMClient que só guarda a 1ª chamada e aborta (nada é enviado)."""

    is_budget_wrapper = True  # o orchestrator não aplica o contador interno

    def __init__(self) -> None:
        self.kwargs: dict | None = None

    def create_message(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        raise GlobalBudgetExceeded("capture-only: request captured, not sent")


def smoke_request(sc: Scenario, config) -> dict:
    """A chamada de PLANO exata que o orchestrator faria neste cenário."""
    from agents.skill_router import DEFAULT_SKILL
    from app.builders import build_agent_orchestrator
    from rag.memory import IncidentMemoryDB

    report, _rows = build_report(sc, config)
    cap = _CaptureOnly()
    with tempfile.TemporaryDirectory(prefix="aiops114-mem-") as tmp:
        memory = IncidentMemoryDB(db_path=str(pathlib.Path(tmp) / "m.db"))
        orch = build_agent_orchestrator(config, client=cap, memory_db=memory)
        tags = orch._extract_tags(report)
        services = list(getattr(report, "affected_services", set()))
        skill = (
            orch.skill_router.route(tags, services)
            if orch.skill_router
            else DEFAULT_SKILL
        )
        try:
            orch._generate_plan(report, skill, [])
        except GlobalBudgetExceeded as exc:
            # Parada ESPERADA: _CaptureOnly guarda o pedido e aborta antes de enviar.
            print(
                f"smoke: pedido de plano capturado sem enviar ({exc})", file=sys.stderr
            )
    if cap.kwargs is None:
        raise RuntimeError("orchestrator did not build a plan request")
    kw = dict(cap.kwargs)
    kw.pop("investigation", None)
    return kw


def cmd_smoke(args) -> int:
    _require_no_api_key()
    sc = SCENARIOS[args.scenario]
    if not sc.sid.startswith("113-"):
        raise SystemExit("smoke só em cenário do 113 (exports já existentes)")
    kw = smoke_request(sc, _config())
    pi = _pi_client()
    error = None
    global_stop = False
    resp = None
    try:
        budget = GlobalBudget(
            pi, LEDGER, max_calls=MAX_CALLS_TOTAL, max_usd=MAX_USD_TOTAL, run_id="smoke"
        )
        resp = budget.create_message(**kw)
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        global_stop = is_global_stop(exc)
    raw = getattr(pi, "last_raw", None) or {}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "smoke-raw-stdout.jsonl").write_text(str(raw.get("stdout") or ""))
    (RESULTS / "smoke-raw-stderr.txt").write_text(str(raw.get("stderr") or ""))
    ledger_rows = LEDGER.read_text().splitlines() if LEDGER.exists() else []
    rec = pi.records[-1] if pi.records else {}
    shown = {
        "scenario": sc.sid,
        "error": error,
        "provider": getattr(resp, "provider", rec.get("provider")),
        "model_requested": kw.get("model"),
        "model": getattr(resp, "model", rec.get("model")),
        "response_model": rec.get("response_model"),
        "usage_raw_do_pi": getattr(resp, "raw_usage", None),
        "cost_total": getattr(resp, "cost_total", rec.get("cost_total")),
        "duration_s": rec.get("duration_s"),
        "returncode": raw.get("returncode"),
        "billing_mentions": billing_mentions(
            str(raw.get("stdout") or "") + "\n" + str(raw.get("stderr") or "")
        ),
        "ledger_line": json.loads(ledger_rows[-1]) if ledger_rows else None,
        "ledger_rows": len(ledger_rows),
        "list_usd_equivalente": round(list_price_usd(rec), 6) if rec else None,
        "prompt_chars": len(kw["messages"][0]["content"]),
        "reply": rec.get("reply"),
    }
    _save("smoke.json", shown)
    print(json.dumps(shown, ensure_ascii=False, indent=2))
    if error:
        return 2 if global_stop else 1
    return 0


def run_one(sid: str, rnd: int, config) -> dict:
    from adapters.llm.counting_client import CountingLLMClient
    from app.builders import build_agent_orchestrator, build_detector_agent
    from rag.memory import IncidentMemoryDB

    sc = SCENARIOS[sid]
    report, rows = build_report(sc, config)
    raw_text = "\n".join(r.line for r in rows)
    pi = _pi_client()
    budget = GlobalBudget(
        pi,
        LEDGER,
        max_calls=MAX_CALLS_TOTAL,
        max_usd=MAX_USD_TOTAL,
        run_id=f"{sid}#{rnd}",
    )
    counting = CountingLLMClient(budget, max_calls=MAX_CALLS_PER_DIAG)
    result: dict[str, Any] = {
        "scenario": sid,
        "round": rnd,
        "lines": len(rows),
        "invalid": [],
    }
    with tempfile.TemporaryDirectory(prefix="aiops114-mem-") as tmp:
        memory = IncidentMemoryDB(db_path=str(pathlib.Path(tmp) / "m.db"))
        orch = build_agent_orchestrator(config, client=counting, memory_db=memory)
        detection = {**build_detector_agent(config).detect(report), "is_incident": True}
        t0 = time.monotonic()
        try:
            outcome = orch.run(report, None, detection=detection)
            diag = outcome.diagnosis or {}
            result["hypothesis"] = outcome.plan.hypothesis
        except Exception as exc:
            if is_global_stop(exc):
                raise
            diag = {}
            result["invalid"].append(f"run raised {type(exc).__name__}: {exc}")
        result["seconds"] = round(time.monotonic() - t0, 2)
    recs = pi.records
    result["diagnosis"] = diag
    result["calls"] = counting.calls
    result["tokens_in"] = sum(
        r["input"] + r["cache_read"] + r["cache_write"] for r in recs
    )
    result["tokens_out"] = sum(r["output"] for r in recs)
    result["cost_total_pi"] = sum(r["cost_total"] for r in recs)
    result["list_usd"] = round(sum(list_price_usd(r) for r in recs), 5)
    if pi.errors:
        result["invalid"].append(f"pi call errors: {pi.errors}")
    if diag and not diagnosis_from_llm(diag, recs):
        result["invalid"].append("root_cause não veio de resposta do LLM (fallback)")
    leaks = find_prompt_leaks(sc, raw_text, audit_texts(recs))
    if leaks:
        result["invalid"].append(f"prompt leak: {leaks}")
    result["auto_score"] = auto_score(sid, diag) if diag else False
    _save(f"llm-{sid}-r{rnd}.json", result)
    _save(f"llm-{sid}-r{rnd}-prompts.json", recs)
    return result


def cmd_llm(args) -> int:
    _require_no_api_key()
    config = _config()
    sids = args.only or list(SCENARIOS)
    for sid in sids:
        if not SCENARIOS[sid].export.exists():
            print(f"{sid}: export ausente — PARE")
            return 1
    for rnd in range(1, args.rounds + 1):
        for sid in sids:
            if (RESULTS / f"llm-{sid}-r{rnd}.json").exists():
                print(f"{sid} r{rnd}: já feito — pulado")
                continue
            try:
                res = run_one(sid, rnd, config)
            except Exception as exc:  # noqa: BLE001
                if is_global_stop(exc):
                    print(f"PARADA DURA: {type(exc).__name__}: {exc}")
                    return 2
                raise
            tag = (
                "INVÁLIDA"
                if res["invalid"]
                else ("ACERTA" if res["auto_score"] else "ERRA")
            )
            print(
                f"{sid} r{rnd}: {tag} calls={res['calls']} {res['seconds']}s "
                f"US${res['list_usd']} | {res['diagnosis'].get('root_cause')}"
            )
    return 0


def _read_json(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"corrupt or unreadable result {path.name}: {exc}") from exc


def cmd_summary(args) -> int:
    heur = (
        _read_json(RESULTS / "heuristic.json")
        if (RESULTS / "heuristic.json").exists()
        else {}
    )
    rows = []
    for sid in SCENARIOS:
        runs = [_read_json(p) for p in sorted(RESULTS.glob(f"llm-{sid}-r[0-9].json"))]
        valid = [r for r in runs if not r["invalid"]]
        hits = sum(r["auto_score"] for r in valid)
        h = heur.get(sid, {})
        rows.append(
            {
                "scenario": sid,
                "heuristic": h.get("auto_score"),
                "heuristic_s": h.get("seconds"),
                "llm_hits": hits,
                "llm_valid": len(valid),
                "llm_runs": len(runs),
                "llm_s": [r["seconds"] for r in runs],
                "calls": [r["calls"] for r in runs],
                "tokens_in": sum(r["tokens_in"] for r in runs),
                "tokens_out": sum(r["tokens_out"] for r in runs),
                "list_usd": round(sum(r["list_usd"] for r in runs), 4),
                "cost_total_pi": sum(r["cost_total_pi"] for r in runs),
                "roots": [r["diagnosis"].get("root_cause") for r in runs],
            }
        )
    _save("summary.json", rows)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=(__doc__ or "AIOPS-114 replay").splitlines()[0]
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("heuristic")
    sm = sub.add_parser("smoke")
    sm.add_argument("--scenario", default="113-r2", choices=list(SCENARIOS))
    p = sub.add_parser("llm")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--only", nargs="*", choices=list(SCENARIOS))
    sub.add_parser("summary")
    args = ap.parse_args(argv)
    return {
        "heuristic": cmd_heuristic,
        "smoke": cmd_smoke,
        "llm": cmd_llm,
        "summary": cmd_summary,
    }[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
