# AIOPS-114 — riscos residuais (entram no RESULTADO.md)

Escrito antes de qualquer chamada LLM. O RESULTADO.md vai copiar esta seção.

## R1. Até 1 chamada cobrada fora da assinatura (revisão P2-5)
O `PiLLMClient` só pode reagir ao que o pi devolve, e a cobrança só aparece
DEPOIS da chamada:
- erro "billing" da extensão claude-code;
- `usage.cost.total > 0`;
- provider, modelo ou `responseModel` diferente.

A chamada que revela a cobrança já foi feita. O que está garantido:
- parada dura imediata (`PiHardStop`);
- marcador STOP no ledger: nenhuma chamada seguinte, nem em outro processo;
- o processo sai com código 2.

Pior caso: **1 chamada** cobrada. Pelo preço de lista do sonnet-4-6 e pelo
tamanho dos prompts do orchestrator (~5k tokens de entrada, até 2k de saída),
isso fica em torno de US$ 0,05.

Mitigação que já existe antes da chamada:
- a extensão claude-code se recusa a usar créditos extras (`isUsingOverage`),
  a não ser que `PI_CLAUDE_CODE_ALLOW_USAGE_CREDITS` esteja ligado;
- essa variável nunca chega ao processo filho, porque o ambiente dele é uma
  lista de permissão.

## R2. Teto em US$ é estimado
O teto confere `gasto + estimativa da próxima chamada`. A estimativa é o maior
custo já visto, com mínimo de US$ 0,05. Uma chamada muito maior que as
anteriores pode passar um pouco do teto, mas só por essa única chamada. Os
valores em US$ são equivalentes a preço de lista: na assinatura, o débito real
é 0.
