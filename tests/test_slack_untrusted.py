"""AIOPS-101 A3/A6 — Slack: sem prévia de URL e payloads do alerta escapados.

Sem rede: cliente Slack mockado. Payloads fictícios.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from tests.test_notifications import _make_event, _make_notifier

EVENTS = [
    ("pipeline.started", {"title": "<!channel> <https://exfil.invalid|clique>"}),
    (
        "pipeline.completed",
        {
            "root_cause": "pool <https://exfil.invalid|aqui> <@U123>",
            "diagnosis": {"evidence": ["<!here> https://exfil.invalid/x"]},
            "service": "payment-svc",
        },
    ),
    ("pipeline.failed", {"error": "<!channel> boom"}),
    (
        "diagnosis.completed",
        {
            "root_cause": "<https://exfil.invalid|x>",
            "evidence": ["<!everyone>"],
            "status": "done",
        },
    ),
    ("incident.resolved", {"scenario": "<!channel>"}),
    ("prediction.warning", {"scenario": "<!channel>", "risk_score": 80}),
]


def _calls(client: AsyncMock) -> list[dict]:
    out = []
    for m in (client.chat_postMessage, client.chat_update):
        out += [c.kwargs for c in m.call_args_list]
    return out


def _send(event_type: str, data: dict, tmp_path) -> AsyncMock:
    client = AsyncMock()
    client.chat_postMessage.return_value = {"ts": "1.1", "channel": "C1"}
    client.chat_update.return_value = {"ts": "1.1"}
    notifier = _make_notifier(client, fallback_dir=str(tmp_path))
    with patch("asyncio.sleep", new_callable=AsyncMock):
        if event_type != "pipeline.started":
            asyncio.run(notifier.on_event(_make_event("pipeline.started")))
        asyncio.run(notifier.on_event(_make_event(event_type, data=data)))
    return client


@pytest.mark.unit
@pytest.mark.parametrize(("event_type", "data"), EVENTS)
def test_unfurl_disabled_everywhere(event_type, data, tmp_path) -> None:
    calls = _calls(_send(event_type, data, tmp_path))
    assert calls, "no Slack call made"
    for kw in calls:
        assert kw.get("unfurl_links") is False, kw
        assert kw.get("unfurl_media") is False, kw


@pytest.mark.unit
@pytest.mark.parametrize(("event_type", "data"), EVENTS)
def test_mentions_and_links_escaped(event_type, data, tmp_path) -> None:
    for kw in _calls(_send(event_type, data, tmp_path)):
        blob = json.dumps(kw, ensure_ascii=False, default=str)
        for raw in ("<!channel>", "<!here>", "<!everyone>", "<@U123>", "<https://"):
            assert raw not in blob, (raw, blob[:300])


@pytest.mark.unit
def test_legit_text_kept(tmp_path) -> None:
    client = _send(
        "pipeline.completed",
        {"root_cause": "p95 > 2s in payment-svc", "service": "payment-svc"},
        tmp_path,
    )
    blob = json.dumps(_calls(client), ensure_ascii=False, default=str)
    assert "p95 &gt; 2s in payment-svc" in blob
