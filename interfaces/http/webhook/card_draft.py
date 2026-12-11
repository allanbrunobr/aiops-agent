"""Local card draft writer (AIOPS-100 PoC).

Writes one markdown file per pipeline run with the diagnosed root cause,
evidence and reproduction steps. It never calls Jira/Slack: it is a local
DRAFT only. Enabled when the runner gets a ``draft_dir``.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from domain.alert import NormalizedAlert


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()[:60] or "alert"


def write_card_draft(
    draft_dir: str | Path,
    alert: NormalizedAlert,
    diagnosis: dict[str, Any],
    *,
    telemetry_source: str,
    telemetry_reason: str,
    safety_verdict: Any = None,
    duration_ms: float | None = None,
) -> Path:
    """Write the draft and return its path."""
    out = Path(draft_dir)
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    path = (
        out
        / f"{now.strftime('%Y%m%dT%H%M%SZ')}-{_slug(alert.title)}-{alert.correlation_id}.md"
    )

    evidence = diagnosis.get("evidence") or []
    affected = diagnosis.get("affected_services") or []
    tags = alert.tags or {}
    labels = (
        "\n".join(f"  - `{k}`: `{v}`" for k, v in sorted(tags.items())) or "  - (none)"
    )
    ev_lines = "\n".join(f"- {e}" for e in evidence) or "- (no evidence returned)"

    is_real = telemetry_source.startswith("loki:")
    kind = "REAL (logs do Loki local)" if is_real else "SIMULADA"
    if is_real:
        repro = (
            f"1. Telemetria do incidente: logs reais puxados do Loki `{telemetry_source}`\n"
            f"   (escolhido por: {telemetry_reason}). Metricas/traces: nenhum.\n"
            "   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor."
        )
        simulated = "- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL."
    else:
        repro = (
            f"1. Telemetria do incidente: cenario simulado `{telemetry_source}`\n"
            f"   (escolhido por: {telemetry_reason}).\n"
            "   Reproduzir offline: `python -c \"import data.sample_incident; from data.registry import get_scenario; get_scenario('<cenario>')(<seed>)\"`."
        )
        simulated = f"- logs/metricas/traces: gerados pelo cenario `{telemetry_source}` (nao vem do Grafana)."

    body = f"""# [DRAFT] {alert.title} — {alert.service or "unknown service"}

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **{kind}** (`{telemetry_source}`).

## Alerta
- correlation_id: `{alert.correlation_id}`
- fonte: `{alert.source}` / source_id `{alert.source_id}`
- severidade: `{alert.severity}`
- startsAt: `{alert.timestamp.isoformat() if alert.timestamp else ""}`
- recebido (UTC): `{now.isoformat()}`
- descricao: {alert.description or "(none)"}
- labels:
{labels}

## Causa raiz diagnosticada
**{diagnosis.get("root_cause", "(none)")}**

- confianca: `{diagnosis.get("confidence", "n/a")}`
- servicos afetados: {", ".join(affected) or "(none)"}
- versao deployada detectada: `{diagnosis.get("deployed_version", "n/a")}`
- safety verdict: `{safety_verdict}`
- duracao do pipeline: `{duration_ms} ms`

## Evidencias
{ev_lines}

## Passos de reproducao (PoC local)
{repro}
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `{alert.title}` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
{simulated}
- o alerta em si (labels/horario) vem do webhook recebido.
"""
    path.write_text(body, encoding="utf-8")
    return path
