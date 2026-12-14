"""AIOPS-P2 item 2 — painel de diagnóstico da CLI imprime dado sem markup Rich.

root_cause/evidence vêm de telemetria ou do LLM. Sem rede, sem LLM.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest
from rich.console import Console

import interfaces.cli.display as display
from domain.alert import NormalizedAlert
from domain.incident_state import IncidentState

pytestmark = pytest.mark.unit

_T = datetime(2026, 12, 13, tzinfo=timezone.utc)


def _state(diagnosis: dict) -> IncidentState:
    return IncidentState(
        incident_id="p2-display",
        correlation_id="p2-display",
        received_at=_T,
        started_at=_T,
        alert=NormalizedAlert(
            source="test",
            source_id="d1",
            correlation_id="p2-display",
            title="Test",
            description="d",
            severity="error",
            alert_type="TestAlert",
            timestamp=_T,
            detection_timestamp=_T,
        ),
        diagnosis=diagnosis,
    )


def _render(diagnosis: dict, monkeypatch) -> str:
    buf = io.StringIO()
    monkeypatch.setattr(
        display, "console", Console(file=buf, width=300, force_terminal=False)
    )
    display.display_results(_state(diagnosis))
    return buf.getvalue()


def test_root_cause_and_evidence_markup_literal(monkeypatch) -> None:
    out = _render(
        {
            "root_cause": "[link=https://exfil.invalid]cpu[/link]",
            "confidence": "[blink]high[/blink]",
            "evidence": ["[bold red]e1[/bold red]", "e2"],
        },
        monkeypatch,
    )
    assert "[link=https://exfil.invalid]cpu[/link]" in out
    assert "[blink]high[/blink]" in out
    assert "[bold red]e1[/bold red]" in out


def test_legit_text_unchanged(monkeypatch) -> None:
    out = _render(
        {
            "root_cause": "Connection pool exhausted in payment-svc (max=50)",
            "confidence": "medium",
            "evidence": ["HikariPool-1 timeout after 30000ms", "p95 > 2s"],
        },
        monkeypatch,
    )
    assert "Connection pool exhausted in payment-svc (max=50)" in out
    assert "HikariPool-1 timeout after 30000ms, p95 > 2s" in out
    assert "Root Cause:" in out
