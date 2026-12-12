# AIOPS-113 — formatação mecânica dos arquivos do autor

Decisão do supervisor: só ruff format + ruff check --fix --select I001 nos 2 .py. PLANO.md intocado.
Original preservado em 316a457 (este repo) e em aiops-113-autor@07b63f5.

## SHA-256 original (316a457)

```
f69bebf120cc61d2a2ba0df55f67596ec31018e4f558f3ce5a5d88f06e358d08  PLANO.md
20c9d3dd65ab68c292e633bf2581cde913ccaacdde0e0065b1d2cf37cb49680f  toy_service.py
a80edcc55a1590bc5703158cd45a1ef7442c7e8ed3d53ca53558810c38a5c7e1  test_toy_service.py
```

## SHA-256 depois da formatação

```
f69bebf120cc61d2a2ba0df55f67596ec31018e4f558f3ce5a5d88f06e358d08  PLANO.md
0cb043db8c84d058d6e9e813bbe5c686f08e7f758ebcc02f9e872286c427ff2e  toy_service.py
ac01d19529a3a9c9ff86dad0c5eb5f93d745ec0f9cd898a51485a3c428f23087  test_toy_service.py
```

## Comandos

```
uvx --offline ruff format teste-loop/aiops-113/autor/toy_service.py teste-loop/aiops-113/autor/test_toy_service.py
uvx --offline ruff check --fix --select I001 teste-loop/aiops-113/autor/toy_service.py teste-loop/aiops-113/autor/test_toy_service.py
uvx --offline ruff format --check teste-loop/aiops-113/autor/*.py   # 2 files already formatted
uvx --offline ruff check teste-loop/aiops-113/autor/*.py            # All checks passed!
python3 -I ast_equiv.py                     # script abaixo, Python 3.15.2
```

## Saída da prova

```
toy_service.py: full_ast_identical=True import_set_identical=True import_order_identical=True rest_ast_identical=True imports=13
test_toy_service.py: full_ast_identical=True import_set_identical=True import_order_identical=True rest_ast_identical=True imports=12
RESULT: EQUIVALENT
rc=0
```

Observação: o I001 só removeu a linha em branco entre `import pytest` e `import toy_service as ts`. A ordem não mudou, então o AST completo é idêntico nos 2 arquivos, inclusive a ordem dos imports.

## Script da prova (ast_equiv.py)

```python
"""AIOPS-113: prove ruff formatting of author files is AST-equivalent."""

import ast
import subprocess
import sys

BASE = "316a457"
D = "teste-loop/aiops-113/autor"


def tree(src: str) -> ast.Module:
    return ast.parse(src)


def split_imports(mod: ast.Module):
    imps, rest = [], []
    for node in mod.body:
        (imps if isinstance(node, (ast.Import, ast.ImportFrom)) else rest).append(node)
    return imps, rest


rc = 0
for name in ("toy_service.py", "test_toy_service.py"):
    orig = subprocess.run(
        ["git", "show", f"{BASE}:{D}/{name}"], capture_output=True, text=True, check=True
    ).stdout
    with open(f"{D}/{name}", encoding="utf-8") as fh:
        new = fh.read()
    a, b = tree(orig), tree(new)
    full = ast.dump(a) == ast.dump(b)
    ia, ra = split_imports(a)
    ib, rb = split_imports(b)
    set_eq = sorted(ast.dump(n) for n in ia) == sorted(ast.dump(n) for n in ib)
    order_eq = [ast.dump(n) for n in ia] == [ast.dump(n) for n in ib]
    rest_eq = ast.dump(ast.Module(body=ra, type_ignores=[])) == ast.dump(
        ast.Module(body=rb, type_ignores=[])
    )
    print(
        f"{name}: full_ast_identical={full} import_set_identical={set_eq} "
        f"import_order_identical={order_eq} rest_ast_identical={rest_eq} "
        f"imports={len(ia)}"
    )
    if not (set_eq and rest_eq):
        rc = 1
print("RESULT:", "EQUIVALENT" if rc == 0 else "DIFFERENT")
sys.exit(rc)
```

## Desvio registrado

- pi-lens acusa em toy_service.py (L514 no original) `RUNNERS[bug](log, stop)`: "Cannot call function of unknown type". É um aviso de tipo estático, não um erro de execução. Não foi corrigido (arquivo do autor). O supervisor decidiu que não bloqueia.
