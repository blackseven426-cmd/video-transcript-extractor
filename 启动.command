#!/usr/bin/env bash
# AI HUB - macOS / Linux launcher
# 对应 Windows 的 启动.ps1
set -e

# 切到脚本所在目录
cd "$(dirname "$0")"

# 读取 .env（密钥放这里，已被 .gitignore 忽略）
if [ -f .env ]; then
    set -a
    . ./.env
    set +a
fi

export APP_HOST="${APP_HOST:-0.0.0.0}"
PORT="${APP_PORT:-5678}"
HOST_NAME="${APP_HOST}"
OPEN_URL="http://localhost:${PORT}"

# 非密钥的默认值
export ENABLE_DEEPSEEK="${ENABLE_DEEPSEEK:-1}"
export SCRIPT_GEN_MODEL="${SCRIPT_GEN_MODEL:-deepseek-v4-pro}"

if [ -z "${DEEPSEEK_API_KEY}" ]; then
    echo "⚠️  未检测到 DEEPSEEK_API_KEY，请复制 .env.example 为 .env 并填入密钥。AI 功能将不可用。"
fi

# 选择 python 命令：优先使用项目 venv
VENV_PY="$(dirname "$0")/.venv/bin/python"
if [ -x "${VENV_PY}" ]; then
    PY="${VENV_PY}"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    PY=python
fi

# 杀掉占用该端口的旧进程
OLD_PID="$(lsof -ti tcp:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
if [ -n "${OLD_PID}" ]; then
    kill -9 ${OLD_PID} 2>/dev/null || true
    sleep 1
fi

# 服务起来后自动打开浏览器（macOS 用 open，Linux 用 xdg-open）
(
    sleep 4
    if command -v open >/dev/null 2>&1; then
        open "${OPEN_URL}"
    elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "${OPEN_URL}"
    fi
) &

echo "============================================"
echo "AI HUB 已启动: ${OPEN_URL}"
if [ "${ENABLE_DEEPSEEK}" = "1" ]; then
    echo "DeepSeek: 已启用（AI 功能需要 DEEPSEEK_API_KEY）"
else
    echo "DeepSeek: 已关闭"
fi
if [ "${HOST_NAME}" = "0.0.0.0" ]; then
    echo "局域网访问: http://本机IP:${PORT}"
fi
echo "停止服务: 按 Ctrl+C 或关闭此窗口"
echo "============================================"

exec "${PY}" app.py
