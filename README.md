# 视频文案提取

本地 Flask 服务，用于批量提取爆款视频文案、生成结构化拆解和参考脚本。多人通过浏览器登录后排队提交任务，结果存为 Excel 可下载。

## 快速开始

需要 `ffmpeg` 和 Python3（唯二的本地依赖）。密钥统一放在 `.env`（复制 `.env.example` 填写）。

**macOS**

```bash
git clone https://github.com/blackseven426-cmd/video-transcript-extractor.git
cd video-transcript-extractor
./install.sh        # 自动装 Homebrew + python + ffmpeg + 依赖，并生成 .env
# 编辑 .env 填入 DEEPSEEK_API_KEY、YGJ_TOKEN
./start.sh          # 浏览器自动打开 http://localhost:5678（也可在访达双击 启动.command）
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
- 抖音下载：F2 框架（Cookie 由浏览器插件自动同步）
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

douyin-cookie-extension/   Chrome 插件：自动同步抖音 Cookie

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
| `DOUYIN_COOKIE_PATH` | 抖音下载 cookies 路径（有插件时可不填） | — |

完整列表见 `部署说明.md`。

## 抖音 Cookie 自动同步

项目附带 Chrome 插件 `douyin-cookie-extension/`，安装后每次打开工具页面会自动从浏览器获取抖音 Cookie 并同步到后端，无需手动导出 cookies.txt。

**安装步骤：**

1. Chrome 打开 `chrome://extensions`，开启「开发者模式」
2. 点击「加载已解压的扩展程序」，选择项目内的 `douyin-cookie-extension` 文件夹
3. 确保 Chrome 已登录抖音

之后每次打开 `http://localhost:5678`，Cookie 自动同步，前端会显示「浏览器 Cookie 已同步」。

## 任务流程

1. 用户登录 → 拖拽上传 Excel（含视频链接）
2. 任务入队（单队列串行，避免风控 / 资源冲突）
3. worker 处理：下载视频 → 提音轨 → ASR → 标点 → 可选结构化 → 生成 Excel
4. 每个任务隔离到 `data/jobs/<任务ID>/`
5. 完成后在「我的任务」下载结果

## 版本

当前基线：`v0.1.0-m1baseline`（M1 阶段不做开发，跑通 100 条爆款拆解、产出钩子库初版）。

迭代节奏对照 3-6 月新品操盘路线图，详见 `CHANGELOG.md`。
