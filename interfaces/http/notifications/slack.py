from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any, Awaitable, Callable, cast

import structlog
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from adapters.credentials import EnvCredentialProvider
from core.lifecycle import LifecycleEvent
from domain.confidence import confidence_to_score

log = structlog.get_logger()

# Mapeamento de nos do pipeline para labels legíveis
_NODE_LABELS: dict[str, str] = {
    "telemetry_sanitizer": "Sanitization",
    "log_parser": "Log Parsing (Drain3)",
    "metric_filter": "Metric Analysis (3-sigma)",
    "trace_filter": "Trace Correlation (p95)",
    "context_compressor": "Context Compression",
    "rag_retriever": "RAG Search",
    "root_cause_analyzer": "Root Cause Analysis",
    "pre_execution_validator": "Safety: Pre-Execution",
    "tnr": "Safety: TNR Check",
    "version_validator": "Safety: Version Check",
    "postmortem_generator": "Postmortem Generation",
}

# Erros do Slack que NAO devem ser retentados
# Erros permanentes: retentar não muda o resultado (antes só auth parava o retry).
_NON_RETRYABLE_ERRORS = {
    "invalid_auth",
    "token_revoked",
    "account_inactive",
    "token_expired",
    "channel_not_found",
    "not_in_channel",
    "is_archived",
    "missing_scope",
    "no_permission",
    "invalid_blocks",
    "invalid_blocks_format",
    "msg_too_long",
    "invalid_arguments",
    "restricted_action",
}
_RATE_LIMITED_ERRORS = {"ratelimited", "rate_limited"}

# Limites da API do Slack (texto de section/field e blocos por mensagem).
MAX_SECTION_TEXT = 3000
MAX_BLOCKS = 50
# Teto para o Retry-After de um 429, para não pendurar o pipeline.
MAX_RETRY_AFTER_S = 30


def _retry_after_seconds(exc: SlackApiError) -> float | None:
    """Segundos do header Retry-After de um 429, se presente e válido."""
    headers = getattr(exc.response, "headers", None)
    if not isinstance(headers, Mapping):
        return None
    raw = headers.get("Retry-After", headers.get("retry-after"))
    if not isinstance(raw, (str, int, float)):
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _truncate(text: str, limit: int = MAX_SECTION_TEXT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _escape_slack(text: str) -> str:
    """Escape Slack control entities; templates do not use Slack link/mention syntax."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fit_text(obj: dict) -> dict:
    if obj.get("type") == "mrkdwn":
        return {**obj, "text": _truncate(_escape_slack(obj["text"])), "verbatim": True}
    return {**obj, "text": _truncate(obj["text"])}


def _fit_blocks(blocks: list[dict] | None) -> list[dict] | None:
    """Ajusta blocos aos limites da API: texto de section/field e nº de blocos.

    Antes uma mensagem final grande (causa raiz ou evidência longas) era
    recusada pela API (invalid_blocks/msg_too_long) e caía no fallback local.
    """
    if not blocks:
        return blocks
    fitted = []
    for block in blocks[:MAX_BLOCKS]:
        block = dict(block)
        text = block.get("text")
        if isinstance(text, dict) and isinstance(text.get("text"), str):
            block["text"] = _fit_text(text)
        if isinstance(block.get("elements"), list):
            block["elements"] = [
                _fit_text(e) if "text" in e else e for e in block["elements"]
            ]
        if isinstance(block.get("fields"), list):
            block["fields"] = [
                _fit_text(f)
                if isinstance(f, dict) and isinstance(f.get("text"), str)
                else f
                for f in block["fields"]
            ]
        fitted.append(block)
    return fitted


class SlackNotifier:
    """Notificador Slack via Bot API com atualizacoes progressivas.

    Implementa LifecycleObserver para receber eventos do BlueprintEngine.
    Falhas no Slack sao logadas mas NUNCA afetam a execucao do pipeline.
    """

    def __init__(
        self,
        channel: str,
        creds: EnvCredentialProvider,
        *,
        token_key: str = "SLACK_BOT_TOKEN",
        max_retries: int = 3,
        initial_backoff_s: float = 1.0,
        backoff_multiplier: float = 2.0,
        fallback_dir: str = "output",
        dry_run: bool = False,
    ) -> None:
        """Inicializa cliente Slack com configuracoes completas."""
        from pathlib import Path

        self._channel = channel
        self._max_retries = max_retries
        self._initial_backoff_s = initial_backoff_s
        self._backoff_multiplier = backoff_multiplier
        self._fallback_dir = Path(fallback_dir)
        self._dry_run = dry_run
        self._message_ts: dict[str, str] = {}  # correlation_id -> message timestamp
        self._channel_ids: dict[str, str] = {}  # correlation_id -> resolved channel ID
        self._completed_nodes: dict[
            str, list[str]
        ] = {}  # correlation_id -> lista de nos concluidos

        if dry_run:
            log.info("slack.dry_run_mode", channel=channel)
            self._client: AsyncWebClient | None = None
        else:
            token = creds.get(token_key)
            if not token:
                log.warning("slack.no_token", key=token_key)
                self._client = None
            else:
                # SLACK_API_BASE_URL permite apontar para o mock local (infra/slack-mock).
                base_url = (
                    os.environ.get("SLACK_API_BASE_URL") or AsyncWebClient.BASE_URL
                )
                self._client = AsyncWebClient(token=token, base_url=base_url)

    async def on_event(self, event: LifecycleEvent) -> None:
        """Recebe eventos do pipeline e atualiza Slack. Nunca lanca excecoes."""
        if self._client is None and not self._dry_run:
            return

        try:
            if event.event_type == "pipeline.started":
                await self._post_initial_message(event)
            elif event.event_type == "node.completed":
                await self._update_progress(event)
            elif event.event_type == "pipeline.completed":
                await self._post_final_message(event)
            elif event.event_type == "pipeline.failed":
                await self._post_failure_message(event)
            elif event.event_type in ("prediction.warning", "prediction.alert"):
                await self._post_prediction_message(event)
            elif event.event_type == "diagnosis.completed":
                await self._post_diagnosis_message(event)
            elif event.event_type == "incident.resolved":
                await self._post_resolved_message(event)
        except SlackApiError as exc:
            log.warning(
                "slack.api_error",
                event_type=event.event_type,
                correlation_id=event.correlation_id,
                error=str(exc),
            )
        except Exception:
            log.warning(
                "slack.unexpected_error",
                event_type=event.event_type,
                correlation_id=event.correlation_id,
                exc_info=True,
            )

    async def _send_with_retry(
        self,
        operation: Callable[[], Awaitable[Any]],
        *,
        context: str,
        correlation_id: str,
    ) -> Any:
        """Executa operacao Slack com retry exponencial.

        Retorna resultado em caso de sucesso.
        Lanca excecao se todos os retries falharem.
        """
        last_error: Exception | None = None

        for attempt in range(1, self._max_retries + 1):
            try:
                result = await operation()
                if attempt > 1:
                    log.info(
                        "slack.retry_succeeded",
                        context=context,
                        correlation_id=correlation_id,
                        attempt=attempt,
                    )
                return result
            except SlackApiError as exc:
                error_code = exc.response.get("error", "unknown")
                last_error = exc

                # Erros de autenticacao nao sao retentaveis
                if error_code in _NON_RETRYABLE_ERRORS:
                    log.error(
                        "slack.non_retryable_error",
                        context=context,
                        correlation_id=correlation_id,
                        error=error_code,
                    )
                    raise

                backoff = self._initial_backoff_s * (
                    self._backoff_multiplier ** (attempt - 1)
                )
                # 429: o Slack diz quanto esperar (Retry-After), com teto.
                if error_code in _RATE_LIMITED_ERRORS:
                    retry_after = _retry_after_seconds(exc)
                    if retry_after is not None:
                        backoff = min(retry_after, float(MAX_RETRY_AFTER_S))
                log.warning(
                    "slack.retry_attempt",
                    context=context,
                    correlation_id=correlation_id,
                    attempt=attempt,
                    max_retries=self._max_retries,
                    backoff_s=backoff,
                    error=error_code,
                )

                if attempt < self._max_retries:
                    await asyncio.sleep(backoff)

            except Exception as exc:
                last_error = exc
                backoff = self._initial_backoff_s * (
                    self._backoff_multiplier ** (attempt - 1)
                )
                log.warning(
                    "slack.retry_attempt",
                    context=context,
                    correlation_id=correlation_id,
                    attempt=attempt,
                    max_retries=self._max_retries,
                    backoff_s=backoff,
                    error=str(exc),
                )

                if attempt < self._max_retries:
                    await asyncio.sleep(backoff)

        # Todos os retries falharam
        raise last_error  # type: ignore[misc]

    async def _post_initial_message(self, event: LifecycleEvent) -> None:
        """Posta ou loga mensagem inicial com resumo do incidente e status 'Diagnosing...'."""
        cid = event.correlation_id
        self._completed_nodes[cid] = []
        blocks = self._build_initial_blocks(event)

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="post_initial",
                correlation_id=cid,
                channel=self._channel,
                blocks=blocks,
            )
            self._message_ts[cid] = "dry-run"
            return

        async def _send() -> Any:
            return await self._client.chat_postMessage(  # type: ignore[union-attr]
                unfurl_links=False,
                unfurl_media=False,
                channel=self._channel,
                blocks=_fit_blocks(blocks),
                text=_escape_slack(f"Incident {cid}: Diagnosing..."),
            )

        response = await self._send_with_retry(
            _send, context="initial_message", correlation_id=cid
        )
        self._message_ts[cid] = response["ts"]
        self._channel_ids[cid] = response.get("channel", self._channel)
        log.info(
            "slack.message_posted",
            correlation_id=cid,
            ts=response["ts"],
            channel_id=response["channel"],
        )

    async def _update_progress(self, event: LifecycleEvent) -> None:
        """Atualiza mensagem com progresso do pipeline via chat.update()."""
        cid = event.correlation_id
        ts = self._message_ts.get(cid)
        if not ts:
            return

        self._completed_nodes.setdefault(cid, []).append(event.node_name or "unknown")
        blocks = self._build_progress_blocks(cid, event)

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="update_progress",
                correlation_id=cid,
                node=event.node_name,
                blocks=blocks,
            )
            return

        # chat.update requer channel ID (nao nome) — usa o ID resolvido no postMessage
        channel_id = self._channel_ids.get(cid, self._channel)

        async def _send() -> Any:
            return await self._client.chat_update(  # type: ignore[union-attr]
                unfurl_links=False,
                unfurl_media=False,
                channel=channel_id,
                ts=ts,
                blocks=_fit_blocks(blocks),
                text=_escape_slack(
                    f"Incident {cid}: Processing stage {event.node_name}..."
                ),
            )

        await self._send_with_retry(
            _send, context="update_progress", correlation_id=cid
        )

    async def _post_final_message(self, event: LifecycleEvent) -> None:
        """Posta mensagem final com retry. Fallback local se todos falharem."""
        cid = event.correlation_id
        ts = self._message_ts.get(cid)
        blocks = self._build_final_blocks(event)
        # O text é o que a notificação, a prévia e o leitor de tela mostram:
        # tem de dizer o mesmo que os blocos (pré-PR em 35b958d).
        if event.data.get("no_incident"):
            fallback_text = _escape_slack(f"No incident detected: {cid}")
        else:
            fallback_text = _escape_slack(f"Incident {cid}: Diagnosis complete")

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="post_final",
                correlation_id=cid,
                channel=self._channel,
                blocks=blocks,
            )
            self._message_ts.pop(cid, None)
            self._completed_nodes.pop(cid, None)
            return

        # chat.update requer channel ID (nao nome)
        channel_id = self._channel_ids.get(cid, self._channel)

        async def _send() -> None:
            if ts:
                await self._client.chat_update(  # type: ignore[union-attr]
                    unfurl_links=False,
                    unfurl_media=False,
                    channel=channel_id,
                    ts=ts,
                    blocks=_fit_blocks(blocks),
                    text=fallback_text,
                )
            else:
                await self._client.chat_postMessage(  # type: ignore[union-attr]
                    unfurl_links=False,
                    unfurl_media=False,
                    channel=self._channel,
                    blocks=_fit_blocks(blocks),
                    text=fallback_text,
                )

        try:
            await self._send_with_retry(
                _send, context="final_message", correlation_id=cid
            )
            log.info("slack.final_message", correlation_id=cid)
        except Exception:
            # Todos os retries falharam — fallback local
            log.error(
                "slack.delivery_exhausted",
                correlation_id=cid,
                max_retries=self._max_retries,
            )
            from interfaces.http.notifications.fallback import LocalFallbackWriter

            fallback = LocalFallbackWriter(str(self._fallback_dir))
            fallback.write(cid, event.data)

        # Limpa estado independente de sucesso/falha
        self._message_ts.pop(cid, None)
        self._channel_ids.pop(cid, None)
        self._completed_nodes.pop(cid, None)

    async def _post_failure_message(self, event: LifecycleEvent) -> None:
        """Posta mensagem de falha do pipeline."""
        cid = event.correlation_id
        ts = self._message_ts.get(cid)
        error = event.data.get("error", "Unknown error")

        blocks = [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"Pipeline Failed: {cid}"},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f":x: *Error:* {error}"},
            },
        ]

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="post_failure",
                correlation_id=cid,
                blocks=blocks,
            )
            self._message_ts.pop(cid, None)
            self._completed_nodes.pop(cid, None)
            return

        # chat.update requer channel ID (nao nome)
        channel_id = self._channel_ids.get(cid, self._channel)

        async def _send() -> None:
            if ts:
                await self._client.chat_update(  # type: ignore[union-attr]
                    unfurl_links=False,
                    unfurl_media=False,
                    channel=channel_id,
                    ts=ts,
                    blocks=_fit_blocks(blocks),
                    text=_escape_slack(f"Incident {cid}: Pipeline failed"),
                )
            else:
                await self._client.chat_postMessage(  # type: ignore[union-attr]
                    unfurl_links=False,
                    unfurl_media=False,
                    channel=self._channel,
                    blocks=_fit_blocks(blocks),
                    text=_escape_slack(f"Incident {cid}: Pipeline failed"),
                )

        await self._send_with_retry(
            _send, context="failure_message", correlation_id=cid
        )
        self._message_ts.pop(cid, None)
        self._channel_ids.pop(cid, None)
        self._completed_nodes.pop(cid, None)

    # --- Block Kit builders ---

    def _build_initial_blocks(self, event: LifecycleEvent) -> list[dict]:
        """Monta blocos iniciais com resumo do incidente."""
        cid = event.correlation_id
        title = event.data.get("title", "Incident detected")
        severity = event.data.get("severity", "unknown")
        service = event.data.get("service", "unknown")

        return [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"Incident: {cid}"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*{title}*\n"
                        f"Severity: `{severity}` | Service: `{service}`\n"
                        f"Status: :hourglass_flowing_sand: *Diagnosing...*"
                    ),
                },
            },
            {"type": "divider"},
        ]

    def _build_progress_blocks(
        self, correlation_id: str, event: LifecycleEvent
    ) -> list[dict]:
        """Monta blocos com checklist de progresso dos estagios."""
        completed = self._completed_nodes.get(correlation_id, [])
        lines = []
        for node_id, label in _NODE_LABELS.items():
            if node_id in completed:
                duration = ""
                if event.node_name == node_id:
                    duration = f" ({event.data.get('duration_ms', '?')}ms)"
                lines.append(f":white_check_mark: {label}{duration}")
            else:
                lines.append(f":black_square_button: {label}")

        return [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"Incident: {correlation_id}"},
            },
            {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}},
        ]

    def _build_prediction_blocks(self, data: dict) -> list[dict]:
        """Monta blocos Block Kit para notificações de predição pré-incidente.

        Aplica cor vermelha para 'prediction.alert' (risk >= 60) e amarela
        para 'prediction.warning' (30 <= risk < 60).

        Args:
            data: Dicionário com campos do PredictionReport:
                  event_level, risk_score, eta_minutes, signals, matched_history.

        Returns:
            Lista de blocos Block Kit prontos para envio via Slack attachments.
        """
        event_level = data.get("event_level", "prediction.warning")
        risk_score = data.get("risk_score", 0.0)
        eta = data.get("eta_minutes")
        signals = data.get("signals", [])
        matched_history = data.get("matched_history", [])

        # Header diferenciado por nível
        if event_level == "prediction.critical":
            header_text = (
                f"🚨 Incident Imminent — ETA ~{eta:.1f} min"
                if eta is not None
                else "🚨 Incident Imminent"
            )
        elif event_level == "prediction.alert":
            header_text = (
                f"⚠️ Degradation Alert — Incident likely in ~{eta:.1f} min"
                if eta is not None
                else "⚠️ Degradation Alert"
            )
        else:
            header_text = f"📈 Degradation Warning — Risk {risk_score:.0f}%"
        if data.get("saturation") and event_level != "prediction.critical":
            header_text = f"📈 Saturação no teto — {data.get('service', 'serviço')}"
        elif data.get("service"):
            header_text = f"{header_text} ({data['service']})"
        if data.get("verification_mode") == "simulated":
            header_text += " [previsão simulada, não validada em infra real]"

        # ETA formatado
        eta_text = f"{eta:.1f} min" if eta is not None else "Unknown"

        # Nomes dos sinais (primeiros 5)
        if signals:
            signal_names = [
                s.__class__.__name__ if not isinstance(s, str) else s
                for s in signals[:5]
            ]
            signals_text = ", ".join(signal_names)
        else:
            signals_text = "No signals"

        # Histórico — apenas primeira correspondência
        if matched_history:
            first = matched_history[0]
            history_text = (
                f"incident_id={first.get('incident_id', '?')} "
                f"(similarity={first.get('similarity_score', 0):.2f})"
            )
        else:
            history_text = "No historical match"

        return [
            {"type": "header", "text": {"type": "plain_text", "text": header_text}},
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Risk:* {risk_score:.0f}%"},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*ETA:* {eta_text}"},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Signals:* {signals_text}"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Historical Match:* {history_text}",
                },
            },
        ]

    async def post_prediction_event(
        self, event_type: str, data: dict, *, color: str
    ) -> None:
        """Evento de predição do app HTTP (AIOPS-P2 item 1).

        Mesmo caminho dos outros envios: unfurl desligado, ``text`` escapado e
        blocos com mrkdwn escapado/verbatim via ``_fit_blocks``.
        """
        blocks = self._build_prediction_blocks(data)
        incident_id = data.get("incident_id", "unknown")
        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="prediction_event",
                event_type=event_type,
                correlation_id=incident_id,
                blocks=blocks,
            )
            return
        if self._client is None:
            return
        await cast(AsyncWebClient, self._client).chat_postMessage(
            unfurl_links=False,
            unfurl_media=False,
            channel=self._channel,
            attachments=[{"color": color, "blocks": _fit_blocks(blocks)}],
            text=_escape_slack(f"Prediction event: {event_type}"),
        )
        log.info(
            "slack.prediction_sent",
            event_type=event_type,
            correlation_id=incident_id,
        )

    async def _post_prediction_message(self, event: LifecycleEvent) -> None:
        """Envia mensagem Slack para eventos prediction.warning, alert e critical."""
        blocks = self._build_prediction_blocks(event.data)
        event_level = event.data.get("event_level", event.event_type)
        if event_level == "prediction.critical":
            color = "#8b0000"  # vermelho escuro — iminente
        elif event.event_type == "prediction.alert":
            color = "#f2495c"  # vermelho
        else:
            color = "#ff780a"  # laranja
        scenario = event.data.get("scenario", event.correlation_id)

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="post_prediction",
                event_type=event.event_type,
                correlation_id=event.correlation_id,
                blocks=len(blocks),
            )
            return

        async def _send() -> None:
            await cast(AsyncWebClient, self._client).chat_postMessage(
                unfurl_links=False,
                unfurl_media=False,
                channel=self._channel,
                text=_escape_slack(f"{event.event_type}: {scenario}"),
                attachments=[{"color": color, "blocks": _fit_blocks(blocks)}],
            )

        await self._send_with_retry(
            _send,
            context="_post_prediction_message",
            correlation_id=event.correlation_id,
        )
        log.info(
            "slack.prediction_posted",
            event_type=event.event_type,
            correlation_id=event.correlation_id,
        )

    async def _post_resolved_message(self, event: LifecycleEvent) -> None:
        """Envia mensagem de recuperação do incidente — risk voltou ao nível normal."""
        blocks = self._build_resolved_blocks(event)
        scenario = event.data.get("scenario", event.correlation_id)

        async def _send() -> None:
            await self._client.chat_postMessage(  # type: ignore[union-attr]
                unfurl_links=False,
                unfurl_media=False,
                channel=self._channel,
                text=_escape_slack(f"Incident resolved: {scenario}"),
                attachments=[
                    {"color": "#2eb886", "blocks": _fit_blocks(blocks)}
                ],  # verde
            )

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="post_resolved",
                correlation_id=event.correlation_id,
                blocks=blocks,
            )
            return

        await self._send_with_retry(
            _send, context="_post_resolved_message", correlation_id=event.correlation_id
        )
        log.info("slack.resolved_posted", correlation_id=event.correlation_id)

    def _build_resolved_blocks(self, event: LifecycleEvent) -> list[dict]:
        """Monta blocos Block Kit para notificação de recuperação de incidente."""
        data = event.data
        risk_score = data.get("risk_score", 0.0)
        duration_min = data.get("incident_duration_minutes")
        fix_detected = data.get("fix_detected", "Sinais voltaram ao normal")

        duration_text = f"{duration_min:.0f} min" if duration_min is not None else "—"

        return [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "✅ Incident Resolved"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*{fix_detected}*\n"
                        f"Risk score voltou a `{risk_score:.0f}%` — sistema operando normalmente."
                    ),
                },
            },
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Duração do incidente:*\n{duration_text}",
                    },
                    {
                        "type": "mrkdwn",
                        "text": f"*Risk Score atual:*\n🟢 {risk_score:.0f}%",
                    },
                ],
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": f"AIOps Agent | {event.correlation_id}"},
                ],
            },
        ]

    async def _post_diagnosis_message(self, event: LifecycleEvent) -> None:
        """Envia mensagem dedicada com diagnóstico + correção proposta."""
        cid = event.correlation_id
        blocks = self._build_diagnosis_blocks(event)

        requires_human = event.data.get("requires_human", False)
        status = "Aguardando aprovação" if requires_human else "Correção proposta"

        if self._dry_run:
            log.info(
                "slack.dry_run",
                action="post_diagnosis",
                correlation_id=cid,
                blocks=blocks,
            )
            return

        async def _send() -> None:
            await self._client.chat_postMessage(  # type: ignore[union-attr]
                unfurl_links=False,
                unfurl_media=False,
                channel=self._channel,
                blocks=_fit_blocks(blocks),
                text=_escape_slack(f"Diagnosis {cid}: {status}"),
            )

        await self._send_with_retry(
            _send, context="diagnosis_message", correlation_id=cid
        )
        log.info("slack.diagnosis_posted", correlation_id=cid)

    def _build_diagnosis_blocks(self, event: LifecycleEvent) -> list[dict]:
        """Monta blocos Block Kit com diagnóstico e correção proposta."""
        cid = event.correlation_id
        data = event.data

        root_cause = data.get("root_cause", "N/A")
        proposed_fix = data.get("proposed_fix") or "N/A"
        risk_level = data.get("risk_level", "unknown")
        requires_human = data.get("requires_human", False)
        confidence = data.get("confidence", 0.0)
        evidence = data.get("evidence", [])

        # confidence pode ser float (0.0–1.0) ou string ("high"/"medium"/"low")
        confidence = confidence_to_score(confidence, default=0.5)
        confidence_pct = int(confidence * 100)
        if confidence >= 0.8:
            conf_emoji = ":large_green_circle:"
        elif confidence >= 0.5:
            conf_emoji = ":large_yellow_circle:"
        else:
            conf_emoji = ":red_circle:"

        evidence_text = (
            "\n".join(f"  • {e}" for e in evidence[:5])
            if evidence
            else "  (sem evidências)"
        )

        blocks: list[dict] = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": "🔍 Diagnóstico + Correção Proposta",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Root Cause:*\n{root_cause}\n\n*Evidências:*\n{evidence_text}"
                    ),
                },
            },
            {"type": "divider"},
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (f"*Correção Proposta:*\n```{proposed_fix}```"),
                },
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Risk Level:*\n`{risk_level}`"},
                    {
                        "type": "mrkdwn",
                        "text": f"*Confidence:*\n{conf_emoji} {confidence_pct}%",
                    },
                ],
            },
        ]

        if requires_human:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            ":warning: *Aguardando aprovação humana antes da execução*"
                        ),
                    },
                }
            )

        blocks.append(
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": f"AIOps Agent | {cid}"},
                ],
            }
        )

        return blocks

    def _build_final_blocks(self, event: LifecycleEvent) -> list[dict]:
        """Monta blocos finais com diagnostico completo para leitura mobile."""
        cid = event.correlation_id
        data = event.data

        if data.get("no_incident"):
            # Janela saudável: não houve diagnóstico nem correção (a CLI marca
            # o pipeline.completed com no_incident).
            return [
                {
                    "type": "header",
                    "text": {
                        "type": "plain_text",
                        "text": f"No Incident Detected: {cid}",
                    },
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            "The analysed window showed no incident. "
                            "No diagnosis or mitigation was produced."
                        ),
                    },
                },
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": (
                                f"AIOps Agent | {cid} | {data.get('total_duration_ms', '?')}ms"
                            ),
                        },
                    ],
                },
            ]

        root_cause = data.get("root_cause") or "N/A"
        confidence = data.get("confidence", 0.0)
        evidence = data.get("evidence", [])
        proposed_fix = data.get("proposed_fix") or "N/A"
        risk_level = data.get("risk_level", "unknown")
        blast_radius = data.get("blast_radius", "unknown")
        duration_ms = data.get("total_duration_ms", "?")

        # Formata lista de evidencias
        evidence_text = (
            "\n".join(f"  - {e}" for e in evidence) if evidence else "  None"
        )

        # Cor do indicador de confianca (confidence pode ser float ou string)
        confidence = confidence_to_score(confidence, default=0.5)
        confidence_pct = int(confidence * 100)
        if confidence >= 0.8:
            conf_emoji = ":large_green_circle:"
        elif confidence >= 0.5:
            conf_emoji = ":large_yellow_circle:"
        else:
            conf_emoji = ":red_circle:"

        return [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"Diagnosis Complete: {cid}"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Root Cause:*\n{root_cause}\n\n*Evidence:*\n{evidence_text}"
                    ),
                },
            },
            {"type": "divider"},
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Confidence:*\n{conf_emoji} {confidence_pct}%",
                    },
                    {"type": "mrkdwn", "text": f"*Risk Level:*\n`{risk_level}`"},
                    {"type": "mrkdwn", "text": f"*Blast Radius:*\n`{blast_radius}`"},
                    {"type": "mrkdwn", "text": f"*Duration:*\n{duration_ms}ms"},
                ],
            },
            {"type": "divider"},
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (f"*Proposed Fix:*\n```{proposed_fix}```"),
                },
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": f"AIOps Agent | {cid}"},
                ],
            },
        ]


def build_monitor_slack_notifier() -> Any:
    """SlackNotifier do monitor: dry-run por padrão.

    Real somente com ``AIOPS_MONITOR_SLACK_REAL=1`` E ``SLACK_BOT_TOKEN``.
    Retorna um objeto com ``on_event`` (async); passe ``notifier.on_event`` como
    ``notify`` do ``EscalationHook`` (o hook aceita callback async).
    """
    real = os.environ.get("AIOPS_MONITOR_SLACK_REAL") == "1" and bool(
        os.environ.get("SLACK_BOT_TOKEN")
    )
    channel = os.environ.get("SLACK_CHANNEL", "aiops-monitor").lstrip("#")
    return SlackNotifier(
        channel=channel, creds=EnvCredentialProvider(), dry_run=not real
    )
