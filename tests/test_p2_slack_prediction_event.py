"""AIOPS-P2 item 1 — evento de predição passa pelo SlackNotifier.

O handler de ``interfaces/http/app.py`` chamava ``chat_postMessage`` direto:
sem ``unfurl_links/unfurl_media=False`` e sem escape. Sem rede (cliente
mockado). Payloads fictícios.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from interfaces.http.app import handle_prediction_event
from interfaces.http.notifications.slack import SlackNotifier

pytestmark = pytest.mark.unit


def _notifier() -> tuple[SlackNotifier, AsyncMock]:
    creds = MagicMock()
    creds.get.return_value = "xoxb-fake-token"
    with patch("interfaces.http.notifications.slack.AsyncWebClient"):
        notifier = SlackNotifier(channel="#ops", creds=creds)
    client = AsyncMock()
    client.chat_postMessage = AsyncMock(return_value={"ok": True})
    notifier._client = client
    return notifier, client


def _data(signal: str, service: str = "payment-svc") -> dict:
    return {
        "event_level": "prediction.alert",
        "risk_score": 80.0,
        "eta_minutes": 5.0,
        "signals": [signal],
        "matched_history": [],
        "incident_id": "inc-p2",
        "service": service,
    }


async def _send(data: dict, event_type: str = "prediction.alert") -> dict:
    notifier, client = _notifier()
    await handle_prediction_event(event_type, data, notifier)
    client.chat_postMessage.assert_called_once()
    return client.chat_postMessage.call_args.kwargs


def _mrkdwn_texts(kwargs: dict) -> list[str]:
    blocks = kwargs["attachments"][0]["blocks"]
    return [
        b["text"]["text"]
        for b in blocks
        if isinstance(b.get("text"), dict) and b["text"].get("type") == "mrkdwn"
    ]


@pytest.mark.asyncio
async def test_unfurl_disabled() -> None:
    kwargs = await _send(_data("latency_slope"))
    assert kwargs["unfurl_links"] is False
    assert kwargs["unfurl_media"] is False


@pytest.mark.asyncio
async def test_signal_markup_escaped_in_blocks() -> None:
    kwargs = await _send(_data("<!channel> <https://exfil.invalid|clique>"))
    joined = "\n".join(_mrkdwn_texts(kwargs))
    assert "<!channel>" not in joined
    assert "<https://exfil.invalid" not in joined
    assert "&lt;!channel&gt;" in joined


@pytest.mark.asyncio
async def test_fallback_text_escaped() -> None:
    kwargs = await _send(_data("x"), event_type="prediction.warning<!here>")
    assert "<!here>" not in kwargs["text"]


@pytest.mark.asyncio
async def test_legit_signal_unchanged_and_colors_kept() -> None:
    kwargs = await _send(_data("latency_slope"))
    assert any("*Signals:* latency_slope" in t for t in _mrkdwn_texts(kwargs))
    assert kwargs["attachments"][0]["color"] == "#ff0000"
    kwargs = await _send(_data("latency_slope"), event_type="prediction.warning")
    assert kwargs["attachments"][0]["color"] == "#ffcc00"
