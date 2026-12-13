"""AIOPS-P2 itens 4, 5 e 6 — mitigator.

4. ``_strict_int`` aceitava "³" (str.isdigit) e int() estourava.
5. Teto do comando de scale: entrada até MAX_REPLICAS, comando até +2 (documentado).
6. ``fault_family`` vindo do LLM é descartado; só a heurística escolhe por família.

Unit, sem rede, sem LLM pago (cliente mockado). Nomes fictícios.
"""

from __future__ import annotations

import pytest

from agents.mitigator import MAX_REPLICAS, MitigationAgent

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
