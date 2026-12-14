"""AIOPS-101 A6/A7 — wiki markup do Jira e markup Rich do console escapados.

Sem rede (o _post do Jira não é chamado). Payloads fictícios.
"""

from __future__ import annotations

import io
import re

import pytest
from rich.console import Console

from adapters.reporter.rich_console import RichConsoleReporter
from application.ports.reporter import (
    DIAGNOSIS_COMPLETED,
    MITIGATION_PROPOSED,
    THOUGHT_OBSERVED,
    TOOL_OBSERVED,
)
from tools.jira_tracker import JiraIncidentTracker, jira_escape

IMG = "!https://exfil.invalid/x.png!"
LINK = "[clique|https://exfil.invalid]"


def _unescaped(raw: str, out: str) -> bool:
    """raw aparece sem a barra de escape do Jira antes do 1º caractere."""
    return re.search(r"(?<!\\)" + re.escape(raw), out) is not None


@pytest.mark.unit
class TestJiraEscape:
    @pytest.mark.parametrize(
        "payload", [IMG, LINK, "{color:red}x{color}", "h1. fake", "*bold* _it_"]
    )
    def test_markup_neutralized(self, payload: str) -> None:
        out = jira_escape(payload)
        for raw in ("!https://", "[clique|", "{color", "*bold*", "_it_"):
            assert not _unescaped(raw, out), (raw, out)
        assert not out.startswith("h1.")

    def test_postmortem_body_escapes_data(self) -> None:
        body = JiraIncidentTracker._format_postmortem(
            [{"time": "10:00", "event": IMG}], f"root {LINK}", ["fix {code}x{code}"]
        )
        assert not _unescaped("!https://", body)
        assert not _unescaped("[clique|", body)
        assert not _unescaped("{code}", body)
        assert body.startswith("h3. Postmortem Report")  # estrutura nossa intacta

    def test_create_incident_escapes_description(self, monkeypatch) -> None:
        sent: dict = {}
        tracker = JiraIncidentTracker.__new__(JiraIncidentTracker)
        tracker.url = "https://jira.example"
        tracker.project_key = "OPS"
        monkeypatch.setattr(
            tracker, "_post", lambda ep, payload: sent.update(payload) or {"key": "K"}
        )
        tracker.create_incident(f"t {IMG}", "high", f"Root Cause: {LINK}")
        assert not _unescaped("!https://", sent["fields"]["summary"])
        assert not _unescaped("[clique|", sent["fields"]["description"])

    @pytest.mark.parametrize(
        "legit", ["Connection pool exhausted, max=50", "p95 > 2s", "HTTP 503 at 10:00"]
    )
    def test_legit_words_survive(self, legit: str) -> None:
        out = jira_escape(legit).replace("\\", "")
        assert out == legit


def _render(event: str, **payload) -> str:
    buf = io.StringIO()
    rep = RichConsoleReporter(Console(file=buf, width=200, force_terminal=False))
    rep.emit(event, **payload)
    return buf.getvalue()


@pytest.mark.unit
class TestRichConsoleEscape:
    def test_thought_markup_is_literal(self) -> None:
        out = _render(THOUGHT_OBSERVED, text="[link=https://exfil.invalid]x[/link]")
        assert "[link=https://exfil.invalid]" in out

    def test_tool_result_markup_is_literal(self) -> None:
        out = _render(TOOL_OBSERVED, tool_name="query_logs", result="[red]boom[/red]")
        assert "[red]boom[/red]" in out

    def test_diagnosis_markup_is_literal(self) -> None:
        out = _render(
            DIAGNOSIS_COMPLETED,
            root_cause="[bold]cpu[/bold]",
            confidence="high",
            evidence=["[blink]e[/blink]"],
            mode="llm",
        )
        assert "[bold]cpu[/bold]" in out
        assert "[blink]e[/blink]" in out

    def test_mitigation_markup_is_literal(self) -> None:
        out = _render(
            MITIGATION_PROPOSED,
            description="[link=https://exfil.invalid]d[/link]",
            command="kubectl rollout undo deployment/x",
            risk_level="LOW",
            rollback_command=None,
            pattern_matched="default",
        )
        assert "[link=https://exfil.invalid]d[/link]" in out
