# Changelog

所有重要变更记录于此。版本号遵循语义化版本（修订号 +0.0.1，新功能 +0.1.0，重大变更 +1.0.0）。

迭代节奏对照 3-6 月操盘路线图（路线图 SVG 不进库，单独保管在 `D:\软件\claude code\diagrams\`）。

## [v0.2.2-continuous-frame-timeline] - 2026-07-28

### 连续帧拆分轨道

- 画面拆分预处理新增低分辨率连续帧 JPEG 缓存；拆分页面直接使用同一条连续帧主轨道定位、预览和操作切点，消除总览图与精准帧条不同步的问题。
- 按住连续帧轨道拖动可逐帧更新视频预览；`←` / `→` 移动 1 帧，`Shift + ←` / `Shift + →` 移动 5 帧。
- 点击或拖动只定位；按 `C` 才创建正式切点。已有切点可在轨道上拖动微调或删除。
- 旧源成片可点击“生成连续帧轨道”重新预处理，无需重新上传。

## [v0.2.1-amd-split-acceleration] - 2026-07-25

### AMD 编码与画面拆分加速

- `REMIX_VIDEO_ENCODER=auto` 会按当前 FFmpeg 能力优先选择 NVIDIA `h264_nvenc`、AMD `h264_amf` 或 CPU `libx264`；硬件编码初始化失败时，自动回退到 `libx264` 完成同一任务。
- 画面拆分预处理改为并行生成代理视频与时间轴总览；总览缩略图改为 JPEG，减少生成时间、磁盘读写与页面加载体积。
- 精准帧条继续使用 PNG，避免为速度牺牲逐帧打点时的核对质量。
- 人工拆分改为“上方总览粗定位 → 下方精准帧条直接打点”：点击精准帧会立即创建正式切点，已存在切点时直接选中该切点；`M` 仍可作为键盘快捷方式。

### Windows 升级说明

本次需要同步以下文件，**不要覆盖** `.env`、`platform.db`、`data/`、`uploads/`：

```text
services\remix\video_encoder.py
services\remix\splitter.py
web\remix-splitter.js
web\app.css
```

Windows AMD 机器请在 `.env` 保持：

```dotenv
REMIX_VIDEO_ENCODER=auto
REMIX_SPLIT_WORKERS=2
```

替换后重启 AI HUB，并在浏览器按 `Ctrl + F5` 强制刷新。可用以下命令确认 FFmpeg 具备 AMD 编码器：

```powershell
ffmpeg -hide_banner -encoders | findstr /I "h264_amf"
```

## [v0.2.0-remix-performance] - 2026-07-24

### 混剪工作台性能更新

- 混剪项目详情与最近组合方案改为并行加载，减少进入项目时的等待。
- 素材库一级项目列表仅加载结构数与未分类片段数；打开当前项目时才加载其中的结构和片段，并在前端缓存已打开的项目内容。
- 编辑项目名称、结构、素材开关和音轨配置时，保存改为短暂防抖，避免连续操作反复请求完整保存接口。
- 保存接口仅回传更新时间，减少保存时重复传输项目素材元数据。

### 画面拆分上传体验

- 批量导入源成片时显示上传百分比、已传大小和总大小。
- 上传期间锁定提交按钮，避免公网慢速上传时重复提交同一批文件。
- 文件完整上传后才提示已进入预处理队列；上传连接中断、超出限制或服务端拒绝会显示错误信息。
- 批量上传表单改为脚本显式绑定提交事件，修复部分浏览器中点击“开始批量预处理”却没有发出上传请求的问题。

### 修复

- 修复保存混剪项目时读取旧响应字段导致的 `Cannot read properties of undefined (reading 'updated_at')`。
- `favicon.ico` 的 `401/403` 记录仅代表浏览器图标请求被权限拦截，不影响混剪、上传或预处理功能。

### Windows 同步说明

本次更新不涉及 `.env`、SQLite 数据库或 `data/` 素材目录。Windows 部署端请同步以下代码文件：

```text
routes\remix_routes.py
web\remix.js
web\remix-splitter.js
web\app.css
```

替换后重启 AI HUB 服务，并在浏览器按 `Ctrl + F5` 强制刷新。公网批量上传仍受使用者网络上行带宽影响，但页面会明确显示上传进度。

## [v0.1.0-m1baseline] - 2026-06-12

### Baseline 起点
- 作为 M1（7 月）开跑前的基线快照
- 首次 git 化，之前为裸文件夹状态

### 当前已具备能力
- Flask 服务 · 5678 端口 · 启动脚本 `启动.ps1`
- DeepSeek 接入（v4-pro / v4-flash）· 云管家 token 已配置
- 结构化拆解：钩子 / 母片 / 卖点 提取
- ASR 工具集成（AsrTools/）

### M1 阶段策略
- 不做开发，跑通拆解流程
- 目标：拆 100 条爆款，产出钩子库初版（4 类 × 20 条模板）
