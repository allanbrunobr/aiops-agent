from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from core.agent_telemetry import AgentTelemetry
from interfaces.http.metrics.pipeline import PipelineMetricsCollector

router = APIRouter(tags=["metrics"])
pipeline_router = APIRouter(prefix="/api/v1", tags=["metrics"])


def get_metrics_collector(request: Request) -> PipelineMetricsCollector:
    return request.app.state.metrics_collector


@pipeline_router.get("/metrics/pipeline")
async def get_pipeline_metrics(
    collector: PipelineMetricsCollector = Depends(get_metrics_collector),
) -> dict[str, Any]:
    """Retorna métricas agregadas de execução de pipelines.

    Inclui contagens (completed/failed/in-progress), distribuição de latência
    (p50/p90/p99), e duração por estágio.
    """
    return collector.get_summary()


def get_agent_telemetry(request: Request) -> AgentTelemetry:
    return request.app.state.agent_telemetry


@router.get("/api/v1/metrics/agent")
async def get_agent_metrics(
    telemetry: AgentTelemetry = Depends(get_agent_telemetry),
) -> dict[str, Any]:
    """Auto-telemetria do agente: chamadas LLM, tokens, latência, escaladas."""
    return telemetry.get_summary()


@router.get("/metrics", response_class=PlainTextResponse)
@router.get("/api/v1/metrics/agent/prometheus", response_class=PlainTextResponse)
async def get_agent_metrics_prometheus(
    telemetry: AgentTelemetry = Depends(get_agent_telemetry),
) -> str:
    """Mesmas métricas em texto de exposição Prometheus."""
    return telemetry.to_prometheus()
