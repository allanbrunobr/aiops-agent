# Loop alerta → diagnóstico: aprendizados (AIOPS-108 a AIOPS-113)

Período: 11 e 12/12/2026. Modo `--no-llm`, local, com Loki e Grafana de teste. O agente roda em container. Não houve dados de produção.

## Placar

| Card | O que mediu | Resultado |
|---|---|---|
| AIOPS-108 | 3 bugs reais nas famílias que a heurística já conhecia (pool, memória, schema) | **3/3**. Prova o caminho de ponta a ponta (log real → Loki → Grafana → webhook → diagnóstico), não a cobertura. |
| AIOPS-109 | 3 bugs fora das famílias conhecidas (deadlock, retry storm, fd leak) | **0/3**. As três respostas foram previstas lendo o código. |
| AIOPS-110 | A heurística passou a cobrir deadlock, retry storm e fd leak, com os casos do 109 como treino | Testes de regressão verdes. Ainda sem medição honesta. |
| AIOPS-111 | Tentativa de medir com bugs "inéditos" | **0/1 em generalização**. O r1 e o r2 repetiram a redação dos testes do 110 e contaram como regressão. Só o r3 era inédito, e errou. |
| AIOPS-112 | Veto de backoff por fonte, Retry-After, contagem real de tentativas, ações do mitigator | Ajustes de regra, com TDD. |
| AIOPS-113 | Medição com autor isolado, que nunca leu a heurística | **1/3 no total e 0/2 nos bugs com redação inédita**. O único acerto (r2) veio da mensagem padrão do sistema operacional ("Errno 24 / Too many open files"). |

## Conclusão
A heurística `--no-llm` só reconhece o que já viu: palavras-chave que alguém pôs numa regra. Contra logs escritos por quem não conhece as regras, ela errou todos os casos de redação nova, inclusive numa família que dizia cobrir (o deadlock do r1 no 113). Quando erra, sai com confiança `low` e causa genérica. Isso é honesto, mas não diagnostica.

Ela é útil como triagem (serviço afetado e regressão de casos conhecidos), não como diagnóstico de falha nova.

## Lições de método
1. A regra "plano e previsão commitados antes do container" funcionou. Em todos os cards, a previsão lendo o código acertou o resultado da heurística. Isso confirma que a heurística é determinística e rasa.
2. Quem escreve as regras não pode escrever o teste de medição. O 111 contaminou a si mesmo, e o 113 corrigiu isso com um autor isolado, SHA-256 do material dele e grep contra os testes antes de rodar.
3. Exportar os logs brutos do Loki antes de limpar os containers. O 110 precisou reconstruir fixtures porque o 108 e o 109 não exportaram.
4. Arquivos novos em `teste-loop/` entram nos testes do repositório: consistência de docs e proibição de except silencioso. Conferir o `ruff format` antes do commit, porque o formatador do editor reformata depois.
5. Erro também é resultado. A regra de parada (menos de 2/3) foi aplicada ao placar final, sem "consertar" a heurística no meio da medição.

## Caminhos possíveis (decisão do Allan; nada aberto)
- Cobrir mais famílias na heurística, como poison message e starvation. Isso mantém o mesmo limite: só cobre o que alguém escrever.
- Testar o mesmo loop com o LLM ligado, por assinatura e sem chave paga, usando os exports do 111 e do 113 como bancada.
