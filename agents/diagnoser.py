"""
Diagnosis Agent — ReAct loop com Claude para Root Cause Analysis.

Baseado nos papers:
  - Microsoft RCA Agent (2024): ReAct loop com tools
  - OpsAgent (Nankai 2025): multi-modal data processing
  - STRATUS (NeurIPS 2025): structured agent loop

O agente raciocina passo a passo, usando tools para buscar
dados adicionais, até convergir em um diagnóstico.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from application.ports.llm_client import LLMClient
from application.ports.reporter import (
    DIAGNOSIS_COMPLETED,
    DIAGNOSIS_STARTED,
    ITERATION_STARTED,
    LLM_CALL_FAILED,
    THOUGHT_OBSERVED,
    TOOL_CALLED,
    TOOL_OBSERVED,
    NullReporter,
    Reporter,
)
from config.loader import LLMConfig as _LLMConfig
from core.llm_json import extract_json_object

# Modelo padrão lido do AppConfig.llm.model_name — evita string hardcoded no agente.
_DEFAULT_MODEL: str = _LLMConfig().model_name
logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert SRE agent performing Root Cause Analysis on a production incident.

You have access to the following tools:
1. query_logs(service, keyword) - Search logs for a specific service and keyword
2. query_metrics(service, metric_name) - Get metric details for a service
3. query_traces(service) - Get slow traces for a service
4. search_similar(query) - Semantic search across all observability data

RULES:
- Think step by step. First understand WHAT is failing, then WHY.
- Use tools to gather evidence. Don't guess.
- Cross-correlate logs, metrics, and traces to build a complete picture.
- Look for temporal correlation (what changed right before the incident?).
- Consider cascade effects (service A failing may cause service B errors).

When you have enough evidence, provide your final diagnosis in this JSON format:
```json
{
    "root_cause": "One sentence describing the root cause",
    "evidence": ["Evidence 1", "Evidence 2", ...],
    "affected_services": ["service1", "service2"],
    "confidence": "high|medium|low",
    "timeline": "Sequence of events"
}
```

IMPORTANT: Wrap your final answer in <DIAGNOSIS> tags like:
<DIAGNOSIS>{"root_cause": "...", ...}</DIAGNOSIS>
"""

REFLECT_PROMPT = """You are reflecting on a completed incident diagnosis.

DIAGNOSIS: {diagnosis}
TNR RESULT: {tnr_result}
TOOLS USED: {tools_used}
ITERATIONS: {iterations}

Analyze what worked, what didn't, and what to do differently next time.
Respond ONLY with valid JSON (no markdown, no extra text):
{{
    "lesson": "Key takeaway in one sentence",
    "score": 0.0,
    "priority_tools": ["tool1", "tool2"],
    "prompt_suggestion": "What to add to the prompt for this incident type"
}}"""


# --- AIOPS-110: famílias extras da heurística --no-llm --------------------
# Sinais genéricos (nenhum nome de serviço). Comparação em minúsculas sobre o
# template + amostras brutas; só níveis WARN/ERROR/FATAL.
_HEUR_LEVELS = ("ERROR", "FATAL", "WARN", "WARNING")
_RE_FD_LEAK = re.compile(
    r"too many open files|\bemfile\b|\benfile\b|errno 24\b"
    r"|file descriptors? (?:\w+ )?(?:exhaust|limit|leak)"
    r"|\b(?:nofile|open files?)(?: limit)? (?:reached|exceeded|exhausted)"
)
_RE_DEADLOCK = re.compile(
    r"deadlock|\block (?:wait )?timeout|\block acquisition timed out"
    r"|could not (?:obtain|acquire) (?:a |the )?lock|waiting for (?:a |the )?lock\b"
    r"|\block not available"
)
_RE_TIMEOUT = re.compile(r"timed out|timeout")
_RE_INTERNAL_WAIT = re.compile(
    r"waiting for (?:a |an |the )?(?:free |available |idle )?"
    r"(?:result|worker|completion|lock|slot|executor)"
    r"|queue (?:depth|size)|backlog|pending=|\d+ (?:tasks?|jobs?|items?) pending"
)
_RE_NETWORK = re.compile(
    r"connect|connection|\bhost\b|socket|upstream|\bdns\b|read timeout|gateway"
    r"|\btcp\b|\btls\b|handshake|\bhttp"
)
_RE_OVERLOAD = re.compile(
    r"\b(?:503|429)\b|overloaded|too many requests|service unavailable"
    r"|rate.?limit|throttl"
)
# Negações e tentativa única não contam como retry (removidas antes do teste).
_RE_RETRY_NEG = re.compile(
    r"\b(?:no|without|not|never|won't|will not) retr\w*|\b(?:1|one|single) attempt\b"
)
_RE_RETRY = re.compile(r"\bretr(?:y|ying|ies|ied)\b|\battempts?\b")
# Contagens de tentativas FEITAS (AIOPS-112): em "attempt 3/5" e "retry 4 of 6"
# vale o numerador (k); em "after 5 attempts|retries|tries", o N.
_RE_RETRY_COUNT = re.compile(
    r"\b(?:attempt|retry)\s+(\d+)\s*(?:/|of)\s*\d+"
    r"|\bafter\s+(\d+)\s+(?:attempts|retries|tries)\b"
)
_RETRY_N_MIN = 3  # PLANO: retries repetidos = N >= 3 tentativas
# Retry-After (header/dica do servidor no 429/503) não é backoff do cliente nem
# retentativa: sai do texto antes dos testes. "retrying after 2s" (gerúndio,
# redação de cliente) não casa aqui e continua contando como delay do cliente.
_RE_RETRY_AFTER = re.compile(
    r"\bretry[- ]after\b\s*[:=]?\s*(?:\d+(?:\.\d+)?\s*(?:ms|s|secs?|seconds?|m|min)?\b)?"
)
# Backoff negado: "without backoff", "no jitter", "backoff disabled".
_RE_BACKOFF_NEG = re.compile(
    r"\b(?:no|without|zero|disabled)\s+(?:backoff|back-off|jitter|delay)\b"
    r"|\b(?:backoff|back-off|jitter)\s*[:=]?\s*(?:off|disabled|none)\b"
)
# Delay explícito do cliente; só vale se o número for > 0 ("in 0ms" não é
# backoff). "delay" sozinho ("high delay") não conta.
_RE_BACKOFF_DELAY = re.compile(
    r"(?:\bretr(?:y|ying) (?:in|after)|\bsleep(?:ing)?(?: for)?"
    r"|\bdelay(?:ed|ing)?(?: of| for| by)?|\bback-?off|\bjitter)"
    r"\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:ms|s|secs?|seconds?|m|min)?\b"
)
# Sem número: a palavra basta ("exponential backoff with jitter").
_RE_BACKOFF_WORD = re.compile(r"backoff|back-off|jitter|retry delay")
_RETRY_STORM_MIN = 10  # linhas de retry contra dependência sobrecarregada
_COMPOSITE_DEADLOCK_MIN = 3  # timeouts esperando trabalho interno


def _heur_text(tpl) -> str:
    samples = " ".join(getattr(tpl, "sample_messages", None) or [])
    return f"{tpl.template} {samples}".lower()


def _retry_clean(text: str) -> str:
    """Tira negações de retry e o Retry-After do servidor."""
    return _RE_RETRY_NEG.sub(" ", _RE_RETRY_AFTER.sub(" ", text))


def _retry_word(text: str) -> bool:
    """Há palavra de retry do cliente (sem negação, sem contar Retry-After)."""
    return bool(_RE_RETRY.search(_retry_clean(text)))


def _retry_signal(text: str) -> bool:
    """Retry repetido: palavra de retry e, se houver contagem, N >= 3 FEITAS.

    N é o maior k observado (numerador de "attempt k/M") ou o N de
    "after N attempts"; o máximo configurado (M) não conta.
    """
    text = _retry_clean(text)
    if not _RE_RETRY.search(text):
        return False
    counts = [int(g) for m in _RE_RETRY_COUNT.finditer(text) for g in m.groups() if g]
    if counts:
        return max(counts) >= _RETRY_N_MIN
    return bool(re.search(r"\bretr(?:ying|ied|ies)\b", text))


def _has_backoff(text: str) -> bool:
    """Backoff do CLIENTE: delay explícito > 0, ou a palavra, sem negação.

    Retry-After (dica do servidor) não conta: o cliente que o ignora é o storm.
    Se há delays explícitos, decide por eles (todos 0 = retry imediato).
    """
    text = _RE_BACKOFF_NEG.sub(" ", _RE_RETRY_AFTER.sub(" ", text))
    delays = [float(d) for d in _RE_BACKOFF_DELAY.findall(text)]
    if delays:
        return any(d > 0 for d in delays)
    return bool(_RE_BACKOFF_WORD.search(text))


def _detect_extra_family(templates, primary_service: str):
    """Retorna (root_cause, evidence, confidence, service) para fd leak, deadlock
    ou retry storm.

    ``None`` se nenhuma família casar. Ordem: fd leak (sinal inequívoco),
    deadlock explícito, retry storm, deadlock composto (timeout esperando fila
    ou resultado interno, sem sinal de rede). ``service`` é o serviço da causa:
    o primary, salvo no retry storm, que cita a fonte do storm.
    """
    fd, dl_strong, dl_comp = [], [], []
    # Retry storm por fonte (serviço emissor, AIOPS-112): o backoff de uma fonte
    # não veta o storm de outra.
    storm: dict[str, list[str]] = {}
    storm_count: dict[str, int] = {}
    backoff_src: set[str] = set()
    for tpl in templates:
        if tpl.level not in _HEUR_LEVELS:
            continue
        text = _heur_text(tpl)
        ev = f"{tpl.template} (x{tpl.count})"
        if _RE_FD_LEAK.search(text):
            fd.append(ev)
        if _RE_DEADLOCK.search(text):
            dl_strong.append(ev)
        elif (
            tpl.level in ("ERROR", "FATAL")
            and tpl.count >= _COMPOSITE_DEADLOCK_MIN
            and _RE_TIMEOUT.search(text)
            and _RE_INTERNAL_WAIT.search(text)
            and not _RE_NETWORK.search(text)
        ):
            dl_comp.append(ev)
        if _RE_OVERLOAD.search(text) and _retry_word(text):
            srcs = tpl.services or {primary_service}
            if _has_backoff(text):
                # Backoff veta a fonte mesmo com uma só tentativa ("attempt 1/3").
                backoff_src.update(srcs)
            elif _retry_signal(text):
                for src in srcs:
                    storm.setdefault(src, []).append(ev)
                    storm_count[src] = storm_count.get(src, 0) + tpl.count
    svc = primary_service
    if fd:
        return (
            f"File descriptor leak (EMFILE / Too many open files) in {svc}: files "
            "or sockets opened and not closed until the nofile limit",
            [f"FD exhaustion: {e}" for e in fd],
            "medium",
            svc,
        )
    if dl_strong:
        return (
            f"Deadlock or lock contention in {svc} (lock waits / deadlock reported "
            "by the lock manager)",
            [f"Lock wait: {e}" for e in dl_strong],
            "medium",
            svc,
        )
    storm_srcs = [
        s for s in storm if s not in backoff_src and storm_count[s] >= _RETRY_STORM_MIN
    ]
    if storm_srcs:
        # Maior volume de retries; no empate, o primary (saída igual à antiga).
        src = max(storm_srcs, key=lambda s: (storm_count[s], s == svc, s))
        return (
            f"Retry storm in {src}: retries without backoff amplify load on an "
            "overloaded dependency (503/429)",
            [f"Retries vs overloaded dependency: {e}" for e in storm[src]],
            "medium",
            src,
        )
    if dl_comp:
        return (
            f"Deadlock or lock contention in {svc} (requests time out waiting on "
            "an internal lock/queue with no progress)",
            [f"Stalled work: {e}" for e in dl_comp],
            # Inferido (sem a palavra lock/deadlock): starvation e fila lenta dão
            # o mesmo log, então não sobe a confiança.
            "low",
            svc,
        )
    return None


class DiagnosisAgent:
    """Agente de diagnóstico usando ReAct loop com Claude."""

    def __init__(
        self,
        max_iterations: int = 8,
        model: str = _DEFAULT_MODEL,
        similar_incidents: list | None = None,
        skill=None,
        reporter: Reporter | None = None,
        client_factory=None,
    ):
        """client_factory: callable(api_key=...) -> LLMClient, injetado pela
        raiz de composição. O agente não importa adapters concretos (regra de
        camadas, ARQ-15)."""
        self._client_factory = client_factory
        self.max_iterations = max_iterations
        self.model = model
        self.client: LLMClient | None = None
        self.similar_incidents: list = similar_incidents or []
        self.skill = skill
        self.tools_used: list[str] = []
        self.iteration_count: int = 0
        self.reporter = reporter or NullReporter()

    def _get_client(self) -> LLMClient:
        if self.client is None:
            api_key = os.environ.get("ANTHROPIC_API_KEY")
            if not api_key:
                raise ValueError("API key not configured")
            if self._client_factory is None:
                raise ValueError("LLM client factory not configured")
            self.client = self._client_factory(api_key=api_key)
        return self.client

    def diagnose(self, report, retriever) -> dict:
        """Executa ReAct loop para diagnosticar o incidente."""
        # Reinicia contexto CoT no início de cada diagnóstico
        try:
            from rag.cot_retriever import CoTObservabilityRetriever

            if isinstance(retriever, CoTObservabilityRetriever):
                retriever.reset_context()
        except ImportError:
            pass

        # Reinicia rastreamento por execução
        self.tools_used = []
        self.iteration_count = 0

        self.reporter.emit(
            DIAGNOSIS_STARTED,
            max_iterations=self.max_iterations,
            similar_count=len(self.similar_incidents),
        )

        # Prepara contexto inicial com dados pré-processados
        initial_context = report.to_text()

        # Fase 1 READ: enriquece contexto com incidentes similares da memória
        if self.similar_incidents:
            precedents = self._format_precedents(self.similar_incidents)
            if precedents:
                initial_context += f"\n\nSIMILAR PAST INCIDENTS:\n{precedents}"

        # Cria as tools simuladas
        tools = self._build_tools(report, retriever)

        # ReAct loop
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    f"Analyze this production incident and find the root cause.\n\n"
                    f"{initial_context}\n\n"
                    f"Use the tools available to investigate further. "
                    f"Think step by step and provide your diagnosis."
                ),
            }
        ]

        diagnosis = None
        mode = "llm"
        for iteration in range(1, self.max_iterations + 1):
            self.iteration_count = iteration
            self.reporter.emit(
                ITERATION_STARTED, current=iteration, total=self.max_iterations
            )

            try:
                response = self._call_llm(messages, tools)
            except Exception as e:
                self.reporter.emit(LLM_CALL_FAILED, error=str(e))
                # Fallback: diagnóstico baseado em heurística
                diagnosis = self.heuristic_diagnosis(report)
                mode = "heuristic"
                self._emit_diagnosis_completed(diagnosis, mode)
                return diagnosis

            # Processa a resposta
            assistant_text = ""
            tool_calls = []

            for block in response.content:
                if block.type == "text":
                    assistant_text += block.text
                elif block.type == "tool_use":
                    tool_calls.append(block)

            # Mostra o raciocínio
            if assistant_text:
                # Extrai thought
                for line in assistant_text.split("\n"):
                    line = line.strip()
                    if line:
                        if any(
                            line.startswith(p)
                            for p in [
                                "Thought:",
                                "Let me",
                                "I need",
                                "Looking",
                                "The",
                                "Based",
                                "This",
                            ]
                        ):
                            self.reporter.emit(THOUGHT_OBSERVED, text=line[:120])
                        break

            # Verifica se tem diagnóstico final
            if "<DIAGNOSIS>" in assistant_text:
                diagnosis = self._parse_diagnosis(assistant_text)
                if diagnosis:
                    break

            # Executa tool calls
            if tool_calls:
                messages.append({"role": "assistant", "content": response.content})

                tool_results = []
                for tc in tool_calls:
                    tool_name = tc.name
                    tool_input = tc.input
                    args_str = json.dumps(tool_input, ensure_ascii=False)[:80]
                    self.reporter.emit(TOOL_CALLED, tool_name=tool_name, args=args_str)

                    result = self._execute_tool(
                        tool_name, tool_input, report, retriever
                    )
                    self.tools_used.append(tool_name)
                    self.reporter.emit(
                        TOOL_OBSERVED, tool_name=tool_name, result=result[:100]
                    )

                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tc.id,
                            "content": result,
                        }
                    )

                messages.append({"role": "user", "content": tool_results})
            elif not diagnosis:
                # Sem tool calls e sem diagnóstico — pede para concluir
                messages.append({"role": "assistant", "content": assistant_text})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Please provide your final diagnosis now. "
                            "Wrap it in <DIAGNOSIS> tags as instructed."
                        ),
                    }
                )

        if not diagnosis:
            diagnosis = self.heuristic_diagnosis(report)
            mode = "heuristic"

        self._emit_diagnosis_completed(diagnosis, mode)
        return diagnosis

    def _emit_diagnosis_completed(self, diagnosis: dict, mode: str) -> None:
        self.reporter.emit(
            DIAGNOSIS_COMPLETED,
            root_cause=diagnosis.get("root_cause", "Unknown"),
            confidence=diagnosis.get("confidence", "unknown"),
            evidence=list(diagnosis.get("evidence", [])),
            mode=mode,
        )

    def _call_llm(self, messages: list, tools: list) -> Any:
        """Chama Claude com tools, usando prompt da skill se disponível."""
        client = self._get_client()
        prompt = self.skill.system_prompt if self.skill else SYSTEM_PROMPT
        return client.create_message(
            model=self.model,
            max_tokens=2048,
            system=prompt,
            messages=messages,
            tools=tools,
        )

    def _build_tools(self, report, retriever) -> list:
        """Define as tools disponíveis para o agente."""
        return [
            {
                "name": "query_logs",
                "description": "Search logs for a specific service and keyword pattern. Returns matching log entries.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "service": {
                            "type": "string",
                            "description": "Service name (e.g., 'payment-svc')",
                        },
                        "keyword": {
                            "type": "string",
                            "description": "Keyword to search for in log messages",
                        },
                    },
                    "required": ["service", "keyword"],
                },
            },
            {
                "name": "query_metrics",
                "description": "Get metric anomaly details for a specific service and metric name.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "description": "Service name"},
                        "metric_name": {
                            "type": "string",
                            "description": "Metric name (e.g., 'cpu_usage', 'latency', 'error_rate', 'connection_pool')",
                        },
                    },
                    "required": ["service"],
                },
            },
            {
                "name": "query_traces",
                "description": "Get slow trace details for a specific service, including call paths and bottlenecks.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "description": "Service name"},
                    },
                    "required": ["service"],
                },
            },
            {
                "name": "search_similar",
                "description": "Semantic search across all observability data (logs, metrics, traces). Use natural language queries.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Natural language search query",
                        },
                    },
                    "required": ["query"],
                },
            },
            # === Enhanced tools (TAMO-inspired) ===
            {
                "name": "correlate_signals",
                "description": (
                    "Cross-correlate signals across logs, metrics, and traces within a time window. "
                    "Finds temporal relationships between anomalies in different data sources. "
                    "Based on TAMO: multi-modality alignment for cross-modal feature consistency."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "service": {
                            "type": "string",
                            "description": "Service to correlate signals for",
                        },
                        "time_window_minutes": {
                            "type": "integer",
                            "description": "Time window in minutes (default: 5)",
                            "default": 5,
                        },
                    },
                    "required": ["service"],
                },
            },
            {
                "name": "reconstruct_timeline",
                "description": (
                    "Build a chronological event timeline from all data sources (logs, metrics, traces). "
                    "Shows the sequence of events leading to the incident. "
                    "Useful for understanding cascade failures and identifying the initial trigger."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "services": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Services to include in timeline (empty = all services)",
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "classify_fault_type",
                "description": (
                    "Classify the type of fault based on observed patterns. "
                    "Returns probable fault categories: config_change, resource_exhaustion, "
                    "dependency_failure, performance_degradation, deployment_issue. "
                    "Based on TAMO: fault type classification tool."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "service": {
                            "type": "string",
                            "description": "Primary affected service",
                        },
                    },
                    "required": ["service"],
                },
            },
        ]

    def _execute_tool(self, tool_name: str, tool_input: dict, report, retriever) -> str:
        """Executa uma tool e retorna o resultado como texto."""
        try:
            if tool_name == "query_logs":
                service = tool_input.get("service", "")
                keyword = tool_input.get("keyword", "")
                matches = []
                for tpl in report.log_templates:
                    if (
                        service.lower() in ",".join(tpl.services).lower()
                        and keyword.lower() in tpl.template.lower()
                    ):
                        svcs = ", ".join(sorted(tpl.services))
                        matches.append(
                            f'[{tpl.level}][{svcs}] "{tpl.template}" x{tpl.count} '
                            f"({tpl.first_seen.strftime('%H:%M:%S')}→{tpl.last_seen.strftime('%H:%M:%S')})"
                        )
                if not matches:
                    return f"No logs found for service='{service}' keyword='{keyword}'"
                return "\n".join(matches[:10])

            elif tool_name == "query_metrics":
                service = tool_input.get("service", "")
                metric = tool_input.get("metric_name", "")
                matches = []
                for a in report.metric_anomalies:
                    if service.lower() in a.service.lower():
                        if not metric or metric.lower() in a.metric_name.lower():
                            matches.append(
                                f"{a.service}/{a.metric_name}: {a.anomaly_type} "
                                f"value={a.value} (baseline={a.mean}, {a.deviation_sigma}sigma) "
                                f"at {a.timestamp.strftime('%H:%M:%S')}"
                            )
                if not matches:
                    return f"No metric anomalies found for service='{service}'"
                return "\n".join(matches)

            elif tool_name == "query_traces":
                service = tool_input.get("service", "")
                matches = []
                for t in report.slow_traces:
                    if (
                        service.lower() in t.bottleneck_service.lower()
                        or service.lower() in " ".join(t.path).lower()
                    ):
                        path_str = " → ".join(t.path)
                        attrs = (
                            ", ".join(f"{k}={v}" for k, v in t.attributes.items())
                            if t.attributes
                            else ""
                        )
                        matches.append(
                            f"{path_str}: {t.total_duration_ms:.0f}ms (normal: {t.normal_duration_ms:.0f}ms) "
                            f"bottleneck={t.bottleneck_service} | {attrs}"
                        )
                if not matches:
                    return f"No slow traces found involving service='{service}'"
                return "\n".join(matches)

            elif tool_name == "search_similar":
                query = tool_input.get("query", "")
                if retriever:
                    try:
                        from rag.cot_retriever import CoTObservabilityRetriever

                        if isinstance(retriever, CoTObservabilityRetriever):
                            results = retriever.search_with_cot(query, top_k=5)
                            formatted = retriever.format_results(results)
                            if retriever.search_history:
                                ctx = retriever.search_history[-1]
                                if ctx.query_expansion:
                                    formatted = f"[Query expanded to: {ctx.query_expansion}]\n{formatted}"
                            return formatted
                    except ImportError:
                        pass
                    except Exception:
                        return "RAG search error — using baseline"
                    results = retriever.search(query, top_k=5)
                    return retriever.format_results(results)
                return "RAG not available"

            # === Enhanced tools (TAMO-inspired) ===

            elif tool_name == "correlate_signals":
                return self._tool_correlate_signals(tool_input, report)

            elif tool_name == "reconstruct_timeline":
                return self._tool_reconstruct_timeline(tool_input, report)

            elif tool_name == "classify_fault_type":
                return self._tool_classify_fault_type(tool_input, report)

            return f"Unknown tool: {tool_name}"

        except Exception as e:
            return f"Tool error: {e}"

    def _format_precedents(self, incidents: list) -> str:
        """Formata até 3 incidentes anteriores para contexto do LLM."""
        lines = []
        for inc in incidents[:3]:
            lines.append(
                f"- [{inc.scenario}] {inc.root_cause} "
                f"(confidence: {inc.diagnosis_confidence:.2f}, "
                f"resolution: {inc.resolution_time_sec:.0f}s)"
            )
        return "\n".join(lines)

    def reflect(
        self,
        diagnosis: dict,
        tnr_result: str,
        tools_used: list[str],
    ) -> dict:
        """Reflexão pós-diagnóstico — LLM avalia o próprio resultado.

        Retorna fallback heurístico quando LLM não está disponível.
        """
        try:
            client = self._get_client()
            response = client.create_message(
                model=self.model,
                max_tokens=512,
                messages=[
                    {
                        "role": "user",
                        "content": REFLECT_PROMPT.format(
                            diagnosis=json.dumps(diagnosis, default=str)[:500],
                            tnr_result=tnr_result,
                            tools_used=tools_used,
                            iterations=self.iteration_count,
                        ),
                    }
                ],
            )
            return extract_json_object(response.content[0].text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("diagnoser.reflection_failed: %s", exc)
            return {
                "lesson": "Reflection unavailable",
                "score": 0.5,
                "priority_tools": tools_used[:3],
                "prompt_suggestion": "",
            }

    def _parse_diagnosis(self, text: str) -> dict | None:
        """Extrai diagnóstico das tags <DIAGNOSIS>."""
        start = text.find("<DIAGNOSIS>")
        end = text.find("</DIAGNOSIS>")
        if start == -1 or end == -1:
            return None

        json_str = text[start + len("<DIAGNOSIS>") : end].strip()
        try:
            return json.loads(json_str)
        except json.JSONDecodeError:
            # Tenta extrair campos manualmente
            return {"root_cause": json_str, "confidence": "medium", "evidence": []}

    # === Enhanced TAMO-inspired tool implementations ===

    def _tool_correlate_signals(self, tool_input: dict, report) -> str:
        """
        Cross-correlate signals across logs, metrics, and traces.
        Based on TAMO: multi-modality alignment for cross-modal feature consistency.
        """
        service = tool_input.get("service", "").lower()
        window_min = tool_input.get("time_window_minutes", 5)

        correlations = []

        # 1. Find all signals for this service
        service_logs = [
            tpl
            for tpl in report.log_templates
            if service in ",".join(tpl.services).lower()
            and tpl.level in ("ERROR", "FATAL", "WARN")
        ]
        service_metrics = [
            a for a in report.metric_anomalies if service in a.service.lower()
        ]
        service_traces = [
            t
            for t in report.slow_traces
            if service in t.bottleneck_service.lower()
            or service in " ".join(t.path).lower()
        ]

        if not service_logs and not service_metrics and not service_traces:
            return f"No signals found for service '{service}'"

        # 2. Temporal correlation: find overlapping time windows
        correlations.append(
            f"=== Signal Correlation for '{service}' (window: {window_min}min) ===\n"
        )

        # Log-Metric correlation
        for a in service_metrics:
            correlated_logs = []
            for tpl in service_logs:
                if tpl.first_seen and a.timestamp:
                    delta = abs((a.timestamp - tpl.first_seen).total_seconds())
                    if delta <= window_min * 60:
                        correlated_logs.append(
                            f'  [{tpl.level}] "{tpl.template}" (x{tpl.count}, '
                            f"delta={delta:.0f}s from metric anomaly)"
                        )
            if correlated_logs:
                correlations.append(
                    f"METRIC-LOG CORRELATION: {a.metric_name} anomaly ({a.deviation_sigma}σ) "
                    f"at {a.timestamp.strftime('%H:%M:%S')} correlates with:"
                )
                correlations.extend(correlated_logs)

        # Metric-Trace correlation
        for t in service_traces:
            correlated_metrics = []
            for a in service_metrics:
                if t.timestamp and a.timestamp:
                    delta = abs((a.timestamp - t.timestamp).total_seconds())
                    if delta <= window_min * 60:
                        correlated_metrics.append(
                            f"  {a.metric_name}: {a.value} ({a.deviation_sigma}σ, delta={delta:.0f}s)"
                        )
            if correlated_metrics:
                path_str = " → ".join(t.path)
                correlations.append(
                    f"\nTRACE-METRIC CORRELATION: slow trace {path_str} ({t.total_duration_ms:.0f}ms) "
                    f"correlates with metric anomalies:"
                )
                correlations.extend(correlated_metrics)

        # Cross-service correlation
        all_services = set()
        for tpl in report.log_templates:
            if tpl.level in ("ERROR", "FATAL"):
                all_services.update(tpl.services)
        for a in report.metric_anomalies:
            all_services.add(a.service)

        other_services = all_services - {
            s for s in all_services if service in s.lower()
        }
        if other_services:
            correlations.append(
                f"\nCROSS-SERVICE: Other services with anomalies in same window: "
                f"{', '.join(sorted(other_services))}"
            )

        # Summary
        total_signals = len(service_logs) + len(service_metrics) + len(service_traces)
        correlations.append(
            f"\nSUMMARY: {total_signals} signals found "
            f"({len(service_logs)} log patterns, {len(service_metrics)} metric anomalies, "
            f"{len(service_traces)} slow traces)"
        )

        return "\n".join(correlations)

    def _tool_reconstruct_timeline(self, tool_input: dict, report) -> str:
        """
        Reconstruct chronological event timeline from all data sources.
        """
        filter_services = [s.lower() for s in tool_input.get("services", [])]

        events = []

        # Collect events from logs
        for tpl in report.log_templates:
            if tpl.level not in ("ERROR", "FATAL", "WARN"):
                continue
            if filter_services and not any(
                fs in ",".join(tpl.services).lower() for fs in filter_services
            ):
                continue
            svcs = ", ".join(sorted(tpl.services))
            if tpl.first_seen:
                events.append(
                    (
                        tpl.first_seen,
                        f'[LOG][{tpl.level}][{svcs}] "{tpl.template}" (first of {tpl.count})',
                    )
                )
            if tpl.last_seen and tpl.last_seen != tpl.first_seen:
                events.append(
                    (
                        tpl.last_seen,
                        f'[LOG][{tpl.level}][{svcs}] "{tpl.template}" (last occurrence)',
                    )
                )

        # Collect events from metrics
        for a in report.metric_anomalies:
            if filter_services and not any(
                fs in a.service.lower() for fs in filter_services
            ):
                continue
            events.append(
                (
                    a.timestamp,
                    f"[METRIC][{a.service}] {a.metric_name} {a.anomaly_type}: "
                    f"{a.value} ({a.deviation_sigma}σ deviation)",
                )
            )

        # Collect events from traces
        for t in report.slow_traces:
            if filter_services and not any(
                fs in t.bottleneck_service.lower() or fs in " ".join(t.path).lower()
                for fs in filter_services
            ):
                continue
            path_str = " → ".join(t.path)
            events.append(
                (
                    t.timestamp,
                    f"[TRACE] {path_str}: {t.total_duration_ms:.0f}ms "
                    f"(bottleneck: {t.bottleneck_service})",
                )
            )

        if not events:
            return "No events found for the specified services."

        # Sort chronologically
        events.sort(key=lambda e: e[0])

        # Format timeline
        lines = ["=== Event Timeline ===\n"]
        prev_time = None
        for ts, desc in events:
            time_str = ts.strftime("%H:%M:%S")
            if prev_time:
                gap = (ts - prev_time).total_seconds()
                if gap > 60:
                    lines.append(f"  ... ({gap:.0f}s gap) ...")
            lines.append(f"{time_str} | {desc}")
            prev_time = ts

        # Add time span
        total_span = (events[-1][0] - events[0][0]).total_seconds()
        lines.append(f"\nTotal span: {total_span:.0f}s ({total_span / 60:.1f} min)")
        lines.append(f"Events: {len(events)}")

        return "\n".join(lines)

    def _tool_classify_fault_type(self, tool_input: dict, report) -> str:
        """
        Classify fault type based on observed patterns.
        Based on TAMO: fault type classification tool.
        """
        service = tool_input.get("service", "").lower()

        # Score each fault type
        fault_scores = {
            "config_change": 0.0,
            "resource_exhaustion": 0.0,
            "dependency_failure": 0.0,
            "performance_degradation": 0.0,
            "deployment_issue": 0.0,
        }
        evidence: dict[str, list[str]] = {k: [] for k in fault_scores}

        # Analyze logs
        for tpl in report.log_templates:
            if service and service not in ",".join(tpl.services).lower():
                continue
            tpl_lower = tpl.template.lower()

            if any(
                kw in tpl_lower
                for kw in ["config", "configuration", "setting", "parameter"]
            ):
                fault_scores["config_change"] += 3.0
                evidence["config_change"].append(
                    f'Log: "{tpl.template}" (x{tpl.count})'
                )

            if any(
                kw in tpl_lower
                for kw in ["pool", "exhausted", "oom", "memory", "limit"]
            ):
                fault_scores["resource_exhaustion"] += 3.0
                evidence["resource_exhaustion"].append(
                    f'Log: "{tpl.template}" (x{tpl.count})'
                )

            if any(
                kw in tpl_lower
                for kw in ["connection refused", "unavailable", "unreachable", "dns"]
            ):
                fault_scores["dependency_failure"] += 3.0
                evidence["dependency_failure"].append(
                    f'Log: "{tpl.template}" (x{tpl.count})'
                )

            if any(
                kw in tpl_lower for kw in ["timeout", "slow", "latency", "deadline"]
            ):
                fault_scores["performance_degradation"] += 2.0
                evidence["performance_degradation"].append(
                    f'Log: "{tpl.template}" (x{tpl.count})'
                )

            if any(
                kw in tpl_lower
                for kw in ["deploy", "version", "rollout", "upgrade", "restart"]
            ):
                fault_scores["deployment_issue"] += 3.0
                evidence["deployment_issue"].append(
                    f'Log: "{tpl.template}" (x{tpl.count})'
                )

        # Analyze metrics
        for a in report.metric_anomalies:
            if service and service not in a.service.lower():
                continue

            if "connection_pool" in a.metric_name or "memory" in a.metric_name:
                fault_scores["resource_exhaustion"] += a.deviation_sigma
                evidence["resource_exhaustion"].append(
                    f"Metric: {a.metric_name} = {a.value} ({a.deviation_sigma}σ)"
                )

            if "latency" in a.metric_name:
                fault_scores["performance_degradation"] += a.deviation_sigma * 0.5
                evidence["performance_degradation"].append(
                    f"Metric: {a.metric_name} = {a.value} ({a.deviation_sigma}σ)"
                )

            if "error_rate" in a.metric_name:
                fault_scores["dependency_failure"] += a.deviation_sigma * 0.3
                fault_scores["config_change"] += a.deviation_sigma * 0.3

        # Analyze traces
        for t in report.slow_traces:
            if service and service not in t.bottleneck_service.lower():
                continue

            slowdown = t.total_duration_ms / max(t.normal_duration_ms, 1)
            if slowdown > 10:
                fault_scores["resource_exhaustion"] += 2.0
                fault_scores["performance_degradation"] += 1.0

            if t.attributes:
                attrs_str = str(t.attributes).lower()
                if "pool" in attrs_str or "connection" in attrs_str:
                    fault_scores["resource_exhaustion"] += 3.0

        # Rank and format
        ranked = sorted(fault_scores.items(), key=lambda x: x[1], reverse=True)

        lines = [
            f"=== Fault Type Classification for '{service or 'all services'}' ===\n"
        ]
        for fault_type, score in ranked:
            if score > 0:
                bar = "█" * min(int(score), 20)
                lines.append(f"{fault_type:30s} | score={score:5.1f} | {bar}")
                for ev in evidence[fault_type][:3]:
                    lines.append(f"  → {ev}")

        if ranked[0][1] > 0:
            lines.append(f"\nMost likely fault type: {ranked[0][0].upper()}")
            lines.append(
                f"Confidence: {'high' if ranked[0][1] > ranked[1][1] * 2 else 'medium'}"
            )

        return "\n".join(lines)

    def _heuristic_diagnosis(self, report) -> dict:
        """Alias legado de :meth:`heuristic_diagnosis` (mantido para testes)."""
        return self.heuristic_diagnosis(report)

    def heuristic_diagnosis(self, report) -> dict:
        """Diagnóstico determinístico sem LLM — API pública (F5-2).

        Usado como fallback pelo próprio agente, pelo ``AgentOrchestrator``,
        pelo node de fallback do Blueprint e pelo modo ``--no-llm`` da CLI.
        """
        # Encontra o serviço mais afetado
        service_errors: dict[str, int] = {}
        for tpl in report.log_templates:
            if tpl.level in ("ERROR", "FATAL"):
                for svc in tpl.services:
                    service_errors[svc] = service_errors.get(svc, 0) + tpl.count

        primary_service = (
            max(service_errors, key=lambda k: service_errors.get(k, 0))
            if service_errors
            else "unknown"
        )

        # Extrai versão do deploy dos templates de log
        import re as _re

        deployed_version = None
        for tpl in report.log_templates:
            m = _re.search(r"image=\S+:(v[\d.]+)", tpl.template)
            if m:
                deployed_version = m.group(1)
                break

        # Busca padrões conhecidos nos templates
        evidence = []
        root_cause = f"Multiple errors detected in {primary_service}"
        known_pattern_matched = False
        # Timeout sozinho é evidência, não causa: não sobe a confiança (AIOPS-110).
        timeout_seen = False

        serialization_signals = []
        for tpl in report.log_templates:
            tpl_lower = tpl.template.lower()
            if "connection pool" in tpl_lower or "pool exhausted" in tpl_lower:
                root_cause = f"Connection pool exhaustion in {primary_service} due to config change (max_connections reduced)"
                evidence.append(f"Pool exhaustion: {tpl.template} (x{tpl.count})")
                known_pattern_matched = True
            elif "memory" in tpl_lower or "oom" in tpl_lower or "heap" in tpl_lower:
                root_cause = f"Memory leak (OOM/heap exhaustion) with unclosed connections detected in {primary_service}"
                evidence.append(f"Memory issue: {tpl.template} (x{tpl.count})")
                known_pattern_matched = True
            elif "timed out" in tpl_lower or "timeout" in tpl_lower:
                evidence.append(f"Timeouts: {tpl.template} (x{tpl.count})")
                timeout_seen = True
            elif "deploy" in tpl_lower or "config" in tpl_lower:
                evidence.append(f"Config change: {tpl.template}")
            if (
                "serial" in tpl_lower
                or "schema" in tpl_lower
                or "corrupt" in tpl_lower
                or "codec" in tpl_lower
            ):
                serialization_signals.append(tpl.template)

        # Famílias extras (AIOPS-110) só quando pool/memória não casaram, para
        # não mudar o resultado das regras existentes.
        extra_confidence = None
        focus_service = primary_service
        if not known_pattern_matched:
            extra = _detect_extra_family(report.log_templates, primary_service)
            if extra is not None:
                root_cause, extra_evidence, extra_confidence, focus_service = extra
                evidence = extra_evidence + evidence
                known_pattern_matched = True

        for a in report.metric_anomalies:
            evidence.append(
                f"Metric anomaly: {a.service}/{a.metric_name} = {a.value} ({a.deviation_sigma}sigma)"
            )

        # Ordena affected_services com primary_service primeiro
        affected = list(report.affected_services)
        if primary_service in affected:
            affected.remove(primary_service)
            affected.insert(0, primary_service)
        # Storm de outra fonte (AIOPS-112): a fonte vai para o topo, que é o
        # alvo do mitigator.
        if focus_service != primary_service:
            if focus_service in affected:
                affected.remove(focus_service)
            affected.insert(0, focus_service)

        # Confidence depende de padrões reconhecidos: "medium" se match, "low" se não.
        if known_pattern_matched:
            confidence = extra_confidence or "medium"
        else:
            confidence = "low"
            if serialization_signals:
                root_cause = f"Data corruption or serialization/schema error detected in {primary_service}"
            elif timeout_seen:
                root_cause = (
                    f"Timeouts detected in {primary_service} (cause not identified: "
                    "check dependencies and locks)"
                )
            else:
                root_cause = f"Unknown fault type detected in {primary_service}"

        result = {
            "root_cause": root_cause,
            "evidence": evidence[:5],
            "affected_services": affected,
            "confidence": confidence,
            "timeline": "Heuristic analysis - check logs for temporal correlation",
        }
        if deployed_version:
            result["deployed_version"] = deployed_version
        return result
