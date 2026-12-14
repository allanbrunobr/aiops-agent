"""EG1: persistência opt-in do estado de escalada + self-health do monitor.

Tudo em ``tmp_path``; diagnóstico mockado; nada toca infra nem ``output/``.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from application.ports.telemetry_sources import MetricsSource
from domain.incident_state import IncidentState
from pipeline.continuous_monitor import (
    ContinuousMonitor,
    EscalationHook,
    EscalationResult,
    EscalationStateStore,
    MonitorHealth,
    MonitorTick,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 11, 22, 8, 0)
WINDOW = (T0 - timedelta(minutes=60), T0)


def _tick(ts: datetime, escalate: bool = True) -> MonitorTick:
    return MonitorTick(
        ts, 90.0, "prediction.alert" if escalate else None, 10.0, None, escalate
    )


def _diag(state: IncidentState) -> IncidentState:
    return state


def _hook(path: Path | None, service: str = "svc") -> EscalationHook:
    return EscalationHook(diagnose=_diag, service=service, state_path=path)


def test_default_is_in_memory_and_writes_nothing(tmp_path: Path) -> None:
    assert _hook(None)(_tick(T0), WINDOW) is not None
    assert _hook(None)(_tick(T0 + timedelta(minutes=1)), WINDOW) is not None
    assert list(tmp_path.iterdir()) == []


def test_persisted_cooldown_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    assert _hook(path)(_tick(T0), WINDOW) is not None
    # "restart": novo hook lê o arquivo; dentro do rearm → não re-escala
    restarted = _hook(path)
    assert restarted(_tick(T0 + timedelta(minutes=5)), WINDOW) is None
    # O tempo sozinho não encerra um incidente ainda ativo.
    assert restarted(_tick(T0 + timedelta(minutes=31)), WINDOW) is None


def test_without_persistence_restart_re_escalates() -> None:
    _hook(None)(_tick(T0), WINDOW)
    assert _hook(None)(_tick(T0 + timedelta(minutes=5)), WINDOW) is not None


def test_reset_clears_persisted_state(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    hook = _hook(path)
    hook(_tick(T0), WINDOW)
    hook(_tick(T0 + timedelta(minutes=1), escalate=False), WINDOW)
    assert json.loads(path.read_text())  # um único tick saudável não rearma
    hook(_tick(T0 + timedelta(minutes=31), escalate=False), WINDOW)
    assert json.loads(path.read_text()) == {}
    assert _hook(path)(_tick(T0 + timedelta(minutes=32)), WINDOW) is not None


def test_state_is_per_service_in_shared_file(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    _hook(path, "a")(_tick(T0), WINDOW)
    assert _hook(path, "b")(_tick(T0 + timedelta(minutes=1)), WINDOW) is not None
    assert set(json.loads(path.read_text())) == {"a", "b"}
    assert _hook(path, "a")(_tick(T0 + timedelta(minutes=2)), WINDOW) is None


def test_corrupt_state_file_falls_back_to_empty(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    assert _hook(path)(_tick(T0), WINDOW) is not None
    assert "svc" in json.loads(path.read_text())


def test_mixed_naive_aware_timestamps_do_not_crash(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    _hook(path)(_tick(T0), WINDOW)  # naive persistido
    aware = (T0 + timedelta(minutes=5)).replace(tzinfo=timezone.utc)
    assert _hook(path)(_tick(aware), WINDOW) is None


def test_store_save_failure_does_not_raise(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    store = EscalationStateStore(blocker / "sub" / "state.json")
    store.save("svc", T0)  # diretório-pai é arquivo → OSError engolido
    assert store.load("svc") is None


class _FlakySource(MetricsSource):
    def __init__(self) -> None:
        self.fail = False

    def query(
        self, promql: str, start: datetime, end: datetime, step_seconds: int = 15
    ) -> list[dict]:
        if self.fail:
            raise RuntimeError("fonte fora")
        return []

    def get_alerts(self, active_only: bool = True) -> list[dict]:
        return []


def test_health_tracks_ticks_and_source_state() -> None:
    src = _FlakySource()
    mon = ContinuousMonitor(src)
    mon.tick(T0)
    mon.tick(T0 + timedelta(minutes=1))
    assert mon.health.ticks_processed == 2
    assert mon.health.source_ok is True
    src.fail = True
    with pytest.raises(RuntimeError):
        mon.tick(T0 + timedelta(minutes=2))
    assert mon.health.source_ok is False
    assert mon.health.consecutive_source_failures == 1
    assert mon.health.ticks_processed == 2
    src.fail = False
    mon.tick(T0 + timedelta(minutes=3))
    assert mon.health.source_ok is True
    assert mon.health.consecutive_source_failures == 0


def test_health_exports_dict_and_prometheus() -> None:
    health = MonitorHealth(
        ticks_processed=7,
        escalations_total=2,
        last_escalation_at=T0,
        source_ok=False,
        consecutive_source_failures=3,
    )
    d = health.to_dict()
    assert d["source_status"] == "FAIL"
    assert d["last_escalation_at"] == T0.isoformat()
    text = health.to_prometheus()
    assert "agent_monitor_ticks_total 7" in text
    assert "agent_monitor_escalations_total 2" in text
    assert "agent_monitor_source_up 0" in text
    assert "agent_monitor_source_failures_consecutive 3" in text


def test_monitor_health_records_escalation() -> None:
    inner = _hook(None)

    class _AlwaysEscalate(EscalationHook):
        def __call__(
            self, tick: MonitorTick, window: tuple[datetime, datetime]
        ) -> EscalationResult | None:
            return inner(_tick(tick.timestamp), window)

    mon = ContinuousMonitor(_FlakySource(), escalation=_AlwaysEscalate(_diag))
    mon.tick(T0)
    assert mon.health.escalations_total == 1
    assert mon.health.last_escalation_at == T0
    assert len(mon.escalations) == 1
