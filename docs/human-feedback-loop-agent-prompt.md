# Prompt — Loop de feedback humano nas mitigações (FB1)

Repo: /Users/allanbrunom5/Projetos/pessoais/aiops-agent (branch main).
Baseline: origin/main HEAD atual. unit 2195 passed/7 skip, snapshot 17 passed/1 skip, ruff clean. mypy TOTAL strict: produção (domain application core pipeline safety agents tools data interfaces) Success 121 files E tests/scripts Success 216 files. Todo código novo E testes novos mypy-Success.

## Ideia / gap real (grounded)
Hoje o `utility_score` de uma skill só se move via reflexão do LLM / TNR:
- `IncidentMemoryDB.update_skill_score(skill_id, tnr_passed: bool, reflection_score: float)` (rag/memory.py:372) — EMA α=0.3: `new_score = 0.3*reflection_score + 0.7*utility_score`; incrementa `total_uses` e `success_count` (se tnr_passed).
- No modo `--no-llm` a reflexão é placeholder (score 0.5) → score não se move (sem sinal real).
- `skill_router.route(tags, services)` (agents/skill_router.py:90) escolhe a skill de maior `utility_score` ≥ SCORE_THRESHOLD 0.3; `find_best_skill` ORDER BY utility_score DESC (rag/memory.py:354).
- Já existe `approve_skill_proposal(proposal_id, reviewer)` (rag/memory.py:458) — aprovação humana de REESCRITA de skill (S8, guarda prompt-injection). Mas NÃO há captura da decisão humana sobre a MITIGAÇÃO proposta para um incidente.
- Quando a mitigação requer humano, o estado terminal é AWAITING_APPROVAL + exit 3 (B5, domain/terminal_state.py).

GAP: a decisão humana real (aprovou/rejeitou a mitigação proposta) é um sinal forte que NÃO é capturado nem realimenta o ranking. FB1 fecha esse loop: proposta → exit 3 AWAITING_APPROVAL → humano decide → registra feedback → utility_score aprende → ranking de mitigações melhora. É o diferencial AIOps de maior crescimento.

## Tarefa FB1 — Loop de feedback humano (UMA tarefa coesa)
1. Persistência + API (rag/memory.py + application/ports/incident_memory.py):
   - Nova tabela `mitigation_feedback` (feedback_id TEXT PK, skill_id TEXT NOT NULL, incident_id TEXT NOT NULL, decision TEXT NOT NULL CHECK approved|rejected, reviewer TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', timestamp TEXT NOT NULL, FK skill_id→diagnostic_skills). DDL no mesmo estilo dos existentes (_DDL_*). Índice por (skill_id, timestamp DESC).
   - Novo método `record_mitigation_feedback(self, skill_id: str, incident_id: str, decision: str, reviewer: str, reason: str = "") -> str`: valida decision ∈ {approved, rejected} (senão ValueError); grava a linha de feedback (audit trail); realimenta o score reusando `update_skill_score(skill_id, tnr_passed=(decision=="approved"), reflection_score=(1.0 if approved else 0.0))`. Retorna feedback_id. Skill inexistente → no-op gracioso (como update_skill_score).
   - Adicionar a assinatura ao Protocol `IncidentMemory` (application/ports/incident_memory.py).
   - (Opcional) `get_mitigation_feedback(skill_id, limit=10) -> list[dict]` p/ auditoria.
2. CLI operador (interfaces/cli/args.py + main.py): flags `--feedback-skill <id> --feedback-incident <id> --feedback-decision approved|rejected [--reviewer <nome>] [--reason <txt>]`. Quando presentes, main chama record_mitigation_feedback, imprime confirmação (skill, decisão, novo score), exit 0. Não interfere nos fluxos normais (sem essas flags, comportamento idêntico). reviewer default ex. "operator".
3. Ranking: o efeito é automático via utility_score (skill_router/find_best_skill já ordenam por ele). NÃO mudar o algoritmo de routing — só o sinal que alimenta o score.
4. Testes (TDD, teste falha antes do fix) tests/test_mitigation_feedback.py:
   - approved sobe utility_score; rejected abaixa (EMA α=0.3 verificável).
   - Após rejeição repetida, route/find_best_skill passa a preferir outra skill (ranking aprende).
   - Feedback persistido (linha de auditoria recuperável).
   - No modo --no-llm o feedback humano AINDA move o score (sinal real, diferente do placeholder 0.5).
   - decision inválida → ValueError; skill inexistente → no-op.
   - CLI: flags produzem o registro + exit 0 (tmp_path p/ DB).
5. docs/human-feedback-loop.md: descreve o loop (proposta→AWAITING_APPROVAL/exit3→decisão humana→record_mitigation_feedback→score→ranking), o schema, as flags CLI, e que é sinal real (não LLM). Nota honesta: feedback humano é ground-truth de utilidade; não substitui TNR medido.

## REGRAS
ZERO mudança de comportamento dos fluxos existentes (2195 unit + 17 snapshot idênticos). Não regen snapshots. Sem deps novas. Nada gravar em output/ (tmp_path). mypy-Success em tudo que tocar (sem Any/ignore genérico; guards None). TNR simulado nunca infra real. Confirme file:line antes de editar. NÃO sobrescreva a estrutura do feature_list (mantenha a entrada FB1; só mude .passes). Não toque B5/ST1/EG1/AL1.

## VERIFICAÇÃO LOCAL M5 (obrigatória, tudo verde antes de commit)
- .venv/bin/python -m pytest tests -m unit -q → ≥2195 passed, 0 failed
- .venv/bin/python -m pytest tests -m snapshot -q → 17 passed, inalterados
- .venv/bin/mypy domain application core pipeline safety agents tools data interfaces → Success
- .venv/bin/mypy tests scripts → Success
- .venv/bin/ruff check . → All checks passed
- NÃO use scripts/ci-local.sh unit nem M1.

Ao terminar: commit 'feat(aprendizado): FB1 loop de feedback humano nas mitigações'. Setar feature_list.json[0].passes=true via python json SOMENTE quando unit+snapshot+mypy total+ruff verdes. Reporte resumo + números da verificação + ignores específicos (se houver).