"""Auto-telemetria do agente (ST1): chamadas LLM, tokens, latência, escaladas.

Puro e sem dependências externas: contadores em memória + texto no formato de
exposição Prometheus (mesmo estilo de ``infra/metrics-exporter/exporter.py``).
Alimentado por ``CountingLLMClient`` (LLM) e ``TelemetryEscalationHook``
(escaladas); lido pelo endpoint ``/api/v1/metrics/agent``.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from typing import Any, Generic, TypeVar

#: Janela máxima de amostras de latência mantidas (evita crescimento ilimitado).
MAX_LATENCY_SAMPLES = 10_000


def extract_usage(response: object) -> tuple[int, int] | None:
    """Lê ``(input_tokens, output_tokens)`` de ``response.usage``.

    ``None`` quando a resposta não tem ``.usage`` ou os campos não são inteiros
    (ex.: resposta mockada) — nunca levanta.
    """
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    in_tok = getattr(usage, "input_tokens", None)
    out_tok = getattr(usage, "output_tokens", None)
    if not isinstance(in_tok, int) or isinstance(in_tok, bool):
        in_tok = None
    if not isinstance(out_tok, int) or isinstance(out_tok, bool):
        out_tok = None
    if in_tok is None and out_tok is None:
        return None
    return (in_tok or 0, out_tok or 0)


def _percentile(sorted_values: list[float], p: int) -> float:
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    k = (p / 100) * (n - 1)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return sorted_values[int(k)]
    return sorted_values[f] + (sorted_values[c] - sorted_values[f]) * (k - f)


class AgentTelemetry:
    """Agregador thread-safe das métricas do agente."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.llm_calls_total = 0
        self.llm_calls_without_usage = 0
        self.tokens_input_total = 0
        self.tokens_output_total = 0
        self.escalations_total = 0
        self._latencies: list[float] = []
        self._latency_sum = 0.0

    def record_llm_call(
        self, latency_seconds: float, usage: tuple[int, int] | None
    ) -> None:
        with self._lock:
            self.llm_calls_total += 1
            self._latency_sum += latency_seconds
            self._latencies.append(latency_seconds)
            if len(self._latencies) > MAX_LATENCY_SAMPLES:
                del self._latencies[: len(self._latencies) - MAX_LATENCY_SAMPLES]
            if usage is None:
                self.llm_calls_without_usage += 1
            else:
                self.tokens_input_total += usage[0]
                self.tokens_output_total += usage[1]

    def record_escalation(self) -> None:
        with self._lock:
            self.escalations_total += 1

    def get_latency_distribution(self) -> dict[str, float | None]:
        with self._lock:
            values = sorted(self._latencies)
        if not values:
            return {"p50": None, "p90": None, "p99": None}
        return {
            "p50": round(_percentile(values, 50), 6),
            "p90": round(_percentile(values, 90), 6),
            "p99": round(_percentile(values, 99), 6),
        }

    def get_summary(self) -> dict[str, Any]:
        with self._lock:
            calls = self.llm_calls_total
            summary: dict[str, Any] = {
                "agent_llm_calls_total": calls,
                "agent_llm_tokens_total": {
                    "input": self.tokens_input_total,
                    "output": self.tokens_output_total,
                },
                "agent_llm_calls_without_usage": self.llm_calls_without_usage,
                "agent_escalations_total": self.escalations_total,
                "agent_llm_latency_sum_seconds": round(self._latency_sum, 6),
            }
        summary["agent_llm_latency_seconds"] = self.get_latency_distribution()
        return summary

    def to_prometheus(self) -> str:
        """Texto de exposição Prometheus (sem ``prometheus_client``)."""
        s = self.get_summary()
        lat = s["agent_llm_latency_seconds"]
        lines = [
            "# TYPE agent_llm_calls_total counter",
            f"agent_llm_calls_total {s['agent_llm_calls_total']}",
            "# TYPE agent_llm_tokens_total counter",
            f'agent_llm_tokens_total{{type="input"}} '
            f"{s['agent_llm_tokens_total']['input']}",
            f'agent_llm_tokens_total{{type="output"}} '
            f"{s['agent_llm_tokens_total']['output']}",
            "# TYPE agent_llm_latency_seconds summary",
        ]
        for q, key in (("0.5", "p50"), ("0.9", "p90"), ("0.99", "p99")):
            if lat[key] is not None:
                lines.append(f'agent_llm_latency_seconds{{quantile="{q}"}} {lat[key]}')
        lines += [
            f"agent_llm_latency_seconds_sum {s['agent_llm_latency_sum_seconds']}",
            f"agent_llm_latency_seconds_count {s['agent_llm_calls_total']}",
            "# TYPE agent_escalations_total counter",
            f"agent_escalations_total {s['agent_escalations_total']}",
        ]
        return "\n".join(lines) + "\n"


_A = TypeVar("_A")
_B = TypeVar("_B")
_R = TypeVar("_R")


class TelemetryEscalationHook(Generic[_A, _B, _R]):
    """Envolve um hook de escalada ``(a, b) -> R | None`` e conta as escaladas.

    Não altera o resultado nem o dedup do hook interno: só registra quando o
    hook devolve algo (escalada efetiva). Exceções do hook propagam intactas.
    """

    def __init__(
        self, inner: Callable[[_A, _B], _R | None], telemetry: AgentTelemetry
    ) -> None:
        self._inner = inner
        self._telemetry = telemetry

    def __call__(self, a: _A, b: _B) -> _R | None:
        result = self._inner(a, b)
        if result is not None:
            self._telemetry.record_escalation()
        return result


__all__ = [
    "AgentTelemetry",
    "TelemetryEscalationHook",
    "extract_usage",
]
