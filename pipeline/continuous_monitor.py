"""Vigia Barato — camada barata de monitoramento contínuo (VB2).

A cada ``tick`` consulta uma janela de métricas numa ``MetricsSource``, monta
``MetricPoint`` por métrica e reaproveita a matemática já existente (a mesma
cadeia de ``interfaces/demo/analyzer.py``): ``compute_ewma_slope`` →
``compute_risk_score`` (+ ``detect_saturation``) → ``RiskTracker.update`` →
``get_event_level``. Aplica os portões D3 de ``predictive_stage`` (série curta,
efeito relativo mínimo) para flat/ruído não alertarem.

Camada barata: NUNCA chama LLM (não importa ``adapters.llm``) e não executa
nada em infra — somente leitura de métricas.

VB3 — escalada: quando ``should_escalate``, o ``EscalationHook`` injetado monta
um ``IncidentState`` para serviço+janela e chama o pipeline de diagnóstico
(camada profunda, injetada: ``make_blueprint_diagnose`` = V1 ``BlueprintEngine``)
e emite o aviso proativo ("vai estourar em ~X min" / "saturação no teto").
O resultado é PROPOSTA + postmortem: nenhum caminho aqui executa infra
(fail-closed; aprovação humana continua obrigatória). A previsão é sempre
``verification_mode="simulated"``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from application.ports.telemetry_sources import MetricsSource
from core.lifecycle import LifecycleEvent
from data.models import MetricPoint
from domain.alert import NormalizedAlert
from domain.incident_state import IncidentState
from pipeline.metric_correlation import compute_metric_correlation
from pipeline.metric_predictor import compute_ewma_slope
from pipeline.predictive_stage import (
    MIN_RELATIVE_EFFECT,
    MIN_SERIES_POINTS,
    _relative_effect,
)
from pipeline.risk_scorer import (
    MetricTrendSignal,
    compute_risk_score,
    get_event_level,
    relative_slope,
)
from pipeline.risk_tracker import RiskTracker
from pipeline.saturation_detector import (
    SaturationSignal,
    detect_saturation,
    detect_sustained_level,
)

logger = logging.getLogger(__name__)

DEFAULT_WINDOW_MINUTES = 60
DEFAULT_ESCALATE_ETA_MINUTES = 30.0
DEFAULT_EWMA_THRESHOLD = 0.90  # mesmo default do DemoAnalyzer (métricas normalizadas)


@dataclass(frozen=True)
class MonitorTick:
    """Resultado de um tick do monitor."""

    timestamp: datetime
    score: float
    level: str | None  # "prediction.alert" | "prediction.warning" | None
    eta_minutes: float | None
    saturation: SaturationSignal | None
    should_escalate: bool


DEFAULT_REARM_MINUTES = 30.0
VERIFICATION_MODE = "simulated"


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _elapsed(now: datetime, last: datetime) -> timedelta:
    """``now - last`` tolerando mistura naive/aware (estado persistido)."""
    if (now.tzinfo is None) == (last.tzinfo is None):
        return now - last
    return _aware(now) - _aware(last)


class EscalationStateStore:
    """Persistência JSON opt-in do ``_last`` de escalada por serviço (EG1).

    Arquivo: ``{"<service>": "<iso timestamp>"}``. Escrita atômica
    (tmp + ``os.replace``). Falhas de I/O ou arquivo corrompido nunca
    derrubam o vigia: logam e seguem com estado vazio/em memória.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _read_all(self) -> dict[str, str]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("continuous_monitor.state_load_failed", exc_info=True)
            return {}
        if not isinstance(raw, dict):
            logger.warning("continuous_monitor.state_invalid")
            return {}
        return {k: v for k, v in raw.items() if isinstance(v, str)}

    def load(self, service: str) -> datetime | None:
        value = self._read_all().get(service)
        if value is None:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            logger.warning("continuous_monitor.state_invalid_timestamp")
            return None

    def save(self, service: str, last: datetime | None) -> None:
        data = self._read_all()
        if last is None:
            data.pop(service, None)
        else:
            data[service] = last.isoformat()
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            logger.warning("continuous_monitor.state_save_failed", exc_info=True)


@dataclass(frozen=True)
class EscalationResult:
    """Resultado de uma escalada: proposta + postmortem, NUNCA execução."""

    tick: MonitorTick
    state: IncidentState
    warning_sent: bool
    error: str | None = None
    executed_infra: bool = False  # invariante: a camada barata não executa infra
    requires_human_approval: bool = True
    verification_mode: str = VERIFICATION_MODE


class EscalationHook:
    """Escala da camada barata para a profunda (diagnóstico) + avisa proativamente.

    ``diagnose``: ``IncidentState -> IncidentState`` (ex.: ``make_blueprint_diagnose``);
    ``notify``: recebe um ``LifecycleEvent`` ``prediction.*`` (ex.: Slack dry-run);
    ``audit``: recebe um dict de auditoria (sempre ``verification_mode=simulated``).
    Dedup: um incidente aberto gera UM diagnóstico (o token da camada profunda é
    o recurso caro). Re-arma só após ``rearm_minutes`` consecutivos de
    recuperação; oscilações breves não abrem um incidente novo.
    """

    def __init__(
        self,
        diagnose: Callable[[IncidentState], IncidentState],
        *,
        notify: Callable[[LifecycleEvent], Any] | None = None,
        audit: Callable[[dict[str, Any]], None] | None = None,
        service: str = "unknown",
        rearm_minutes: float = DEFAULT_REARM_MINUTES,
        state_path: str | Path | None = None,
    ) -> None:
        self.diagnose = diagnose
        self.notify = notify
        self.audit = audit
        self.service = service
        self.rearm = timedelta(minutes=rearm_minutes)
        self._healthy_since: datetime | None = None
        # EG1: persistência opt-in; sem ``state_path`` tudo segue em memória.
        self._store = EscalationStateStore(state_path) if state_path else None
        self._last: datetime | None = (
            self._store.load(service) if self._store is not None else None
        )

    def reset(self) -> None:
        self._healthy_since = None
        if self._last is None:
            return
        self._last = None
        if self._store is not None:
            self._store.save(self.service, None)

    def __call__(
        self, tick: MonitorTick, window: tuple[datetime, datetime]
    ) -> EscalationResult | None:
        if not tick.should_escalate:
            if self._last is not None:
                if self._healthy_since is None:
                    self._healthy_since = tick.timestamp
                if _elapsed(tick.timestamp, self._healthy_since) >= self.rearm:
                    self.reset()
            return None
        self._healthy_since = None
        if self._last is not None:
            return None
        self._last = tick.timestamp
        if self._store is not None:
            self._store.save(self.service, self._last)
        state = self._build_state(tick, window)
        warning_sent = self._warn(tick, state)
        error: str | None = None
        try:
            state = self.diagnose(state)
        except Exception as exc:  # camada profunda fora não derruba o vigia
            logger.exception("continuous_monitor.diagnose_failed")
            error = str(exc)
        result = EscalationResult(tick, state, warning_sent, error)
        self._audit(result)
        return result

    def _build_state(
        self, tick: MonitorTick, window: tuple[datetime, datetime]
    ) -> IncidentState:
        ts = (
            tick.timestamp
            if tick.timestamp.tzinfo
            else tick.timestamp.replace(tzinfo=timezone.utc)
        )
        cid = f"inc-{ts.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
        sat = tick.saturation is not None
        eta = f"~{tick.eta_minutes:.0f} min" if tick.eta_minutes is not None else "?"
        alert = NormalizedAlert(
            source="continuous_monitor",
            source_id=f"monitor-{cid}",
            correlation_id=cid,
            title=(
                f"Saturação no teto em {self.service}"
                if sat
                else f"Previsão de estouro em {eta} — {self.service}"
            ),
            description=(
                f"Vigia barato: nível {tick.level}, score {tick.score:.0f}, "
                f"ETA {eta}. Previsão {VERIFICATION_MODE}."
            ),
            severity="critical" if tick.level == "prediction.alert" else "warning",
            alert_type="PredictiveSaturation" if sat else "PredictiveTrend",
            timestamp=ts,
            detection_timestamp=ts,
            service=self.service,
            tags={"verification_mode": VERIFICATION_MODE},
        )
        return IncidentState(
            incident_id=cid,
            correlation_id=cid,
            alert=alert,
            received_at=ts,
            started_at=ts,
            no_llm=False,
            metadata={
                "monitor_window": {
                    "start": window[0].isoformat(),
                    "end": window[1].isoformat(),
                },
                "monitor_tick": {
                    "score": tick.score,
                    "level": tick.level,
                    "eta_minutes": tick.eta_minutes,
                    "saturation": sat,
                },
                "verification_mode": VERIFICATION_MODE,
            },
        )

    def _warn(self, tick: MonitorTick, state: IncidentState) -> bool:
        if self.notify is None:
            return False
        event = LifecycleEvent(
            event_type=tick.level or "prediction.warning",
            node_name=None,
            correlation_id=state.correlation_id,
            timestamp=tick.timestamp,
            data={
                "event_level": tick.level,
                "risk_score": tick.score,
                "eta_minutes": tick.eta_minutes,
                "saturation": tick.saturation is not None,
                "service": self.service,
                "signals": ["saturation"] if tick.saturation else ["trend"],
                "scenario": state.alert.title,
                "verification_mode": VERIFICATION_MODE,
            },
        )
        try:
            out = self.notify(event)
            if inspect.isawaitable(out):
                asyncio.run(_await(out))
            return True
        except Exception:  # Slack nunca bloqueia o diagnóstico
            logger.warning("continuous_monitor.notify_failed", exc_info=True)
            return False

    def _audit(self, result: EscalationResult) -> None:
        record = {
            "event": "continuous_monitor.escalation",
            "correlation_id": result.state.correlation_id,
            "service": self.service,
            "level": result.tick.level,
            "eta_minutes": result.tick.eta_minutes,
            "verification_mode": result.verification_mode,
            "executed_infra": result.executed_infra,
            "requires_human_approval": result.requires_human_approval,
            "error": result.error,
        }
        logger.info("continuous_monitor.escalation %s", record)
        if self.audit is not None:
            try:
                self.audit(record)
            except Exception:
                logger.warning("continuous_monitor.audit_failed", exc_info=True)


async def _await(awaitable: Any) -> Any:
    return await awaitable


@dataclass
class MonitorHealth:
    """Self-health do vigia (EG1): ticks, última escalada, estado da fonte."""

    ticks_processed: int = 0
    escalations_total: int = 0
    last_escalation_at: datetime | None = None
    source_ok: bool = True
    consecutive_source_failures: int = 0
    last_source_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticks_processed": self.ticks_processed,
            "escalations_total": self.escalations_total,
            "last_escalation_at": (
                self.last_escalation_at.isoformat() if self.last_escalation_at else None
            ),
            "source_status": "OK" if self.source_ok else "FAIL",
            "consecutive_source_failures": self.consecutive_source_failures,
            "last_source_error": self.last_source_error,
        }

    def to_prometheus(self) -> str:
        """Exposição Prometheus (mesmo estilo de ``AgentTelemetry``)."""
        last = self.last_escalation_at.timestamp() if self.last_escalation_at else 0
        return (
            "# TYPE agent_monitor_ticks_total counter\n"
            f"agent_monitor_ticks_total {self.ticks_processed}\n"
            "# TYPE agent_monitor_escalations_total counter\n"
            f"agent_monitor_escalations_total {self.escalations_total}\n"
            "# TYPE agent_monitor_last_escalation_timestamp_seconds gauge\n"
            f"agent_monitor_last_escalation_timestamp_seconds {last}\n"
            "# TYPE agent_monitor_source_up gauge\n"
            f"agent_monitor_source_up {1 if self.source_ok else 0}\n"
            "# TYPE agent_monitor_source_failures_consecutive gauge\n"
            f"agent_monitor_source_failures_consecutive "
            f"{self.consecutive_source_failures}\n"
        )


class ContinuousMonitor:
    """Loop barato: ``tick(now)`` é determinístico e testável sem sleep."""

    def __init__(
        self,
        source: MetricsSource,
        *,
        interval_seconds: float = 60,
        ewma_threshold: float | None = DEFAULT_EWMA_THRESHOLD,
        escalate_eta_minutes: float = DEFAULT_ESCALATE_ETA_MINUTES,
        tracker: RiskTracker | None = None,
        metrics: list[str] | None = None,
        ceilings: dict[str, float] | None = None,
        sustained_levels: dict[str, tuple[float, float]] | None = None,
        window_minutes: float = DEFAULT_WINDOW_MINUTES,
        step_seconds: int = 60,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] | None = None,
        escalation: EscalationHook | None = None,
        correlation_enabled: bool = False,
        correlation_min_strength: float = 0.6,
        correlation_min_metrics: int = 2,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds deve ser > 0")
        self.source = source
        self.interval_seconds = interval_seconds
        self.ewma_threshold = ewma_threshold
        self.escalate_eta_minutes = escalate_eta_minutes
        self.tracker = tracker if tracker is not None else RiskTracker()
        self.metrics = list(metrics) if metrics else [""]  # "" = todas (CSV)
        self.ceilings = dict(ceilings or {})
        # métrica -> (nível-alvo, teto/denominador) para nível crônico acima do alvo
        self.sustained_levels = dict(sustained_levels or {})
        self.window = timedelta(minutes=window_minutes)
        self.step_seconds = step_seconds
        self.correlation_enabled = correlation_enabled
        self.correlation_min_strength = correlation_min_strength
        self.correlation_min_metrics = correlation_min_metrics
        self._sleep = sleep
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.history: list[MonitorTick] = []
        self.escalation = escalation
        self.escalations: list[EscalationResult] = []
        self.health = MonitorHealth()

    def _points(self, now: datetime) -> dict[str, list[MetricPoint]]:
        by_name: dict[str, list[MetricPoint]] = {}
        for query in self.metrics:
            rows = self.source.query(
                query, now - self.window, now, step_seconds=self.step_seconds
            )
            for r in rows:
                ts = r["timestamp"]
                if isinstance(ts, str):
                    ts = datetime.fromisoformat(ts)
                by_name.setdefault(r["metric"], []).append(
                    MetricPoint(ts, r.get("service", ""), r["metric"], r["value"])
                )
        for pts in by_name.values():
            pts.sort(key=lambda p: p.timestamp)
        return by_name

    def tick(self, now: datetime) -> MonitorTick:
        """Avalia a janela terminada em ``now`` (sem sleep, sem relógio)."""
        best: MetricTrendSignal | None = None
        saturation: SaturationSignal | None = None
        informative: dict[str, list[MetricPoint]] = {}
        try:
            by_name = self._points(now)
        except Exception as exc:  # estado da fonte p/ self-health; propaga igual
            self.health.source_ok = False
            self.health.consecutive_source_failures += 1
            self.health.last_source_error = str(exc)
            logger.warning(
                "continuous_monitor.health source=FAIL consecutive=%d",
                self.health.consecutive_source_failures,
            )
            raise
        self.health.source_ok = True
        self.health.consecutive_source_failures = 0
        self.health.last_source_error = None
        for name, points in by_name.items():
            if len(points) < MIN_SERIES_POINTS:
                continue
            values = [p.value for p in points]
            sat = detect_saturation(points, self.ceilings.get(name))
            if sat is None and name in self.sustained_levels:
                target_level, denom = self.sustained_levels[name]
                sat = detect_sustained_level(points, target_level, denom)
            if sat is not None and (
                saturation is None
                or sat.sustained_samples > saturation.sustained_samples
            ):
                saturation = sat
            if _relative_effect(values) < MIN_RELATIVE_EFFECT:
                continue  # flat/ruído (D3)
            informative[name] = points
            slope, eta = compute_ewma_slope(
                points, span=10, threshold=self.ewma_threshold
            )
            # ETA dentro do horizonte de escalada = "vai cruzar o limiar em
            # breve": sinal forte de tendência (equivale a ponto de mudança).
            imminent = (
                slope > 0 and eta is not None and eta <= self.escalate_eta_minutes
            )
            if best is None or slope > best.slope:
                best = MetricTrendSignal(
                    slope=slope,
                    eta_minutes=eta,
                    change_point_detected=imminent,
                    relative_slope=relative_slope(slope, sum(values) / len(values)),
                )
        corr = None
        if self.correlation_enabled:
            corr = compute_metric_correlation(
                informative,
                min_strength=self.correlation_min_strength,
                min_metrics=self.correlation_min_metrics,
            )
        raw = compute_risk_score(
            best,
            None,
            None,
            use_relative_slope=True,
            saturation_signal=saturation,
            correlation_signal=corr,
        )
        score = self.tracker.update(raw)
        level = get_event_level(score)
        eta = best.eta_minutes if best else None
        should_escalate = level is not None and (
            level == "prediction.alert"
            or saturation is not None
            or (eta is not None and eta <= self.escalate_eta_minutes)
        )
        result = MonitorTick(now, score, level, eta, saturation, should_escalate)
        self.history.append(result)
        self.health.ticks_processed += 1
        if self.escalation is not None:
            try:
                esc = self.escalation(result, (now - self.window, now))
            except Exception:  # a escalada nunca derruba o tick barato
                logger.exception("continuous_monitor.escalation_failed")
                esc = None
            if esc is not None:
                self.escalations.append(esc)
                self.health.escalations_total += 1
                self.health.last_escalation_at = result.timestamp
                logger.info("continuous_monitor.health %s", self.health.to_dict())
        return result

    async def atick(self, now: datetime) -> MonitorTick:
        """``tick`` sem bloquear o event loop (diagnóstico roda em thread)."""
        return await asyncio.to_thread(self.tick, now)

    def run_for(self, ticks: int) -> list[MonitorTick]:
        """Executa ``ticks`` iterações com ``sleep(interval_seconds)`` entre elas."""
        out: list[MonitorTick] = []
        for i in range(ticks):
            out.append(self.tick(self._clock()))
            if i < ticks - 1:
                self._sleep(self.interval_seconds)
        return out

    def run_forever(self) -> None:  # pragma: no cover - loop infinito
        while True:
            try:
                self.tick(self._clock())
            except Exception:  # o vigia não pode morrer por uma falha de fonte
                logger.exception("continuous_monitor.tick_failed")
            self._sleep(self.interval_seconds)
