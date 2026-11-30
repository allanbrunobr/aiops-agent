"""FB2: seção "Human Feedback" no postmortem (markdown + JSON).

Sem feedback o postmortem é idêntico ao de antes (snapshot default intacto);
com feedback aparece a seção/campo. O feedback chega via ``result["human_feedback"]``,
populado de ``get_mitigation_feedback(skill_id)`` (porta IncidentMemory).
"""

from __future__ import annotations

import json
from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from application.use_cases.postmortem import (
    render_postmortem_markdown,
    serialize_result,
)
from rag.memory import IncidentMemoryDB

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 2, 3, 4, 5)
INCIDENT = SimpleNamespace(
    deploy_time=NOW,
    spike_start=NOW + timedelta(minutes=1),
    detection_time=NOW + timedelta(minutes=2),
    fix_time=NOW + timedelta(minutes=10),
)
FEEDBACK = [
    {
        "feedback_id": "f2",
        "skill_id": "s1",
        "incident_id": "inc-2",
        "decision": "rejected",
        "reviewer": "bob",
        "reason": "",
        "timestamp": "2026-01-02T10:00:00",
    },
    {
        "feedback_id": "f1",
        "skill_id": "s1",
        "incident_id": "inc-1",
        "decision": "approved",
        "reviewer": "alice",
        "reason": "rollback seguro",
        "timestamp": "2026-01-01T10:00:00",
    },
]


def _result(**extra: Any) -> dict[str, Any]:
    return {
        "success": True,
        "stages": {"diagnosis": {"root_cause": "pool", "confidence": "high"}},
        "timeline": [],
        **extra,
    }


def test_markdown_with_feedback_has_section() -> None:
    md = render_postmortem_markdown(_result(human_feedback=FEEDBACK), INCIDENT, now=NOW)
    assert "## Human Feedback" in md
    assert "--feedback-" in md
    assert (
        "- **approved** por alice em 2026-01-01T10:00:00: rollback seguro "
        "(incidente inc-1)" in md
    )
    assert (
        "- **rejected** por bob em 2026-01-02T10:00:00: (sem justificativa) "
        "(incidente inc-2)" in md
    )
    # posição: depois de Mitigation Proposed, antes de Action Items
    assert (
        md.index("## Mitigation Proposed")
        < md.index("## Human Feedback")
        < md.index("## Action Items")
    )


@pytest.mark.parametrize("extra", [{}, {"human_feedback": []}])
def test_markdown_without_feedback_is_unchanged(extra: dict[str, Any]) -> None:
    base = render_postmortem_markdown(_result(), INCIDENT, now=NOW)
    md = render_postmortem_markdown(_result(**extra), INCIDENT, now=NOW)
    assert "Human Feedback" not in md
    assert md == base


def test_json_with_feedback_has_field() -> None:
    out = serialize_result(_result(human_feedback=FEEDBACK), INCIDENT)
    assert out["human_feedback"] == FEEDBACK
    json.dumps(out, default=str)


@pytest.mark.parametrize("extra", [{}, {"human_feedback": []}])
def test_json_without_feedback_has_no_field(extra: dict[str, Any]) -> None:
    assert "human_feedback" not in serialize_result(_result(**extra), INCIDENT)


def test_feedback_recorded_for_routed_skill_reaches_postmortem(tmp_path: Path) -> None:
    """Fim a fim: feedback gravado para a skill roteada chega ao postmortem."""
    from interfaces.cli.v1_runner import run_v1

    def _args(fmt: str) -> Namespace:
        return Namespace(
            config=None,
            no_llm=True,
            no_rag=True,
            compact=True,
            scenario=None,
            output_format=fmt,
            output_dir=str(tmp_path / "out"),
            data_source="simulated",
            tracker=None,
            rebuild_rag=False,
        )

    run_v1(_args("markdown"))  # semeia skills + outcome
    db = IncidentMemoryDB()
    with db._connect() as conn:
        skill_id = conn.execute("SELECT skill_id FROM skill_outcomes").fetchone()[0]
    db.record_mitigation_feedback(
        skill_id, "inc-x", "approved", "carol", reason="funcionou"
    )

    out = tmp_path / "out"
    for p in out.glob("*"):
        p.unlink()
    run_v1(_args("both"))

    md = next(out.glob("postmortem*.md")).read_text()
    assert "## Human Feedback" in md
    assert "**approved** por carol" in md and "funcionou" in md
    data = json.loads(next(out.glob("postmortem*.json")).read_text())
    assert data["human_feedback"][0]["reviewer"] == "carol"
