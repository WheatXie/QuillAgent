#!/usr/bin/env bash
# 一起启动后端与前端，端口固定：后端 8000，前端 5173。
# 用法：scripts/dev.sh
# 注意：脚本会先结束占用这两个端口的旧进程，Ctrl+C 退出时也会把两个服务一起停掉。

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"

# 按端口结束占用进程，旧的服务不清掉就会撞端口
free_port() {
  local port="$1"
  local pids
  pids="$(lsof -ti:"$port" 2>/dev/null || true)"
  if [ -n "$pids" ]; then
    echo "端口 $port 已被占用，先结束 $pids"
    # shellcheck disable=SC2086
    kill $pids 2>/dev/null || true
    sleep 1
  fi
}

free_port "$BACKEND_PORT"
free_port "$FRONTEND_PORT"

# 表结构先升到最新，第一次跑也不会因为缺表报错
(cd "$ROOT_DIR/backend" && uv run alembic upgrade head >/dev/null)

# 退出时按端口收尾，连带 uvicorn 的 reload 子进程
cleanup() {
  free_port "$BACKEND_PORT"
  free_port "$FRONTEND_PORT"
}
trap cleanup EXIT INT TERM

(cd "$ROOT_DIR/backend" && exec uv run uvicorn quill_agent.main:app --reload --port "$BACKEND_PORT") &
(cd "$ROOT_DIR/frontend" && exec pnpm dev --port "$FRONTEND_PORT" --strictPort) &

# 等后端探活通过再报地址，避免页面先起来但接口还没好
for _ in $(seq 1 60); do
  if curl -sf "http://127.0.0.1:$BACKEND_PORT/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

echo "后端 http://127.0.0.1:$BACKEND_PORT/api/health"
echo "前端 http://localhost:$FRONTEND_PORT"
echo "Ctrl+C 停止两个服务"

wait
