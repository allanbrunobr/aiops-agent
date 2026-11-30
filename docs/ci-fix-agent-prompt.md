# CI-fix agent prompt — deixar o badge de CI verde

Repo: /Users/allanbrunom5/Projetos/pessoais/aiops-agent (branch main). Um worker Claude. O CI público (.github/workflows/ci.yml) está VERMELHO desde ~27/11. Três jobs falham, todos reproduzidos localmente. Corrija os TRÊS e verifique com os MESMOS comandos que o CI usa.

BASELINE: origin/main 1cdbdbc. unit 2206 passed/7 skip, snapshot 17 passed, mypy total strict (produção 121 + tests/scripts 218 Success), ruff CHECK clean. NÃO regredir nada disso.

## Tarefa FMT — formatação (job "Lint & Type Check", step "Ruff format")
O CI roda `ruff format --check .` (NÃO `ruff check`). 10 arquivos estão fora do formato:
application/use_cases/postmortem.py, interfaces/cli/data_sources.py, tests/test_edge_auth_negatives.py, tests/test_knowledge_admin_mounted.py, tests/test_oauth_mcp.py, tests/test_orchestrator_termination.py, tests/test_rust_boundary_thresholds.py (+3).
- Rode `.venv/bin/ruff format .` para formatar.
- Remova o comentário leftover `# PROBE_MARKER_12345` em tests/test_orchestrator_termination.py:206 (debug probe antigo, não faz nada).
- Verifique: `.venv/bin/ruff format --check .` → "448 files already formatted" (0 would be reformatted) E `.venv/bin/ruff check .` → All checks passed.

## Tarefa TEST — expectativa pré-B5 (job "Integration & Snapshot Tests")
`tests/test_scenario_agnostic.py::TestAllScenariosCompleteSuccessfully::test_pipeline_succeeds[payment-pool-exhaustion]` falha: exige `result.get("success") is True`, mas o B5 (estado terminal honesto, commit c8ddef4) retorna `terminal_state=AWAITING_APPROVAL, success=False` quando a mitigação é bloqueada (blast radius 4 services > max 3) ou requer aprovação humana. ISSO É CORRETO — a pipeline rodou certo; o incidente só precisa de aprovação.
- Atualize o teste para refletir o contrato B5 SEM enfraquecê-lo: a pipeline deve COMPLETAR com um terminal_state válido; `success is True` SÓ quando `terminal_state == "RESOLVED"`; quando `AWAITING_APPROVAL`, `success is False` é o desfecho honesto esperado (NÃO falha). Asserte a CONSISTÊNCIA: `result["success"] == (result["terminal_state"] == "RESOLVED")` e `terminal_state in {RESOLVED, AWAITING_APPROVAL, FAILED, ...estados válidos}` e que os stages (detection/diagnosis/mitigation/safety_validation/verification) estão presentes. NÃO simplesmente trocar `is True` por `is not None` (isso esvazia o teste). Preserve a intenção: "a pipeline processa o cenário corretamente até um estado terminal coerente".
- Leia domain/incident_state.py + docs/exit-codes.md para os estados/exit codes válidos.
- Verifique: `.venv/bin/python -m pytest tests/test_scenario_agnostic.py -q` → todos os cenários passam.

## Tarefa CLIPPY — warnings Rust (job "Rust Build & PyO3 Extension", step "Rust lint (clippy, warnings are errors)")
`cargo clippy --all-targets` gera 2 warnings (viram erro com -D warnings no CI):
- "the variable `cur_depth` is used as a loop counter"
- "the variable `current_depth` is used as a loop counter"
- Localize no rust/src/ (grep cur_depth/current_depth). Refatore o loop manual para iterador (ex.: `for (depth, item) in iter.enumerate()` ou `for item in &collection`) eliminando o contador manual, SEM mudar a lógica/resultado.
- Verifique: `cd rust && cargo clippy --all-targets -- -D warnings` → sem warnings/errors. E `cargo test` → 56 passed (não regredir). E `cargo fmt --check` → limpo.

## REGRAS
- ZERO mudança de comportamento funcional. FMT é cosmético; TEST corrige expectativa desatualizada (não enfraquecer); CLIPPY refatora loop sem mudar resultado.
- mypy total deve continuar Success (produção + tests scripts). unit 2206 + snapshot 17 inalterados (exceto o test_scenario_agnostic que agora passa).
- Sem deps novas. Nada gravar em output/ (tmp_path). Confirme file:line antes de editar. NÃO sobrescreva a estrutura do feature_list (mantenha a entrada CI; só mude .passes).

## VERIFICAÇÃO LOCAL M5 — os MESMOS gates do CI (tudo verde antes de commit)
- .venv/bin/ruff format --check . → 0 would be reformatted
- .venv/bin/ruff check . → All checks passed
- .venv/bin/python -m pytest tests -m unit -q → ≥2206 passed, 0 failed
- .venv/bin/python -m pytest tests -m "integration or snapshot" -q → verde (inclui test_scenario_agnostic)
- .venv/bin/mypy domain application core pipeline safety agents tools data interfaces → Success
- .venv/bin/mypy tests scripts → Success
- cd rust && cargo clippy --all-targets -- -D warnings → limpo; cargo test → 56 passed; cargo fmt --check → limpo
- NÃO use scripts/ci-local.sh unit nem M1.

Ao terminar: commit 'fix(ci): ruff format + test_scenario_agnostic pós-B5 + clippy loop counters'. Setar feature_list.json[0].passes=true via python json SOMENTE quando TODOS os gates acima verdes. Reporte: arquivos formatados, mudança no teste, loops Rust corrigidos, números da verificação.