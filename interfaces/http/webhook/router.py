from __future__ import annotations

import json
import time
import uuid
from collections import deque
from datetime import datetime, timezone

import structlog
from fastapi import APIRouter, Request

from application.ports.credential_provider import CredentialProvider
from interfaces.http.webhook.dedup import DedupStore, generate_fingerprint
from interfaces.http.webhook.errors import WebhookError
from interfaces.http.webhook.normalizers.registry import NormalizerRegistry
from interfaces.http.webhook.pipeline_runner import PipelineRunner
from interfaces.http.webhook.schemas import ProblemDetail, WebhookResponse

log = structlog.get_logger()

webhook_router = APIRouter(tags=["webhook"])

# Tamanho maximo de payload padrao (1MB) — configuravel via WebhookConfig
DEFAULT_MAX_PAYLOAD_BYTES = 1_048_576


def identify_source(headers: dict[str, str]) -> str | None:
    """Use routing headers only; never trust a source asserted by the body."""
    # Header explicito (nossa convencao)
    alert_source = headers.get("alert-source")
    if alert_source:
        return alert_source.lower()

    # Deteccao por headers especificos de cada fonte
    if "x-pagerduty-signature" in headers:
        return "pagerduty"

    return None


def _admit(request: Request, limit: int) -> bool:
    """Process-wide rolling minute, bounded by limit; no untrusted IP keys."""
    recent: deque[float] | None = getattr(request.app.state, "webhook_requests", None)
    if recent is None:
        recent = deque()
        request.app.state.webhook_requests = recent
    now = time.monotonic()
    while recent and recent[0] <= now - 60:
        recent.popleft()
    if len(recent) >= limit:
        return False
    recent.append(now)
    return True


async def _read_body_limited(request: Request, max_bytes: int) -> bytes | None:
    """Lê o corpo em pedaços; devolve None assim que passar de `max_bytes`."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@webhook_router.post("/webhook", status_code=202)
async def receive_webhook(request: Request) -> WebhookResponse:
    """Recebe alerta via webhook com validacao completa.

    Pipeline de validacao:
    1. Limitação de taxa e de bytes
    2. Identificação por cabeçalhos
    3. Autenticação sobre o corpo bruto
    4. Parse do JSON autenticado
    5. Normalizacao do payload
    6. Deduplicacao
    7. Submissao ao pipeline
    8. Retorno 202 Accepted
    """
    correlation_id = (
        f"inc-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
    )
    bound_log = log.bind(correlation_id=correlation_id)

    # Obtem configuracao e credenciais do app.state
    config = getattr(request.app.state, "config", None)
    credentials: CredentialProvider | None = getattr(
        request.app.state, "credentials", None
    )
    max_payload = DEFAULT_MAX_PAYLOAD_BYTES
    if config and hasattr(config, "webhook"):
        max_payload = getattr(
            config.webhook, "max_payload_bytes", DEFAULT_MAX_PAYLOAD_BYTES
        )

    if not _admit(
        request, getattr(getattr(config, "webhook", None), "requests_per_minute", 120)
    ):
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:rate-limit",
                title="Too Many Requests",
                status=429,
                detail="Webhook request budget exhausted; retry later",
                correlation_id=correlation_id,
            )
        )

    # 1. Verificacao de tamanho via Content-Length header
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_length = int(content_length)
        except ValueError:
            bound_log.warning("webhook.rejected", reason="invalid_content_length")
            raise WebhookError(
                ProblemDetail(
                    type="urn:aiops:error:invalid-content-length",
                    title="Bad Request",
                    status=400,
                    detail="Content-Length must be an integer",
                    correlation_id=correlation_id,
                )
            )
        if declared_length < 0:
            raise WebhookError(
                ProblemDetail(
                    type="urn:aiops:error:invalid-content-length",
                    title="Bad Request",
                    status=400,
                    detail="Content-Length must be zero or positive",
                    correlation_id=correlation_id,
                )
            )
        if declared_length > max_payload:
            bound_log.warning(
                "webhook.rejected",
                reason="payload_too_large",
                content_length=content_length,
                max_bytes=max_payload,
            )
            raise WebhookError(
                ProblemDetail(
                    type="urn:aiops:error:payload-too-large",
                    title="Payload Too Large",
                    status=413,
                    detail=f"Payload exceeds maximum size of {max_payload} bytes",
                    correlation_id=correlation_id,
                )
            )

    # 2. Parse JSON (le body uma vez e reutiliza). Leitura LIMITADA: sem
    # Content-Length (chunked) o corpo era lido inteiro antes do limite.
    body = await _read_body_limited(request, max_payload)
    if body is None:
        bound_log.warning("webhook.rejected", reason="payload_too_large_actual")
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:payload-too-large",
                title="Payload Too Large",
                status=413,
                detail=f"Payload exceeds maximum size of {max_payload} bytes",
                correlation_id=correlation_id,
            )
        )

    headers = dict(request.headers)
    if not headers.get("authorization") and "x-pagerduty-signature" not in headers:
        # Sem credencial nenhuma: 401, mesmo sem cabeçalho de origem.
        bound_log.warning("webhook.rejected", reason="missing_credential")
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:unauthorized",
                title="Unauthorized",
                status=401,
                detail="Missing source credential",
                correlation_id=correlation_id,
            )
        )
    source = identify_source(headers)
    if (
        source is None
        and headers.get("authorization", "").startswith("Bearer ")
        and credentials is not None
    ):
        # Senders without custom routing headers: exactly one credential must match.
        matches = [
            name
            for name in ("grafana", "databricks")
            if (candidate := NormalizerRegistry.get(name)) is not None
            and candidate.validate_auth(headers, body, credentials)
        ]
        if len(matches) != 1:
            raise WebhookError(
                ProblemDetail(
                    type="urn:aiops:error:unauthorized",
                    title="Unauthorized",
                    status=401,
                    detail="Invalid or ambiguous source credential",
                    correlation_id=correlation_id,
                )
            )
        source = matches[0]
    if source is None:
        bound_log.warning("webhook.rejected", reason="unknown_source")
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:unknown-source",
                title="Bad Request",
                status=400,
                detail=(
                    "Could not identify alert source from transport headers. "
                    "Provide 'Alert-Source' header or source-specific headers."
                ),
                correlation_id=correlation_id,
            )
        )

    bound_log = bound_log.bind(source=source)

    # Verifica se normalizer existe para a fonte
    normalizer = NormalizerRegistry.get(source)
    if normalizer is None:
        bound_log.warning("webhook.rejected", reason="unsupported_source")
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:unsupported-source",
                title="Bad Request",
                status=400,
                detail=(
                    f"No normalizer registered for source '{source}'. "
                    f"Supported sources: {NormalizerRegistry.list_sources()}"
                ),
                correlation_id=correlation_id,
            )
        )

    # 4. Autenticacao por fonte
    if credentials is None:
        bound_log.error("webhook.rejected", reason="no_credential_provider")
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:server-error",
                title="Internal Server Error",
                status=500,
                detail="Credential provider not configured",
                correlation_id=correlation_id,
            )
        )

    if not normalizer.validate_auth(headers, body, credentials):
        bound_log.warning("webhook.rejected", reason="auth_failed")
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:unauthorized",
                title="Unauthorized",
                status=401,
                detail=f"Authentication failed for source '{source}'",
                correlation_id=correlation_id,
            )
        )

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:invalid-payload",
                title="Unprocessable Entity",
                status=422,
                detail="Invalid JSON payload",
                correlation_id=correlation_id,
            )
        )
    if not isinstance(payload, dict):
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:invalid-payload",
                title="Bad Request",
                status=400,
                detail="JSON body must be an object",
                correlation_id=correlation_id,
            )
        )

    # 5. Normalizacao
    try:
        alert = normalizer.normalize(payload)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        # TypeError/AttributeError: payload autenticado com tipo inesperado.
        # Antes viravam 500 e o emissor reenviava.
        bound_log.warning(
            "webhook.rejected", reason="normalization_failed", error=str(e)
        )
        raise WebhookError(
            ProblemDetail(
                type="urn:aiops:error:validation-failed",
                title="Unprocessable Entity",
                status=422,
                detail=f"Payload validation failed for source '{source}': {e}",
                correlation_id=correlation_id,
            )
        )

    # 5b. Notificação de resolução não é incidente novo: aceita sem pipeline
    # (antes abria um pipeline para cada "resolved" — 4B-06).
    if alert.alert_type.endswith(".resolved"):
        bound_log.info("webhook.resolved_ignored", alert_title=alert.title)
        return WebhookResponse(
            status="accepted",
            correlation_id=alert.correlation_id,
            ignored_reason="resolved_notification",
        )

    # 6. Deduplicacao. Consulta e reserva acontecem juntas, sem `await` no
    # meio: o `submit` abaixo pode ceder o event loop (lock de admissão
    # disputado), e com o registro só depois dele dois envios simultâneos do
    # mesmo alerta passavam ambos. Se o pipeline RECUSAR, a reserva é
    # desfeita: o retry de um 503 (fila cheia) não pode virar duplicata e
    # perder o alerta (4B-01).
    dedup_store: DedupStore | None = getattr(request.app.state, "dedup_store", None)
    fingerprint = None
    dedup_window = 300
    if dedup_store is not None:
        if config and hasattr(config, "webhook"):
            dedup_window = getattr(config.webhook, "dedup_window_seconds", 300)

        fingerprint = generate_fingerprint(alert)
        is_dup, original_cid = dedup_store.is_duplicate(fingerprint)

        if is_dup:
            bound_log.info(
                "webhook.deduplicated",
                fingerprint=fingerprint[:16],
                original_correlation_id=original_cid,
            )
            return WebhookResponse(
                status="accepted",
                correlation_id=alert.correlation_id,
                deduplicated=True,
            )
        dedup_store.record(fingerprint, alert.correlation_id, dedup_window)  # reserva

    # 7. Submissao ao pipeline
    pipeline_runner: PipelineRunner | None = getattr(
        request.app.state, "pipeline_runner", None
    )
    if pipeline_runner is not None:
        try:
            accepted = await pipeline_runner.submit(alert)
        except BaseException:
            if fingerprint is not None and dedup_store is not None:
                dedup_store.release(fingerprint, alert.correlation_id)
            raise
        if not accepted:
            if fingerprint is not None and dedup_store is not None:
                dedup_store.release(fingerprint, alert.correlation_id)
            bound_log.warning("webhook.rejected", reason="queue_full")
            raise WebhookError(
                ProblemDetail(
                    type="urn:aiops:error:service-unavailable",
                    title="Service Unavailable",
                    status=503,
                    detail="Pipeline queue is full. Try again later.",
                    correlation_id=correlation_id,
                )
            )

    # 8. Sucesso — log de auditoria
    bound_log.info(
        "webhook.accepted",
        alert_severity=alert.severity,
        alert_title=alert.title,
        service=alert.service,
    )

    return WebhookResponse(
        status="accepted",
        incident_id=alert.correlation_id,
        correlation_id=alert.correlation_id,
    )
