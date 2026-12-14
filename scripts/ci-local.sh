#!/usr/bin/env bash
# Run a locked GitHub test job locally with its own disposable environment.
set -euo pipefail
cd "$(dirname "$0")/.."
job=${1:-all}
if [[ $job == all ]]; then
  for j in lint unit integration real-rag rust; do "$0" "$j"; done
  exit
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export UV_PROJECT_ENVIRONMENT="$tmp/venv"
export PATH="$UV_PROJECT_ENVIRONMENT/bin:$PATH"
sync() { uv sync --frozen --no-install-project "$@"; }
case "$job" in
  lint)
    sync --only-group dev
    ruff check . && ruff format --check .
    mypy domain application core pipeline safety data agents tools rag auth interfaces/http interfaces/mcp interfaces/cli validation app interfaces/demo ;;
  unit)
    sync --only-group unit
    pytest tests/ -m unit --ignore=tests/rust --cov --cov-report=term-missing ;;
  integration)
    sync --group test
    pytest tests/ -m '(integration or snapshot) and not real_rag' --cov ;;
  real-rag)
    sync --group test
    pytest tests/ -m real_rag ;;
  rust)
    sync --group test --group build
    cargo fmt --manifest-path rust/Cargo.toml --check
    cargo clippy --locked --manifest-path rust/Cargo.toml --all-targets -- -D warnings
    cargo test --locked --manifest-path rust/Cargo.toml
    maturin build --locked --manifest-path rust/Cargo.toml --release -o "$tmp/dist"
    uv pip install --python "$UV_PROJECT_ENVIRONMENT/bin/python" --no-deps "$tmp"/dist/*.whl
    python -c 'import _aiops_rust'
    python -m pytest tests/ -m 'not real_rag' --cov --cov-fail-under=80 ;;
  *) echo "usage: $0 [lint|unit|integration|real-rag|rust|all]" >&2; exit 2 ;;
esac
