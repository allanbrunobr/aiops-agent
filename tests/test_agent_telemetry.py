"""ST1: auto-telemetria do agente (tokens, latência, escaladas)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from adapters.llm.counting_client import CountingLLMClient, LLMBudgetExceeded
from core.agent_telemetry import (
    AgentTelemetry,
    TelemetryEscalationHook,
    extract_usage,
)
from interfaces.http.api.metrics import get_agent_telemetry, router

pytestmark = pytest.mark.unit


class _FakeLLM:
    def __init__(self, response: object = None, fail: bool = False) -> None:
        self.response = response
        self.fail = fail

    def create_message(self, **kwargs: Any) -> Any:
        if self.fail:
            raise RuntimeError("boom")
        return self.response


def _resp(i: int, o: int) -> SimpleNamespace:
    return SimpleNamespace(usage=SimpleNamespace(input_tokens=i, output_tokens=o))


def test_token_capture_with_usage() -> None:
    t = AgentTelemetry()
    c = CountingLLMClient(_FakeLLM(_resp(100, 20)), max_calls=5, telemetry=t)
    c.create_message(model="m")
    c.create_message(model="m")
    s = t.get_summary()
    assert s["agent_llm_calls_total"] == 2
    assert s["agent_llm_tokens_total"] == {"input": 200, "output": 40}
    assert s["agent_llm_calls_without_usage"] == 0


@pytest.mark.parametrize(
    "response",
    ["texto", SimpleNamespace(), SimpleNamespace(usage=None), object()],
)
def test_response_without_usage_is_guarded(response: object) -> None:
    t = AgentTelemetry()
    c = CountingLLMClient(_FakeLLM(response), max_calls=5, telemetry=t)
    assert c.create_message() is response
    s = t.get_summary()
    assert s["agent_llm_calls_total"] == 1
    assert s["agent_llm_tokens_total"] == {"input": 0, "output": 0}
    assert s["agent_llm_calls_without_usage"] == 1


def test_extract_usage_ignores_non_int_fields() -> None:
    weird = SimpleNamespace(usage=SimpleNamespace(input_tokens="x", output_tokens=True))
    assert extract_usage(weird) is None
    partial = SimpleNamespace(usage=SimpleNamespace(input_tokens=7))
    assert extract_usage(partial) == (7, 0)


def test_latency_is_measured_with_monotonic(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter([10.0, 10.5])
    monkeypatch.setattr(
        "adapters.llm.counting_client.time.monotonic", lambda: next(ticks)
    )
    t = AgentTelemetry()
    CountingLLMClient(_FakeLLM(_resp(1, 1)), max_calls=2, telemetry=t).create_message()
    dist = t.get_latency_distribution()
    assert dist["p50"] == pytest.approx(0.5)
    assert t.get_summary()["agent_llm_latency_sum_seconds"] == pytest.approx(0.5)


def test_latency_distribution_empty_and_multi() -> None:
    t = AgentTelemetry()
    assert t.get_latency_distribution() == {"p50": None, "p90": None, "p99": None}
    for v in (1.0, 2.0, 3.0, 4.0, 5.0):
        t.record_llm_call(v, None)
    d = t.get_latency_distribution()
    assert d["p50"] == 3.0
    assert d["p90"] == pytest.approx(4.6)


def test_inner_failure_is_recorded_and_propagates() -> None:
    t = AgentTelemetry()
    c = CountingLLMClient(_FakeLLM(fail=True), max_calls=2, telemetry=t)
    with pytest.raises(RuntimeError):
        c.create_message()
    assert c.calls == 1
    assert t.get_summary()["agent_llm_calls_total"] == 1
    assert t.get_summary()["agent_llm_calls_without_usage"] == 1


def test_budget_unchanged_and_blocked_call_not_recorded() -> None:
    t = AgentTelemetry()
    c = CountingLLMClient(_FakeLLM(_resp(1, 1)), max_calls=2, telemetry=t)
    assert c.is_budget_wrapper is True
    c.create_message()
    c.create_message()
    with pytest.raises(LLMBudgetExceeded):
        c.create_message()
    assert c.calls == 2
    assert c.remaining == 0
    assert t.get_summary()["agent_llm_calls_total"] == 2
    with pytest.raises(ValueError):
        CountingLLMClient(_FakeLLM(), max_calls=0, telemetry=t)


def test_without_telemetry_behaves_as_before() -> None:
    c = CountingLLMClient(_FakeLLM("r"), max_calls=1)
    assert c.telemetry is None
    assert c.create_message() == "r"


def test_escalation_hook_counts_only_effective_escalations() -> None:
    t = AgentTelemetry()
    results: list[str | None] = ["esc", None, "esc"]

    def inner(a: int, b: int) -> str | None:
        return results.pop(0)

    hook = TelemetryEscalationHook(inner, t)
    assert [hook(1, 2), hook(1, 2), hook(1, 2)] == ["esc", None, "esc"]
    assert t.get_summary()["agent_escalations_total"] == 2


def test_prometheus_text() -> None:
    t = AgentTelemetry()
    t.record_llm_call(0.2, (10, 5))
    t.record_escalation()
    text = t.to_prometheus()
    assert "agent_llm_calls_total 1" in text
    assert 'agent_llm_tokens_total{type="input"} 10' in text
    assert 'agent_llm_tokens_total{type="output"} 5' in text
    assert 'agent_llm_latency_seconds{quantile="0.5"} 0.2' in text
    assert "agent_llm_latency_seconds_count 1" in text
    assert "agent_escalations_total 1" in text


def test_latency_samples_are_bounded() -> None:
    t = AgentTelemetry()
    for _ in range(10_050):
        t.record_llm_call(0.1, None)
    assert t.get_summary()["agent_llm_calls_total"] == 10_050
    assert len(t._latencies) == 10_000


def _app(t: AgentTelemetry) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_agent_telemetry] = lambda: t
    return app


@pytest.mark.asyncio
async def test_endpoint_json_and_prometheus() -> None:
    t = AgentTelemetry()
    t.record_llm_call(0.3, (11, 4))
    t.record_escalation()
    async with AsyncClient(
        transport=ASGITransport(app=_app(t)), base_url="http://test"
    ) as client:
        r = await client.get("/api/v1/metrics/agent")
        assert r.status_code == 200
        body = r.json()
        assert body["agent_llm_calls_total"] == 1
        assert body["agent_llm_tokens_total"] == {"input": 11, "output": 4}
        assert body["agent_escalations_total"] == 1
        p = await client.get("/api/v1/metrics/agent/prometheus")
        assert p.status_code == 200
        assert p.headers["content-type"].startswith("text/plain")
        assert "agent_llm_calls_total 1" in p.text
