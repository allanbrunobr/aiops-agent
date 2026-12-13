"""Real log telemetry from a Loki instance (AIOPS-108).

Opt-in per alert: label ``aiops_telemetry=loki``. The runner then pulls the
service's log lines from Loki (``GET /loki/api/v1/query_range``) instead of a
simulated fixture, and builds the incident from those lines only (no metrics,
no traces). Loki base URL comes from ``AIOPS_LOKI_URL`` (default
``http://127.0.0.1:3108``, the local test Loki; a warning is logged when the
default is used). Only ``http``/``https`` URLs are accepted. Stdlib only (urllib).

Stream selector: ``{service="<alert.service>"}`` plus ``round="<aiops_round>"``
when the alert carries that label. Window: last ``AIOPS_LOKI_WINDOW_S`` seconds
(default 900). Lines are requested newest-first (``direction=backward``, so the
``limit`` keeps the most recent lines) and sorted oldest-first afterwards.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import structlog

from domain.alert import NormalizedAlert
from domain.incident import LogEntry, SimulatedIncident

log = structlog.get_logger()

DEFAULT_LOKI_URL = "http://127.0.0.1:3108"
DEFAULT_WINDOW_S = 900
DEFAULT_LIMIT = 2000
# AIOPS-101: teto por linha (a linha é texto livre de quem gera o log).
MAX_LINE_CHARS = 2048


class LokiFetchError(RuntimeError):
    """Loki unreachable or returned an invalid payload."""


def wants_loki(alert: NormalizedAlert) -> bool:
    return (alert.tags or {}).get("aiops_telemetry") == "loki"


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_selector(alert: NormalizedAlert) -> str:
    parts = [f'service="{_quote(alert.service or "unknown")}"']
    rnd = (alert.tags or {}).get("aiops_round")
    if rnd:
        parts.append(f'round="{_quote(rnd)}"')
    return "{" + ",".join(parts) + "}"


@dataclass(frozen=True)
class LokiTelemetry:
    incident: SimulatedIncident
    selector: str
    lines: int
    reason: str

    @property
    def source_label(self) -> str:
        return f"loki:{self.selector}:lines={self.lines}"


def _json_object(line: str) -> dict[str, Any] | None:
    """Return the line as a JSON object, or None for plain-text lines."""
    try:
        obj = json.loads(line)
    except ValueError:
        return None  # plain-text line: the caller keeps the raw line
    return obj if isinstance(obj, dict) else None


def _resolve_base_url(base_url: str | None) -> str:
    raw = base_url or os.environ.get("AIOPS_LOKI_URL")
    if not raw:
        log.warning(
            "loki_telemetry.default_url",
            url=DEFAULT_LOKI_URL,
            detail="AIOPS_LOKI_URL not set; using the local test default",
        )
        raw = DEFAULT_LOKI_URL
    scheme = urllib.parse.urlsplit(raw).scheme.lower()
    if scheme not in ("http", "https"):
        raise LokiFetchError(
            f"AIOPS_LOKI_URL must be http(s); got scheme {scheme or '<none>'!r}"
        )
    return raw.rstrip("/")


def _cap(text: str) -> str:
    if len(text) <= MAX_LINE_CHARS:
        return text
    return text[:MAX_LINE_CHARS] + " [truncated]"


def _parse_line(ts_ns: str, line: str, stream: dict) -> LogEntry:
    ts = datetime.fromtimestamp(int(ts_ns) / 1e9, tz=timezone.utc).replace(tzinfo=None)
    level = (stream.get("level") or "").upper()
    # AIOPS-101 A5(a): o label do stream (coletor/seletor) vence o "service" do
    # corpo da linha, que é texto livre e escolheria o alvo do kubectl.
    stream_service = stream.get("service")
    service = stream_service or "unknown"
    message = line
    obj = _json_object(line)
    if obj is not None:
        level = str(obj.get("level") or level).upper()
        if not stream_service:
            service = str(obj.get("service") or service)
        message = str(obj.get("msg") or obj.get("message") or line)
    return LogEntry(
        timestamp=ts,
        level=_cap(level or "INFO")[:16],
        service=_cap(service)[:253],
        message=_cap(message),
    )


def fetch_loki_telemetry(
    alert: NormalizedAlert,
    *,
    base_url: str | None = None,
    window_s: int | None = None,
    limit: int = DEFAULT_LIMIT,
    timeout_s: float = 10.0,
) -> LokiTelemetry:
    base = _resolve_base_url(base_url)
    window = window_s or int(os.environ.get("AIOPS_LOKI_WINDOW_S", DEFAULT_WINDOW_S))
    selector = build_selector(alert)
    end_ns = time.time_ns()
    start_ns = end_ns - window * 1_000_000_000
    qs = urllib.parse.urlencode(
        {
            "query": selector,
            "start": str(start_ns),
            "end": str(end_ns),
            "limit": str(limit),
            "direction": "backward",
        }
    )
    url = f"{base}/loki/api/v1/query_range?{qs}"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:  # noqa: S310 — local test Loki
            payload = json.load(resp)
    except (OSError, ValueError) as exc:
        raise LokiFetchError(f"Loki query failed ({base}, {selector}): {exc}") from exc

    try:
        logs = [
            _parse_line(ts_ns, line, stream.get("stream", {}))
            for stream in payload.get("data", {}).get("result", [])
            for ts_ns, line in stream.get("values", [])
        ]
    except (AttributeError, TypeError, ValueError) as exc:
        raise LokiFetchError(
            f"Loki returned an unexpected payload ({base}, {selector}): {exc}"
        ) from exc
    logs.sort(key=lambda e: e.timestamp)  # backward query -> oldest first
    if not logs:
        log.warning(
            "loki_telemetry.no_lines",
            selector=selector,
            window_s=window,
            url=base,
        )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    first = logs[0].timestamp if logs else now
    incident = SimulatedIncident(
        logs=logs,
        metrics=[],
        traces=[],
        deploy_time=first,
        spike_start=first,
        detection_time=now,
        fix_time=now,
        actual_root_cause="unknown (real telemetry from Loki)",
        actual_fix="unknown",
    )
    return LokiTelemetry(
        incident=incident,
        selector=selector,
        lines=len(logs),
        reason=f"label aiops_telemetry=loki ({base})",
    )
