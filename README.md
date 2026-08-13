# AI HUB

AI HUB 是一套面向短视频带货团队的本地 Web 工具，覆盖视频文案提取、高频话术分析、文案结构化、参考脚本生成，以及独立的批量混剪工作台。主文案流程止于脚本生成；混剪在独立项目中管理结构、视频素材、BGM、低清预览和高清成片。多人可以通过浏览器登录使用，任务记录和结果文件保存在部署机器上。

> 当前版本已具备公网试用的基础账号隔离、哈希密码支持、登录限流、上传上限和 HTTPS Cookie 配置，但仍未替换 Flask 开发服务器，也未实现多人渲染队列。因此不要直接暴露 `5678` 端口；应仅经安全隧道访问，并按 [公网部署规划](公网部署规划.md) 完成服务化后再长期使用。

## 功能概览

| 阶段 | 主要能力 | 关键依赖 | 主要输出 |
|---|---|---|---|
| 1. 文案提取 | 从内网直链、抖音链接或云管家详情页下载视频，提取音轨并进行 ASR | ffmpeg、AsrTools；抖音还需要 Cookie，云管家需要 Token | 文案提取 Excel、封面 |
| 2. 文案分析 | 统计高频整句和高频话术片段，可按抖音链接去重、按产品筛选 | `jieba`；AI 总结需要 DeepSeek | 分析 Excel、页面分析结果 |
| 3. 文案结构化 | 拆解钩子、痛点、功效、买点、促单和结构序列；可引用案例库 | DeepSeek | 结构化 Excel、训练集 JSONL |
| 4. 脚本生成 | 根据结构化素材和产品信息卡生成多条参考脚本 | DeepSeek | 脚本 Excel |
| 独立混剪工作台 | 按结构段排列组合视频素材和 BGM，先生成低清预览，再批量输出选中的高清成片 | ffmpeg、ffprobe | MP4 预览、MP4 成片、批次 ZIP |

辅助能力包括多人登录、管理员上传用户表、提取任务队列、任务历史、结果下载、产品信息卡、抖音 Cookie 导入，以及混剪预览的打标、筛选和差异度排序。

## 运行要求

### 必需

- Python 3.10 或更高版本，推荐 Python 3.12
- `ffmpeg` 和 `ffprobe`，安装 `ffmpeg` 时通常会同时提供
- AsrTools 源码，并确保项目中存在 `AsrTools/bk_asr/`
- 能访问视频源、剪映 ASR 接口以及所启用的第三方 API

### 按功能选用

- DeepSeek API Key：AI 总结、文案结构化和脚本生成必需
- 有效的抖音 Cookie：抖音链接表模式必需
- 云管家 Token：云管家详情页模式必需
- 足够的本地磁盘空间：混剪原素材、低清预览和高清成片都保存在部署机器上

## 快速开始

### macOS

推荐使用独立虚拟环境：

```bash
git clone https://github.com/blackseven426-cmd/video-transcript-extractor.git ai-hub
cd ai-hub

brew install python@3.12 ffmpeg
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

# AsrTools 不在主仓库中；目录已存在时跳过这一步
git clone https://github.com/WEIFENG2333/AsrTools.git AsrTools

cp .env.example .env
```

编辑 `.env`，至少完成首次登录安全配置：

```dotenv
APP_HOST=127.0.0.1
APP_PORT=5678
APP_SECRET=请替换为足够长的随机字符串
PLATFORM_USERS=admin:本机强密码

# 按需填写
DEEPSEEK_API_KEY=sk-你的-deepseek-key
YGJ_TOKEN=你的云管家-token
```

启动：

```bash
./启动.command
```

也可以直接使用虚拟环境启动，行为最明确：

```bash
set -a
source .env
set +a
.venv/bin/python app.py
```

访问 `http://localhost:5678`，使用 `.env` 中配置的管理员账号登录。

项目还提供 `./install.sh` 和 `./start.sh`。需要注意：

- `install.sh` 会安装 Homebrew、Python、ffmpeg 和 `requirements.txt` 中的依赖，但不会获取 AsrTools。
- `启动.command` 会优先使用 `.venv/bin/python`。
- 当前 `start.sh` 使用系统 `python3`，不会自动选择 `.venv`。
- `start.sh` 和 `启动.command` 在未配置 `APP_HOST` 时默认监听 `0.0.0.0`。仅本机使用时，请在 `.env` 中显式设置 `APP_HOST=127.0.0.1`。

### Windows

先安装 Python 3.10+ 和 ffmpeg，并确认 `python`、`ffmpeg`、`ffprobe` 都能在 PowerShell 中运行：

```powershell
git clone https://github.com/blackseven426-cmd/video-transcript-extractor.git ai-hub
cd ai-hub

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# AsrTools 不在主仓库中；目录已存在时跳过这一步
git clone https://github.com/WEIFENG2333/AsrTools.git AsrTools

copy .env.example .env
```

编辑 `.env`，至少添加：

```dotenv
APP_HOST=127.0.0.1
APP_PORT=5678
APP_SECRET=请替换为足够长的随机字符串
PLATFORM_USERS=admin:本机强密码
```

`启动.ps1` 当前调用命令名为 `python`，不自动选择 `.venv`。推荐这样启动：

```powershell
$env:Path = "$PWD\.venv\Scripts;$env:Path"
.\启动.ps1
```

访问 `http://localhost:5678`。更详细的系统部署说明见 [Windows 部署说明](部署说明.md) 和 [macOS 部署说明](部署说明-macOS.md)，其中若与本 README 冲突，以当前代码和本 README 为准。

如需在画面审核完成后自动执行本地 AI 音频初筛，请先把最新代码同步到实际部署目录，再用管理员 PowerShell 运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_visual_review_audio.ps1 -AppDir D:\ai-hub
```

脚本会在现有 `.venv` 安装 CPU 版 PyTorch，校验随代码提供的 NAVER AASIST-L 固定版本模型，并自动写入 `.env`。完成后重启 AI HUB。模型结果仅用于初筛，疑似 AI 或结果不一致的音频仍需人工试听确认。

### 启动前检查

```bash
ffmpeg -version
ffprobe -version
python -c "import sys; sys.path.insert(0, 'AsrTools'); from bk_asr import JianYingASR; print('依赖检查通过')"
```

启动成功后，终端会显示访问地址。若启动脚本检测到端口已被占用，会终止占用该端口的旧进程。

## 首次登录与用户管理

未配置 `PLATFORM_USERS` 或用户文件时，系统没有默认账号，登录会失败。请先在 `.env` 设置至少一个管理员账号。

`.env` 示例：

```dotenv
PLATFORM_USERS=admin:一个足够强的密码,zhangsan:另一个密码
# 公网混剪试用账号，仅可进入混剪项目、素材库与画面拆分
REMIX_ONLY_USERS=trial_a,trial_b
```

管理员登录后可以进入“用户管理”，上传 `.xlsx`、`.xls` 或 `.csv` 用户表。表头至少包含：

| 账号 | 密码 |
|---|---|
| zhangsan | 示例密码 |
| lisi | 示例密码 |

也兼容 `用户名` / `用户` / `username` 和 `password` / `pwd` 等表头。上传操作会合并账号，不会删除旧账号；结果保存在 `PLATFORM_USERS_FILE` 指定的 JSON 文件中。该文件中的同名账号会覆盖 `PLATFORM_USERS` 中的账号。

新导入的用户表会以密码哈希写入 `platform_users.json`。已有的明文用户文件会在该用户首次成功登录后自动升级为哈希；`.env` 中的明文账号仅用于本机/局域网兼容，不会自动回写。

公网试用时，先为每个密码生成哈希：

```bash
.venv/bin/python -c "from werkzeug.security import generate_password_hash; print(generate_password_hash(input('Password: ')))"
```

将输出填入 `.env`，并用单引号包住整行，防止哈希中的 `$` 被 shell 展开：

```dotenv
PLATFORM_USERS='admin:scrypt:...$...,trial_a:scrypt:...$...'
REMIX_ONLY_USERS=trial_a
PUBLIC_TRIAL_MODE=1
SESSION_COOKIE_SECURE=1
TRUST_PROXY_HEADERS=1
```

`REMIX_ONLY_USERS` 中的账号登录后会直接进入独立混剪工作台；后端只允许其访问自己的混剪项目、素材库、画面拆分、混剪任务和产物。文案工作台、产品信息、Cookie 与用户管理接口会返回 `403`。`PUBLIC_TRIAL_MODE=1` 会在启动时拒绝固定/缺失的 `APP_SECRET`、未启用 HTTPS Cookie 或仍含明文密码的账号配置。

## 第一步：文案提取

页面支持三种视频源。为了与当前解析器兼容，建议统一使用 `.xlsx`，不要使用旧版 `.xls`。

### 内网直链表

当前解析器按固定列读取第一个 Sheet，并跳过第 1 行：

| 列 | 内容 | 要求 |
|---|---|---|
| B | 原抖音链接 | 建议使用单元格超链接，写入输出结果 |
| C | 可直接下载的视频地址 | 必须是 Excel 超链接，这是实际下载地址 |
| D | 曝光 | 可选，写入输出结果 |
| E | 日期 | 使用 `YYYY-MM-DD`，日期筛选依赖此格式 |
| F | 三级类目 | 可选 |
| G | 二级类目 | 可选 |
| H | 一级类目 | 可选 |

没有 C 列超链接的行不会进入处理列表。

### 抖音链接表

每个 Sheet 的格式为：

| 列 | 内容 | 要求 |
|---|---|---|
| A | 标题 | 可选 |
| B | 抖音链接 | 必填，可以是文本或超链接 |
| C | 关键词 | 可选 |

Sheet 名会作为“产品”名称。多 Sheet 文件可以在页面中选择要处理的 Sheet；不选择表示处理全部。重复链接会自动去重。

抖音下载需要有效 Cookie，推荐导入方式：

1. 安装 Chrome 插件 [Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc)。
2. 打开 `douyin.com` 并完成登录。
3. 在插件中选择 Export，导出 Netscape 格式的 `cookies.txt`。
4. 在 AI HUB 选择“抖音链接表”，将文件拖入 Cookie 上传区域。
5. 页面显示“Cookie 已导入”后开始提取。

也可以通过 `DOUYIN_COOKIE_PATH` 指定服务器上的 Cookie 文件。项目中的 `douyin-cookie-extension/` 是自动同步 Cookie 的备选实现。

### 云管家详情页表

解析器会扫描每行中的超链接和文本，寻找包含 `ygj.chicmax.net`、`video-detail` 的详情页地址；也会尝试识别长数字视频 ID。建议将标题放在 A 列，并在同一行放置完整详情页链接。

云管家 Token 可以写入 `.env` 的 `YGJ_TOKEN`，也可以在页面本次填写。无有效 Token 时，云管家任务不能运行。

### 提取过程与结果

提取任务会执行：

```text
读取 Excel → 下载视频 → ffmpeg 提取音轨/封面 → AsrTools 识别 → 添加标点 → 生成 Excel
```

- “简单标点”不消耗 DeepSeek；AI 标点仅在后端有 Key 时可用。
- 提取任务进入全局单队列，但单个任务内部可设置并发数。
- 可以暂停、继续或停止任务。
- 每个任务的输入、封面和结果隔离在 `data/jobs/<任务ID>/`。
- 抖音模式按产品分别生成 Excel；其他模式生成一个提取结果 Excel。

## 第二步：文案分析

输入文案提取结果 Excel 后，可以：

- 按“抖音链接”去重；
- 按“产品”字段或 Sheet 名筛选；
- 统计精确高频句、曝光总和、曝光 ARPU 和高频话术片段；
- 下载分析 Excel；
- 使用 DeepSeek 总结话术分类、同义表达和爆款套路，或针对统计结果继续提问。

分析输入至少需要“文案”列。曝光分析依赖“曝光”列，产品筛选依赖“产品”列或 Sheet 名。

## 第三步：文案结构化

结构化需要 `DEEPSEEK_API_KEY`。输入至少包含“文案”列，并支持以下辅助输入：

- 高频句 Excel：可使用第二步导出的“精确高频句”数据；
- 案例库：支持训练集 `.jsonl`、结构化 `.xlsx` 或 `.xlsm`；
- 按抖音链接去重；
- 设置处理条数、并发数和每条参考案例数。

结构化输出包含钩子、痛点、功效、买点、促单、结构序列、顺序拆解和备注等字段。完成后还可以：

- 从结果中提炼通用脚本模板；
- 将当前任务导出为训练集 JSONL；
- 将历史结构化 Excel 转换成训练集 JSONL。

案例库 Excel 应包含“文案”列，并尽量包含“钩子”“痛点”“功效”“买点”“促单”“结构序列”“顺序拆解”“备注”等列。若工作簿中存在“结构化”Sheet，会优先读取该 Sheet。

## 第四步：脚本生成

脚本生成需要 `SCRIPT_GEN_API_KEY` 或 `DEEPSEEK_API_KEY`。基本流程：

1. 上传第三步生成的结构化 Excel，并解析素材库。
2. 选择每个结构字段参与组合的素材。
3. 新建或选择产品信息卡。
4. 设置生成条数、字数范围和并发数。
5. 生成并下载脚本 Excel。

产品信息卡字段包括：

- 产品名称（必填）
- 品类
- 核心成分
- 可用功效
- 适用人群
- 使用方法/场景
- 价格机制/优惠
- 其他卖点
- 禁用词

产品信息卡保存在 `PRODUCT_PROFILES_FILE` 指定的 JSON 文件中。生成器只应使用信息卡中的产品事实，不应保留竞品素材中的产品名、成分、功效或价格。

## 独立模块：混剪工作台

混剪工作台不再承接脚本生成后的自动剪辑步骤，而是一个独立项目模块。项目列表只展示工程；创建项目或打开已有项目时，会进入单独的编辑页面。

### 1. 建立结构并从素材库导入

每个项目可以新建结构段，也可以导入一个只描述单个结构的 JSON 文件。结构段的素材统一从素材库选择或导入，而不是在项目内重复上传。随后可设置：

- **单镜头**：该结构在每条成片中只选择 1 个启用素材；
- **智能混剪**：可设置镜头数，范围为 2 到该结构启用素材数，素材选择和镜头顺序都会参与排列组合；
- **需要原声：是/否**：选择“是”时保留素材原声；选择“否”时该结构必须由 BGM 覆盖；
- **结构原声音量和素材音量**：两者共同控制最终原声大小。

点击结构段中的“前往素材库”会携带当前项目和目标结构；在素材库选择一个结构后可直接导回项目。素材卡片采用紧凑预览，支持启用、停用、调节音量和删除。删除素材或 BGM 会同时移除服务器本地文件，操作前应确认不再需要。

### 2. 素材库与画面拆分：沉淀可复用片段

`/remix/splitter` 默认打开**素材库**。素材库按两级文件夹组织：一级为按产品或活动创建的**素材项目**，二级为该项目内的“钩子、卖点、展示、促单”等**素材结构**。每个素材项目还包含“未分类片段”，用于暂存画面拆分后、尚未归入结构的片段。

素材项目支持改名和删除；删除普通素材项目时，项目内结构、未分类片段和源成片会迁移到“未归类素材项目”，不会删除视频文件。“未归类素材项目”用于保护未归档资产，不能删除。

素材库支持两种入库方式：

- **本地上传**：将已经包装好的 MP4、MOV 或 WebM 直接上传到已有或新建素材结构；无需先经过人工拆分；
- **画面拆分**：在选定素材项目后点击“画面拆分”，批量导入源成片，手动打点并导出片段；导出的片段会先进入该项目的“未分类片段”，再保存到指定素材结构。

画面拆分流程如下：

```text
选择素材项目 → 批量导入源成片 → 逐条预处理代理视频、总览缩略图与连续帧 → 在连续帧轨道确认切点 → 精确导出片段 → 未分类片段 → 保存到素材结构 → 导入混剪项目的对应结构
```

- 一次可选择多条 MP4、MOV 或 WebM；代理视频、时间轴总览缩略图与低分辨率连续帧会并行生成，并受 `REMIX_SPLIT_WORKERS` 进程级并发上限约束；
- 人工拆分使用同一条连续帧主轨道：按住鼠标拖动即可逐帧更新右侧预览，点击只定位，不会创建切点；`←` / `→` 前后移动 1 帧，`Shift + ←` / `Shift + →` 前后移动 5 帧；按 `C` 才会在当前帧创建正式切点。已有切点可选中、拖动微调或删除；
- 升级前已完成预处理的旧源成片没有连续帧缓存，页面会显示“生成连续帧轨道”；点击后重新预处理即可，无需重新上传；
- 正式切点完全由人工确认，系统不会使用 AI 自动判断片段属于哪个结构；
- 导出会按人工帧边界重新编码，保证切点精确，并默认保留片段原声；
- 每个已导出片段均可直接点击“保存到结构”；也可多选后批量保存。未分类片段也可预览并保存到结构。保存弹窗可选择当前素材项目内已有结构，或当场新建“钩子、卖点、产品展示”等结构；
- 素材结构不绑定单一混剪项目。后续在混剪项目的素材库中选择结构库素材池，即可导入到指定结构并参与排列组合；
- 预处理失败时源文件会保留，可在工作台点击“重试预处理”。任务会显示 FFmpeg 的具体错误尾部，方便排查编码、磁盘或文件问题。
- 画面拆分页的源成片支持多选和批量删除。删除时会移除源视频、代理视频和缩略图；已保存到素材库或已导入混剪项目的拆分片段会保留，未被引用的片段会一并清理。

### 3. 配置 BGM 组合

独立音轨池支持上传多条 BGM，每条音轨都可以启用、停用、试听、调节音量或删除。当前提供两种模式：

- **全局单 BGM**：每条成片从所有启用音轨中选择 1 条覆盖全部结构。若有 10 条 BGM，它们会作为 10 个候选参与组合，并按生成数量随机分配；
- **多段 BGM 时间线**：为音轨设置“从第几个结构到第几个结构”。相同结构区间内的多条音轨构成候选组，每条成片从每个候选组选择 1 条；不同候选组的结构范围不能重叠。

视频组合数会与 BGM 候选组合数相乘。例如画面有 10 种组合、全局 BGM 有 5 条，则唯一组合上限为 50。保留原声的结构遇到 BGM 时会按各自设置的音量正常混合，不会自动压低 BGM；界面不提供重复的全局音量或结构段 BGM 音量。

### 4. 预生成、打标和批量成片

设置目标数量和随机种子后，点击预生成会完成以下流程：

```text
抽取唯一的视频与 BGM 组合 → FFmpeg 生成低清 MP4 预览 → 打标/筛选/排序 → 勾选满意组合 → 批量生成高清 MP4
```

- 相同项目配置、目标数量和随机种子会得到相同的组合抽样，方便复现；
- 低清预览最长边限制为 640 像素、24 FPS，用于快速筛选，不代表最终清晰度；
- 预览支持“优选”“备选”“淘汰”标签，可按标签筛选；
- 默认按视频差异度从高到低排序，也可以切回原组合顺序；
- 只有勾选了已完成的低清预览后，才能批量生成高清成片。

视频差异度只比较各结构使用的素材 ID 和镜头顺序，不参考 BGM、音量等音频信息，也不是逐帧画面相似度的 AI 分析。它表示当前预览批次中某个组合相对其他组合的平均结构差异，用于把更不相似的画面组合优先展示。

混剪视频重编码默认使用 `REMIX_VIDEO_ENCODER=auto`：启动后会检测 FFmpeg 可用编码器，优先调用 `h264_nvenc`（NVIDIA）或 `h264_amf`（AMD）；硬件编码不可用时，会自动以 `libx264` 重试同一条任务。画面拆分预处理会并行生成代理视频、JPEG 时间轴总览缩略图和低分辨率连续帧，连续帧用于同轨道定位与切点操作。音频混合和 ZIP 打包仍主要消耗 CPU。

默认并发上限为：高清成片 `3`、低清预览 `2`、画面拆分 `2`。这是进程级 FFmpeg 上限：多个项目同时提交时也会共用这些额度，避免显存被无上限任务耗尽。素材分辨率、总时长、镜头数量、输出分辨率、FPS 和磁盘读写速度仍会影响生成时间。

### 5. 我的任务与产物中心

点击“生成选中高清成片”时，系统会按高清批次在“我的任务”中创建一条“混剪成片”任务。任务依次显示排队中、处理中、打包中和已完成状态，并以 `已完成数/总数` 展示进度。

所有选中的高清 MP4 处理结束后，系统会在该批次目录中自动生成一个 ZIP。任务完成后：

- 在“我的任务”中点击“下载 ZIP”，直接下载整个批次；
- 同一个 ZIP 会自动出现在“产物中心”，换页面或刷新后仍可查看；
- 产物中心支持下载或删除 ZIP；删除 ZIP 不会删除项目中已经生成的单条高清 MP4；
- 混剪工作台仍保留单条高清 MP4 的预览与下载入口。

ZIP 使用封装方式集中交付多个 MP4。视频文件本身已经压缩，因此打包后体积通常不会明显变小。旧版本已经完成的高清批次不会自动补建任务或 ZIP，新逻辑只作用于升级后新提交的高清批次。

## 环境变量

`.env` 会被 macOS/Linux 启动脚本和 Windows PowerShell 启动脚本读取，并已被 `.gitignore` 忽略。

| 变量 | 用途 | 代码默认值 |
|---|---|---|
| `APP_HOST` | Flask 监听地址 | 直接运行和 Windows 为 `127.0.0.1`；macOS 启动脚本为 `0.0.0.0` |
| `APP_PORT` | 服务端口 | `5678` |
| `APP_SECRET` | Flask Session 签名密钥 | 未配置时每次启动临时随机生成；公网必须显式配置 |
| `PLATFORM_USERS` | 逗号分隔的 `账号:密码` 或 `账号:密码哈希` | 无 |
| `REMIX_ONLY_USERS` | 逗号分隔的仅混剪账号 | 无 |
| `PUBLIC_TRIAL_MODE` | 公网试用安全启动检查 | `0` |
| `TRUST_PROXY_HEADERS` | 信任安全隧道的转发 IP/HTTPS 头 | `0` |
| `SESSION_COOKIE_SECURE` | 仅通过 HTTPS 发送 Session Cookie | `0` |
| `MAX_UPLOAD_BYTES` | 单次上传请求最大字节数 | `1073741824`（1GB） |
| `MAX_SOURCE_FILES_PER_REQUEST` | 一次导入源成片数量上限 | `20` |
| `MAX_MEDIA_FILES_PER_REQUEST` | 一次上传普通素材数量上限 | `50` |
| `LOGIN_MAX_FAILURES` | 登录窗口内允许的失败次数 | `5` |
| `LOGIN_WINDOW_SECONDS` | 登录失败统计窗口 | `900` 秒 |
| `LOGIN_LOCK_SECONDS` | 达到失败上限后的锁定时长 | `900` 秒 |
| `PLATFORM_USERS_FILE` | 用户 JSON 文件路径 | `platform_users.json` |
| `ENABLE_DEEPSEEK` | 是否启用 DeepSeek | `1` |
| `DEEPSEEK_API_KEY` | DeepSeek 通用 Key | 无 |
| `DEEPSEEK_KEY` | 通用 Key 的兼容变量 | 无 |
| `DEEPSEEK_MODEL` | 标点、总结和结构化模型 | `deepseek-v4-flash` |
| `DEEPSEEK_PROXY` | DeepSeek HTTP/HTTPS 代理 | 无 |
| `SCRIPT_GEN_API_KEY` | 脚本生成独立 Key；空时回落到通用 Key | 无 |
| `SCRIPT_GEN_MODEL` | 脚本生成模型 | `deepseek-v4-pro` |
| `YGJ_TOKEN` | 云管家鉴权 Token | 无 |
| `DOUYIN_COOKIE_PATH` | 服务器上的抖音 Cookie 文件 | 无 |
| `UPLOAD_DIR` | 网页上传文件目录 | `uploads/` |
| `DEFAULT_EXCEL` | 默认输入 Excel 路径 | 无 |
| `DEFAULT_OUTDIR` | 默认输出目录 | `uploads/outputs/` |
| `APP_DB_PATH` | 平台任务数据库 | `platform.db` |
| `JOBS_DIR` | 提取任务目录 | `data/jobs/` |
| `PRODUCT_PROFILES_FILE` | 产品信息卡 JSON | `data/product_profiles.json` |
| `REMIX_MEDIA_DIR` | 混剪项目原始视频和 BGM 目录 | `data/remix_media/` |
| `REMIX_OUTPUT_DIR` | 混剪低清预览和高清成片目录 | `data/remix_outputs/` |
| `REMIX_SPLIT_DIR` | 素材工作台的源成片、代理视频、总览缩略图、连续帧与拆分片段目录 | `data/remix_splits/` |
| `REMIX_VIDEO_ENCODER` | `auto` 自动选择 `h264_nvenc`（NVIDIA）或 `h264_amf`（AMD），失败回退 `libx264`；也可显式设为三者之一 | `auto` |
| `REMIX_RENDER_WORKERS` | 高清成片 FFmpeg 并发上限 | `3` |
| `REMIX_PREVIEW_WORKERS` | 低清预览 FFmpeg 并发上限 | `2` |
| `REMIX_SPLIT_WORKERS` | 画面拆分预处理与片段导出 FFmpeg 并发上限 | `2` |

## 任务、数据与重启行为

- `platform.db` 保存任务元数据，不保存实时进度队列。
- 提取结果和中间产物保存在 `data/jobs/`；网页上传文件和部分分析结果保存在 `uploads/`。
- 混剪项目配置、计划、渲染批次和高清任务记录保存在 `platform.db`，原素材与音轨保存在 `data/remix_media/`，预览、单条高清成片和批次 ZIP 保存在 `data/remix_outputs/`。
- 素材库的直接上传片段，以及画面拆分的源成片、代理视频、时间轴缩略图、连续帧和精确导出的片段保存在 `data/remix_splits/`；一个片段归入多个素材结构时只引用同一文件，不重复复制。删除源成片时，已归档或已导入项目的片段会保留。
- F2 可能生成 `douyin_users.db`、`douyin_videos.db` 和 `logs/` 下的下载日志。
- `data/product_profiles.json` 保存产品信息卡。
- 抖音 Cookie、账号文件、数据库、日志和任务产物均可能包含敏感或大体积数据，已通过 `.gitignore` 排除。
- 服务重启时，数据库中处于排队、运行、打包或停止中的任务会被标记为错误；已生成文件仍保留在磁盘上。
- “我的任务”默认显示最近 100 条。普通用户只能看到自己的任务，管理员可以看到全部任务。
- 一个高清生成批次对应一条“混剪成片”任务和一个 ZIP，任务下载与产物中心共用同一个 ZIP 文件，不重复占用磁盘。
- 提取任务使用单队列串行调度；结构化、脚本生成和混剪渲染使用后台线程。单个混剪项目同一时间只允许一个渲染批次运行。

建议定期备份 `platform.db`、`platform_users.json` 和 `data/product_profiles.json`，并根据磁盘空间清理 `data/jobs/`、`data/remix_media/`、`data/remix_outputs/`、`data/remix_splits/`、`uploads/` 和 `logs/`。优先通过工作台删除素材，以免数据库仍引用已手动删除的文件。

## 目录结构

```text
app.py                       Flask 入口、数据库初始化、任务 worker 启动
config.py                    环境变量和路径配置
auth.py                      登录、账号文件解析和权限辅助
db.py                        platform.db 初始化和任务更新
task_queue.py                文案提取单队列 worker
analyze.py                   高频句和高频片段分析
structure.py                 结构化提示词与兼容逻辑

routes/
  auth_routes.py             登录、退出、用户管理
  extract_routes.py          提取任务、进度、暂停、下载、任务历史
  analyze_routes.py          文案分析和 AI 总结
  structure_routes.py        结构化、模板和训练集导出
  script_routes.py           素材解析、产品信息卡和脚本生成
  remix_routes.py            混剪项目、素材工作台、组合计划、打标、渲染任务和产物接口
  upload_routes.py           Excel/案例库上传与统计
  cookie_routes.py           抖音 Cookie 文件和扩展接收

services/
  asr_proc.py                AsrTools 调用、标点和单条处理
  extraction.py              提取流程编排和 Excel 输出
  video.py                   F2 下载和 Cookie 配置
  ygj_video.py               云管家视频详情接入
  excel_parser.py            三类输入 Excel 解析
  excel_format.py            输出 Excel 格式化
  structuring.py             并发结构化和结果生成
  case_library.py            JSONL/Excel 案例库
  script_gen.py              素材组合和脚本生成
  remix/planner.py           视频与 BGM 唯一组合规划、差异度评分
  remix/renderer.py          FFmpeg 预览/高清渲染与高清批次 ZIP 打包
  remix/media_probe.py       视频和音频元数据探测
  remix/splitter.py          成片代理预处理、连续帧轨道缓存和人工切点精确导出

web/                         原生 HTML/CSS/JavaScript 前端
  remix-list.html/js         混剪项目列表
  remix-project.html         独立混剪编辑页
  remix.js                   混剪编辑器交互
  remix-splitter.html/js     独立素材工作台与人工画面拆分交互
data/product_profiles.json   产品信息卡
data/jobs/                   任务输入、封面和结果
data/remix_media/            混剪原始视频和 BGM，不随仓库提交
data/remix_outputs/          混剪预览和高清成片，不随仓库提交
data/remix_splits/           源成片、代理、缩略图与拆分片段，不随仓库提交
uploads/                     网页上传与部分中间结果
AsrTools/                    独立 ASR 工具源码，不随主仓库提交
douyin-cookie-extension/     可选的 Chrome Cookie 同步扩展
```

`app_old.py` 是重构前的单文件版本，仅保留作参考，不是当前启动入口。

## 常见问题

### 启动或识别时报 `No module named 'bk_asr'`

确认存在 `AsrTools/bk_asr/`。如果是新克隆的主仓库，需要单独获取 AsrTools：

```bash
git clone https://github.com/WEIFENG2333/AsrTools.git AsrTools
```

### 提示 ffmpeg 转换失败

```bash
ffmpeg -version
ffprobe -version
```

两个命令都应能直接运行。修改 PATH 后需要重新打开终端或重启服务。

### 抖音下载失败、Cookie 过期或触发风控

- 重新登录抖音并导出新的 `cookies.txt`；
- 确认文件是 Netscape cookies.txt 格式；
- 降低单任务并发数；
- 避免多人频繁重复下载同一批链接；
- 查看页面任务日志和 `logs/` 下的 F2 日志。

### 云管家任务没有数据

- 确认详情页链接或视频 ID 能被识别；
- 确认 `YGJ_TOKEN` 未过期；
- Token 也可以在页面中临时填写；
- 查看任务日志中的接口错误。

### DeepSeek 功能不可用

- 检查 `ENABLE_DEEPSEEK=1`；
- 检查 `DEEPSEEK_API_KEY`；
- 脚本生成也可以单独配置 `SCRIPT_GEN_API_KEY`；
- 需要代理时设置 `DEEPSEEK_PROXY`；
- 修改 `.env` 后重启服务。

### 混剪无法生成组合或提示数量超过上限

- 确认每个必选结构至少有一个已启用视频素材；
- 智能混剪的镜头数不能大于该结构已启用素材数；
- 选择“不需要原声”的结构必须落在某个 BGM 区间内；
- 多段 BGM 的不同候选组不能覆盖同一个结构；
- 目标数量不能超过页面计算的视频与 BGM 唯一组合上限。

### 混剪预览或高清成片生成较慢

`REMIX_VIDEO_ENCODER=auto` 会优先使用当前 FFmpeg 支持的 NVIDIA `h264_nvenc` 或 AMD `h264_amf`，不可用时才回退 CPU `libx264`。可以先减少预生成数量和智能混剪镜头数完成筛选，再只对满意组合生成高清成片；素材时长与分辨率、目标分辨率、磁盘速度和硬件编码器可用性都会影响耗时。

### 画面拆分批量预处理失败

- 打开失败的源成片，查看页面显示的 FFmpeg 错误尾部，再点击“重试预处理”；不必重新上传；
- 批量源成片会按 `REMIX_SPLIT_WORKERS` 的并发上限处理；等待额度时，后续任务会显示为等待状态；
- 检查磁盘剩余空间、源文件是否能在本机播放，以及 `ffmpeg -version` 是否可用；
- 新代码生效前需要重启 AI HUB；重启后再重试此前失败的源成片。

### 删除源成片后，素材库片段是否还能用

可以。已保存到素材结构或已导入混剪项目的片段会保留，仍可预览、导入和参与混剪；删除操作只清理源成片、代理、缩略图和未被引用的拆分片段。

### 高清成片和 ZIP 在哪里

- 单条高清 MP4：混剪工作台对应组合卡片中的“下载高清成片”；
- 批量 ZIP：“我的任务”中的“下载 ZIP”，或“产物中心”的 ZIP 卡片；
- 服务器文件：`REMIX_OUTPUT_DIR/<用户>/<项目ID>/<批次ID>/`。

产物中心删除操作只删除 ZIP，单条 MP4 继续保留；删除整个混剪项目时，项目素材、MP4 和 ZIP 会统一清理。

### 局域网其他设备无法访问

- 设置 `APP_HOST=0.0.0.0`；
- 放行 `APP_PORT` 对应的防火墙入站规则；
- 使用部署机器的局域网 IP，而不是 `localhost`；
- 修改默认管理员密码和 `APP_SECRET` 后再开放局域网访问。

### 服务重启后运行中任务显示失败

这是当前设计：实时队列保存在内存中，重启后无法恢复。数据库会将未完成任务标记为“服务重启，运行中任务已中断”。已经写入磁盘的文件不会自动删除。

## 测试

混剪组合、画面拆分、接口、打标持久化、FFmpeg 渲染、高清任务同步和 ZIP 产物的聚焦测试：

```bash
python3 -m unittest tests.test_remix -v
```

渲染测试需要本机可以直接调用 `ffmpeg` 和 `ffprobe`。

## 已知限制

- 已支持密码哈希、登录限流、同源写请求校验和 HTTPS Cookie 配置；但尚未替换 Flask 开发服务器，也没有显式 CSRF Token 或长期公网运行守护能力。
- 输入解析主要针对 `.xlsx`；部分上传控件虽然允许 `.xls`，底层流程并不完整支持旧格式。
- 内网直链表使用固定列位置，不按表头自动识别。
- 实时任务状态保存在内存中，服务重启后不能续跑。
- `REMIX_VIDEO_ENCODER=auto` 已支持 NVIDIA `h264_nvenc` 和 AMD `h264_amf`，并在硬件编码失败时自动回退 `libx264`；Apple VideoToolbox 等其他硬件编码器尚未接入。
- 视频差异度是基于结构、素材 ID 和镜头顺序的元数据评分，不是逐帧视觉相似度分析。
- 主项目尚未声明许可证；`AsrTools/` 使用其自身许可证。

## 版本与相关文档

- 当前基线标签：`v0.1.0-m1baseline`
- [CHANGELOG](CHANGELOG.md)
- [Windows 部署说明](部署说明.md)
- [macOS 部署说明](部署说明-macOS.md)
- [结构化提示词优化备忘](结构化提示词优化备忘.md)
- [AI HUB 整体优化与混剪工作台 PRD](AIHUB-整体优化与混剪工作台-PRD.md)
- [公网部署规划](公网部署规划.md)
