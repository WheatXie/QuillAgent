#!/usr/bin/env bash
# 统一的代码门禁。提交前跑这个脚本，它替代 AGENTS.md 里所有口头约定。
#
#   ./scripts/check.sh          # 全部检查
#   ./scripts/check.sh fix      # 能自动修的先修一遍，再检查
#
# 每一关都对应一条机器可判定的规则，关掉任何一关都必须有 ADR 说明原因。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/backend/.venv/bin"
MODE="${1:-check}"

step() { printf '\n\033[1m%s\033[0m\n' "== $1"; }
fail() { printf '\033[31m失败：%s\033[0m\n' "$1" >&2; }

if [ ! -x "$PY/ruff" ] || [ ! -x "$PY/pyright" ]; then
  fail "后端虚拟环境缺 ruff / pyright，先跑 cd backend && uv sync"
  exit 1
fi

if [ "$MODE" = "fix" ]; then
  step "Python 自动修复"
  "$PY/ruff" check --fix "$ROOT"
fi

step "文档路径死链检查（check-docs.py）"
"$PY/python" "$ROOT/scripts/check-docs.py"

step "Python 静态检查（ruff check）"
"$PY/ruff" check "$ROOT"

step "Python 格式（ruff format --check）"
if [ "$MODE" = "fix" ]; then
  "$PY/ruff" format "$ROOT"
else
  "$PY/ruff" format --check "$ROOT"
fi

step "Python 类型（pyright standard）"
"$PY/pyright" --project "$ROOT/pyrightconfig.json"

cd "$ROOT/frontend"
if [ "$MODE" = "fix" ]; then
  step "前端格式自动修复"
  pnpm format
fi

step "前端格式（prettier --check）"
pnpm format:check

step "前端静态检查（eslint）"
pnpm lint

step "前端类型（tsc）"
pnpm typecheck

printf '\n\033[32m全部通过\033[0m\n'
