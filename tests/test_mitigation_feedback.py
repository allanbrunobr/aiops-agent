"""FB1: loop de feedback humano nas mitigações.

A decisão humana (approved/rejected) sobre a mitigação proposta é registrada
e realimenta o utility_score da skill (EMA α=0.3 já existente). O ranking
(find_best_skill / SkillRouter.route) aprende sem mudança de algoritmo.
O conftest isola IncidentMemoryDB() em tmp_path.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from agents.skill_router import DEFAULT_SKILL, SkillRouter
from rag.memory import DiagnosticSkill, IncidentMemoryDB

pytestmark = pytest.mark.unit

ALPHA = 0.3


def _skill(skill_id: str, score: float = 0.5, pattern: str = "pool") -> DiagnosticSkill:
    return DiagnosticSkill(
        skill_id=skill_id,
        name=skill_id,
        scenario_pattern=pattern,
        system_prompt="p",
        priority_tools=[],
        utility_score=score,
    )


@pytest.fixture
def db(tmp_path: Path) -> IncidentMemoryDB:
    return IncidentMemoryDB(str(tmp_path / "fb.db"))


def _score(db: IncidentMemoryDB, skill_id: str) -> float:
    skill = db.get_skill(skill_id)
    assert skill is not None
    return skill.utility_score


def test_approved_raises_score_by_ema(db: IncidentMemoryDB) -> None:
    db.save_skill(_skill("s1", 0.5))
    db.record_mitigation_feedback("s1", "INC-1", "approved", "ana")
    assert _score(db, "s1") == pytest.approx(ALPHA * 1.0 + (1 - ALPHA) * 0.5)
    skill = db.get_skill("s1")
    assert skill is not None
    assert skill.success_count == 1
    assert skill.total_uses == 1


def test_rejected_lowers_score_by_ema(db: IncidentMemoryDB) -> None:
    db.save_skill(_skill("s1", 0.5))
    db.record_mitigation_feedback("s1", "INC-1", "rejected", "ana", "ação arriscada")
    assert _score(db, "s1") == pytest.approx((1 - ALPHA) * 0.5)
    skill = db.get_skill("s1")
    assert skill is not None
    assert skill.success_count == 0


def test_repeated_rejection_makes_router_prefer_other_skill(
    db: IncidentMemoryDB,
) -> None:
    db.save_skill(_skill("bad", 0.6))
    db.save_skill(_skill("good", 0.5))
    router = SkillRouter(db)
    assert router.route(["pool"], []).skill_id == "bad"
    for i in range(3):
        db.record_mitigation_feedback("bad", f"INC-{i}", "rejected", "ana")
    best = db.find_best_skill(["pool"], [])
    assert best is not None
    assert best.skill_id == "good"
    assert router.route(["pool"], []).skill_id == "good"


def test_feedback_is_persisted_as_audit_row(db: IncidentMemoryDB) -> None:
    db.save_skill(_skill("s1"))
    fid = db.record_mitigation_feedback("s1", "INC-9", "rejected", "bia", "motivo")
    rows = db.get_mitigation_feedback("s1")
    assert len(rows) == 1
    row = rows[0]
    assert row["feedback_id"] == fid
    assert (row["skill_id"], row["incident_id"]) == ("s1", "INC-9")
    assert (row["decision"], row["reviewer"], row["reason"]) == (
        "rejected",
        "bia",
        "motivo",
    )
    assert row["timestamp"]


def test_no_llm_placeholder_does_not_move_score_but_feedback_does(
    db: IncidentMemoryDB,
) -> None:
    db.save_skill(_skill("s1", 0.5))
    # placeholder do modo --no-llm: reflexão 0.5 sobre score 0.5 → imóvel
    db.update_skill_score("s1", tnr_passed=False, reflection_score=0.5)
    assert _score(db, "s1") == pytest.approx(0.5)
    db.record_mitigation_feedback("s1", "INC-1", "approved", "ana")
    assert _score(db, "s1") > 0.5


def test_invalid_decision_raises_and_changes_nothing(db: IncidentMemoryDB) -> None:
    db.save_skill(_skill("s1", 0.5))
    with pytest.raises(ValueError):
        db.record_mitigation_feedback("s1", "INC-1", "maybe", "ana")
    assert _score(db, "s1") == 0.5
    assert db.get_mitigation_feedback("s1") == []


def test_unknown_skill_is_noop(db: IncidentMemoryDB) -> None:
    fid = db.record_mitigation_feedback("ghost", "INC-1", "rejected", "ana")
    assert fid == ""
    assert db.get_mitigation_feedback("ghost") == []
    assert db.get_skill("ghost") is None


def test_router_still_falls_back_to_default_without_skills(
    db: IncidentMemoryDB,
) -> None:
    assert SkillRouter(db).route(["pool"], []) is DEFAULT_SKILL


def _run_cli(*argv: str) -> tuple[int, str]:
    from main import main

    out = io.StringIO()
    with (
        patch("sys.argv", ["main.py", *argv]),
        patch("main.load_local_env"),
        redirect_stdout(out),
        redirect_stderr(io.StringIO()),
    ):
        code = main()
    return code, out.getvalue()


def test_cli_flags_record_feedback_and_exit_zero() -> None:
    IncidentMemoryDB().save_skill(_skill("s1", 0.5))
    code, out = _run_cli(
        "--feedback-skill",
        "s1",
        "--feedback-incident",
        "INC-1",
        "--feedback-decision",
        "rejected",
        "--reviewer",
        "ana",
        "--reason",
        "arriscado",
    )
    assert code == 0
    assert "s1" in out and "rejected" in out
    rows = IncidentMemoryDB().get_mitigation_feedback("s1")
    assert len(rows) == 1 and rows[0]["reviewer"] == "ana"
    skill = IncidentMemoryDB().get_skill("s1")
    assert skill is not None
    assert skill.utility_score == pytest.approx(0.35)


def test_cli_feedback_requires_all_three_flags() -> None:
    with pytest.raises(SystemExit) as exc:
        _run_cli("--feedback-skill", "s1")
    assert exc.value.code == 1


def test_cli_unknown_skill_reports_and_exits_one() -> None:
    code, out = _run_cli(
        "--feedback-skill",
        "ghost",
        "--feedback-incident",
        "INC-1",
        "--feedback-decision",
        "approved",
    )
    assert code == 1
    assert "ghost" in out
