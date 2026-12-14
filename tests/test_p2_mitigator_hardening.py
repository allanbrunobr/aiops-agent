"""AIOPS-P2 itens 4, 5 e 6 — mitigator.

4. ``_strict_int`` aceitava "³" (str.isdigit) e int() estourava.
5. Teto do comando de scale: entrada até MAX_REPLICAS, comando até +2 (documentado).
6. ``fault_family`` vindo do LLM é descartado; só a heurística escolhe por família.

Unit, sem rede, sem LLM pago (cliente mockado). Nomes fictícios.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from agents.diagnoser import DiagnosisAgent
from agents.mitigator import MAX_REPLICAS, MitigationAgent, drop_llm_fault_family

pytestmark = pytest.mark.unit

_CPU = {
    "root_cause": "High CPU saturation in api",
    "affected_services": ["api"],
    "confidence": "high",
}


def _propose(diagnosis: dict) -> dict:
    return MitigationAgent().propose(diagnosis)


# ------------------------------------------------------------- item 4
@pytest.mark.parametrize("value", ["³", "²", "٣", "３", "1³", " ¹ "])
def test_non_ascii_digits_go_to_manual_review(value: str) -> None:
    out = _propose({**_CPU, "current_replicas": value})
    assert out["pattern_matched"] == "invalid_replicas"
    assert out["action"].command == ""
    assert out["action"].risk_level == "HIGH"


@pytest.mark.parametrize("value", ["³", "٣"])
def test_non_ascii_revision_goes_to_manual_review(value: str) -> None:
    out = _propose({**_CPU, "previous_revision": value})
    assert out["pattern_matched"] == "invalid_replicas"


@pytest.mark.parametrize(("value", "expected"), [("4", 6), (" 7 ", 9), (3, 5)])
def test_ascii_digits_still_accepted(value, expected) -> None:
    out = _propose({**_CPU, "current_replicas": value})
    assert (
        out["action"].command == f"kubectl scale deployment/api --replicas={expected}"
    )


# ------------------------------------------------------------- item 5
def test_scale_ceiling_documented() -> None:
    """Entrada até MAX_REPLICAS; o comando soma 2 (teto efetivo MAX_REPLICAS+2)."""
    top = _propose({**_CPU, "current_replicas": MAX_REPLICAS})
    assert top["action"].command == (
        f"kubectl scale deployment/api --replicas={MAX_REPLICAS + 2}"
    )
    above = _propose({**_CPU, "current_replicas": MAX_REPLICAS + 1})
    assert above["pattern_matched"] == "invalid_replicas"
    assert above["action"].command == ""


# ------------------------------------------------------------- item 6
def test_drop_llm_fault_family_helper() -> None:
    d = {**_CPU, "fault_family": "connection_pool"}
    out = drop_llm_fault_family(d)
    assert "fault_family" not in out
    assert out["root_cause"] == _CPU["root_cause"]
    assert drop_llm_fault_family(["not", "a dict"]) == ["not", "a dict"]


def test_parse_diagnosis_drops_fault_family() -> None:
    payload = {**_CPU, "fault_family": "connection_pool"}
    text = f"<DIAGNOSIS>{json.dumps(payload)}</DIAGNOSIS>"
    d = DiagnosisAgent()._parse_diagnosis(text)
    assert d is not None
    assert "fault_family" not in d
    out = _propose(d)
    assert out["pattern_matched"] == "cpu"
    assert "rollout undo" not in out["action"].command


def test_orchestrator_synthesis_drops_fault_family() -> None:
    from agents.orchestrator import AgentOrchestrator, InvestigationPlan

    msg = MagicMock()
    msg.content = [
        MagicMock(text=json.dumps({**_CPU, "fault_family": "connection_pool"}))
    ]
    client = MagicMock()
    client.create_message.return_value = msg
    orch = AgentOrchestrator(
        client=client, model="m", memory_db=None, skill_router=None
    )
    plan = InvestigationPlan(hypothesis="h", steps=[])
    report = MagicMock()
    report.to_compact_text.return_value = "summary"
    d = orch._synthesize_diagnosis(plan, report, {})
    assert "fault_family" not in d
    assert _propose(d)["pattern_matched"] == "cpu"


def test_heuristic_keeps_fault_family() -> None:
    """Caminho heurístico: a família continua valendo (sem mudança)."""
    out = _propose(
        {
            "root_cause": "Unknown fault in api-cpu",
            "affected_services": ["api-cpu"],
            "confidence": "low",
            "fault_family": "connection_pool",
        }
    )
    assert out["pattern_matched"] == "connection pool"
