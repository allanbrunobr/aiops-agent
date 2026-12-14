"""AIOPS-108 — real log telemetry from Loki for the webhook pipeline.

Sem rede: o ``urlopen`` é sempre substituído por mock.
"""

from __future__ import annotations

import io
import json
import urllib.parse
from datetime import datetime, timezone
from types import TracebackType
from typing import Any
from unittest.mock import patch

import pytest
from structlog.testing import capture_logs

from adapters.persistence.in_memory_store import InMemoryStore
from domain.alert import NormalizedAlert
from interfaces.http.webhook import loki_telemetry
from interfaces.http.webhook.loki_telemetry import (
    LokiFetchError,
    _parse_line,
    build_selector,
    fetch_loki_telemetry,
    wants_loki,
)
from interfaces.http.webhook.pipeline_runner import PipelineRunner

pytestmark = pytest.mark.unit

TS_NS = "1765478400000000000"  # 2025-12-11T18:40:00Z


def _make_alert(**overrides: Any) -> NormalizedAlert:
    defaults: dict[str, Any] = {
        "source": "grafana",
        "source_id": "G1",
        "correlation_id": "inc-20261211-loki0001",
        "title": "ToyOrdersErrorLogsHigh",
        "description": "test",
        "severity": "critical",
        "alert_type": "alerting",
        "timestamp": datetime.now(timezone.utc),
        "detection_timestamp": datetime.now(timezone.utc),
        "service": "toy-orders",
        "tags": {"aiops_telemetry": "loki", "aiops_round": "r1"},
    }
    defaults.update(overrides)
    return NormalizedAlert(**defaults)


class _FakeResponse(io.BytesIO):
    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def _loki_payload(*streams: tuple[dict[str, str], list[list[str]]]) -> bytes:
    return json.dumps(
        {
            "status": "success",
            "data": {
                "resultType": "streams",
                "result": [{"stream": s, "values": v} for s, v in streams],
            },
        }
    ).encode()


# ---------------------------------------------------------------- selector
class TestBuildSelector:
    def test_service_and_round(self):
        assert build_selector(_make_alert()) == '{service="toy-orders",round="r1"}'

    def test_without_round(self):
        alert = _make_alert(tags={"aiops_telemetry": "loki"})
        assert build_selector(alert) == '{service="toy-orders"}'

    def test_escapes_quotes_and_backslash(self):
        alert = _make_alert(service='svc"a\\b', tags={"aiops_round": 'r"1\\'})
        assert build_selector(alert) == r'{service="svc\"a\\b",round="r\"1\\"}'

    def test_missing_service_falls_back_to_unknown(self):
        alert = _make_alert(service=None, tags={})
        assert build_selector(alert) == '{service="unknown"}'


# ---------------------------------------------------------------- parse
class TestParseLine:
    def test_json_line_uses_fields(self):
        # AIOPS-101 A5(a): o service do corpo da linha é texto livre do emissor
        # do log; o label do stream (coletor + seletor) vence. Antes do 101 este
        # teste fixava o contrário (toy-billing), que deixava o log escolher o
        # alvo do kubectl.
        line = json.dumps({"level": "error", "service": "toy-billing", "msg": "boom"})
        entry = _parse_line(TS_NS, line, {"level": "INFO", "service": "other"})
        assert entry.level == "ERROR"
        assert entry.service == "other"
        assert entry.message == "boom"
        assert entry.timestamp == datetime(2025, 12, 11, 18, 40, 0)

    def test_json_body_service_used_only_without_stream_label(self):
        line = json.dumps({"level": "error", "service": "toy-billing", "msg": "boom"})
        entry = _parse_line(TS_NS, line, {"level": "INFO"})
        assert entry.service == "toy-billing"

    def test_forged_body_service_does_not_pick_mitigation_target(self):
        """A5(a): linha forjada com outro service não vira alvo do kubectl."""
        import io as _io
        from contextlib import redirect_stdout

        from agents.diagnoser import DiagnosisAgent
        from agents.mitigator import MitigationAgent
        from pipeline.aggregator import Aggregator

        stream = {"service": "toy-orders", "level": "ERROR"}
        forged = json.dumps(
            {"service": "payments-db", "level": "ERROR", "msg": "pool exhausted"}
        )
        logs = [
            _parse_line(str(int(TS_NS) + i * 1_000_000), forged, stream)
            for i in range(30)
        ] + [
            _parse_line(str(int(TS_NS) + 99_000_000), "real error", stream),
        ]
        with redirect_stdout(_io.StringIO()):
            report = Aggregator().process(logs, [], [])
        d = DiagnosisAgent().heuristic_diagnosis(report)
        cmd = MitigationAgent().propose(d)["action"].command
        assert "payments-db" not in cmd
        assert d["affected_services"][0] == "toy-orders"

    def test_oversized_line_is_truncated(self):
        entry = _parse_line(TS_NS, "E" * 100_000, {"service": "s"})
        assert len(entry.message) <= loki_telemetry.MAX_LINE_CHARS + 32
        assert entry.message.endswith("[truncated]")

    def test_oversized_json_message_is_truncated(self):
        line = json.dumps({"msg": "M" * 50_000})
        entry = _parse_line(TS_NS, line, {"service": "s"})
        assert len(entry.message) <= loki_telemetry.MAX_LINE_CHARS + 32

    def test_json_line_with_message_key(self):
        line = json.dumps({"message": "hello"})
        entry = _parse_line(TS_NS, line, {"level": "warn", "service": "s1"})
        assert (entry.level, entry.service, entry.message) == ("WARN", "s1", "hello")

    def test_plain_text_line_keeps_raw_message_and_stream_labels(self):
        entry = _parse_line(
            TS_NS, "plain text line", {"level": "error", "service": "s"}
        )
        assert entry.message == "plain text line"
        assert entry.level == "ERROR"
        assert entry.service == "s"

    def test_plain_text_without_labels_defaults(self):
        entry = _parse_line(TS_NS, "just text", {})
        assert (entry.level, entry.service) == ("INFO", "unknown")

    def test_json_non_object_is_treated_as_text(self):
        entry = _parse_line(TS_NS, "[1, 2]", {"level": "info"})
        assert entry.message == "[1, 2]"


# ---------------------------------------------------------------- wants_loki
class TestWantsLoki:
    def test_true_with_label(self):
        assert wants_loki(_make_alert()) is True

    @pytest.mark.parametrize(
        "tags", [{}, {"aiops_telemetry": "fixture"}, {"aiops_telemetry": "LOKI "}]
    )
    def test_false_without_exact_label(self, tags):
        assert wants_loki(_make_alert(tags=tags)) is False


# ---------------------------------------------------------------- fetch
class TestFetchLokiTelemetry:
    def test_parses_streams_sorted_oldest_first_and_queries_backward(self):
        payload = _loki_payload(
            (
                {"service": "toy-orders", "round": "r1", "level": "ERROR"},
                [
                    ["1765478402000000000", '{"level":"ERROR","msg":"pool exhausted"}'],
                    ["1765478401000000000", '{"level":"ERROR","msg":"pool exhausted"}'],
                ],
            ),
            (
                {"service": "toy-orders", "round": "r1", "level": "INFO"},
                [["1765478400000000000", '{"level":"INFO","msg":"200 ok"}']],
            ),
        )
        with patch.object(
            loki_telemetry.urllib.request,
            "urlopen",
            return_value=_FakeResponse(payload),
        ) as m:
            tel = fetch_loki_telemetry(_make_alert(), base_url="http://loki:3100")

        url = m.call_args.args[0]
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert url.startswith("http://loki:3100/loki/api/v1/query_range?")
        assert qs["direction"] == ["backward"]
        assert qs["query"] == ['{service="toy-orders",round="r1"}']
        assert tel.lines == 3
        assert [e.message for e in tel.incident.logs] == [
            "200 ok",
            "pool exhausted",
            "pool exhausted",
        ]
        ts = [e.timestamp for e in tel.incident.logs]
        assert ts == sorted(ts)
        assert tel.incident.metrics == [] and tel.incident.traces == []
        assert tel.source_label == 'loki:{service="toy-orders",round="r1"}:lines=3'

    def test_loki_down_raises_loki_fetch_error(self):
        with patch.object(
            loki_telemetry.urllib.request,
            "urlopen",
            side_effect=ConnectionRefusedError("refused"),
        ):
            with pytest.raises(LokiFetchError, match="Loki query failed"):
                fetch_loki_telemetry(_make_alert(), base_url="http://loki:3100")

    def test_invalid_json_body_raises_loki_fetch_error(self):
        with patch.object(
            loki_telemetry.urllib.request,
            "urlopen",
            return_value=_FakeResponse(b"<html>not json</html>"),
        ):
            with pytest.raises(LokiFetchError):
                fetch_loki_telemetry(_make_alert(), base_url="http://loki:3100")

    def test_unexpected_payload_shape_raises_loki_fetch_error(self):
        body = json.dumps({"data": {"result": [{"stream": {}, "values": [["x"]]}]}})
        with patch.object(
            loki_telemetry.urllib.request,
            "urlopen",
            return_value=_FakeResponse(body.encode()),
        ):
            with pytest.raises(LokiFetchError, match="unexpected payload"):
                fetch_loki_telemetry(_make_alert(), base_url="http://loki:3100")

    @pytest.mark.parametrize(
        "url", ["file:///etc/passwd", "ftp://loki:21", "loki:3100", "gopher://x"]
    )
    def test_rejects_non_http_scheme_without_network(self, url):
        with patch.object(loki_telemetry.urllib.request, "urlopen") as m:
            with pytest.raises(LokiFetchError, match="http"):
                fetch_loki_telemetry(_make_alert(), base_url=url)
        m.assert_not_called()

    def test_default_url_logs_warning(self, monkeypatch):
        monkeypatch.delenv("AIOPS_LOKI_URL", raising=False)
        with (
            patch.object(
                loki_telemetry.urllib.request,
                "urlopen",
                return_value=_FakeResponse(_loki_payload()),
            ) as m,
            capture_logs() as logs,
        ):
            fetch_loki_telemetry(_make_alert())
        assert m.call_args.args[0].startswith("http://127.0.0.1:3108/")
        events = [e["event"] for e in logs if e["log_level"] == "warning"]
        assert "loki_telemetry.default_url" in events

    def test_env_url_is_used_without_default_warning(self, monkeypatch):
        monkeypatch.setenv("AIOPS_LOKI_URL", "https://loki.local:3100/")
        with (
            patch.object(
                loki_telemetry.urllib.request,
                "urlopen",
                return_value=_FakeResponse(_loki_payload()),
            ) as m,
            capture_logs() as logs,
        ):
            fetch_loki_telemetry(_make_alert())
        assert m.call_args.args[0].startswith("https://loki.local:3100/loki/")
        assert "loki_telemetry.default_url" not in [e["event"] for e in logs]

    def test_zero_lines_logs_warning(self):
        with (
            patch.object(
                loki_telemetry.urllib.request,
                "urlopen",
                return_value=_FakeResponse(_loki_payload()),
            ),
            capture_logs() as logs,
        ):
            tel = fetch_loki_telemetry(_make_alert(), base_url="http://loki:3100")
        assert tel.lines == 0
        warn = [e for e in logs if e["event"] == "loki_telemetry.no_lines"]
        assert warn and warn[0]["selector"] == '{service="toy-orders",round="r1"}'


# ---------------------------------------------------------------- runner
class TestRunnerTelemetrySelection:
    @pytest.mark.anyio
    async def test_without_loki_label_runner_uses_fixture(self):
        store = InMemoryStore()
        runner = PipelineRunner(store=store, engine=None)
        alert = _make_alert(service="payment-svc", tags={})
        with patch.object(
            loki_telemetry,
            "fetch_loki_telemetry",
            side_effect=AssertionError("no Loki"),
        ):
            await runner._execute_pipeline(alert, _NullLog())
        state = store.get(alert.correlation_id)
        assert state is not None
        source = state.metadata["telemetry_source"]
        assert source.startswith("simulated-fixture:payment-pool-exhaustion:")

    @pytest.mark.anyio
    async def test_with_loki_label_runner_uses_loki(self):
        store = InMemoryStore()
        runner = PipelineRunner(store=store, engine=None)
        payload = _loki_payload(
            ({"service": "toy-orders", "level": "ERROR"}, [[TS_NS, "boom"]])
        )
        with patch.object(
            loki_telemetry.urllib.request,
            "urlopen",
            return_value=_FakeResponse(payload),
        ):
            await runner._execute_pipeline(_make_alert(), _NullLog())
        state = store.get("inc-20261211-loki0001")
        assert state is not None
        source = state.metadata["telemetry_source"]
        assert source == 'loki:{service="toy-orders",round="r1"}:lines=1'


class _NullLog:
    def info(self, *a: Any, **k: Any) -> None:
        return None

    def warning(self, *a: Any, **k: Any) -> None:
        return None
