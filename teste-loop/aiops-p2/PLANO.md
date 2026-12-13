# AIOPS-P2 — PLANO (acompanhamento dos 10 P2 do AIOPS-101)

Card provisório "AIOPS-P2 acompanhamento 101". Branch `fix/aiops-p2-acompanhamento-101`, base `eb05a0f`.
Fluxo: para cada item, um commit com o teste falhando e outro com o fix. Testes unit, sem rede, sem LLM
(cliente mockado), com casos negativos de texto legítimo. Os testes do 101 e do 108 a 113 não mudam.

1. **Slack de predição (`interfaces/http/app.py:341`).** O envio sai do handler e vai para
   `SlackNotifier.post_prediction_event`: `unfurl_links=False`, `unfurl_media=False`, `text` com
   `_escape_slack` e blocos com `_fit_blocks` (mrkdwn escapado e `verbatim`). As cores e o dry-run continuam.
   Teste: `tests/test_p2_slack_prediction_event.py` (sinal `<!channel>` e link no dado saem escapados; sinal
   comum sai igual). Fora: retry no evento de predição.
2. **Painel da CLI (`interfaces/cli/display.py:275-277`).** `root_cause`, `confidence` e `evidence` passam por
   `rich.markup.escape`. Teste: `tests/test_p2_cli_display_escape.py` (`[link=...]`/`[bold]` aparecem literais;
   texto comum igual). Fora: os outros painéis, que mostram texto nosso.
3. **Falsos positivos do sanitizer (`pipeline/telemetry_sanitizer.py:83-84`).** "you are now" não vale quando
   seguido de connected/disconnected/logged/signed/subscribed. "rules" só conta com previous/prior/above/
   earlier/your/system/my/these/the/any logo antes ("all" sozinho não). Teste: `tests/test_p2_sanitizer_false_positives.py` (psql "You are now connected to
   database", "override applied to all alerting rules" e afins como negativos; as injeções do 101 seguem
   positivas). Fora: novos padrões de injeção.
4. **`isdigit` (`agents/mitigator.py:178`).** `_strict_int` aceita só `isascii() and isdecimal()`. "³" e "٣"
   vão para `invalid_replicas` sem exceção. Teste: `tests/test_p2_mitigator_hardening.py`.
5. **Teto de réplicas (`agents/mitigator.py:306`).** Fica documentado em teste, sem mudar o comando: o teste
   do 101 já fixa `(50, 52)` e a ordem pede que as ações antigas não mudem. O teto da entrada é `MAX_REPLICAS`
   e o teto do comando é `MAX_REPLICAS + 2`; comentário no código. Teste: no mesmo arquivo do item 4.
   Fora: limitar o `scale_up` (exige mudar o teste do 101; decisão do supervisor).
6. **`fault_family` do LLM (`agents/mitigator.py:211`).** O mitigator não sabe a origem do dict, então a
   chave é descartada onde o JSON do LLM entra: `DiagnosisAgent._parse_diagnosis` e
   `AgentOrchestrator._synthesize_diagnosis` (helper `drop_llm_fault_family` no mitigator). A heurística
   (incluindo o fallback do orquestrador) mantém a chave. Teste: no arquivo do item 4 (LLM com
   `fault_family="connection_pool"` e causa de CPU não vira rollback de pool). Fora: mudar a heurística.
7. **Largura zero (`core/untrusted.py:35`).** `neutralize_untrusted` remove os caracteres Cf (U+200B,
   U+200D, U+FEFF, U+00AD, U+2060…) antes de trocar o "<". Teste: `tests/test_p2_untrusted_zero_width.py`
   (`<\u200b/untrusted_data>`, `<\ufeffDIAGNOSIS>`; texto com acento igual). Fora: homoglifos.
8. **Lições no skill evolver (`agents/skill_evolver.py:100-113`).** As lições vão em
   `wrap_untrusted(..., "reflection_lessons")` e a chamada leva `system=with_untrusted_rule(None)`. Teste:
   `tests/test_p2_skill_evolver_untrusted.py` (cliente mockado; marcador forjado neutralizado; sem lições, o
   texto padrão continua). Fora: revisar o prompt devolvido (já é proposta pendente).
9. **Jira cosmético (`tools/jira_tracker.py:185-186`, `interfaces/cli/trackers.py:88`).** O summary é texto
   puro no Jira: sai sem barras, com quebras dobradas, esquema de URL desarmado e teto de 255. Na
   description, "- " no início da linha deixa de ser escapado (lista volta); "-" sem espaço segue escapado;
   cada evidência vira uma linha só. Teste: `tests/test_p2_jira_cosmetic.py`. Fora: ADF/API v3.
10. **Asserções afrouxadas no 101.** `eddfac6`: `text.count("D") <= MAX_FIELD_CHARS` virou "nenhuma sequência
    de MAX_FIELD_CHARS+1 D" porque o próprio template do rascunho tem letras "D" (DRAFT etc.) e a contagem
    total passava do teto mesmo com o campo truncado. `cc46512`: `"!https://" not in out` virou "não aparece
    sem a barra antes" porque o fix escapa com barra (`\!https://`) em vez de remover o texto; a substring
    continua presente, mas inerte. As duas mudanças mantêm a intenção do teste. Só registro, sem código.

Fora do card: heurística de diagnóstico para bugs novos, push e PR.
