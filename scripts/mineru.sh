#!/usr/bin/env bash
# 启动 MinerU 原生解析服务。固定 MINERU_HOME 指向 tools/mineru，避免路径偏差触发重下 864MB 模型。
# 用法：./scripts/mineru.sh

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export MINERU_HOME="$ROOT/tools/mineru"
export MINERU_DEVICE_MODE="${MINERU_DEVICE_MODE:-mps}"

cd "$MINERU_HOME"
exec "$MINERU_HOME/.venv/bin/mineru-api" --host 127.0.0.1 --port 8010 --tier basic "$@"
