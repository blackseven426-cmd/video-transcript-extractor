# AI HUB macOS 部署说明

Windows 用 `启动.ps1`，macOS 用 `start.sh`，Python 代码完全通用。

## 0. 一键装好需要的东西（复制到终端执行）

```bash
# 1) Homebrew（macOS 包管理器，已装可跳过）
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 2) Python3 和 ffmpeg
brew install python ffmpeg

# 3) 进项目目录，装 Python 依赖
cd "ai-hub 所在路径"
pip3 install -r requirements.txt
```

> 装不上 Homebrew 或没网络时：
> - Python3：到 https://www.python.org/downloads/macos/ 下载安装包手动装
> - ffmpeg：到 https://evermeet.cx/ffmpeg/ 下载，把 `ffmpeg` 放进 `/usr/local/bin/`（确保终端里 `ffmpeg -version` 能跑通）

## 1. 启动

第一次需要给脚本可执行权限（只做一次）：

```bash
chmod +x start.sh
```

之后每次启动：

```bash
./start.sh
# 浏览器自动打开 http://localhost:5678
```

`start.sh` 已内置 DeepSeek Key、云管家 Token 默认值，开箱即用；启动时会自动杀掉占用 5678 端口的旧进程。

## 2. 环境变量（可选，和 Windows 一致，写法换成 export）

```bash
export ENABLE_DEEPSEEK="1"
export DEEPSEEK_API_KEY="你的 DeepSeek Key"   # 不配则用脚本内置默认
export DEEPSEEK_PROXY="http://127.0.0.1:26001" # 需要代理时
export APP_HOST="0.0.0.0"                      # 给局域网其他人用
export APP_PORT="5678"
export APP_SECRET="换成一串随机字符"
export DOUYIN_COOKIE_PATH="/Users/你/ai-hub/cookies.txt"
```

临时不想产生 DeepSeek 费用：

```bash
export ENABLE_DEEPSEEK="0"
```

## 3. 局域网访问

把 `APP_HOST` 设成 `0.0.0.0` 启动后，同一局域网的人用：

```text
http://你的Mac的IP:5678
```

Mac 的 IP 在「系统设置 → 网络」里查。首次访问若被拦，系统会弹窗问是否允许 Python 接收网络连接，点允许即可。

## 4. 说明

- 业务逻辑、登录、任务队列、多人使用规则与 Windows 完全相同，详见 `部署说明.md` 第 4 节。
- ASR 用的是剪映在线接口（走网络，不需要本地模型），唯一的本地外部依赖就是 `ffmpeg`。
- 双击运行：可把 `start.sh` 复制一份改名为 `启动.command`，在「访达」里双击即可启动（首次右键 → 打开以绕过安全提示）。
