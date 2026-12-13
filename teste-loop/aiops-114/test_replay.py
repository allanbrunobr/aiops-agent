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


def _budget(tmp_path, inner, **kw):
    args = {"max_calls": 99, "max_usd": 6.0, "run_id": "t"}
    args.update(kw)
    return replay.GlobalBudget(inner, tmp_path / "ledger.jsonl", **args)


_SMALL = {
    "input": 100,
    "output": 10,
    "cache_read": 0,
    "cache_write": 0,
    "cost_total": 0.0,
}
_BIG = {
    "input": 1_000_000,
    "output": 0,
    "cache_read": 0,
    "cache_write": 0,
    "cost_total": 0.0,
}


@pytest.fixture(autouse=True)
def _release_locks():
    yield
    replay.release_ledger_locks()


def test_global_budget_counts_persists_and_stops_before_call(tmp_path):
    inner = _Inner(_SMALL)
    b = _budget(tmp_path, inner, max_calls=2)
    b.create_message()
    b.create_message()
    with pytest.raises(replay.GlobalBudgetExceeded):
        b.create_message()
    assert inner.calls == 2
    # outra instância lê o ledger e continua contando
    b2 = _budget(tmp_path, _Inner(_SMALL), max_calls=2, run_id="t2")
    assert b2.calls == 2
    with pytest.raises(replay.GlobalBudgetExceeded):
        b2.create_message()


def test_global_budget_usd_cap_includes_next_call_estimate(tmp_path):
    # P2-6: 1a chamada US$ 3; a 2a estimaria +3 (=6 > 5): não é enviada.
    inner = _Inner(_BIG)
    b = _budget(tmp_path, inner, max_usd=5.0)
    b.create_message()
    with pytest.raises(replay.GlobalBudgetExceeded, match="estimate"):
        b.create_message()
    assert inner.calls == 1


def test_first_call_uses_default_estimate(tmp_path):
    inner = _Inner(_SMALL)
    b = _budget(tmp_path, inner, max_usd=replay.DEFAULT_NEXT_CALL_USD / 2)
    with pytest.raises(replay.GlobalBudgetExceeded):
        b.create_message()
    assert inner.calls == 0


def test_global_budget_exceeded_is_budget_exceeded():
    assert issubclass(replay.GlobalBudgetExceeded, LLMBudgetExceeded)


def test_global_budget_counts_failed_calls(tmp_path):
    class Boom:
        records: list = []

        def create_message(self, **kw):
            raise RuntimeError("x")

    b = _budget(tmp_path, Boom(), max_calls=1)
    with pytest.raises(RuntimeError):
        b.create_message()
    with pytest.raises(replay.GlobalBudgetExceeded):
        b.create_message()


# --- P1-2: parada dura persistida, ledger âncora, trava de processo ----------


class _HardStopper:
    records: list = []

    def create_message(self, **kw):
        raise PiHardStop("unexpected provider 'anthropic'")


def test_hard_stop_writes_stop_marker_and_blocks_new_budgets(tmp_path):
    b = _budget(tmp_path, _HardStopper())
    with pytest.raises(PiHardStop):
        b.create_message()
    rows = [json.loads(x) for x in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert any(r.get("stop") for r in rows)
    replay.release_ledger_locks()
    with pytest.raises(replay.LedgerRefused, match="STOP"):
        _budget(tmp_path, _Inner(_SMALL))


def test_hard_stop_also_blocks_the_same_instance(tmp_path):
    b = _budget(tmp_path, _HardStopper())
    with pytest.raises(PiHardStop):
        b.create_message()
    inner = _Inner(_SMALL)
    b.inner = inner
    with pytest.raises(replay.LedgerRefused):
        b.create_message()
    assert inner.calls == 0


def test_refuses_when_ledger_vanished_after_calls(tmp_path):
    _budget(tmp_path, _Inner(_SMALL)).create_message()
    replay.release_ledger_locks()
    (tmp_path / "ledger.jsonl").unlink()
    with pytest.raises(replay.LedgerRefused, match="ledger"):
        _budget(tmp_path, _Inner(_SMALL))


def test_corrupt_ledger_is_refused(tmp_path):
    (tmp_path / "ledger.jsonl").write_text("{not json\n")
    with pytest.raises(replay.LedgerRefused, match="corrupt"):
        _budget(tmp_path, _Inner(_SMALL))


def test_corrupt_anchor_is_refused(tmp_path):
    _budget(tmp_path, _Inner(_SMALL)).create_message()
    replay.release_ledger_locks()
    replay.anchor_path(tmp_path / "ledger.jsonl").write_text("x1")
    with pytest.raises(replay.LedgerRefused, match="anchor"):
        _budget(tmp_path, _Inner(_SMALL))


def test_refuses_when_ledger_shrank(tmp_path):
    b = _budget(tmp_path, _Inner(_SMALL))
    b.create_message()
    b.create_message()
    replay.release_ledger_locks()
    led = tmp_path / "ledger.jsonl"
    led.write_text(led.read_text().splitlines()[0] + "\n")
    with pytest.raises(replay.LedgerRefused):
        _budget(tmp_path, _Inner(_SMALL))


def test_anchor_lives_outside_the_ledger_dir(tmp_path):
    led_dir = tmp_path / "res"
    b = replay.GlobalBudget(
        _Inner(_SMALL), led_dir / "ledger.jsonl", max_calls=9, max_usd=6, run_id="t"
    )
    b.create_message()
    assert replay.anchor_path(led_dir / "ledger.jsonl").parent == tmp_path


def test_second_process_is_refused_by_file_lock(tmp_path):
    import subprocess

    _budget(tmp_path, _Inner(_SMALL))  # este processo segura a trava
    code = (
        "import sys, importlib.util, pathlib;"
        f"sys.path.insert(0, {str(ROOT)!r});"
        f"spec = importlib.util.spec_from_file_location('r', {str(HERE / 'replay.py')!r});"
        "m = importlib.util.module_from_spec(spec); sys.modules['r'] = m;"
        "spec.loader.exec_module(m);"
        "\ntry:\n"
        f"    m.GlobalBudget(None, pathlib.Path({str(tmp_path / 'ledger.jsonl')!r}),"
        " max_calls=1, max_usd=1, run_id='x')\n"
        "except m.LedgerRefused as e:\n    print('REFUSED', e); sys.exit(3)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "lock" in proc.stdout


def test_same_process_can_build_many_budgets(tmp_path):
    _budget(tmp_path, _Inner(_SMALL))
    _budget(tmp_path, _Inner(_SMALL), run_id="t2")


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


# --- smoke: UMA chamada, prompt de plano do orchestrator num cenário do 113 ---


def test_billing_mentions_finds_terms_case_insensitive():
    raw = '{"x": "Claude Code BILLING note"}\nusage credits here\nextra usage\n'
    hits = replay.billing_mentions(raw)
    assert {h["term"] for h in hits} >= {"billing", "credits", "extra usage"}
    assert replay.billing_mentions('{"type":"message_end","text":"ok"}') == []


def test_billing_mentions_ignores_zero_cost_fields():
    raw = '{"cost":{"input":0,"output":0,"total":0}}'
    assert replay.billing_mentions(raw) == []


def test_smoke_messages_are_the_orchestrator_plan_prompt(monkeypatch):
    sc = replay.SCENARIOS["113-r2"]
    kw = replay.smoke_request(sc, replay._config())
    assert kw["model"] == replay.MODEL
    assert "tools" not in kw
    assert len(kw["messages"]) == 1 and kw["messages"][0]["role"] == "user"
    prompt = kw["messages"][0]["content"]
    assert '<untrusted_data kind="incident_summary">' in prompt
    assert "toy-pagerelay" in prompt
    assert kw["system"]  # regra de dado não confiável


def test_smoke_makes_exactly_one_call(tmp_path, monkeypatch):
    calls = []

    class FakePi:
        def __init__(self):
            self.records = []
            self.last_raw = {"stdout": '{"type":"x"}', "stderr": "", "returncode": 0}

        def create_message(self, **kw):
            calls.append(kw)
            self.records.append(
                {
                    "provider": "claude-code",
                    "model": replay.MODEL,
                    "response_model": None,
                    "input": 10,
                    "output": 5,
                    "cache_read": 0,
                    "cache_write": 0,
                    "cost_total": 0.0,
                    "duration_s": 1.0,
                    "reply": "{}",
                    "prompt": kw["messages"][0]["content"],
                    "system": kw.get("system"),
                }
            )

            class R:
                provider, model, cost_total = "claude-code", replay.MODEL, 0.0
                raw_usage = {"input": 10, "output": 5, "cost": {"total": 0}}

            return R()

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(replay, "_pi_client", FakePi)
    monkeypatch.setattr(replay, "RESULTS", tmp_path)
    monkeypatch.setattr(replay, "LEDGER", tmp_path / "ledger.jsonl")
    rc = replay.main(["smoke", "--scenario", "113-r2"])
    assert rc == 0
    assert len(calls) == 1
    shown = json.loads((tmp_path / "smoke.json").read_text())
    assert shown["scenario"] == "113-r2"
    assert shown["billing_mentions"] == []
    assert shown["ledger_line"]["run_id"] == "smoke"
    assert (tmp_path / "smoke-raw-stdout.jsonl").exists()


# --- critério de cobrança (opção 1): o smoke real soma ao teto ---------------


def test_real_smoke_reply_adds_its_list_cost_to_the_budget(tmp_path):
    from adapters.llm.pi_client import PiLLMClient, PiRunResult

    end = json.loads(
        (ROOT / "tests/fixtures/aiops114/smoke_message_end.json").read_text()
    )
    out = json.dumps({"type": "agent_start"}) + "\n" + json.dumps(end) + "\n"

    def runner(cmd, *, env, cwd, timeout):
        return PiRunResult(0, out, "")

    pi = PiLLMClient(model=replay.MODEL, runner=runner)
    b = _budget(tmp_path, pi)
    b.create_message(
        model=replay.MODEL,
        max_tokens=1024,
        system="S",
        messages=[{"role": "user", "content": "P"}],
    )
    row = json.loads((tmp_path / "ledger.jsonl").read_text().splitlines()[-1])
    assert row["ok"] is True
    assert row["cost_total"] == pytest.approx(0.017823)
    assert row["list_usd"] == pytest.approx(0.017823)
    assert row["cost_from_provider"] is False
    assert b.usd == pytest.approx(0.017823)
    assert "stop" not in row and "hard_stop" not in row


def test_list_usd_prefers_pi_cost_total_over_local_table():
    rec = {
        "input": 901,
        "output": 1008,
        "cache_read": 0,
        "cache_write": 0,
        "cost_total": 0.5,
    }
    assert replay.list_price_usd(rec) == pytest.approx(0.5)
    rec0 = {
        "input": 1_000_000,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "cost_total": 0.0,
    }
    assert replay.list_price_usd(rec0) == pytest.approx(3.0)


# --- P2 (a): brutos do pi, âncora e trava fora do git -------------------------


@pytest.mark.parametrize(
    "rel",
    [
        "teste-loop/aiops-114/resultados/smoke-raw-stdout.jsonl",
        "teste-loop/aiops-114/resultados/smoke-raw-stderr.txt",
        "teste-loop/aiops-114/resultados/smoke.json",
        "teste-loop/aiops-114/resultados/ledger.jsonl",
        "teste-loop/aiops-114/resultados/llm-113-r1-r1-raw.txt",
        "teste-loop/aiops-114/.aiops114-anchor-resultados-ledger.jsonl",
        "teste-loop/aiops-114/.aiops114-anchor-resultados-ledger.jsonl.lock",
    ],
)
def test_raw_outputs_anchor_and_lock_are_git_ignored(rel):
    import subprocess

    proc = subprocess.run(
        ["git", "check-ignore", "-q", rel], cwd=ROOT, capture_output=True
    )
    assert proc.returncode == 0, f"{rel} is not git-ignored"


@pytest.mark.parametrize(
    "rel",
    [
        "teste-loop/aiops-114/resultados/heuristic.json",
        "teste-loop/aiops-114/resultados/llm-113-r1-r1.json",
        "teste-loop/aiops-114/resultados/summary.json",
    ],
)
def test_result_summaries_stay_trackable(rel):
    import subprocess

    proc = subprocess.run(
        ["git", "check-ignore", "-q", rel], cwd=ROOT, capture_output=True
    )
    assert proc.returncode == 1, f"{rel} should not be git-ignored"


# --- P2 (d): código de saída por is_global_stop; GlobalBudget dentro do try ---


def _smoke_env(monkeypatch, tmp_path, pi_factory):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(replay, "_pi_client", pi_factory)
    monkeypatch.setattr(replay, "RESULTS", tmp_path)
    monkeypatch.setattr(replay, "LEDGER", tmp_path / "ledger.jsonl")


class _NoCallPi:
    def __init__(self):
        self.records: list = []
        self.last_raw = None

    def create_message(self, **kw):
        raise AssertionError("must not be called")


def test_smoke_refused_ledger_exits_2_and_does_not_call(tmp_path, monkeypatch):
    _smoke_env(monkeypatch, tmp_path, _NoCallPi)
    (tmp_path / "ledger.jsonl").write_text('{"stop": "x"}\n')
    assert replay.main(["smoke", "--scenario", "113-r2"]) == 2
    shown = json.loads((tmp_path / "smoke.json").read_text())
    assert "LedgerRefused" in shown["error"]


def test_smoke_exit_code_uses_is_global_stop_not_the_name(tmp_path, monkeypatch):
    class Weird(PiHardStop):
        pass

    Weird.__name__ = "Something"

    class StopPi(_NoCallPi):
        def create_message(self, **kw):
            raise Weird("x")

    _smoke_env(monkeypatch, tmp_path, StopPi)
    assert replay.main(["smoke", "--scenario", "113-r2"]) == 2


def test_smoke_common_error_exits_1(tmp_path, monkeypatch):
    class HardName(_NoCallPi):
        def create_message(self, **kw):
            raise RuntimeError("HardStop Budget Ledger words in message")

    _smoke_env(monkeypatch, tmp_path, HardName)
    assert replay.main(["smoke", "--scenario", "113-r2"]) == 1
