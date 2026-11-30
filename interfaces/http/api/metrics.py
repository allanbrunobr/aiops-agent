from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from core.agent_telemetry import AgentTelemetry
from interfaces.http.metrics.pipeline import PipelineMetricsCollector

router = APIRouter(prefix="/api/v1", tags=["metrics"])


def get_metrics_collector() -> PipelineMetricsCollector:
    """Placeholder — substituído pelo composition root em server/app.py."""
    raise NotImplementedError("Collector must be injected via app.dependency_overrides")


@router.get("/metrics/pipeline")
async def get_pipeline_metrics(
    collector: PipelineMetricsCollector = Depends(get_metrics_collector),
) -> dict[str, Any]:
    """Retorna métricas agregadas de execução de pipelines.

    Inclui contagens (completed/failed/in-progress), distribuição de latência
    (p50/p90/p99), e duração por estágio.
    """
    return collector.get_summary()


def get_agent_telemetry() -> AgentTelemetry:
    """Placeholder — substituído pelo composition root em server/app.py."""
    raise NotImplementedError("Telemetry must be injected via app.dependency_overrides")


@router.get("/metrics/agent")
async def get_agent_metrics(
    telemetry: AgentTelemetry = Depends(get_agent_telemetry),
) -> dict[str, Any]:
    """Auto-telemetria do agente: chamadas LLM, tokens, latência, escaladas."""
    return telemetry.get_summary()


@router.get("/metrics/agent/prometheus", response_class=PlainTextResponse)
async def get_agent_metrics_prometheus(
    telemetry: AgentTelemetry = Depends(get_agent_telemetry),
) -> str:
    """Mesmas métricas em texto de exposição Prometheus."""
    return telemetry.to_prometheus()
