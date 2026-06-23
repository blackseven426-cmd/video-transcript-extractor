# 视频文案提取

本地 Flask 服务，用于批量提取爆款视频文案、生成结构化拆解和参考脚本。多人通过浏览器登录后排队提交任务，结果存为 Excel 可下载。

## 快速开始

需要 `ffmpeg` 和 Python 3.10+（唯二的本地依赖）。密钥统一放在 `.env`（复制 `.env.example` 填写）。

**macOS**

```bash
git clone https://github.com/blackseven426-cmd/video-transcript-extractor.git
cd video-transcript-extractor
./install.sh        # 自动装 Homebrew + python + ffmpeg + 依赖，并生成 .env
# 编辑 .env 填入 DEEPSEEK_API_KEY、YGJ_TOKEN
# 如需 Python 3.12 venv（推荐）：
brew install python@3.12
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
./start.sh          # 浏览器自动打开 http://localhost:5678（也可在访达双击 启动.command）
# 启动脚本会自动优先使用 .venv/bin/python
```

**Windows**

```powershell
cd "项目目录"
python -m pip install -r requirements.txt
copy .env.example .env   # 然后编辑 .env 填入密钥
.\启动.ps1               # 浏览器自动打开 http://localhost:5678
```

详细部署：macOS 见 `部署说明-macOS.md`，Windows 见 `部署说明.md`。

## 技术栈

- 后端：Flask（同步路由 + 单队列后台 worker）
- 前端：原生 HTML / CSS / JS（位于 `web/`）
- ASR：本地 AsrTools（独立工具，需单独获取）
- LLM：DeepSeek（v4-pro / v4-flash）
- 视频/音频处理：ffmpeg（系统依赖，需自行安装）
- 抖音下载：F2 框架（Cookie 通过前端上传 cookies.txt 导入）
- 存储：SQLite × 3（用户 / 抖音视频缓存 / 平台）

## 启动说明

`启动.ps1`（Windows）和 `start.sh` / `启动.command`（macOS）都会自动读取 `.env` 里的密钥，并在端口冲突时杀掉旧进程、启动后自动打开浏览器。密钥不再写死在脚本里，统一改到 `.env`（已被 `.gitignore` 忽略，不入库）。

## 目录

```
app.py              入口：注册路由 + 启动 worker
config.py           配置常量
db.py               SQLite 初始化
auth.py             登录认证
task_queue.py       后台单队列 worker
structure.py        老版结构化逻辑（即将归并入 services/）
analyze.py          分析脚本
app_old.py          老版单文件（保留参考）

routes/             HTTP 路由（按域拆分）
  auth_routes.py        登录 / 注销
  extract_routes.py     文案提取任务（上传 + 进度 + 下载）
  analyze_routes.py     分析接口
  structure_routes.py   结构化拆解
  script_routes.py      参考脚本生成（默认 deepseek-v4-pro）
  upload_routes.py      文件上传
  cookie_routes.py      浏览器 Cookie 接收

services/           业务逻辑
  asr_proc.py           ASR 调用 + 文本清洗
  case_library.py       钩子 / 案例库
  excel_parser.py       Excel 输入解析
  extraction.py         整体提取流程编排
  script_gen.py         脚本生成
  structuring.py        结构化拆解
  video.py              视频下载 / 音轨提取
  ygj_video.py          云管家视频接入

web/                前端
  index.html / login.html
  app.css / app.js

data/
  product_profiles.json     产品画像（入库）
  jobs/                     运行任务产物（不入库，体量大）

AsrTools/           第三方 ASR 工具（不入库）
uploads/            用户上传（不入库）
logs/               运行日志（不入库）

douyin_users.db     抖音用户缓存
douyin_videos.db    抖音视频缓存
platform.db         平台数据
platform_users.json 账号密码（不入库，含明文，按需用环境变量替代）

douyin-cookie-extension/   Chrome 插件：可选的自动同步方式（推荐手动导入）

CHANGELOG.md        版本变更记录
部署说明.md         详细部署说明
结构化提示词优化备忘.md
```

## 关键环境变量

| 变量 | 用途 | 默认 |
|---|---|---|
| `APP_HOST` | 监听地址 | `127.0.0.1`（局域网用改 `0.0.0.0`） |
| `APP_PORT` | 端口 | `5678` |
| `DEEPSEEK_API_KEY` | DeepSeek key | 启动脚本内置 |
| `ENABLE_DEEPSEEK` | 是否启用 AI 标点 / 总结 / 结构化 | `1` |
| `SCRIPT_GEN_MODEL` | 脚本生成模型 | `deepseek-v4-pro` |
| `YGJ_TOKEN` | 云管家鉴权 token | 启动脚本内置 |
| `PLATFORM_USERS_FILE` | 用户表路径 | `platform_users.json` |
| `DOUYIN_COOKIE_PATH` | 抖音下载 cookies 路径（前端导入后可不填） | — |

完整列表见 `部署说明.md`。

## 抖音 Cookie 导入

F2 下载抖音视频需要有效的 Cookie。推荐使用 Chrome 插件 **Get cookies.txt LOCALLY** 导出，然后在前端上传。

**步骤：**

1. 安装 Chrome 插件 [Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc)
2. 在 Chrome 中打开 `douyin.com` 并确认已登录
3. 点击插件图标 → Export 导出 `cookies.txt`
4. 在工具页面选择「抖音链接表」模式，将 `cookies.txt` 拖入 Cookie 上传区域
5. 前端显示「Cookie 已导入 ✓」即可开始提取

Cookie 过期后重复上述步骤即可。项目仍保留 `douyin-cookie-extension/` 自动同步插件作为备选方案。

## 任务流程

1. 用户登录 → 拖拽上传 Excel（含视频链接）
2. 任务入队（单队列串行，避免风控 / 资源冲突）
3. worker 处理：下载视频 → 提音轨 → ASR → 标点 → 可选结构化 → 生成 Excel
4. 每个任务隔离到 `data/jobs/<任务ID>/`
5. 完成后在「我的任务」下载结果

## 版本

当前基线：`v0.1.0-m1baseline`（M1 阶段不做开发，跑通 100 条爆款拆解、产出钩子库初版）。

迭代节奏对照 3-6 月新品操盘路线图，详见 `CHANGELOG.md`。
