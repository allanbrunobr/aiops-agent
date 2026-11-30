# Loop de feedback humano nas mitigações (FB1)

Fecha o ciclo entre a mitigação proposta pelo agente e a decisão do operador.
Antes do FB1, o `utility_score` de uma skill só se movia por reflexão do LLM
ou por TNR; no modo `--no-llm` a reflexão é placeholder (0.5) e o score
ficava parado. A decisão humana real não era capturada.

## O loop

```
proposta de mitigação
   → pipeline termina em AWAITING_APPROVAL (exit 3, ver docs/exit-codes.md)
   → humano revisa e decide: approved | rejected
   → python main.py --feedback-skill ... --feedback-decision ...
   → IncidentMemoryDB.record_mitigation_feedback
        ├─ grava linha de auditoria em mitigation_feedback
        └─ update_skill_score(skill_id,
                              tnr_passed=(decision == "approved"),
                              reflection_score=1.0 | 0.0)   # EMA α=0.3
   → utility_score da skill muda
   → SkillRouter.route / find_best_skill (ORDER BY utility_score DESC)
     passam a preferir as skills que o humano aprova
```

O algoritmo de roteamento não muda: só o sinal que alimenta o score.
Aprovar: `novo = 0.3·1.0 + 0.7·atual`. Rejeitar: `novo = 0.3·0.0 + 0.7·atual`.
Skills com score abaixo de `SkillRouter.SCORE_THRESHOLD` (0.3) deixam de ser
escolhidas; o roteador cai em `DEFAULT_SKILL`.

## Schema

```sql
CREATE TABLE mitigation_feedback (
    feedback_id TEXT PRIMARY KEY,
    skill_id    TEXT NOT NULL,          -- FK diagnostic_skills(skill_id)
    incident_id TEXT NOT NULL,
    decision    TEXT NOT NULL CHECK (decision IN ('approved','rejected')),
    reviewer    TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    timestamp   TEXT NOT NULL           -- ISO 8601 UTC
);
CREATE INDEX idx_feedback_skill ON mitigation_feedback (skill_id, timestamp DESC);
```

API (`rag/memory.py`, porta `application/ports/incident_memory.py`):

- `record_mitigation_feedback(skill_id, incident_id, decision, reviewer, reason="") -> str`
  devolve o `feedback_id`. `decision` fora de `approved|rejected` lança
  `ValueError` (nada é gravado). Skill inexistente é no-op e devolve `""`.
- `get_mitigation_feedback(skill_id, limit=10) -> list[dict]`: trilha de
  auditoria, mais recente primeiro.

## CLI

```
python main.py --feedback-skill seed-connection-pool \
               --feedback-incident INC-123 \
               --feedback-decision rejected \
               [--reviewer ana] [--reason "ação arriscada"]
```

- As três flags `--feedback-*` valem juntas; faltando uma, o parser sai com
  código 1.
- `--reviewer` tem default `operator`; `--reason` é opcional.
- O modo não roda o pipeline. Imprime skill, incidente, decisão, revisor e o
  novo score. Exit 0 se registrou; exit 1 se a skill não existe.
- Sem essas flags o comportamento da CLI é idêntico ao anterior.

## Nota honesta

O feedback humano é ground-truth de **utilidade percebida**: o operador disse
que a mitigação serve ou não. Ele **não substitui o TNR medido**, que mede se a
mitigação melhora a saúde do sistema. Os dois sinais entram no mesmo EMA
(α=0.3), então um aprova/rejeita isolado desloca o score, mas não o fixa:
várias decisões na mesma direção são necessárias para virar o ranking. O
feedback também não valida o `reason`; ele fica só como registro de auditoria.
