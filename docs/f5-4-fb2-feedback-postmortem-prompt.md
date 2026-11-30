# FB2 — Superfície do feedback humano no postmortem

## Contexto (ground-truth verificado)
O loop de feedback humano JÁ existe e funciona:
- CLI `main.py --feedback-skill X --feedback-incident Y --feedback-decision approved|rejected --reviewer Z --reason "..."` → `main.py:89 _record_feedback` → `rag/memory.py:426 record_mitigation_feedback(skill_id, incident_id, decision, reviewer, reason="") -> str` grava auditoria SQLite `mitigation_feedback` E já chama `update_skill_score(tnr_passed=approved, reflection_score=1.0/0.0)` (realimenta ranking).
- `rag/memory.py:464 get_mitigation_feedback(self, skill_id: str, limit: int = 10) -> list[dict]` retorna a trilha (mais recente primeiro); cada dict tem campos: feedback_id, skill_id, incident_id, decision, reviewer, reason, timestamp.
- Testes existentes: `tests/test_mitigation_feedback.py` (4 funcs).

**GAP:** o postmortem NÃO mostra essas decisões humanas. Objetivo: adicionar seção "Human Feedback" ao postmortem (markdown + JSON) quando houver feedback para a skill do incidente.

## Assinaturas reais (CONFIRME file:line antes de editar)
- `application/use_cases/postmortem.py:269 render_postmortem_markdown(result, incident, *, now, tracker_url=None, tracker_issue_key=None) -> str`
- `application/use_cases/postmortem.py:145 serialize_result(result, incident) -> dict`
- `interfaces/cli/postmortem.py:27 step_postmortem(result, incident, output_dir="output", output_format="markdown", tracker_url=None, tracker_issue_key=None)` — NÃO recebe DB; só `result`+`incident`.
- `blueprint/adapters/pipeline_nodes.py:453 skill_id = getattr(skill, "skill_id", "default")`; nó de memória/skill tem `memory_db` (IncidentMemoryDB) + `update_skill_score`/`get_skill` (:481-482); `summary["skill"] = skill_id` (:530).
- Snapshot protegido: `tests/snapshots/postmortem_structure.txt` (protege cada caractere do template DEFAULT).
- Porta: `application/ports/incident_memory.py` (IncidentMemoryDB protocol).

## Design (backward-compatible — PRIORIDADE)
1. O feedback deve fluir via `result` (dict). No nó do blueprint que tem `memory_db` + `skill_id` (pipeline_nodes.py, região memória/skill ~453-530), popular `result["human_feedback"] = memory_db.get_mitigation_feedback(skill_id, limit=10)` (lista; vazia se nenhum). Respeite a porta/protocolo — se `get_mitigation_feedback` não estiver na porta `application/ports/incident_memory.py`, adicione-o lá (assinatura igual) para o nó depender da porta, não do concreto.
2. `render_postmortem_markdown`: se `result.get("human_feedback")` for lista NÃO-vazia, renderizar seção `## Human Feedback` (posicione após "## Mitigation Proposed" / antes de "## Action Items" — escolha coerente e documente). Formato por entrada: `- **{decision}** por {reviewer} em {timestamp}: {reason ou "(sem justificativa)"} (incidente {incident_id})`. Cabeçalho curto explicando que são decisões humanas registradas via CLI `--feedback-*`.
3. `serialize_result`: se `result.get("human_feedback")` não-vazio, incluir campo `"human_feedback": <lista>` no dict JSON.
4. **BACKWARD COMPAT (crítico):** quando `human_feedback` ausente/vazio → NENHUMA seção nova, NENHUM campo novo → `tests/snapshots/postmortem_structure.txt` INALTERADO e os 2206 unit tests passam SEM mudança. NÃO regenere o snapshot default. Se precisar de snapshot para o caminho COM feedback, crie um NOVO arquivo de snapshot separado (ex: postmortem_with_feedback.txt) + teste próprio.

## Testes (novos)
- `tests/test_postmortem_human_feedback.py`: (a) render COM feedback → seção "## Human Feedback" presente + decisions/reviewer/reason corretos; (b) render SEM feedback (default) → seção AUSENTE + snapshot default intacto; (c) serialize_result COM feedback → campo human_feedback; (d) SEM → campo ausente. Use tmp_path se gravar; NADA em output/ do repo.
- Se tocar pipeline_nodes.py: teste que o nó popula result["human_feedback"] a partir do DB (mock/stub da porta).

## REGRAS
- ZERO mudança de comportamento dos fluxos existentes (2206 unit + 17 snapshot verdes SEM alteração).
- mypy TOTAL Success (produção+tests+scripts, tudo strict). ruff check + format clean.
- Sem deps novas. TNR simulado, nada infra real. Confirme file:line. Não use M1/ci-local.sh unit.
- Não sobrescreva a estrutura do feature_list.json (mantenha o array; só setar passes).
- Se `get_mitigation_feedback` já está na porta, não duplique.

## VERIFICAÇÃO LOCAL M5 (tudo verde antes de commit)
- `.venv/bin/python -m pytest tests -m unit -q -p no:cacheprovider` (2206+ verdes)
- `.venv/bin/python -m pytest tests -m snapshot -q -p no:cacheprovider` (17 verdes, default intacto)
- `.venv/bin/python -m pytest tests/ -m "not real_rag" -q -p no:cacheprovider` (comando job Rust, ~2538 verdes)
- `.venv/bin/mypy domain application core pipeline safety agents tools data interfaces` (Success)
- `.venv/bin/mypy tests scripts` (Success)
- `.venv/bin/ruff check . && .venv/bin/ruff format --check .`

Ao terminar: commit mensagem incluindo 'FB2' (ex: "feat(postmortem): FB2 seção Human Feedback via get_mitigation_feedback"). Setar feature_list.json[0].passes=true (python json). Reportar resumo + números da verificação.