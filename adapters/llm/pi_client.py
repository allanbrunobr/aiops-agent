"""Adapter ``PiLLMClient`` — porta ``LLMClient`` sobre ``pi -p --mode json`` (AIOPS-114).

Usado só no teste-loop do AIOPS-114 (replay dos exports do Loki na máquina de
orquestração). Cada ``create_message`` roda um processo ``pi`` efêmero, sem
sessão, sem tools, sem extensões além das passadas em ``extensions`` (o
provider de assinatura ``claude-code`` vem de uma extensão) e sem arquivos de
contexto, num diretório temporário vazio.

Escopo deliberadamente estreito:

- Só aceita UMA mensagem ``user`` de texto (o ``AgentOrchestrator`` só manda
  isso). ``tools`` não vazio levanta ``NotImplementedError``: o loop ReAct do
  ``DiagnosisAgent`` (tool use da API) fica fora deste adapter.
- ``max_tokens`` não tem flag no pi: é registrado em ``records``, não aplicado.
- Credenciais: o adapter não lê chave nem arquivo de autenticação. O ambiente
  do filho é uma LISTA DE PERMISSÃO (PATH, HOME, TMPDIR, LANG, LC_*, TERM, USER,
  LOGNAME, SHELL); o pi usa o login que já tem.
- Prompt e system que começam com ``@`` ou ``-`` (o pi leria arquivo ou
  trataria como opção) ou que são um caminho existente são recusados.

Paradas duras (``PiHardStop``, subclasse de ``LLMBudgetExceeded`` para o
orchestrator re-levantar em vez de cair na heurística): resposta de outro
provider ou modelo (inclui ``responseModel``), entrada recusada, texto de
cobrança (``billing``) do provider, ou o critério de cobrança do coordenador
(``_billing_evidence_problem``: ``totalFromProvider``, ``isUsingOverage``,
``status``/``overageStatus`` do evento ``claude-code.rate-limit``; sem
evidência também para). ``usage.cost.total`` é só estimativa de preço de lista
(``records[*].cost_total``) e não para nada. Depois da primeira parada, o
cliente fica travado e não chama mais o pi.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from core.llm_json import LLMBudgetExceeded

logger = logging.getLogger(__name__)

DEFAULT_PROVIDER = "claude-code"
DEFAULT_TIMEOUT_SECONDS = 180.0
_BILLING_MARK = "billing"
_STOP_MAP = {"stop": "end_turn", "length": "max_tokens", "toolUse": "tool_use"}


class PiCallError(RuntimeError):
    """Falha comum de uma chamada (exit != 0, timeout, erro do provider)."""


class PiHardStop(LLMBudgetExceeded):
    """Parada dura: cobrança fora da assinatura ou provider/modelo inesperado."""


@dataclass(frozen=True)
class PiRunResult:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[..., PiRunResult]


def _subprocess_runner(
    cmd: Sequence[str], *, env: dict[str, str], cwd: str, timeout: float
) -> PiRunResult:
    proc = subprocess.run(  # noqa: S603 — argv fixo, sem shell
        list(cmd),
        env=env,
        cwd=cwd,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return PiRunResult(proc.returncode, proc.stdout, proc.stderr)


@dataclass(frozen=True)
class TextBlock:
    text: str
    type: str = "text"


@dataclass(frozen=True)
class PiUsage:
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True)
class PiMessage:
    content: list[TextBlock]
    usage: PiUsage
    stop_reason: str
    provider: str
    model: str
    cost_total: float
    raw_usage: dict = field(default_factory=dict)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


#: Lista de PERMISSÃO do ambiente do filho (revisão P1-1). Nada de
#: ANTHROPIC_*, CLAUDE_*, PI_CLAUDE_CODE_*, AWS_*, CLOUD_ML_*, GOOGLE_*, proxy ou
#: NODE_OPTIONS: o pi e o claude CLI usam o login padrão em HOME.
_ENV_ALLOW = ("PATH", "HOME", "TMPDIR", "LANG", "TERM", "USER", "LOGNAME", "SHELL")
_ENV_ALLOW_PREFIX = ("LC_",)


def _child_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k in _ENV_ALLOW or k.startswith(_ENV_ALLOW_PREFIX)
    }


def _unsafe_arg(text: str) -> str | None:
    """Motivo para recusar ``text`` como argv do pi (revisão P1-3), ou None."""
    head = text.lstrip()
    if head.startswith("@"):
        return "starts with @ (pi would read a file)"
    if head.startswith("-"):
        return "starts with - (pi could parse it as an option)"
    candidate = text.strip()
    if candidate and "\n" not in candidate and len(candidate) < 4096:
        try:
            if os.path.exists(os.path.expanduser(candidate)):
                return "names an existing path"
        except (OSError, ValueError) as exc:
            # Não dá para checar como caminho (ex.: byte nulo): não é caminho
            # existente; segue como texto, como antes.
            logger.debug("pi_client.path_check_skipped: %s", type(exc).__name__)
    return None


_RATE_LIMIT_EVENT = "claude-code.rate-limit"


def _rate_limits(message: dict) -> list[dict]:
    diags = message.get("diagnostics")
    if not isinstance(diags, list):
        return []
    out: list[dict] = []
    for d in diags:
        if isinstance(d, dict) and d.get("type") == _RATE_LIMIT_EVENT:
            details = d.get("details")
            out.append(details if isinstance(details, dict) else {})
    return out


def _billing_evidence_problem(message: dict) -> str | None:
    """Motivo de parada dura pelo critério de cobrança, ou None.

    Critério do coordenador (opção 1), por chamada: para se
    ``usage.cost.totalFromProvider`` não for ``False``; ou se, em QUALQUER
    evento ``claude-code.rate-limit``, ``isUsingOverage`` não for ``False``,
    ``status`` não for ``"allowed"`` ou ``overageStatus`` não for
    ``"rejected"``. Sem o evento ou sem algum campo = sem evidência = para.
    ``cost.total`` (preço de lista calculado pelo pi) NÃO para.
    """
    cost = (message.get("usage") or {}).get("cost")
    from_provider = cost.get("totalFromProvider") if isinstance(cost, dict) else None
    if from_provider is not False:
        return f"billing evidence: totalFromProvider={from_provider!r} (need false)"
    events = _rate_limits(message)
    if not events:
        return "billing evidence: no claude-code.rate-limit event in reply"
    for rl in events:
        for key, want in (
            ("isUsingOverage", False),
            ("status", "allowed"),
            ("overageStatus", "rejected"),
        ):
            if key not in rl:
                return f"billing evidence: rate-limit field {key} missing"
            got = rl[key]
            if type(got) is not type(want) or got != want:
                return f"billing evidence: rate-limit {key}={got!r} (need {want!r})"
    return None


class PiLLMClient:
    """``LLMClient`` que chama o runtime do Pi (ver docstring do módulo)."""

    def __init__(
        self,
        *,
        provider: str = DEFAULT_PROVIDER,
        model: str | None = None,
        extensions: Sequence[str] = (),
        pi_path: str = "pi",
        timeout_s: float = DEFAULT_TIMEOUT_SECONDS,
        runner: Runner | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.extensions = tuple(extensions)
        self.pi_path = pi_path
        self.timeout_s = timeout_s
        self._runner: Runner = runner or _subprocess_runner
        self.records: list[dict[str, Any]] = []
        self.errors: list[str] = []
        #: stdout/stderr brutos da última chamada (auditoria de cobrança).
        self.last_raw: dict[str, Any] | None = None
        self.hard_stop_reason: str | None = None

    # -- entrada ---------------------------------------------------------
    @staticmethod
    def _prompt_of(messages: Any) -> str:
        if not isinstance(messages, list) or len(messages) != 1:
            raise ValueError("PiLLMClient accepts exactly one user message")
        msg = messages[0]
        if not isinstance(msg, dict) or msg.get("role") != "user":
            raise ValueError("PiLLMClient accepts exactly one user message")
        content = msg.get("content")
        if not isinstance(content, str):
            raise ValueError("PiLLMClient accepts only plain-text user content")
        return content

    def _command(self, model: str, system: str | None, prompt: str) -> list[str]:
        cmd = [
            self.pi_path,
            "-p",
            "--mode",
            "json",
            "--no-session",
            "--no-tools",
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-context-files",
            "--no-mcp",
        ]
        for ext in self.extensions:
            cmd += ["-e", ext]
        cmd += [
            "--provider",
            self.provider,
            "--model",
            model,
            "--thinking",
            "off",
        ]
        if system:
            cmd += ["--system-prompt", system]
        cmd += ["--", prompt]
        return cmd

    # -- saída -----------------------------------------------------------
    def _stop(self, reason: str) -> PiHardStop:
        self.hard_stop_reason = reason
        return PiHardStop(reason)

    @staticmethod
    def _parse(stdout: str) -> tuple[dict | None, Any]:
        last: dict | None = None
        retry_error: Any = None
        for line in stdout.split("\n"):
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            if etype == "auto_retry_end" and event.get("success") is False:
                retry_error = event.get("finalError") or "provider retry failed"
            elif etype == "message_end":
                message = event.get("message") or {}
                if isinstance(message, dict) and message.get("role") == "assistant":
                    last = message
                    retry_error = None
        return last, retry_error

    def _check_hard_stops(
        self, model: str, run: PiRunResult, message: dict | None, retry_error: Any
    ) -> None:
        """Cobrança ou troca de provider/modelo: trava o cliente e aborta o run."""
        error_text = str((message or {}).get("errorMessage") or "")
        if _BILLING_MARK in (run.stderr + error_text + str(retry_error)).lower():
            raise self._stop(
                f"billing message from provider: {error_text or run.stderr}"[:500]
            )
        if message is None:
            return
        got_provider = str(message.get("provider") or "")
        got_model = str(message.get("model") or "")
        if got_provider != self.provider:
            raise self._stop(f"unexpected provider {got_provider!r}")
        if got_model != model:
            raise self._stop(f"unexpected model {got_model!r}")
        response_model = message.get("responseModel")
        if response_model is not None and str(response_model) != model:
            raise self._stop(f"unexpected responseModel {response_model!r}")
        reason = _billing_evidence_problem(message)
        if reason:
            raise self._stop(reason)

    @staticmethod
    def _check_call_errors(
        run: PiRunResult, message: dict | None, retry_error: Any
    ) -> dict:
        """Falhas comuns (o orchestrator cai na heurística; a rodada é inválida)."""
        if run.returncode != 0:
            raise PiCallError(f"pi exited {run.returncode}: {run.stderr[-500:]}")
        if retry_error is not None:
            raise PiCallError(f"provider retry failed: {retry_error}")
        if message is None:
            raise PiCallError("pi produced no assistant message")
        stop = str(message.get("stopReason") or "")
        if stop in ("error", "aborted"):
            error_text = str(message.get("errorMessage") or "")
            raise PiCallError(f"provider stop {stop}: {error_text[:500]}")
        return message

    def create_message(self, **kwargs: Any) -> Any:
        try:
            return self._create_message(**kwargs)
        except PiCallError as exc:
            self.errors.append(str(exc))
            raise

    def _create_message(self, **kwargs: Any) -> Any:
        if self.hard_stop_reason:
            raise PiHardStop(f"client latched: {self.hard_stop_reason}")
        if kwargs.get("tools"):
            raise NotImplementedError("PiLLMClient does not support tool use")
        model = kwargs.get("model") or self.model
        if not model:
            raise ValueError("model is required")
        if self.model and model != self.model:
            raise self._stop(f"model {model!r} differs from pinned {self.model!r}")
        prompt = self._prompt_of(kwargs.get("messages"))
        system = kwargs.get("system")
        for name, value in (("prompt", prompt), ("system", system)):
            reason = _unsafe_arg(value) if isinstance(value, str) else None
            if reason:
                raise self._stop(f"{name} refused: {reason}")

        cmd = self._command(model, system, prompt)
        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="pi-llm-") as cwd:
            try:
                run = self._runner(
                    cmd, env=_child_env(), cwd=cwd, timeout=self.timeout_s
                )
            except subprocess.TimeoutExpired as exc:
                raise PiCallError(f"pi timed out after {self.timeout_s}s") from exc
        duration = time.monotonic() - start
        self.last_raw = {
            "stdout": run.stdout,
            "stderr": run.stderr,
            "returncode": run.returncode,
        }

        message, retry_error = self._parse(run.stdout)
        self._check_hard_stops(model, run, message, retry_error)
        message = self._check_call_errors(run, message, retry_error)
        stop = str(message.get("stopReason") or "")

        text = "".join(
            b.get("text", "")
            for b in message.get("content") or []
            if isinstance(b, dict) and b.get("type") == "text"
        )
        usage = message.get("usage") or {}
        pi_usage = PiUsage(
            input_tokens=_int(usage.get("input")),
            output_tokens=_int(usage.get("output")),
            cache_read_input_tokens=_int(usage.get("cacheRead")),
            cache_creation_input_tokens=_int(usage.get("cacheWrite")),
        )
        cost_total = float((usage.get("cost") or {}).get("total") or 0.0)
        self.records.append(
            {
                "provider": message.get("provider"),
                "model": message.get("model"),
                "response_model": message.get("responseModel"),
                "input": pi_usage.input_tokens,
                "output": pi_usage.output_tokens,
                "cache_read": pi_usage.cache_read_input_tokens,
                "cache_write": pi_usage.cache_creation_input_tokens,
                "cost_total": cost_total,
                "cost_from_provider": (usage.get("cost") or {}).get(
                    "totalFromProvider"
                ),
                "rate_limit": next(reversed(_rate_limits(message)), None),
                "stop_reason": stop,
                "duration_s": round(duration, 3),
                "max_tokens_requested": kwargs.get("max_tokens"),
                "system": system,
                "prompt": prompt,
                "reply": text,
            }
        )
        return PiMessage(
            content=[TextBlock(text)],
            usage=pi_usage,
            stop_reason=_STOP_MAP.get(stop, stop),
            provider=str(message.get("provider")),
            model=str(message.get("model")),
            cost_total=cost_total,
            raw_usage=dict(usage),
        )


__all__ = ["PiCallError", "PiHardStop", "PiLLMClient", "PiMessage", "PiRunResult"]
