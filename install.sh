#!/usr/bin/env bash
# 视频文案提取 - macOS 一键环境安装
# 用法：clone 仓库后，在项目目录里执行  ./install.sh
set -e

cd "$(dirname "$0")"

echo "============================================"
echo " 视频文案提取 - 环境安装 (macOS)"
echo "============================================"

# 1) Homebrew
if ! command -v brew >/dev/null 2>&1; then
    echo "[1/4] 未检测到 Homebrew，开始安装..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    # 让当前会话能用到 brew（Apple Silicon 默认装在 /opt/homebrew）
    if [ -x /opt/homebrew/bin/brew ]; then eval "$(/opt/homebrew/bin/brew shellenv)"; fi
    if [ -x /usr/local/bin/brew ];  then eval "$(/usr/local/bin/brew shellenv)";  fi
else
    echo "[1/4] Homebrew 已安装 ✓"
fi

# 2) python3 + ffmpeg
echo "[2/4] 安装 python3 与 ffmpeg..."
brew install python ffmpeg

# 3) Python 依赖
echo "[3/4] 安装 Python 依赖..."
if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r requirements.txt

# 4) .env
echo "[4/4] 准备 .env..."
if [ ! -f .env ]; then
    cp .env.example .env
    echo "    已生成 .env，请打开填入 DEEPSEEK_API_KEY 和 YGJ_TOKEN。"
else
    echo "    .env 已存在，跳过。"
fi

chmod +x start.sh 启动.command 2>/dev/null || true

echo ""
echo "============================================"
echo " 安装完成！"
echo " 1. 编辑 .env 填入密钥"
echo " 2. 运行:  ./start.sh   （或在访达里双击 启动.command）"
echo "============================================"
