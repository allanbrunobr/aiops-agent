# Higiene mypy em tests/ + scripts/ (zerar dívida fora do gate de produção)

Worker Claude: implemente no repo `/Users/allanbrunom5/Projetos/pessoais/aiops-agent` (branch main). Leia PRIMEIRO `claude-progress.txt`, `pyproject.toml` ([tool.mypy]), e `git log --oneline -6`.

## Contexto
A produção está fully strict (gate `domain application core pipeline safety agents tools data interfaces` = 136 arquivos, Success; AIOPS-99 done, HEAD d1196f5). Resta dívida mypy em **tests/ (358 erros, 73 arquivos)** e **scripts/ (2 erros)**. O pi-lens reporta blockers a cada edit nesses arquivos (ex: `tests/test_llm_model_config.py:142,191` e `tests/test_v1_cache_summary.py:73,105` — `.read_text()` em `Optional[Path]`). Zere esses erros SEM mudar comportamento.

## Distribuição (verifique com `.venv/bin/mypy tests` / `.venv/bin/mypy scripts`)
- tests: arg-type 153, attr-defined 78, union-attr 70, index 12, var-annotated 10, method-assign 7, misc 6, list-item 5, call-arg 5, operator 4, return-value 3, outros.
- scripts/backtest_continuous.py:210,214 — assignment float→int.

## Regras INVIOLÁVEIS
- **ZERO mudança de comportamento.** Só anotações de tipo, guards `None` (`assert x is not None` antes de uso), `typing.Callable`/`Optional`/`cast`, `TYPE_CHECKING`, construir o objeto real esperado (ex: `SafetyConfig(...)` em vez de `dict` quando o teste passa dict onde se espera dataclass — sem mudar o que o teste verifica). A suíte deve continuar **idêntica em resultado** (2169 passed antes; não pode cair).
- Para `.read_text()`/`.read_bytes()` em `Optional[Path]`: adicione `assert path is not None` (ou guard equivalente) antes — NÃO use `# type: ignore`.
- Para mocks/atributos dinâmicos (`attr-defined`): use `cast` ou anotação adequada; se um `# type: ignore[code]` específico for inevitável, justifique em comentário e conte no relatório. **Não** use `Any` indiscriminado nem ignore genérico.
- **Não** regen snapshots. Se algum snapshot mudar, PARE e reporte (indica mudança de comportamento proibida).
- Sem deps novas. Nada gravar em `output/` (use tmp_path). Confirme `file:line` antes de editar.

## Batches (commits incrementais por grupo coerente de arquivos; pode parar e reportar progresso)
- **HY1** — auth/notifications/a2a: `tests/test_notifications.py`, `tests/test_jwks_endpoint.py`, `tests/test_oauth_client_auth.py`, `tests/test_a2a_simulation.py` (~70 erros).
- **HY2** — RAG/skills/reranker: `tests/test_reranker_integration.py`, `tests/test_reranker.py`, `tests/test_rag_deep_integration.py`, `tests/test_cot_retriever.py`, `tests/test_federated_skill_invocation.py`, `tests/test_skill_score_learning.py`, `tests/test_v1_memory_skills.py` (~87 erros).
- **HY3** — core/engine/safety/databricks: `tests/test_core.py`, `tests/test_engine.py`, `tests/test_safety.py`, `tests/test_tnr_simulation.py`, `tests/test_scenario_agnostic.py`, `tests/test_cli_safety_decision.py`, `tests/test_databricks_parameterized.py`, `tests/test_databricks_connector.py`, `tests/test_databricks_live_queries.py` (~88 erros).
- **HY4** — restante dos tests (~50 arquivos, incl. os blockers recorrentes `tests/test_llm_model_config.py`, `tests/test_v1_cache_summary.py`, `tests/test_output_dir.py`, `tests/test_search_incidents.py`, `tests/rust/*`, `tests/webhook_ingest/*`) + `scripts/backtest_continuous.py` (2 erros). Pode subdividir em HY4a/HY4b se grande.

Faça UM batch por sessão. Ao terminar um batch, commit e reporte; o coordenador despacha o próximo.

## Verificação LOCAL M5 (obrigatória antes de CADA commit)
- `.venv/bin/python -m pytest tests -m unit -q` → **2169 passed** (ou mais), 0 failed.
- `.venv/bin/python -m pytest tests -m snapshot -q` → 17 passed, snapshots INALTERADOS.
- `.venv/bin/mypy <arquivos do batch>` → Success (ou redução clara; reporte contagem restante).
- `.venv/bin/ruff check .` → All checks passed.
- NÃO use `scripts/ci-local.sh unit` nem M1.

Ao terminar o batch: commit com mensagem incluindo `higiene mypy tests` + o batch (ex: `chore(higiene): mypy limpo em tests auth/notifications/a2a (HY1)`). Setar `feature_list.json` entrada do batch `.passes=true` SOMENTE quando os arquivos do batch estiverem mypy-Success E unit/snapshot verdes. Reporte: erros corrigidos, ignores específicos usados (se houver), contagem mypy tests restante.