"""AIOPS-P2 item 9 — Jira: summary sem barras visíveis, lista de evidências viva.

O summary é texto puro no Jira (wiki markup não renderiza): o escape com
barra aparecia para o usuário. Na description, "- ev" virava "\\- ev" e a
lista sumia. Sem rede (_post substituído). Payloads fictícios.
"""

from __future__ import annotations

import pytest

from interfaces.cli.trackers import step_tracking
from tools.jira_tracker import JiraIncidentTracker, jira_escape, jira_summary

pytestmark = pytest.mark.unit


def _tracker(sent: dict, monkeypatch) -> JiraIncidentTracker:
    tracker = JiraIncidentTracker.__new__(JiraIncidentTracker)
    tracker.url = "https://jira.example"
    tracker.project_key = "OPS"
    monkeypatch.setattr(
        tracker, "_post", lambda ep, payload: sent.update(payload) or {"key": "K"}
    )
    return tracker


# ----------------------------------------------------------------- summary
@pytest.mark.parametrize(
    "title",
    [
        "Deadlock in orders_db [pool] *critical* {x}",
        "payment-svc: p95 > 2s | retry_storm!",
    ],
)
def test_summary_has_no_backslashes(title: str) -> None:
    assert jira_summary(title) == title


def test_summary_folds_newlines_and_caps() -> None:
    out = jira_summary("a\nb\r\nc" + "x" * 400)
    assert "\n" not in out and "\r" not in out
    assert out.startswith("a b c")
    assert len(out) <= 255


def test_summary_defangs_urls() -> None:
    out = jira_summary("see !https://exfil.invalid/x.png! now")
    assert "https://" not in out
    assert "exfil.invalid" in out


@pytest.mark.parametrize(
    "legit", ["Missing file: config.yaml", "data: 5 rows", "ftp: disabled"]
)
def test_summary_scheme_word_without_slashes_kept(legit: str) -> None:
    """AIOPS-P2 revisão: file:/data:/ftp: só são desarmados com // depois."""
    assert jira_summary(legit) == legit


@pytest.mark.parametrize(
    ("raw", "gone"),
    [
        ("open file:///etc/passwd", "file://"),
        ("get ftp://exfil.invalid/x", "ftp://"),
        ("img data://x", "data://"),
        ("javascript:alert(1)", "javascript:"),
    ],
)
def test_summary_dangerous_schemes_defanged(raw: str, gone: str) -> None:
    assert gone not in jira_summary(raw)


def test_create_incident_summary_plain(monkeypatch) -> None:
    sent: dict = {}
    _tracker(sent, monkeypatch).create_incident(
        "Pool [orders_db] exhausted", "high", "d"
    )
    assert sent["fields"]["summary"] == "Pool [orders_db] exhausted"


# -------------------------------------------------------------- description
def test_dash_list_survives_escape() -> None:
    out = jira_escape("Evidence:\n- ev one\n- ev two")
    assert "\n- ev one\n- ev two" in out


@pytest.mark.parametrize("raw", ["-strike-", "----", "--x", "-", "# item", "h1. x"])
def test_other_line_start_markup_still_escaped(raw: str) -> None:
    out = jira_escape(raw)
    assert out.startswith("\\"), out


def test_step_tracking_keeps_evidence_list(monkeypatch) -> None:
    sent: dict = {}
    tracker = _tracker(sent, monkeypatch)
    result = {
        "stages": {
            "detection": {"severity": "high", "is_incident": True},
            "diagnosis": {
                "root_cause": "Pool exhausted in payment-svc",
                "evidence": ["HikariPool-1 timeout", "line1\nh1. forged\n- x"],
            },
        }
    }
    step_tracking(result, tracker)
    desc = sent["fields"]["description"]
    assert "\n- HikariPool-1 timeout" in desc
    lines = desc.split("\n")
    assert not any(line.startswith("h1.") for line in lines)
    assert sum(1 for line in lines if line.startswith("- ")) == 2
