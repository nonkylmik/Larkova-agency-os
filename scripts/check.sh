#!/usr/bin/env bash
# Run every mandatory check that CI runs (except the security job).
#
#   ./scripts/check.sh                 # unit tests only
#   ./scripts/check.sh --integration   # also run integration tests (needs postgres & redis)
#
# Works in Git Bash on Windows, macOS and Linux.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INTEGRATION=0
[[ "${1:-}" == "--integration" ]] && INTEGRATION=1

step() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

step "Backend: install"
cd "$ROOT/apps/api"
uv sync --frozen

step "Backend: ruff lint"
uv run ruff check .

step "Backend: ruff format check"
uv run ruff format --check .

step "Backend: pytest"
if [[ $INTEGRATION -eq 1 ]]; then
  LARKOVA_INTEGRATION_TESTS=1 uv run pytest
else
  uv run pytest
fi

step "Frontend: install"
cd "$ROOT/apps/web"
npm ci --no-audit --no-fund

step "Frontend: eslint"
npm run lint

step "Frontend: typecheck"
npm run typecheck

step "Frontend: vitest"
npm test

step "Frontend: production build"
npm run build

printf '\n\033[1;32mAll checks passed.\033[0m\n'
