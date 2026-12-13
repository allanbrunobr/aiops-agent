"""
Agent Orchestrator — orquestração agentic com plan/execute/reflect/replan.

Substitui o ReAct loop do DiagnosisAgent por um agente que decide seu próprio
plano de investigação baseado em skills e memória do Estágio 1.

Safety invariant (STRATUS): o agente decide O QUE investigar.
A safety layer (TNRSafetyGuard, validators) decide SE pode executar — e é
invariante, nunca controlada pelo LLM.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import cast

from agents.detector import DetectionAgent
from agents.diagnoser import DiagnosisAgent
from agents.mitigator import MitigationAgent, drop_llm_fault_family
from agents.skill_router import DEFAULT_SKILL, SkillRouter
from application.ports.incident_memory import IncidentMemory
from application.ports.llm_client import LLMClient
from application.ports.reporter import NullReporter, Reporter
from core.llm_json import LLMBudgetExceeded, LLMJsonError, extract_json_object
from core.untrusted import with_untrusted_rule, wrap_untrusted
from safety.tnr import TNRSafetyGuard

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

PLAN_PROMPT = """You are an SRE agent planning an incident investigation.

INCIDENT SUMMARY:
{incident_summary}

AVAILABLE TOOLS:
{available_tools}

SELECTED SKILL: {skill_name} (utility: {utility_score}, based on {total_uses} past uses)
SKILL GUIDANCE: {skill_prompt_summary}

SIMILAR PAST INCIDENTS:
{similar_incidents}

LESSONS FROM PAST FAILURES:
{recent_reflections}

Create an investigation plan. Each step should:
1. Have a clear goal (what are you trying to find out?)
2. Specify which tool to use
3. Explain what result would confirm or refute the hypothesis

You can SKIP steps if past experience shows they're unnecessary for this type.
You can REORDER steps based on what's most likely to give signal fast.

Respond as JSON:
{{
    "hypothesis": "Initial hypothesis based on available data",
    "steps": [
        {{
            "step_id": 1,
            "goal": "What am I trying to find out",
            "tool": "tool_name",
            "tool_args": {{}},
            "expected_signal": "What result would confirm the hypothesis",
            "skip_condition": "Skip this step if..."
        }}
    ],
    "confidence_threshold": 0.8,
    "max_steps": 5
}}"""


STEP_REFLECT_PROMPT = """You are evaluating one step of an incident investigation.

HYPOTHESIS: {hypothesis}
STEP GOAL: {step_goal}
TOOL USED: {step_tool}
RESULT: {step_result}
EXPECTED SIGNAL: {expected_signal}
REMAINING STEPS: {remaining_steps}

Decide:
- "continue" — this step gave useful info, proceed to next step
- "replan" — this step shows the hypothesis is wrong, need new approach
- "finalize" — enough evidence to make a diagnosis now

Respond as JSON:
{{
    "decision": "continue|replan|finalize",
    "assessment": "What this result tells us",
    "confidence": 0.0,
    "reason": "Why this decision (only if replan)"
}}"""


REPLAN_PROMPT = """An incident investigation plan failed. Create a new plan.

ORIGINAL HYPOTHESIS: {original_hypothesis}
WHAT WAS TRIED:
{executed_steps}

WHY IT FAILED: {failure_reason}

INCIDENT DATA:
{incident_summary}

SKILL GUIDANCE:
{skill_guidance}

Create a NEW plan with a different approach. Don't repeat what already failed.
Respond as JSON:
{{
    "hypothesis": "New hypothesis based on what we learned",
    "steps": [
        {{
            "step_id": 1,
            "goal": "...",
            "tool": "tool_name",
            "tool_args": {{}},
            "expected_signal": "..."
        }}
    ]
}}"""


SYNTHESIZE_PROMPT = """Synthesize a final incident diagnosis from investigation evidence.

HYPOTHESIS: {hypothesis}
EVIDENCE COLLECTED:
{evidence}

INCIDENT SUMMARY:
{incident_summary}

Provide your diagnosis as JSON:
{{
    "root_cause": "One sentence describing the root cause",
    "evidence": ["Evidence 1", "Evidence 2"],
    "affected_services": ["service1"],
    "confidence": "high|medium|low",
    "timeline": "Sequence of events"
}}"""


FINAL_REFLECT_PROMPT = """Reflect on a completed incident investigation.

DIAGNOSIS: {diagnosis}
TNR RESULT: {tnr_result}
TOOLS USED: {tools_used}
PLAN STEPS: {plan_steps}
HYPOTHESIS: {hypothesis}

What worked? What should change next time?
Respond as JSON:
{{
    "lesson": "Key takeaway",
    "score": 0.0,
    "priority_tools": ["tool1", "tool2"],
    "prompt_suggestion": "What to improve"
}}"""


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class InvestigationStep:
    """Um passo no plano de investigação."""

    step_id: int
    goal: str
    tool: str
    tool_args: dict
    expected_signal: str
    skip_condition: str = ""
    result: str | None = None
    reflection: str | None = None


@dataclass
class InvestigationPlan:
    """Plano de investigação gerado pelo LLM."""

    hypothesis: str
    steps: list[InvestigationStep]
    confidence_threshold: float = 0.8
    max_steps: int = 5


class LLMCallBudgetExhausted(Exception):
    """Orçamento de chamadas ao LLM desta execução esgotado (NFR6).

    Exceção própria do contador interno por-run (``_create_message``): os
    handlers a capturam em ``except Exception`` e DEGRADAM para fallback
    heurístico (filosofia theirs). Distinta de ``LLMBudgetExceeded`` do wrapper
    ``CountingLLMClient``, que ABORTA o run (correção pós-revisão #1) via
    ``except LLMBudgetExceeded: raise``. Os dois mecanismos coexistem.
    """


@dataclass
class AgentOutcome:
    """Resultado completo de uma execução do AgentOrchestrator."""

    diagnosis: dict
    plan: InvestigationPlan
    tools_used: list[str] = field(default_factory=list)
    iterations: int = 0
    replans: int = 0
    tnr_passed: bool = False
    tnr_result: str = ""  # "success" | "regression" | "not_verified" | ...
    tnr_health_delta: float = 0.0
    tnr_message: str = ""
    tnr_verification_mode: str = "simulated"
    mitigation: dict = field(default_factory=dict)
    reflection: dict | None = None
    llm_calls: int = 0  # chamadas ao LLM feitas nesta execução
    llm_budget_exhausted: bool = False  # True se max_llm_calls foi atingido


# ---------------------------------------------------------------------------
# AgentOrchestrator
# ---------------------------------------------------------------------------

# Tools que o planner pode incluir num plano — qualquer outra é filtrada.
_VALID_TOOLS = frozenset(
    {
        "query_logs",
        "query_metrics",
        "query_traces",
        "search_similar",
        "correlate_signals",
        "reconstruct_timeline",
        "classify_fault_type",
    }
)


class AgentOrchestrator:
    """Orquestrador agentic — decide o próprio plano de investigação.

    Fluxo:
      1. CONTEXTUALIZE — consulta skills + memória (Estágio 1)
      2. PLAN          — LLM gera plano de investigação
      3. EXECUTE       — executa steps com reflect entre cada um
      4. SAFETY        — Mitigation + TNR internamente (para replanning);
                         VersionValidator e PreValidator ficam no pipeline externo
                         (nodes version_validator / pre_validator do V1).
      5. LEARN         — reflexão final; persistência fica no caller (run_v1)
    """

    MAX_REPLANS = 2
    # Teto de steps por plano vindo do LLM. Junto com MAX_REPLANS e a saída
    # quando o plano se esgota, limita as chamadas de reflexão por run a
    # (MAX_REPLANS + 1) * MAX_STEPS_PER_PLAN.
    MAX_STEPS_PER_PLAN = 8
    # Usado quando não há config.blueprint.max_llm_calls (mesmo default do AppConfig).
    DEFAULT_MAX_LLM_CALLS = 15

    def __init__(
        self,
        client: LLMClient | None,
        model: str,
        memory_db: IncidentMemory | None,
        skill_router: SkillRouter | None,
        config=None,
        reporter: Reporter | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.memory_db = memory_db
        self.skill_router = skill_router
        self.config = config
        self.reporter = reporter or NullReporter()
        # F6-5: uma instância de DiagnosisAgent por orchestrator — antes era
        # recriada a cada step (e no fallback), descartando estado/cliente.
        self._diagnoser = DiagnosisAgent(reporter=self.reporter)
        self._llm_calls = 0
        self._llm_budget_exhausted = False

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def run(self, report, retriever, *, detection: dict | None = None) -> AgentOutcome:
        """Execução completa: detect → plan → execute → safety → learn.

        Args:
            detection: resultado já computado de ``DetectionAgent.detect``.
                Quando o chamador já detectou (CLI V0, que usa os thresholds de
                ``config``), passar aqui evita detectar duas vezes — e com
                thresholds diferentes (F5-2). ``None`` mantém o comportamento
                antigo: detecta com ``DetectionAgent`` default.
        """
        self._llm_calls = 0
        self._llm_budget_exhausted = False
        # ── DETECT (determinístico — não muda) ────────────────────────
        if detection is None:
            detector = DetectionAgent(reporter=self.reporter)
            detection = detector.detect(report)

        if not detection.get("is_incident"):
            return AgentOutcome(
                diagnosis={"root_cause": None, "is_incident": False},
                plan=InvestigationPlan(hypothesis="No incident detected", steps=[]),
            )

        # ── 1. CONTEXTUALIZE ─────────────────────────────────────────
        tags = self._extract_tags(report)
        services = list(getattr(report, "affected_services", set()))
        skill = (
            self.skill_router.route(tags, services)
            if self.skill_router
            else DEFAULT_SKILL
        )

        similar: list = []
        if self.memory_db is not None:
            similar = self.memory_db.find_similar_incidents(
                affected_services=services,
                tags=tags,
                limit=3,
            )

        # ── 2. PLAN ──────────────────────────────────────────────────
        plan = self._generate_plan(report, skill, similar)
        replans = 0
        tools_used: list[str] = []
        diagnosis: dict | None = None

        # ── 3. EXECUTE (loop com reflect) ─────────────────────────────
        while replans <= self.MAX_REPLANS:
            for step in plan.steps:
                step.result = self._execute_step(step, report, retriever)
                tools_used.append(step.tool)

                step_reflection = self._reflect_on_step(plan, step, report)
                step.reflection = step_reflection.get("assessment", "")
                decision = step_reflection.get("decision", "continue")

                if decision == "finalize":
                    diagnosis = self._synthesize_diagnosis(
                        plan, report, step_reflection, skill
                    )
                    break

                if decision == "replan":
                    replans += 1
                    if replans <= self.MAX_REPLANS:
                        plan = self._replan(plan, step_reflection, report, skill)
                    break

                # decision == "continue" → próximo step
            else:
                # Plano esgotado sem finalize nem replan (inclusive quando toda
                # reflexão falha e vira "continue"): repetir o mesmo plano não
                # traz evidência nova. Sai e sintetiza com o que foi coletado.
                break

            if diagnosis:
                break

        if not diagnosis:
            diagnosis = self._synthesize_diagnosis(plan, report, {}, skill)

        # ── 4. SAFETY (invariante — nunca controlada pelo LLM) ────────
        mitigator = MitigationAgent(reporter=self.reporter)
        mitigation = mitigator.propose_safe(diagnosis)
        tnr_guard = TNRSafetyGuard()
        # F2-3: o loop agentic opta por TNR SIMULADO (projeção determinística a
        # partir da telemetria do report) para dirigir o replanning. O modo
        # "simulated" fica explícito no outcome/audit — não é uma medição real.
        tnr_result = mitigator.simulate_tnr_verification(mitigation, tnr_guard, report)
        tnr_value = getattr(getattr(tnr_result, "result", None), "value", None)
        tnr_passed = tnr_value == "success"

        # Só REGRESSÃO medida dispara replan; "not_verified" não é regressão.
        if tnr_value == "regression" and replans < self.MAX_REPLANS:
            replans += 1
            plan = self._replan(
                plan,
                {
                    "reason": f"TNR regression: {tnr_result.message}",
                    "decision": "replan",
                },
                report,
                skill,
            )
            for step in plan.steps:
                step.result = self._execute_step(step, report, retriever)
                tools_used.append(step.tool)
            diagnosis = self._synthesize_diagnosis(plan, report, {}, skill)
            mitigation = mitigator.propose_safe(diagnosis)
            tnr_result = mitigator.simulate_tnr_verification(
                mitigation, tnr_guard, report
            )
            tnr_value = getattr(getattr(tnr_result, "result", None), "value", None)
            tnr_passed = tnr_value == "success"

        # ── 5. LEARN ─────────────────────────────────────────────────
        final_reflection = self._reflect_final(
            diagnosis, tnr_value or "unknown", tools_used, plan
        )

        return AgentOutcome(
            diagnosis=diagnosis,
            plan=plan,
            mitigation=mitigation,
            tnr_passed=tnr_passed,
            tnr_result=tnr_value or "",
            tnr_health_delta=getattr(tnr_result, "health_delta", 0.0),
            tnr_message=getattr(tnr_result, "message", ""),
            tnr_verification_mode=getattr(tnr_result, "verification_mode", "simulated"),
            tools_used=tools_used,
            iterations=sum(1 for s in plan.steps if s.result is not None),
            replans=replans,
            reflection=final_reflection,
            llm_calls=self._llm_calls,
            llm_budget_exhausted=self._llm_budget_exhausted,
        )

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _max_llm_calls(self) -> int:
        blueprint = getattr(self.config, "blueprint", None)
        value = getattr(blueprint, "max_llm_calls", None)
        return (
            value
            if isinstance(value, int) and value >= 0
            else self.DEFAULT_MAX_LLM_CALLS
        )

    def _create_message(self, *, investigation: bool = False, **kwargs):
        """Única porta para o LLM.

        Correção pós-revisão #1: quando o cliente é o wrapper ``CountingLLMClient``
        (sempre, via ``build_agent_orchestrator``), ele é a autoridade de orçamento:
        conta chamadas reais ao provider e levanta ``LLMBudgetExceeded``, que ABORTA
        o run (``except LLMBudgetExceeded: raise`` nos call sites + engine). O contador
        interno por-run NÃO deve pré-emptar o wrapper — isso degradava para heurística
        antes do abort (regressão coberta pelos testes de orçamento). O contador interno só se
        aplica a clientes sem wrapper (ex.: testes com client direto).
        """
        if not getattr(type(self.client), "is_budget_wrapper", False):
            limit = self._max_llm_calls()
            if investigation:
                limit = max(0, limit - 1)
            if self._llm_calls >= limit:
                if not self._llm_budget_exhausted:
                    logging.getLogger(__name__).warning(
                        "LLM call budget exhausted (%d calls); falling back to heuristics",
                        limit,
                    )
                self._llm_budget_exhausted = True
                raise LLMCallBudgetExhausted(f"max_llm_calls={limit} reached")
            self._llm_calls += 1
        # AIOPS-101: toda chamada leva a regra de dado não confiável no system.
        kwargs["system"] = with_untrusted_rule(kwargs.get("system"))
        return cast(LLMClient, self.client).create_message(**kwargs)

    def _generate_plan(self, report, skill, similar) -> InvestigationPlan:
        """LLM gera plano de investigação baseado em contexto + skill."""
        similar_text = (
            "\n".join(
                f"- [{inc.scenario}] {inc.root_cause} (confidence: {inc.diagnosis_confidence})"
                for inc in similar[:3]
            )
            or "(nenhum incidente similar encontrado)"
        )

        try:
            response = self._create_message(
                investigation=True,
                model=self.model,
                max_tokens=1024,
                messages=[
                    {
                        "role": "user",
                        "content": PLAN_PROMPT.format(
                            incident_summary=wrap_untrusted(
                                report.to_compact_text()[:1500], "incident_summary"
                            ),
                            available_tools=self._list_tools(),
                            skill_name=skill.name,
                            utility_score=skill.utility_score,
                            total_uses=skill.total_uses,
                            skill_prompt_summary=skill.system_prompt[:300],
                            similar_incidents=wrap_untrusted(
                                similar_text, "memory_precedents"
                            ),
                            recent_reflections=wrap_untrusted(
                                skill.last_reflection or "(nenhuma)", "reflections"
                            ),
                        ),
                    }
                ],
            )
            data = extract_json_object(response.content[0].text)
        except LLMJsonError as exc:
            logger.warning("orchestrator.plan_parse_failed: %s", exc)
            return self._default_plan(report)
        except LLMBudgetExceeded:
            # Correção pós-revisão #1: estouro de orçamento NÃO é erro comum —
            # sobe para o engine abortar o run (exit 1), sem fallback heurístico.
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator.plan_failed: %s", exc)
            return self._default_plan(report)

        steps = [
            InvestigationStep(
                step_id=s["step_id"],
                goal=s["goal"],
                tool=s["tool"],
                tool_args=s.get("tool_args", {}),
                expected_signal=s.get("expected_signal", ""),
                skip_condition=s.get("skip_condition", ""),
            )
            for s in data.get("steps", [])
            if s.get("tool") in _VALID_TOOLS
        ][: self.MAX_STEPS_PER_PLAN]

        if not steps:
            return self._default_plan(report)

        return InvestigationPlan(
            hypothesis=data.get("hypothesis", "Unknown root cause"),
            steps=steps,
            confidence_threshold=data.get("confidence_threshold", 0.8),
            max_steps=data.get("max_steps", 5),
        )

    def _default_plan(self, report) -> InvestigationPlan:
        """Plano de fallback quando o LLM falha ou retorna plano inválido."""
        services = list(getattr(report, "affected_services", ["unknown"]))
        svc = services[0] if services else "unknown"
        return InvestigationPlan(
            hypothesis="Unknown fault — using default investigation strategy",
            steps=[
                InvestigationStep(
                    step_id=1,
                    goal="Classify fault type",
                    tool="classify_fault_type",
                    tool_args={"service": svc},
                    expected_signal="Fault category",
                ),
                InvestigationStep(
                    step_id=2,
                    goal="Correlate signals",
                    tool="correlate_signals",
                    tool_args={"service": svc, "time_window_minutes": 30},
                    expected_signal="Correlated anomalies",
                ),
            ],
        )

    def _execute_step(self, step: InvestigationStep, report, retriever) -> str:
        """Executa um step do plano reutilizando a infra de tools do DiagnosisAgent."""
        try:
            return self._diagnoser._execute_tool(
                step.tool, step.tool_args, report, retriever
            )
        except Exception as exc:  # noqa: BLE001
            return f"Tool execution failed: {exc}"

    def _reflect_on_step(
        self, plan: InvestigationPlan, step: InvestigationStep, report
    ) -> dict:
        """LLM avalia resultado de um step e decide: continue/replan/finalize."""
        remaining = len(
            [s for s in plan.steps if s.step_id > step.step_id and s.result is None]
        )
        try:
            response = self._create_message(
                investigation=True,
                model=self.model,
                max_tokens=512,
                messages=[
                    {
                        "role": "user",
                        "content": STEP_REFLECT_PROMPT.format(
                            hypothesis=wrap_untrusted(plan.hypothesis, "hypothesis"),
                            step_goal=wrap_untrusted(step.goal, "step_goal"),
                            step_tool=step.tool,
                            step_result=wrap_untrusted(
                                (step.result or "")[:800], f"tool_result:{step.tool}"
                            ),
                            expected_signal=wrap_untrusted(
                                step.expected_signal, "expected_signal"
                            ),
                            remaining_steps=remaining,
                        ),
                    }
                ],
            )
            return extract_json_object(response.content[0].text)
        except LLMBudgetExceeded:
            raise  # Correção pós-revisão #1: orçamento estourado aborta o run
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator.step_reflection_failed: %s", exc)
            return {"decision": "continue", "assessment": "Reflection parse failed"}

    def _replan(
        self,
        old_plan: InvestigationPlan,
        reflection: dict,
        report,
        skill,
    ) -> InvestigationPlan:
        """LLM gera novo plano baseado no que deu errado."""
        executed = [
            f"Step {s.step_id} ({s.tool}): {(s.result or 'not executed')[:100]}"
            for s in old_plan.steps
        ]
        try:
            response = self._create_message(
                investigation=True,
                model=self.model,
                max_tokens=1024,
                messages=[
                    {
                        "role": "user",
                        "content": REPLAN_PROMPT.format(
                            original_hypothesis=wrap_untrusted(
                                old_plan.hypothesis, "hypothesis"
                            ),
                            executed_steps=wrap_untrusted(
                                "\n".join(executed), "executed_steps"
                            ),
                            failure_reason=wrap_untrusted(
                                str(reflection.get("reason", "unknown")),
                                "failure_reason",
                            ),
                            incident_summary=wrap_untrusted(
                                report.to_compact_text()[:1000], "incident_summary"
                            ),
                            skill_guidance=skill.system_prompt[:300],
                        ),
                    }
                ],
            )
            data = extract_json_object(response.content[0].text)
            steps = [
                InvestigationStep(
                    step_id=s["step_id"],
                    goal=s["goal"],
                    tool=s["tool"],
                    tool_args=s.get("tool_args", {}),
                    expected_signal=s.get("expected_signal", ""),
                )
                for s in data.get("steps", [])
                if s.get("tool") in _VALID_TOOLS
            ][: self.MAX_STEPS_PER_PLAN]
            return InvestigationPlan(
                hypothesis=data.get("hypothesis", old_plan.hypothesis),
                steps=steps or old_plan.steps,
            )
        except LLMBudgetExceeded:
            raise  # Correção pós-revisão #1: orçamento estourado aborta o run
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator.replan_failed: %s", exc)
            return old_plan  # fallback: mantém plano original

    def _synthesize_diagnosis(
        self, plan: InvestigationPlan, report, last_reflection: dict, skill=None
    ) -> dict:
        """LLM sintetiza diagnóstico final a partir das evidências coletadas.

        O skill.system_prompt é injetado como system message para que o domínio
        de conhecimento da skill guie não só o plano mas também a síntese.
        """
        evidence = [
            f"[{s.tool}] {s.goal}: {(s.result or 'no data')[:200]}"
            for s in plan.steps
            if s.result
        ]
        skill_prompt = getattr(skill, "system_prompt", None)
        system_msg = skill_prompt[:300] if skill_prompt else None
        kwargs: dict = {
            "model": self.model,
            "max_tokens": 1024,
            "messages": [
                {
                    "role": "user",
                    "content": SYNTHESIZE_PROMPT.format(
                        hypothesis=wrap_untrusted(plan.hypothesis, "hypothesis"),
                        evidence=wrap_untrusted(
                            "\n".join(evidence) or "(no evidence collected)",
                            "evidence",
                        ),
                        incident_summary=wrap_untrusted(
                            report.to_compact_text()[:500], "incident_summary"
                        ),
                    ),
                }
            ],
        }
        if system_msg:
            kwargs["system"] = system_msg
        try:
            response = self._create_message(**kwargs)
            data = extract_json_object(response.content[0].text)
        except LLMBudgetExceeded:
            raise  # Correção pós-revisão #1: orçamento estourado aborta o run
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator.synthesis_failed_using_heuristic: %s", exc)
            return self._diagnoser.heuristic_diagnosis(report)
        # O resto do pipeline faz diagnosis.get(...) e decide por root_cause:
        # lista, null ou dict sem root_cause não são diagnóstico.
        if not isinstance(data, dict) or not data.get("root_cause"):
            return self._diagnoser.heuristic_diagnosis(report)
        # AIOPS-P2 item 6: fault_family só vale no caminho heurístico.
        return cast(dict, drop_llm_fault_family(data))

    def _reflect_final(
        self,
        diagnosis: dict,
        tnr_result: str,
        tools_used: list[str],
        plan: InvestigationPlan,
    ) -> dict:
        """Reflexão final sobre toda a investigação."""
        try:
            response = self._create_message(
                model=self.model,
                max_tokens=512,
                messages=[
                    {
                        "role": "user",
                        "content": FINAL_REFLECT_PROMPT.format(
                            diagnosis=wrap_untrusted(
                                json.dumps(diagnosis, default=str)[:500], "diagnosis"
                            ),
                            tnr_result=tnr_result,
                            tools_used=tools_used,
                            plan_steps=len(plan.steps),
                            hypothesis=wrap_untrusted(plan.hypothesis, "hypothesis"),
                        ),
                    }
                ],
            )
            return extract_json_object(response.content[0].text)
        except LLMBudgetExceeded:
            raise  # Correção pós-revisão #1: orçamento estourado aborta o run
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator.final_reflection_failed: %s", exc)
            return {"lesson": "Reflection unavailable", "score": 0.5}

    def _extract_tags(self, report) -> list[str]:
        """Extrai fault tags do report para roteamento de skills."""
        tags = []
        for tpl in getattr(report, "log_templates", []):
            tpl_lower = tpl.template.lower()
            if "connection pool" in tpl_lower:
                tags.append("connection_pool")
            if "memory" in tpl_lower or "oom" in tpl_lower:
                tags.append("memory_leak")
            if "timeout" in tpl_lower:
                tags.append("timeout")
            if "serial" in tpl_lower or "schema" in tpl_lower:
                tags.append("serialization_error")
        return list(set(tags)) or ["unknown"]

    def _list_tools(self) -> str:
        """Lista tools disponíveis para o planner."""
        return (
            "- query_logs(service, keyword): Search logs for patterns\n"
            "- query_metrics(service, metric_name): Get metric anomaly details\n"
            "- query_traces(service): Get slow trace details\n"
            "- search_similar(query): Semantic search across all data (RAG)\n"
            "- correlate_signals(service, time_window_minutes): Cross-correlate log/metric/trace\n"
            "- reconstruct_timeline(services): Build chronological event timeline\n"
            "- classify_fault_type(service): Classify probable fault category"
        )
