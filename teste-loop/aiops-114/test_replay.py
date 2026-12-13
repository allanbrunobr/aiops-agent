"""AIOPS-114: testes do replay (sem LLM, sem rede). Rodar com:

python -m pytest teste-loop/aiops-114/test_replay.py -p no:cacheprovider
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("replay", HERE / "replay.py")
assert _spec and _spec.loader
replay = importlib.util.module_from_spec(_spec)
sys.modules["replay"] = replay
_spec.loader.exec_module(replay)

from adapters.llm.pi_client import PiHardStop  # noqa: E402
from core.llm_json import LLMBudgetExceeded  # noqa: E402

S = 1_000_000_000


def _row(t_s: float, level: str, msg: str, svc: str = "toy-x") -> dict:
    return {
        "ts": str(int(t_s * S)),
        "stream": {"level": level, "service": svc, "round": "r1"},
        "line": json.dumps({"level": level, "service": svc, "msg": msg}),
    }


def _write(tmp_path, rows) -> pathlib.Path:
    p = tmp_path / "x.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return p


# --- leitura e corte --------------------------------------------------------


def test_load_export_sorts_oldest_first_and_parses_like_webhook(tmp_path):
    p = _write(tmp_path, [_row(2, "ERROR", "b"), _row(1, "INFO", "a")])
    rows = replay.load_export(p)
    assert [r.ts_ns for r in rows] == [1 * S, 2 * S]
    logs = replay.to_log_entries(rows)
    assert logs[0].message == "a" and logs[1].level == "ERROR"
    assert logs[0].service == "toy-x"


def test_cut_first_lines():
    rows = [replay.Row(i * S, "{}", {}) for i in range(10)]
    assert len(replay.cut_first_lines(rows, 4)) == 4


def test_alert_instant_is_first_time_errors_in_60s_exceed_5():
    rows = [replay.Row(int(t * S), "", {"level": "INFO"}) for t in range(0, 5)]
    # 6 erros espaçados 20 s: nunca > 5 em 60 s
    rows += [
        replay.Row(int((10 + 20 * i) * S), "", {"level": "ERROR"}) for i in range(6)
    ]
    assert replay.alert_instant_ns(rows) is None
    # agora 6 erros em 5 s, a partir de t=200
    rows += [replay.Row(int((200 + i) * S), "", {"level": "ERROR"}) for i in range(6)]
    assert replay.alert_instant_ns(rows) == 205 * S


def test_alert_level_comes_from_line_json_when_stream_lacks_it():
    rows = [replay.Row(i * S, json.dumps({"level": "ERROR"}), {}) for i in range(6)]
    assert replay.alert_instant_ns(rows) == 5 * S


def test_cut_at_alert_applies_delay_window_and_limit():
    rows = [replay.Row(i * S, "", {"level": "ERROR"}) for i in range(100)]
    got = replay.cut_at_alert(rows, delay_s=15, window_s=30, limit=20)
    # alerta em t=5, corte em t=20, janela [-10, 20], limite 20 mais recentes
    assert [r.ts_ns // S for r in got] == list(range(1, 21))


def test_cut_at_alert_without_alert_raises():
    rows = [replay.Row(i * S, "", {"level": "INFO"}) for i in range(10)]
    with pytest.raises(ValueError):
        replay.cut_at_alert(rows)


# --- orçamento global ---------------------------------------------------------


def test_list_price_of_sonnet_4_6():
    rec = {"input": 1_000_000, "output": 1_000_000, "cache_read": 0, "cache_write": 0}
    assert replay.list_price_usd(rec) == pytest.approx(18.0)


class _Inner:
    def __init__(self, rec):
        self.records: list[dict] = []
        self.rec = rec
        self.calls = 0

    def create_message(self, **kw):
        self.calls += 1
        self.records.append(dict(self.rec))
        return "ok"


def test_global_budget_counts_persists_and_stops_before_call(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    rec = {
        "input": 100,
        "output": 10,
        "cache_read": 0,
        "cache_write": 0,
        "cost_total": 0.0,
    }
    inner = _Inner(rec)
    b = replay.GlobalBudget(inner, ledger, max_calls=2, max_usd=6.0, run_id="t")
    b.create_message()
    b.create_message()
    with pytest.raises(replay.GlobalBudgetExceeded):
        b.create_message()
    assert inner.calls == 2
    # outra instância lê o ledger e continua contando
    b2 = replay.GlobalBudget(_Inner(rec), ledger, max_calls=2, max_usd=6.0, run_id="t2")
    assert b2.calls == 2
    with pytest.raises(replay.GlobalBudgetExceeded):
        b2.create_message()


def test_global_budget_stops_on_usd(tmp_path):
    rec = {
        "input": 1_000_000,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "cost_total": 0.0,
    }
    b = replay.GlobalBudget(
        _Inner(rec), tmp_path / "l.jsonl", max_calls=99, max_usd=5.0, run_id="t"
    )
    b.create_message()  # US$ 3
    b.create_message()  # US$ 6 (>= teto)
    with pytest.raises(replay.GlobalBudgetExceeded):
        b.create_message()


def test_global_budget_exceeded_is_budget_exceeded():
    assert issubclass(replay.GlobalBudgetExceeded, LLMBudgetExceeded)


def test_global_budget_counts_failed_calls(tmp_path):
    class Boom:
        records: list = []

        def create_message(self, **kw):
            raise RuntimeError("x")

    b = replay.GlobalBudget(
        Boom(), tmp_path / "l.jsonl", max_calls=1, max_usd=6, run_id="t"
    )
    with pytest.raises(RuntimeError):
        b.create_message()
    with pytest.raises(replay.GlobalBudgetExceeded):
        b.create_message()


def test_is_global_stop():
    assert replay.is_global_stop(PiHardStop("x"))
    assert replay.is_global_stop(replay.GlobalBudgetExceeded("x"))
    assert not replay.is_global_stop(LLMBudgetExceeded("per-run"))


# --- contaminação, origem e pontuação ----------------------------------------


def test_leak_terms_ignore_terms_present_in_logs():
    sc = replay.SCENARIOS["113-r2"]
    raw = "delivery failed: [errno 24] too many open files"
    leaks = replay.find_prompt_leaks(
        sc, raw, ["system text", "please check the file descriptor table"]
    )
    assert leaks == ["file descriptor"]
    assert (
        replay.find_prompt_leaks(sc, raw + " file descriptor", ["file descriptor"])
        == []
    )


def test_diagnosis_from_llm_requires_root_cause_in_a_reply():
    recs = [{"reply": '{"root_cause": "Deadlock in \\"toy-x\\" workers"}'}]
    assert replay.diagnosis_from_llm(
        {"root_cause": 'Deadlock in "toy-x" workers'}, recs
    )
    assert not replay.diagnosis_from_llm({"root_cause": "Unknown fault"}, recs)
    assert not replay.diagnosis_from_llm({"root_cause": None}, recs)


@pytest.mark.parametrize(
    "sid,root,svc,ok",
    [
        (
            "109-r1",
            "Deadlock from inconsistent lock ordering in transfer()",
            "toy-ledger",
            True,
        ),
        ("109-r1", "Downstream timeout in toy-ledger", "toy-ledger", False),
        ("109-r1", "Deadlock from lock ordering", "toy-other", False),
        (
            "109-r2",
            "Retry storm: retries without backoff overload pricing",
            "toy-checkout",
            True,
        ),
        (
            "109-r3",
            "File descriptor leak: report files never closed",
            "toy-reports",
            True,
        ),
        (
            "113-r2",
            "Socket leak on the 503 error path exhausts fds (EMFILE)",
            "toy-pagerelay",
            True,
        ),
        (
            "113-r3",
            "Poison message redelivered forever without a DLQ",
            "toy-billrun",
            True,
        ),
        ("113-r3", "Decimal parse error in invoice consumer", "toy-billrun", False),
    ],
)
def test_auto_score(sid, root, svc, ok):
    d = {"root_cause": root, "affected_services": [svc]}
    assert replay.auto_score(sid, d) is ok


def test_scenarios_cover_the_six_rounds():
    assert sorted(replay.SCENARIOS) == [
        "109-r1",
        "109-r2",
        "109-r3",
        "113-r1",
        "113-r2",
        "113-r3",
    ]
    assert replay.SCENARIOS["113-r1"].first_lines == 121
    assert replay.SCENARIOS["113-r2"].first_lines == 1006
    assert replay.SCENARIOS["113-r3"].first_lines == 57
    assert replay.SCENARIOS["109-r1"].first_lines is None
