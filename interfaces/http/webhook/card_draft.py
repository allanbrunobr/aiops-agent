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

# AIOPS-101 A4/A6: tudo que vem do alerta ou do log é texto não confiável.
MAX_FIELD_CHARS = 2000
_MD_SPECIAL = re.compile(r"([\\`*_\[\]()#!|~])")
_URL_SCHEME = re.compile(r"(?i)\b(?:http(s?)|ftp|file|javascript|data):(//)?")


def _one_line(value: object) -> str:
    text = value if isinstance(value, str) else str(value)
    text = re.sub(r"\s*[\r\n]+\s*", " \u23ce ", text)
    if len(text) > MAX_FIELD_CHARS:
        text = (
            text[:MAX_FIELD_CHARS] + f" [truncated {len(text) - MAX_FIELD_CHARS} chars]"
        )
    return text


def _defang(text: str) -> str:
    """Esquema de URL inerte: nada clicável nem carregável no .md."""
    return _URL_SCHEME.sub(
        lambda m: (
            m.group(0).replace(":", "[:]", 1).replace("[", "\\[").replace("]", "\\]")
        ),
        text,
    )


def md_text(value: object) -> str:
    """Texto inline de uma linha, com markdown/HTML neutralizados."""
    text = _one_line(value)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = _MD_SPECIAL.sub(r"\\\1", text)
    return _defang(text)


def md_code(value: object) -> str:
    """Conteúdo de code span: sem crase, sem URL ativa, sem ![ / ](."""
    text = _one_line(value).replace("`", "\u02b9")
    text = text.replace("<", "\u2039").replace(">", "\u203a")
    text = text.replace("![", "!\\[").replace("](", "]\\(")
    return _URL_SCHEME.sub(lambda m: m.group(0).replace(":", "[:]", 1), text)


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
        "\n".join(
            f"  - `{md_code(k)}`: `{md_code(v)}`" for k, v in sorted(tags.items())
        )
        or "  - (none)"
    )
    ev_lines = (
        "\n".join(f"- {md_text(e)}" for e in evidence) or "- (no evidence returned)"
    )
    src = md_code(telemetry_source)
    reason = md_text(telemetry_reason)

    is_real = telemetry_source.startswith("loki:")
    kind = "REAL (logs do Loki local)" if is_real else "SIMULADA"
    if is_real:
        repro = (
            f"1. Telemetria do incidente: logs reais puxados do Loki `{src}`\n"
            f"   (escolhido por: {reason}). Metricas/traces: nenhum.\n"
            "   Reproduzir: subir o servico de brinquedo da rodada (teste-loop/aiops-108/) e consultar o mesmo seletor."
        )
        simulated = "- nada: os logs vem do Loki; o alerta vem do Grafana por LogQL."
    else:
        repro = (
            f"1. Telemetria do incidente: cenario simulado `{src}`\n"
            f"   (escolhido por: {reason}).\n"
            "   Reproduzir offline: `python -c \"import data.sample_incident; from data.registry import get_scenario; get_scenario('<cenario>')(<seed>)\"`."
        )
        simulated = f"- logs/metricas/traces: gerados pelo cenario `{src}` (nao vem do Grafana)."

    body = f"""# [DRAFT] {md_text(alert.title)} — {md_text(alert.service or "unknown service")}

> RASCUNHO LOCAL gerado pelo aiops-agent (modo no-llm). Nao e card real; nada
> foi enviado ao Jira/Slack. Telemetria: **{kind}** (`{src}`).

## Alerta
- correlation_id: `{md_code(alert.correlation_id)}`
- fonte: `{md_code(alert.source)}` / source_id `{md_code(alert.source_id)}`
- severidade: `{md_code(alert.severity)}`
- startsAt: `{alert.timestamp.isoformat() if alert.timestamp else ""}`
- recebido (UTC): `{now.isoformat()}`
- descricao: {md_text(alert.description or "(none)")}
- labels:
{labels}

## Causa raiz diagnosticada
**{md_text(diagnosis.get("root_cause", "(none)"))}**

- confianca: `{md_code(diagnosis.get("confidence", "n/a"))}`
- servicos afetados: {md_text(", ".join(str(a) for a in affected) or "(none)")}
- versao deployada detectada: `{md_code(diagnosis.get("deployed_version", "n/a"))}`
- safety verdict: `{md_code(safety_verdict)}`
- duracao do pipeline: `{md_code(duration_ms)} ms`

## Evidencias
{ev_lines}

## Passos de reproducao (PoC local)
{repro}
2. Subir o webhook local: `GRAFANA_WEBHOOK_TOKEN=test-grafana-token-local AIOPS_DRAFT_DIR=teste-loop/rascunhos python infra/run_webhook_server.py`.
3. Disparar o alerta `{md_code(alert.title)}` (Grafana local ou `infra/test-webhook.sh`).
4. Conferir este rascunho em `teste-loop/rascunhos/`.

## O que e simulado
{simulated}
- o alerta em si (labels/horario) vem do webhook recebido.
"""
    path.write_text(body, encoding="utf-8")
    return path
