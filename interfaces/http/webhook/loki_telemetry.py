"""Real log telemetry from a Loki instance (AIOPS-108).

Opt-in per alert: label ``aiops_telemetry=loki``. The runner then pulls the
service's log lines from Loki (``GET /loki/api/v1/query_range``) instead of a
simulated fixture, and builds the incident from those lines only (no metrics,
no traces). Loki base URL comes from ``AIOPS_LOKI_URL`` (default
``http://127.0.0.1:3108``, the local test Loki). Stdlib only (urllib).

Stream selector: ``{service="<alert.service>"}`` plus ``round="<aiops_round>"``
when the alert carries that label. Window: last ``AIOPS_LOKI_WINDOW_S`` seconds
(default 900).
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from domain.alert import NormalizedAlert
from domain.incident import LogEntry, SimulatedIncident

DEFAULT_LOKI_URL = "http://127.0.0.1:3108"
DEFAULT_WINDOW_S = 900
DEFAULT_LIMIT = 2000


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


def _parse_line(ts_ns: str, line: str, stream: dict) -> LogEntry:
    ts = datetime.fromtimestamp(int(ts_ns) / 1e9, tz=timezone.utc).replace(tzinfo=None)
    level = (stream.get("level") or "").upper()
    service = stream.get("service") or "unknown"
    message = line
    try:
        obj = json.loads(line)
        if isinstance(obj, dict):
            level = str(obj.get("level") or level).upper()
            service = str(obj.get("service") or service)
            message = str(obj.get("msg") or obj.get("message") or line)
    except ValueError:
        obj = None  # plain-text line: keep the raw line as message
    return LogEntry(
        timestamp=ts, level=level or "INFO", service=service, message=message
    )


def fetch_loki_telemetry(
    alert: NormalizedAlert,
    *,
    base_url: str | None = None,
    window_s: int | None = None,
    limit: int = DEFAULT_LIMIT,
    timeout_s: float = 10.0,
) -> LokiTelemetry:
    base = (base_url or os.environ.get("AIOPS_LOKI_URL") or DEFAULT_LOKI_URL).rstrip(
        "/"
    )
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
            "direction": "forward",
        }
    )
    url = f"{base}/loki/api/v1/query_range?{qs}"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:  # noqa: S310 — local test Loki
            payload = json.load(resp)
    except (OSError, ValueError) as exc:
        raise LokiFetchError(f"Loki query failed ({base}, {selector}): {exc}") from exc

    logs: list[LogEntry] = []
    for stream in payload.get("data", {}).get("result", []):
        labels = stream.get("stream", {})
        for ts_ns, line in stream.get("values", []):
            logs.append(_parse_line(ts_ns, line, labels))
    logs.sort(key=lambda e: e.timestamp)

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
