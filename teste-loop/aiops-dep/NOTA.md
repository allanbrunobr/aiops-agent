# AIOPS-DEP — bump do filelock (card provisório, Dependabot)

Branch: `fix/aiops-dep-filelock` (base: main 528894f). Commit só local, sem push nem PR.

## Versões
- Antes: filelock 4.2.10 (uv.lock)
- Depois: filelock 4.3.3 (é a mais nova do cache local; versão menor, não é 5.x)
- Correção exigida: >= 4.3.0 (o alerta #51 já fica corrigido a partir da 4.2.12)

## Alertas cobertos (30, todos do filelock, em uv.lock)
Medium (5):
- #48 GHSA-jcf5-mpj4-xfg8
- #53 GHSA-cx2x-xp53-fq3w
- #56 GHSA-c7vg-7rqj-fjhq
- #65 GHSA-22wc-j8c9-7gxg
- #71 GHSA-fmp2-7mgr-gp5h

Low (25):
- #49 GHSA-gvhc-qmqx-22pq
- #50 GHSA-69rv-9gxw-r2jh
- #51 GHSA-386w-3w6q-9c53 (corrigido em 4.2.12)
- #52 GHSA-f65c-c2qh-wf3m
- #54 GHSA-qg3h-xpfc-449f
- #55 GHSA-57mc-wxv7-332q
- #57 GHSA-qhq2-c99f-cqjv
- #58 GHSA-6w8w-m5rc-xhvp
- #59 GHSA-q5j8-xrw5-8mhf
- #60 GHSA-f37p-fqrx-f498
- #61 GHSA-fff3-xpx8-wvvv
- #62 GHSA-8f2v-28m2-26xx
- #63 GHSA-jw9g-h6rh-jp8v
- #64 GHSA-8gxc-gmm5-cjc4
- #66 GHSA-h4mc-mqxc-5vrm
- #67 GHSA-hjx8-83j4-9x3q
- #68 GHSA-x3f4-g3q6-f985
- #69 GHSA-v72p-9mx4-gh3c
- #70 GHSA-vggp-mrgc-7g8j
- #72 GHSA-gqj6-5294-r46r
- #73 GHSA-7mx6-8qvh-pvc4
- #74 GHSA-jcqr-c9r9-vgjh
- #75 GHSA-6hxh-7x44-pwfg
- #76 GHSA-j77v-qg7h-37qr
- #77 GHSA-5qxg-3g64-7g62

## Diff resumido do uv.lock
- 1 pacote mudou: o bloco `[[package]] name = "filelock"`.
- `uv.lock`: 3 linhas a mais e 3 a menos (version, URL e hash do sdist, URL e hash do wheel).
- Comando: `uv lock --upgrade-package filelock --offline`. Resolveu pelo cache local do uv, sem rede.
- `uv lock --check --offline`: ok (136 pacotes resolvidos).

## O que NÃO mudou
- `pyproject.toml`: não mudou (o filelock é transitivo, vem de huggingface-hub e de torch).
- Nenhum outro pacote do lock mudou. torch e huggingface-hub ficaram nas mesmas versões.
- Código: nenhum uso direto do filelock no repo (grep sem resultado fora do uv.lock).
- Nada instalado no sistema. Não houve sync do venv.
