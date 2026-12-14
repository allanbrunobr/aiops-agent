"""AIOPS-101 A5(e) — o nome do serviço não pode escolher a ação do mitigator.

O mitigator escolhia o padrão por substring no ``root_cause`` (``cpu``,
``memory``...). A heurística escreve o nome do serviço no ``root_cause``, então
um serviço chamado ``payments-cpu`` virava ``kubectl scale`` mesmo sem LLM.

Unit, sem rede, sem LLM. Nomes de serviço e mensagens são fictícios.
"""

from __future__ import annotations

import datetime
import io
from contextlib import redirect_stdout

import pytest

from agents.diagnoser import DiagnosisAgent
from agents.mitigator import FAULT_FAMILIES, MitigationAgent
from data.models import LogEntry
from pipeline.aggregator import Aggregator

T0 = datetime.datetime(2026, 12, 12, 10, 0, 0, tzinfo=datetime.timezone.utc)


def _diagnose(svc: str, errors: list[str], level: str = "ERROR") -> dict:
    rows = [("INFO", f"handled request {i} ok in {10 + i}ms") for i in range(20)]
    rows += [(level, msg) for msg in errors]
    logs = [
        LogEntry(
            timestamp=T0 + datetime.timedelta(milliseconds=100 * i),
            level=lvl,
            service=svc,
            message=msg,
        )
        for i, (lvl, msg) in enumerate(rows)
    ]
    with redirect_stdout(io.StringIO()):
        report = Aggregator().process(logs, [], [])
    return DiagnosisAgent().heuristic_diagnosis(report)


UNKNOWN = [f"ledger rejected entry {i} with code E42" for i in range(12)]
TIMEOUTS = [f"request {i} timed out after 30s" for i in range(12)]
OOM = [f"java.lang.OutOfMemoryError: Java heap space in worker {i}" for i in range(12)]
POOL = [f"Connection pool exhausted, max=50, waiting={i}" for i in range(12)]
EMFILE = [f"accept failed: EMFILE (Too many open files) fd={i}" for i in range(12)]


def _propose(diagnosis: dict) -> dict:
    return MitigationAgent().propose(diagnosis)


# ------------------------------------------------ heurística (modo --no-llm)
@pytest.mark.unit
class TestHeuristicServiceNameDoesNotPickAction:
    def test_payments_cpu_unknown_fault_is_not_scale(self) -> None:
        d = _diagnose("payments-cpu", UNKNOWN)
        assert d["fault_family"] == "unknown"
        out = _propose(d)
        assert out["pattern_matched"] == "unknown", out["pattern_matched"]
        assert "scale" not in out["action"].command

    def test_x_memory_timeouts_is_timeout_not_memory(self) -> None:
        d = _diagnose("x-memory", TIMEOUTS)
        assert d["fault_family"] == "timeout"
        assert _propose(d)["pattern_matched"] == "timeout"

    def test_memory_leak_in_x_cpu_is_memory(self) -> None:
        d = _diagnose("x-cpu", OOM)
        assert d["fault_family"] == "memory"
        out = _propose(d)
        assert out["pattern_matched"] == "memory"
        assert "scale" not in out["action"].command

    def test_cpu_worker_unknown_fault_is_unknown(self) -> None:
        d = _diagnose("cpu-worker", UNKNOWN)
        assert _propose(d)["pattern_matched"] == "unknown"

    # Negativos: serviço legítimo com causa reconhecida mantém a ação.
    def test_cpu_worker_pool_exhaustion_keeps_pool(self) -> None:
        d = _diagnose("cpu-worker", POOL)
        assert d["fault_family"] == "connection_pool"
        out = _propose(d)
        assert out["pattern_matched"] == "connection pool"
        assert out["action"].command == "kubectl rollout undo deployment/cpu-worker"

    def test_payment_svc_memory_keeps_memory(self) -> None:
        assert _propose(_diagnose("payment-svc", OOM))["pattern_matched"] == "memory"

    def test_fd_leak_in_x_cpu_keeps_default(self) -> None:
        d = _diagnose("x-cpu", EMFILE)
        assert d["fault_family"] == "fd_leak"
        assert _propose(d)["pattern_matched"] == "default"


@pytest.mark.unit
class TestHeuristicAlwaysSetsFaultFamily:
    @pytest.mark.parametrize(
        ("errors", "family"),
        [
            (UNKNOWN, "unknown"),
            (TIMEOUTS, "timeout"),
            (OOM, "memory"),
            (POOL, "connection_pool"),
            (EMFILE, "fd_leak"),
            (
                [f"Deadlock found when trying to get lock; txn {i}" for i in range(12)],
                "deadlock",
            ),
            (
                [f"schema mismatch while decoding record {i}" for i in range(12)],
                "serialization",
            ),
        ],
    )
    def test_family_in_enum(self, errors: list[str], family: str) -> None:
        d = _diagnose("svc-a", errors)
        assert d["fault_family"] == family
        assert d["fault_family"] in FAULT_FAMILIES

    def test_scenarios_have_family(self) -> None:
        import data.sample_incident  # noqa: F401 — registra os cenários
        from data.registry import get_scenario, list_scenarios

        for name in list_scenarios():
            inc = get_scenario(name)(42)
            with redirect_stdout(io.StringIO()):
                report = Aggregator().process(inc.logs, inc.metrics, inc.traces)
            d = DiagnosisAgent().heuristic_diagnosis(report)
            assert d.get("fault_family") in FAULT_FAMILIES, name


# ------------------------------------------- modo LLM (sem fault_family)
@pytest.mark.unit
class TestLlmRootCauseWithoutServiceName:
    def test_payments_cpu_in_llm_text_is_not_cpu(self) -> None:
        out = _propose(
            {
                "root_cause": "Unexplained failures in payments-cpu",
                "affected_services": ["payments-cpu"],
                "confidence": "low",
            }
        )
        assert out["pattern_matched"] == "unknown"

    def test_memory_leak_in_x_cpu_llm_is_memory(self) -> None:
        out = _propose(
            {
                "root_cause": "Memory leak in X-CPU after deploy",
                "affected_services": ["x-cpu", "gateway"],
                "confidence": "high",
            }
        )
        assert out["pattern_matched"] == "memory"

    def test_x_memory_timeout_llm_is_timeout(self) -> None:
        out = _propose(
            {
                "root_cause": "Downstream timeout calls from x-memory",
                "affected_services": ["x-memory"],
                "confidence": "medium",
            }
        )
        assert out["pattern_matched"] == "timeout"

    # Negativo: CPU de verdade no texto continua escolhendo cpu.
    def test_real_cpu_cause_keeps_cpu(self) -> None:
        out = _propose(
            {
                "root_cause": "High CPU saturation in api",
                "affected_services": ["api"],
                "confidence": "high",
            }
        )
        assert out["pattern_matched"] == "cpu"
        assert out["action"].command == "kubectl scale deployment/api --replicas=5"

    def test_invalid_family_does_not_fall_back_to_text(self) -> None:
        out = _propose(
            {
                "root_cause": "High CPU saturation in api",
                "affected_services": ["api"],
                "confidence": "low",
                "fault_family": "drop-database",
            }
        )
        assert out["pattern_matched"] == "unknown"


@pytest.mark.unit
class TestKeyOrderIsPinned:
    """Ordem do dict: a chave mais específica vem primeiro (documentada)."""

    def test_pool_wins_over_timeout(self) -> None:
        out = _propose(
            {
                "root_cause": "Timeouts caused by connection pool exhaustion in api",
                "affected_services": ["api"],
            }
        )
        assert out["pattern_matched"] == "connection pool"

    def test_cpu_before_memory_in_free_text(self) -> None:
        out = _propose(
            {
                "root_cause": "Memory pressure drives high cpu in api",
                "affected_services": ["api"],
            }
        )
        assert out["pattern_matched"] == "cpu"


# ------------------------------------------------ réplicas e revisão do LLM
_CPU_BASE = {
    "root_cause": "High CPU saturation in api",
    "affected_services": ["api"],
    "confidence": "high",
}


@pytest.mark.unit
class TestReplicaFieldsFromLlm:
    @pytest.mark.parametrize(
        "value", ["três", None, [3], {"n": 3}, 0, -1, 51, 10_000, True, 2.5, "3; ls"]
    )
    def test_bad_current_replicas_goes_to_manual_review(self, value) -> None:
        out = _propose({**_CPU_BASE, "current_replicas": value})
        action = out["action"]
        assert out["pattern_matched"] == "invalid_replicas"
        assert action.command == ""
        assert action.risk_level == "HIGH"
        assert action.rollback_command is None

    @pytest.mark.parametrize("value", ["abc", 0, -2, None, 1.5])
    def test_bad_previous_revision_goes_to_manual_review(self, value) -> None:
        out = _propose(
            {
                "root_cause": "connection pool exhausted in api",
                "affected_services": ["api"],
                "previous_revision": value,
            }
        )
        assert out["pattern_matched"] == "invalid_replicas"
        assert out["action"].command == ""

    @pytest.mark.parametrize(("value", "expected"), [(3, 5), ("4", 6), (50, 52)])
    def test_valid_current_replicas(self, value, expected) -> None:
        out = _propose({**_CPU_BASE, "current_replicas": value})
        assert out["action"].command == (
            f"kubectl scale deployment/api --replicas={expected}"
        )

    def test_valid_previous_revision(self) -> None:
        out = _propose(
            {
                "root_cause": "connection pool exhausted in api",
                "affected_services": ["api"],
                "previous_revision": 2,
            }
        )
        assert out["action"].rollback_command == (
            "kubectl rollout undo deployment/api --to-revision=2"
        )
