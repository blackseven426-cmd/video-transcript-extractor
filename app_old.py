"""
竞品视频文案提取工具 - Web 版
运行: python app.py  然后访问 http://localhost:5678
局域网访问: set APP_HOST=0.0.0.0 后启动，用 http://服务器IP:5678 打开
"""
import os, sys, re, time, random, threading, queue, json, uuid, zipfile, subprocess, glob, sqlite3, shutil, hmac, csv
import urllib.request, urllib.parse
from functools import wraps
from xml.etree import ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, "AsrTools"))

from flask import Flask, request, Response, jsonify, send_file, render_template_string, session, redirect, url_for
import requests as _req
import openpyxl
from openpyxl.styles import Alignment
import analyze as ana
import structure as stru

ENABLE_DEEPSEEK = os.getenv("ENABLE_DEEPSEEK", "1").strip().lower() in ("1", "true", "yes", "on")
DEEPSEEK_KEY = (os.getenv("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_KEY", "")) if ENABLE_DEEPSEEK else ""
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
DEEPSEEK_PROXY = os.getenv("DEEPSEEK_PROXY", "").strip()
DEEPSEEK_PROXIES = {"http": DEEPSEEK_PROXY, "https": DEEPSEEK_PROXY} if DEEPSEEK_PROXY else None

UPLOAD_DIR = os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
DEFAULT_EXCEL = os.getenv("DEFAULT_EXCEL", "")
DEFAULT_OUTDIR = os.getenv("DEFAULT_OUTDIR", os.path.join(UPLOAD_DIR, "outputs"))
DOUYIN_COOKIE_PATH = os.getenv("DOUYIN_COOKIE_PATH", "").strip()
DB_PATH = os.getenv("APP_DB_PATH", os.path.join(BASE_DIR, "platform.db"))
JOBS_DIR = os.getenv("JOBS_DIR", os.path.join(BASE_DIR, "data", "jobs"))
APP_SECRET = os.getenv("APP_SECRET", "change-me-intranet-video-tool")
USERS_FILE = os.getenv("PLATFORM_USERS_FILE", os.path.join(BASE_DIR, "platform_users.json"))

app = Flask(__name__)
app.secret_key = APP_SECRET
_jobs = {}
_task_queue = queue.Queue()


# ── 平台层：登录、任务记录、单队列 ──────────────────────────────────────────────
def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _platform_users():
    raw = os.getenv("PLATFORM_USERS", "admin:admin123")
    users = {}
    for item in raw.split(","):
        if ":" in item:
            name, pwd = item.split(":", 1)
            name = name.strip()
            if name:
                users[name] = pwd
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users.update(json.load(f))
        except Exception:
            pass
    return users


def _save_platform_users(users):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)


def _parse_user_table(path):
    ext = os.path.splitext(path)[1].lower()
    rows = []
    if ext == ".csv":
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    else:
        wb = openpyxl.load_workbook(path, read_only=True)
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if not raw_rows:
            return {}
        header = [str(v or "").strip() for v in raw_rows[0]]
        rows = [{header[i]: row[i] if i < len(row) else "" for i in range(len(header))} for row in raw_rows[1:]]
    name_keys = {"账号", "用户名", "用户", "username", "user", "name"}
    pwd_keys = {"密码", "password", "pwd"}
    users = {}
    for row in rows:
        norm = {str(k or "").strip().lower(): v for k, v in row.items()}
        username = ""
        password = ""
        for k, v in norm.items():
            if k in name_keys:
                username = str(v or "").strip()
            if k in pwd_keys:
                password = str(v or "").strip()
        if username and password:
            users[username] = password
    return users


def _check_password(username, password):
    expected = _platform_users().get(username)
    return bool(expected) and hmac.compare_digest(expected, password or "")


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            if request.path.startswith("/api/") or request.path not in ("/", "/login"):
                return jsonify({"error": "请先登录"}), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def db_conn():
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                user TEXT NOT NULL,
                type TEXT NOT NULL,
                title TEXT,
                source_type TEXT,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                total INTEGER DEFAULT 0,
                done INTEGER DEFAULT 0,
                input_path TEXT,
                out_path TEXT,
                job_dir TEXT,
                error TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_user_time ON tasks(user, created_at DESC)")
        conn.execute(
            "UPDATE tasks SET status='error', error='服务重启，运行中任务已中断', updated_at=? "
            "WHERE status IN ('queued','running','stopping')",
            (_now(),),
        )


def update_task(job_id, **fields):
    if not fields:
        return
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [job_id]
    with db_conn() as conn:
        conn.execute(f"UPDATE tasks SET {cols} WHERE id=?", vals)


def get_task(job_id):
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None


def user_can_access(job_id):
    task = get_task(job_id)
    return task and (task["user"] == session.get("user") or session.get("user") == "admin")


def _job_dir(job_id):
    return os.path.join(JOBS_DIR, job_id)


def _copy_input_to_job(job_id, path):
    src = _clean_path(path)
    if not src or not os.path.exists(src):
        raise FileNotFoundError("Excel 文件不存在")
    os.makedirs(_job_dir(job_id), exist_ok=True)
    ext = os.path.splitext(src)[1] or ".xlsx"
    dst = os.path.join(_job_dir(job_id), "input" + ext)
    if os.path.abspath(src) != os.path.abspath(dst):
        shutil.copy2(src, dst)
    return dst


def task_worker():
    while True:
        job_id = _task_queue.get()
        job = _jobs.get(job_id)
        if not job:
            _task_queue.task_done()
            continue
        update_task(job_id, status="running")
        job["status"] = "running"
        job["queue"].put({"type": "log", "level": "info", "msg": "任务已开始处理"})
        try:
            run_extraction(job_id, job["config"])
        finally:
            _task_queue.task_done()


def start_task_worker_once():
    if getattr(start_task_worker_once, "_started", False):
        return
    start_task_worker_once._started = True
    threading.Thread(target=task_worker, daemon=True).start()

# ── Excel 解析 ────────────────────────────────────────────────────────────────
NS = {
    "ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}

def _clean_path(p):
    """清理粘贴进来的路径：去首尾空白和引号（Windows「复制为路径」会带双引号）"""
    return (p or "").strip().strip('"').strip("'").strip()

def _cell_value(c, shared):
    """提取单元格文本，支持 inlineStr / 共享字符串 / 普通值"""
    t = c.get("t", "")
    if t == "inlineStr":
        return "".join(x.text or "" for x in c.findall(".//ss:t", NS))
    v = c.find("ss:v", NS)
    if v is None or v.text is None:
        return ""
    return shared[int(v.text)] if t == "s" else v.text

def parse_excel_fast(path, limit, date_from="", date_to=""):
    df = date_from or "0000-00-00"
    dt = date_to or "9999-99-99"
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as f:
                for si in ET.parse(f).findall(".//ss:si", NS):
                    shared.append("".join(t.text or "" for t in si.findall(".//ss:t", NS)))

        sheet_file = next(n for n in zf.namelist()
                          if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
        sheet_name = sheet_file.split("/")[-1]
        rel_path = f"xl/worksheets/_rels/{sheet_name}.rels"
        rid_to_url = {}
        if rel_path in zf.namelist():
            with zf.open(rel_path) as f:
                for rel in ET.parse(f).getroot():
                    rid_to_url[rel.get("Id")] = rel.get("Target", "")

        with zf.open(sheet_file) as f:
            root = ET.parse(f).getroot()

        hl_map = {}
        for hl in root.findall(".//ss:hyperlinks/ss:hyperlink", NS):
            rid = hl.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
            hl_map[hl.get("ref", "")] = rid_to_url.get(rid, "")

        rows_data = []
        for row_el in root.findall(".//ss:sheetData/ss:row", NS):
            r_idx = int(row_el.get("r", 0))
            if r_idx == 1:
                continue
            if len(rows_data) >= limit:
                break
            cells = {}
            for c in row_el.findall("ss:c", NS):
                coord = c.get("r", "")
                col = "".join(ch for ch in coord if ch.isalpha())
                cells[col] = _cell_value(c, shared)
            # 按时间（E 列）过滤
            e = cells.get("E", "")
            if not (df <= e <= dt):
                continue
            rows_data.append((r_idx, cells))
    return rows_data, hl_map

def excel_summary(path, date_from="", date_to=""):
    """一次扫描 E 列：返回（按日期筛选后的）条数 + 整表日期范围"""
    import re as _re
    df = date_from or "0000-00-00"
    dt = date_to or "9999-99-99"
    with zipfile.ZipFile(path) as zf:
        sheet_file = next(n for n in zf.namelist()
                          if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
        with zf.open(sheet_file) as f:
            root = ET.parse(f).getroot()
    count = 0
    dmin = dmax = None
    for row_el in root.findall(".//ss:sheetData/ss:row", NS):
        if row_el.get("r") == "1":
            continue
        for c in row_el.findall("ss:c", NS):
            if "".join(ch for ch in c.get("r", "") if ch.isalpha()) == "E":
                e = (c.findtext(".//ss:t", default="", namespaces=NS) or "").strip()
                if _re.match(r"^\d{4}-\d{2}-\d{2}$", e):
                    if dmin is None or e < dmin:
                        dmin = e
                    if dmax is None or e > dmax:
                        dmax = e
                    if df <= e <= dt:
                        count += 1
                break
    return {"count": count, "date_min": dmin or "", "date_max": dmax or ""}

# ── 抖音表支持（f2 下载） ──────────────────────────────────────────────────────
def cookies_txt_to_str(cookie_path):
    """Netscape cookies.txt -> 'k=v; k=v' 字符串"""
    pairs = []
    for l in open(cookie_path, encoding="utf-8", errors="ignore"):
        if l.startswith("#") or not l.strip():
            continue
        p = l.rstrip("\n").split("\t")
        if len(p) >= 7 and "douyin" in p[0]:
            pairs.append(p[5] + "=" + p[6])
    return "; ".join(pairs)

def make_f2_config(cookie_path, out_dir):
    """生成 f2 配置文件（含 cookie），返回配置路径"""
    import yaml
    cookie = cookies_txt_to_str(cookie_path)
    conf = {"douyin": {
        "cookie": cookie, "mode": "one", "path": out_dir,
        "music": False, "cover": False, "desc": False, "folderize": False,
        "naming": "{aweme_id}", "interval": "all", "languages": "zh_CN", "lyric": False,
        "timeout": 30, "max_retries": 2, "max_connections": 3, "max_tasks": 2,
        "max_counts": 0, "page_counts": 20,
    }}
    cfg = os.path.join(out_dir, "_f2conf.yaml")
    with open(cfg, "w", encoding="utf-8") as f:
        yaml.safe_dump(conf, f, allow_unicode=True)
    return cfg

def download_douyin(url, out_dir, cfg_path):
    """用 f2 下载单个抖音视频，返回 mp4 本地路径（文件在 out_dir 子目录里，递归查找）"""
    m = re.search(r"/video/(\d+)", url)
    aid = m.group(1) if m else None
    if not aid:
        return None
    found = glob.glob(os.path.join(out_dir, "**", f"{aid}*.mp4"), recursive=True)
    if found:
        return found[0]
    try:
        subprocess.run([sys.executable, "-m", "f2", "dy", "-c", cfg_path, "-u", url],
                       capture_output=True, timeout=180)
    except Exception:
        return None
    found = glob.glob(os.path.join(out_dir, "**", f"{aid}*.mp4"), recursive=True)
    return found[0] if found else None

def parse_douyin_excel(path, limit, sheets_filter=None):
    """读抖音表（多 sheet，A标题/B抖音链接/C关键词），返回 items 列表，含 product=sheet名。
    sheets_filter: 若指定（如["造物者","蚕丝蛋白"]），只处理这些 sheet。"""
    with zipfile.ZipFile(path) as zf:
        # 读 workbook.xml.rels → rId -> 文件路径
        rid_to_file = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            with zf.open("xl/_rels/workbook.xml.rels") as f:
                for r in ET.parse(f).getroot():
                    target = r.get("Target", "")
                    full = ("xl/" + target) if not target.startswith("xl/") else target
                    rid_to_file[r.get("Id", "")] = full
        # 读 workbook.xml → 文件路径 -> sheet 显示名称
        file_to_name = {}
        if "xl/workbook.xml" in zf.namelist():
            WB_NS = {"ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                     "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
            with zf.open("xl/workbook.xml") as f:
                for sh in ET.parse(f).findall(".//ss:sheet", WB_NS):
                    rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                    name = sh.get("name", "")
                    fp = rid_to_file.get(rid, "")
                    if fp:
                        file_to_name[fp] = name

        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as f:
                for si in ET.parse(f).findall(".//ss:si", NS):
                    shared.append("".join(t.text or "" for t in si.findall(".//ss:t", NS)))
        sheets = sorted(n for n in zf.namelist()
                        if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
        items = []
        sheets_set = set(sheets_filter) if sheets_filter else None
        for sf in sheets:
            product_name = file_to_name.get(sf, sf.split("/")[-1].replace(".xml", ""))
            if sheets_set and product_name not in sheets_set:
                continue
            sn = sf.split("/")[-1]
            rid2url = {}
            rel = f"xl/worksheets/_rels/{sn}.rels"
            if rel in zf.namelist():
                with zf.open(rel) as f:
                    for r in ET.parse(f).getroot():
                        rid2url[r.get("Id")] = r.get("Target", "")
            with zf.open(sf) as f:
                root = ET.parse(f).getroot()
            hl = {}
            for h in root.findall(".//ss:hyperlinks/ss:hyperlink", NS):
                rid = h.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                hl[h.get("ref", "")] = rid2url.get(rid, "")
            for row_el in root.findall(".//ss:sheetData/ss:row", NS):
                r_idx = int(row_el.get("r", 0))
                if r_idx == 1:
                    continue
                if len(items) >= limit:
                    break
                cells = {}
                for c in row_el.findall("ss:c", NS):
                    col = "".join(ch for ch in c.get("r", "") if ch.isalpha())
                    cells[col] = _cell_value(c, shared)
                url = hl.get(f"B{r_idx}", "") or cells.get("B", "")
                if url:
                    items.append({"url": url, "title": cells.get("A", ""),
                                  "keyword": cells.get("C", ""), "product": product_name})
    return items

def count_douyin(path, sheets_filter=None):
    """抖音表视频数 = 指定（或全部）sheet 的 B 列超链接数"""
    sheets_set = set(sheets_filter) if sheets_filter else None
    n = 0
    with zipfile.ZipFile(path) as zf:
        # 读 sheet 文件名 → 显示名映射
        rid_to_file = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            with zf.open("xl/_rels/workbook.xml.rels") as f:
                for r in ET.parse(f).getroot():
                    target = r.get("Target", "")
                    full = ("xl/" + target) if not target.startswith("xl/") else target
                    rid_to_file[r.get("Id", "")] = full
        file_to_name = {}
        if "xl/workbook.xml" in zf.namelist():
            WB_NS = {"ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                     "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
            with zf.open("xl/workbook.xml") as f:
                for sh in ET.parse(f).findall(".//ss:sheet", WB_NS):
                    rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                    name = sh.get("name", "")
                    fp = rid_to_file.get(rid, "")
                    if fp:
                        file_to_name[fp] = name
        for sf in zf.namelist():
            if not (sf.startswith("xl/worksheets/sheet") and "_rels" not in sf):
                continue
            if sheets_set:
                sheet_name = file_to_name.get(sf, "")
                if sheet_name not in sheets_set:
                    continue
            with zf.open(sf) as f:
                root = ET.parse(f).getroot()
            for h in root.findall(".//ss:hyperlinks/ss:hyperlink", NS):
                if "".join(ch for ch in h.get("ref", "") if ch.isalpha()) == "B":
                    n += 1
    return n

# ── 标点 ──────────────────────────────────────────────────────────────────────
def punct_simple(segments):
    parts = []
    segs = list(segments)
    for i, seg in enumerate(segs):
        text = seg.text.strip()
        if not text:
            continue
        if text[-1] in "，。！？,.!?":
            parts.append(text)
        elif i == len(segs) - 1:
            parts.append(text + "。")
        else:
            parts.append(text + "，")
    return "".join(parts)

def punct_ai(text):
    if not DEEPSEEK_KEY:
        return text
    resp = _req.post(
        "https://api.deepseek.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
        json={
            "model": DEEPSEEK_MODEL,
            "max_tokens": 10000,
            "messages": [
                {"role": "system", "content": "你是文案标点助手。给用户的语音识别文本加上中文标点符号，保持原文内容不变，不要添加或删除任何词语，直接输出加好标点的文本。"},
                {"role": "user", "content": text}
            ]
        },
        proxies=DEEPSEEK_PROXIES,
        timeout=30
    )
    return resp.json()["choices"][0]["message"]["content"].strip()

# ── 提取任务 ──────────────────────────────────────────────────────────────────
def process_one(item, idx, total, job, out_dir, punct_mode):
    """单条视频处理，供并发调用"""
    from bk_asr import JianYingASR
    q = job["queue"]

    def log(msg, level="info"):
        q.put({"type": "log", "level": level, "msg": f"[{idx}/{total}] {msg}"})

    # 暂停等待：暂停时停在这里，不开新的一条；点继续后接着跑
    while job.get("paused") and not job.get("stop"):
        time.sleep(0.5)
    if job.get("stop"):
        return

    source_type = item.get("source_type", "direct")
    covers_dir = os.path.join(out_dir, "covers")
    os.makedirs(covers_dir, exist_ok=True)

    if source_type == "douyin":
        url = item["url"]
        m = re.search(r"/video/(\d+)", url)
        aid = m.group(1) if m else f"row{idx}"
        safe_name = aid
        mp3_path = os.path.join(out_dir, aid + ".mp3")
        cover_path = os.path.join(covers_dir, aid + ".jpg")
        log((item.get("title") or url)[:45])
        t0 = time.time()
        mp4_path = download_douyin(url, out_dir, item.get("f2cfg"))
        if mp4_path:
            log(f"下载完成 {os.path.getsize(mp4_path)/1024/1024:.1f}MB  {time.time()-t0:.1f}s")
        else:
            log("抖音下载失败（cookie 可能过期或被风控）", "error")
    else:
        c_url     = item["c_url"]
        raw_name  = urllib.parse.unquote(c_url.split("/")[-1])
        base_name = re.sub(r'[\\/:*?"<>|]', "_", raw_name)
        # 加行号前缀，保证本地文件名唯一——避免不同视频 basename 碰撞导致串内容/重复
        safe_name = f"{item['r_idx']}_{base_name}"
        mp4_path  = os.path.join(out_dir, safe_name)
        mp3_path  = os.path.splitext(mp4_path)[0] + ".mp3"
        cover_path = os.path.join(covers_dir, os.path.splitext(safe_name)[0] + ".jpg")
        log(base_name[:55])
        if not os.path.exists(mp4_path):
            parsed  = urllib.parse.urlparse(c_url)
            enc_url = parsed._replace(path=urllib.parse.quote(parsed.path, safe="/")).geturl()
            t0 = time.time()
            try:
                urllib.request.urlretrieve(enc_url, mp4_path)
                log(f"下载完成 {os.path.getsize(mp4_path)/1024/1024:.1f}MB  {time.time()-t0:.1f}s")
            except Exception as e:
                log(f"下载失败: {e}", "error")
                return

    # 提音频 + 首帧封面 + ASR（mp4 不存在则跳过，输出空文案）
    transcript = ""
    if mp4_path and os.path.exists(mp4_path):
        if not os.path.exists(mp3_path):
            os.system(f'ffmpeg -i "{mp4_path}" -vn -ar 16000 -ac 1 -ab 128k "{mp3_path}" -y -loglevel quiet')
        if not os.path.exists(cover_path):
            os.system(f'ffmpeg -i "{mp4_path}" -frames:v 1 -q:v 3 -vf scale=360:-1 "{cover_path}" -y -loglevel quiet')
        t0 = time.time()
        try:
            asr = JianYingASR(mp3_path)
            asr.tdid = str(random.randint(1000000000000000, 9999999999999999))
            asr_result = asr.run()
            if punct_mode == "simple":
                transcript = punct_simple(asr_result)
                log(f"完成 {len(transcript)} 字（简单标点）{time.time()-t0:.1f}s")
            elif punct_mode == "ai":
                transcript = "".join(seg.text for seg in asr_result)
                log("识别完成，AI 加标点...")
                transcript = punct_ai(transcript)
                log(f"完成 {len(transcript)} 字  {time.time()-t0:.1f}s")
            else:
                transcript = "".join(seg.text for seg in asr_result)
                log(f"完成 {len(transcript)} 字  {time.time()-t0:.1f}s")
        except Exception as e:
            log(f"识别失败: {e}", "error")
            transcript = ""

    has_cover = os.path.exists(cover_path)
    cover_url = ("/cover?path=" + urllib.parse.quote(cover_path)) if has_cover else ""
    if source_type == "douyin":
        row = {
            "产品":     item.get("product", ""),
            "标题":     item.get("title", ""),
            "抖音链接": item["url"],
            "关键词":   item.get("keyword", ""),
            "文案":     transcript,
            "封面":     cover_path if has_cover else "",
            "cover_url": cover_url,
        }
    else:
        cells = item["cells"]
        row = {
            "曝光":     cells.get("D", ""),
            "时间":     cells.get("E", ""),
            "三级类目": cells.get("F", ""),
            "二级类目": cells.get("G", ""),
            "一级类目": cells.get("H", ""),
            "抖音链接": item["b_url"],
            "文案":     transcript,
            "封面":     cover_path if has_cover else "",
            "cover_url": cover_url,
        }
    with job["lock"]:
        job["results"].append(row)
        done = len(job["results"])
    update_task(job.get("id", ""), done=done)
    q.put({"type": "result", "row": row, "current": done})

    # 处理完立即删除 mp4/mp3，节省磁盘（封面 jpg 保留）
    for f in (mp4_path, mp3_path):
        try:
            if f and os.path.exists(f):
                os.remove(f)
        except Exception:
            pass


def run_extraction(job_id, config):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    job = _jobs[job_id]
    q   = job["queue"]

    def log(msg, level="info"):
        q.put({"type": "log", "level": level, "msg": msg})

    try:
        excel_path   = _clean_path(config["excel_path"])
        out_dir      = config["out_dir"]
        limit        = int(config["limit"])
        punct_mode   = config.get("punct_mode", "ai")
        concurrency  = int(config.get("concurrency", 3))
        date_from    = config.get("date_from", "").strip()
        date_to      = config.get("date_to", "").strip()

        os.makedirs(out_dir, exist_ok=True)
        os.makedirs(os.path.join(out_dir, "covers"), exist_ok=True)
        source_type = config.get("source_type", "direct")
        if source_type == "douyin":
            cookie_path = (config.get("cookie_path", "") or DOUYIN_COOKIE_PATH).strip()
            if not cookie_path or not os.path.exists(cookie_path):
                log("抖音模式需要有效的 cookie 文件路径", "error")
                job["status"] = "error"; q.put({"type": "done"}); return
            f2cfg = make_f2_config(cookie_path, out_dir)
            sheets_filter = config.get("sheets_filter") or None
            sf_desc = f"，sheet：{'/'.join(sheets_filter)}" if sheets_filter else ""
            log(f"解析抖音表，读取 {limit} 条{sf_desc}...")
            items = []
            seen_urls = set()
            for it in parse_douyin_excel(excel_path, limit, sheets_filter=sheets_filter):
                if it["url"] in seen_urls:
                    continue
                seen_urls.add(it["url"])
                items.append({"source_type": "douyin", "url": it["url"],
                              "title": it["title"], "keyword": it["keyword"],
                              "product": it.get("product", ""), "f2cfg": f2cfg})
        else:
            rng = f"，时间 {date_from or '不限'} ~ {date_to or '不限'}" if (date_from or date_to) else ""
            log(f"解析 Excel，读取 {limit} 条{rng}...")
            rows_data, hl_map = parse_excel_fast(excel_path, limit, date_from, date_to)
            items = []
            seen_urls = set()
            for r_idx, cells in rows_data:
                c_url = hl_map.get(f"C{r_idx}", "")
                b_url = hl_map.get(f"B{r_idx}", "")
                if c_url and c_url not in seen_urls:
                    seen_urls.add(c_url)
                    items.append({"source_type": "direct", "r_idx": r_idx, "c_url": c_url, "b_url": b_url, "cells": cells})

        log(f"共 {len(items)} 条，并发数 {concurrency}，开始处理")
        q.put({"type": "total", "total": len(items)})
        update_task(job_id, total=len(items), done=0)

        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = {
                executor.submit(process_one, item, i, len(items), job, out_dir, punct_mode): item
                for i, item in enumerate(items, 1)
            }
            for future in as_completed(futures):
                if job.get("stop"):
                    executor.shutdown(wait=False, cancel_futures=True)
                    log("已停止", "warn")
                    break
                try:
                    future.result()
                except Exception as e:
                    log(f"任务异常: {e}", "error")

        # 保存 Excel
        if job["results"]:
            out_path = os.path.join(out_dir, f"文案提取结果_{time.strftime('%m%d_%H%M')}.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "文案"
            if source_type == "douyin":
                cols = ["封面", "产品", "标题", "抖音链接", "关键词", "文案"]
            else:
                cols = ["封面", "曝光", "时间", "三级类目", "二级类目", "一级类目", "抖音链接", "文案"]
            ws.append(cols)
            for r in job["results"]:
                ws.append(["" if c == "封面" else r.get(c, "") for c in cols])
            # 封面列写成可点击打开本地图片的超链接
            cover_col = openpyxl.utils.get_column_letter(cols.index("封面") + 1)
            for i, r in enumerate(job["results"], start=2):
                cp = r.get("封面")
                cell = ws[f"{cover_col}{i}"]
                if cp:
                    cell.value = "查看封面"
                    cell.hyperlink = "file:///" + cp.replace("\\", "/")
                    cell.style = "Hyperlink"
            ws.column_dimensions[cover_col].width = 12
            cl = openpyxl.utils.get_column_letter(cols.index("文案") + 1)
            ws.column_dimensions[cl].width = 80
            for cell in ws[cl][1:]:
                cell.alignment = Alignment(wrap_text=True)
            wb.save(out_path)
            job["out_path"] = out_path
            update_task(job_id, out_path=out_path)
            log(f"✓ Excel 已保存: {out_path}", "success")

        job["status"] = "done"
        update_task(job_id, status="done", done=len(job["results"]), out_path=job.get("out_path", ""))
        q.put({"type": "done"})

    except Exception as e:
        log(f"任务出错: {e}", "error")
        job["status"] = "error"
        update_task(job_id, status="error", error=str(e), done=len(job.get("results", [])))
        q.put({"type": "done"})


# ── 文案结构化任务 ──────────────────────────────────────────────────────────────
def _read_result_rows(path, dedup_col="抖音链接"):
    """读取文案提取结果 Excel，返回行字典列表，可按某列去重"""
    wb = openpyxl.load_workbook(path, read_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    header = list(next(it))
    di = header.index(dedup_col) if (dedup_col and dedup_col in header) else None
    out, seen = [], set()
    for row in it:
        d = {header[i]: (row[i] if i < len(row) else "") for i in range(len(header))}
        if not d.get("文案"):
            continue
        if di is not None and di < len(row) and row[di]:
            if row[di] in seen:
                continue
            seen.add(row[di])
        out.append(d)
    wb.close()
    return out

def _structure_one_job(d, total, job):
    q = job["queue"]
    while job.get("paused") and not job.get("stop"):
        time.sleep(0.5)
    if job.get("stop"):
        return
    res = stru.structure_one(d.get("文案", ""))
    row = {k: d.get(k, "") for k in ["曝光", "时间", "三级类目", "二级类目", "一级类目", "抖音链接", "文案"]}
    row.update({f: res.get(f, "") for f in stru.FIELDS})
    row["结构序列"] = res.get("结构序列", "")
    row["备注"] = res.get("备注", "")
    with job["lock"]:
        job["results"].append(row)
        done = len(job["results"])
    q.put({"type": "log", "level": "info", "msg": f"[{done}/{total}] {row['结构序列'] or '（未识别出结构）'}"})
    q.put({"type": "result", "row": row, "current": done})

def run_structure(job_id, config):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from collections import Counter
    job = _jobs[job_id]
    q = job["queue"]
    def log(m, l="info"):
        q.put({"type": "log", "level": l, "msg": m})
    try:
        path = _clean_path(config["excel_path"])
        limit = int(config["limit"])
        conc = int(config.get("concurrency", 20))
        dedup = config.get("dedup", True)
        if not os.path.exists(path):
            log("结果文件不存在", "error"); job["status"] = "error"; q.put({"type": "done"}); return
        rows = _read_result_rows(path, "抖音链接" if dedup else None)[:limit]
        log(f"共 {len(rows)} 条文案，并发 {conc}，开始结构化（DeepSeek）")
        q.put({"type": "total", "total": len(rows)})
        with ThreadPoolExecutor(max_workers=conc) as ex:
            futs = [ex.submit(_structure_one_job, d, len(rows), job) for d in rows]
            for f in as_completed(futs):
                if job.get("stop"):
                    ex.shutdown(wait=False, cancel_futures=True); log("已停止", "warn"); break
                try:
                    f.result()
                except Exception as e:
                    log(f"异常: {e}", "error")
        job["seq_counter"] = Counter(r["结构序列"] for r in job["results"] if r.get("结构序列")).most_common()
        if job["results"]:
            out = os.path.join(os.path.dirname(path), f"文案结构化_{time.strftime('%m%d_%H%M')}.xlsx")
            wb = openpyxl.Workbook(); ws = wb.active; ws.title = "结构化"
            cols = ["曝光", "时间", "三级类目", "二级类目", "一级类目", "抖音链接", "文案"] + stru.FIELDS + ["结构序列", "备注"]
            ws.append(cols)
            for r in job["results"]:
                ws.append([r.get(c, "") for c in cols])
            ws.column_dimensions[openpyxl.utils.get_column_letter(cols.index("文案") + 1)].width = 50
            wb.save(out); job["out_path"] = out
            log(f"✓ 已保存: {out}", "success")
        job["status"] = "done"; q.put({"type": "done"})
    except Exception as e:
        log(f"任务出错: {e}", "error"); job["status"] = "error"; q.put({"type": "done"})


# ── Flask 路由 ────────────────────────────────────────────────────────────────
@app.before_request
def require_login_for_app():
    if request.endpoint in ("login",):
        return None
    if not session.get("user"):
        if request.path == "/":
            return redirect(url_for("login"))
        return jsonify({"error": "请先登录"}), 401
    return None


@app.route("/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        if _check_password(username, password):
            session["user"] = username
            return redirect(url_for("index"))
        err = "账号或密码不正确"
    return render_template_string(LOGIN_HTML, error=err)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return render_template_string(HTML,
        default_excel=DEFAULT_EXCEL,
        default_outdir=DEFAULT_OUTDIR,
        deepseek_enabled=bool(DEEPSEEK_KEY),
        has_server_cookie=bool(DOUYIN_COOKIE_PATH),
        current_user=session.get("user", ""),
        is_admin=session.get("user") == "admin")

@app.route("/start", methods=["POST"])
def start():
    config = request.json or {}
    job_id = str(uuid.uuid4())
    try:
        input_path = _copy_input_to_job(job_id, config.get("excel_path", ""))
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    job_dir = _job_dir(job_id)
    config["excel_path"] = input_path
    config["out_dir"] = job_dir
    title = os.path.basename(input_path)
    os.makedirs(job_dir, exist_ok=True)
    with db_conn() as conn:
        conn.execute("""
            INSERT INTO tasks(id,user,type,title,source_type,status,created_at,updated_at,input_path,job_dir)
            VALUES(?,?,?,?,?,?,?,?,?,?)
        """, (job_id, session["user"], "extract", title, config.get("source_type", ""), "queued", _now(), _now(), input_path, job_dir))
    _jobs[job_id] = {
        "id": job_id, "queue": queue.Queue(), "results": [], "status": "queued",
        "stop": False, "paused": False, "lock": threading.Lock(), "type": "extract",
        "config": config, "user": session["user"],
    }
    _task_queue.put(job_id)
    return jsonify({"job_id": job_id, "status": "queued"})

@app.route("/start_structure", methods=["POST"])
def start_structure():
    if not DEEPSEEK_KEY:
        return jsonify({"error": "服务器未启用 DeepSeek，文案结构化不可用"}), 400
    config = request.json
    for jid, j in _jobs.items():
        if j.get("status") == "running" and j.get("type") == "structure":
            return jsonify({"error": "已有结构化任务在运行，请先停止或等它跑完", "running_job": jid}), 409
    job_id = str(uuid.uuid4())
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (job_id, session["user"], "structure", "文案结构化", "running", _now(), _now()),
        )
    _jobs[job_id] = {"queue": queue.Queue(), "results": [], "status": "running", "stop": False, "paused": False, "lock": threading.Lock(), "type": "structure", "user": session["user"]}
    threading.Thread(target=run_structure, args=(job_id, config), daemon=True).start()
    return jsonify({"job_id": job_id})

@app.route("/structure_template", methods=["POST"])
def structure_template():
    if not DEEPSEEK_KEY:
        return jsonify({"error": "服务器未启用 DeepSeek，模板提炼不可用"}), 400
    data = request.get_json(force=True) or {}
    job = _jobs.get(data.get("job_id"))
    if not job or not job.get("results"):
        return jsonify({"error": "请先完成结构化"}), 400
    seqc = job.get("seq_counter") or []
    samples, seen = [], set()
    for r in job["results"]:
        s = r.get("结构序列")
        if s and s not in seen:
            seen.add(s); samples.append((s, r.get("文案", "")))
    try:
        return jsonify({"text": stru.summarize_templates(seqc, samples), "dist": seqc[:15]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/stream/<job_id>")
def stream(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    def generate():
        if job_id not in _jobs:
            yield 'data: {"type":"error","msg":"job not found"}\n\n'
            return
        q = _jobs[job_id]["queue"]
        while True:
            try:
                msg = q.get(timeout=25)
                yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                if msg.get("type") == "done":
                    break
            except:
                yield 'data: {"type":"ping"}\n\n'
    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/status/<job_id>")
def status(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    job = _jobs.get(job_id)
    task = get_task(job_id) or {}
    if not job:
        return jsonify({
            "status": task.get("status", "unknown"),
            "results": [],
            "out_path": task.get("out_path", ""),
            "total": task.get("total", 0),
            "done": task.get("done", 0),
            "paused": False,
        })
    return jsonify({
        "status":   job["status"],
        "results":  job["results"],
        "out_path": job.get("out_path", "") or task.get("out_path", ""),
        "total":    len(job["results"]),
        "done":     len(job["results"]),
        "paused":   job.get("paused", False),
    })

@app.route("/stop/<job_id>", methods=["POST"])
def stop_job(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    if job_id in _jobs:
        _jobs[job_id]["stop"] = True
        _jobs[job_id]["paused"] = False
        update_task(job_id, status="stopping")
    return jsonify({"ok": True})

@app.route("/pause/<job_id>", methods=["POST"])
def pause_job(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    if job_id in _jobs:
        _jobs[job_id]["paused"] = True
    return jsonify({"ok": True})

@app.route("/resume/<job_id>", methods=["POST"])
def resume_job(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    if job_id in _jobs:
        _jobs[job_id]["paused"] = False
    return jsonify({"ok": True})

@app.route("/download/<job_id>")
def download(job_id):
    if not user_can_access(job_id):
        return "not found", 404
    task = get_task(job_id) or {}
    p = (_jobs.get(job_id) or {}).get("out_path") or task.get("out_path")
    if not p or not os.path.exists(p):
        return "file not ready", 404
    return send_file(p, as_attachment=True, download_name=os.path.basename(p))


@app.route("/convert_excel_to_jsonl", methods=["POST"])
def convert_excel_to_jsonl():
    data = request.get_json(force=True) or {}
    path = _clean_path(data.get("excel_path", ""))
    if not path or not os.path.exists(path):
        return jsonify({"error": "文件不存在"}), 400
    try:
        wb = openpyxl.load_workbook(path, read_only=True)
        ws = wb.active
        headers = [str(c.value or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1))]
        def col(name):
            return headers.index(name) if name in headers else -1
        if col("文案") < 0:
            return jsonify({"error": 'Excel 中没有"文案"列'}), 400
        lines = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            text = str(row[col("文案")] or "").strip()
            if not text:
                continue
            def get(name, fallback=None):
                i = col(name)
                v = str(row[i] or "").strip() if i >= 0 else ""
                if not v and fallback:
                    i2 = col(fallback)
                    v = str(row[i2] or "").strip() if i2 >= 0 else ""
                return v
            # 兼容旧格式：卖点→金句，背书追加到金句
            jinsens_str = get("金句", "卖点")
            bei_shu = get("背书") if col("金句") < 0 else ""
            if bei_shu:
                jinsens_str = "｜".join(filter(None, [jinsens_str, bei_shu]))
            hooks = [h for h in get("钩子").split("｜") if h.strip()]
            jinsens = [j for j in jinsens_str.split("｜") if j.strip()]
            seq = [s for s in get("结构序列").split("→") if s.strip()]
            assistant_out = {
                "钩子": hooks, "痛点": get("痛点"),
                "金句": jinsens, "买点": get("买点"),
                "促单": get("促单"), "结构序列": seq, "备注": get("备注"),
            }
            lines.append(json.dumps({
                "messages": [
                    {"role": "system", "content": stru._STRUCT_SYS.strip()},
                    {"role": "user", "content": text},
                    {"role": "assistant", "content": json.dumps(assistant_out, ensure_ascii=False)},
                ]
            }, ensure_ascii=False))
        wb.close()
        if not lines:
            return jsonify({"error": "没有可转换的行（文案列全为空）"}), 400
        fname = f"训练集_{time.strftime('%m%d_%H%M')}.jsonl"
        return Response("\n".join(lines), mimetype="application/jsonl",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}",
                                 "X-Row-Count": str(len(lines))})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/export_training/<job_id>")
def export_training(job_id):
    if not user_can_access(job_id):
        return "not found", 404
    job = _jobs.get(job_id)
    if not job or not job.get("results"):
        return "no results", 404
    lines = []
    for row in job["results"]:
        text = row.get("文案", "").strip()
        if not text or row.get("_error"):
            continue
        hooks = [h for h in row.get("钩子", "").split("｜") if h.strip()]
        jinsens = [j for j in row.get("金句", "").split("｜") if j.strip()]
        seq = [s for s in row.get("结构序列", "").split("→") if s.strip()]
        assistant_out = {
            "钩子": hooks,
            "痛点": row.get("痛点", ""),
            "金句": jinsens,
            "买点": row.get("买点", ""),
            "促单": row.get("促单", ""),
            "结构序列": seq,
            "备注": row.get("备注", ""),
        }
        lines.append(json.dumps({
            "messages": [
                {"role": "system", "content": stru._STRUCT_SYS.strip()},
                {"role": "user", "content": text},
                {"role": "assistant", "content": json.dumps(assistant_out, ensure_ascii=False)},
            ]
        }, ensure_ascii=False))
    if not lines:
        return "no valid rows", 404
    content = "\n".join(lines)
    fname = f"训练集_{time.strftime('%m%d_%H%M')}.jsonl"
    return Response(
        content,
        mimetype="application/jsonl",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )


@app.route("/tasks")
def tasks():
    params = () if session.get("user") == "admin" else (session["user"],)
    sql = "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100" if session.get("user") == "admin" else "SELECT * FROM tasks WHERE user=? ORDER BY created_at DESC LIMIT 100"
    with db_conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return jsonify({"tasks": rows})


@app.route("/users")
def users():
    if session.get("user") != "admin":
        return jsonify({"error": "仅管理员可用"}), 403
    return jsonify({"users": sorted(_platform_users().keys())})


@app.route("/upload_users", methods=["POST"])
def upload_users():
    if session.get("user") != "admin":
        return jsonify({"error": "仅管理员可用"}), 403
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".xlsx", ".xls", ".csv")):
        return jsonify({"error": "请上传 xlsx/xls/csv 用户表"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = os.path.splitext(f.filename)[1].lower()
    save_path = os.path.join(UPLOAD_DIR, f"用户表_{time.strftime('%m%d_%H%M%S')}{ext}")
    f.save(save_path)
    try:
        new_users = _parse_user_table(save_path)
        if not new_users:
            return jsonify({"error": "未识别到账号和密码列，请使用表头：账号、密码"}), 400
        users = _platform_users()
        users.update(new_users)
        _save_platform_users(users)
        return jsonify({"ok": True, "count": len(new_users), "users": sorted(users.keys())})
    except Exception as e:
        return jsonify({"error": f"解析失败: {e}"}), 400

@app.route("/upload", methods=["POST"])
def upload():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".xlsx", ".xls")):
        return jsonify({"error": "请上传 xlsx 文件"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    save_path = os.path.join(UPLOAD_DIR, f"素材_{time.strftime('%m%d_%H%M%S')}.xlsx")
    f.save(save_path)
    source_type = request.form.get("source_type", "direct")
    try:
        if source_type == "douyin":
            info = {"count": count_douyin(save_path), "date_min": "", "date_max": ""}
        else:
            info = excel_summary(save_path)
    except Exception as e:
        os.remove(save_path)
        return jsonify({"error": f"解析失败: {e}"}), 400
    info["path"] = save_path
    return jsonify(info)

@app.route("/count")
def count():
    p = _clean_path(request.args.get("excel_path", ""))
    if not p or not os.path.exists(p):
        return jsonify({"error": "文件不存在"}), 404
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    source_type = request.args.get("source_type", "direct")
    try:
        if source_type == "douyin":
            sheets_raw = request.args.get("sheets", "").strip()
            sheets_filter = [s for s in sheets_raw.split("|") if s] if sheets_raw else None
            return jsonify({"count": count_douyin(p, sheets_filter), "date_min": "", "date_max": ""})
        return jsonify(excel_summary(p, date_from, date_to))
    except Exception as e:
        return jsonify({"error": str(e)}), 500

_analysis = {"path": None}

@app.route("/upload_result", methods=["POST"])
def upload_result():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".xlsx"):
        return jsonify({"error": "请上传 xlsx 文件"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    save_path = os.path.join(UPLOAD_DIR, f"结果_{time.strftime('%m%d_%H%M%S')}.xlsx")
    f.save(save_path)
    return jsonify({"path": save_path})

@app.route("/excel_sheets", methods=["POST"])
def excel_sheets_route():
    data = request.get_json(force=True) or {}
    p = _clean_path(data.get("excel_path") or "")
    if not p or not os.path.exists(p):
        return jsonify({"sheets": []})
    try:
        with zipfile.ZipFile(p) as zf:
            rid_to_file = {}
            if "xl/_rels/workbook.xml.rels" in zf.namelist():
                with zf.open("xl/_rels/workbook.xml.rels") as f:
                    for r in ET.parse(f).getroot():
                        target = r.get("Target", "")
                        full = ("xl/" + target) if not target.startswith("xl/") else target
                        rid_to_file[r.get("Id", "")] = full
            sheets = []
            if "xl/workbook.xml" in zf.namelist():
                WB_NS = {"ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                         "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
                with zf.open("xl/workbook.xml") as f:
                    for sh in ET.parse(f).findall(".//ss:sheet", WB_NS):
                        name = sh.get("name", "")
                        if name:
                            sheets.append(name)
        return jsonify({"sheets": sheets})
    except Exception as e:
        return jsonify({"sheets": [], "error": str(e)})

@app.route("/analyze_products", methods=["POST"])
def analyze_products_route():
    data = request.get_json(force=True) or {}
    p = _clean_path(data.get("excel_path") or "")
    if not p or not os.path.exists(p):
        return jsonify({"products": []})
    try:
        wb = openpyxl.load_workbook(p, read_only=True)
        ws = wb.active
        header = [c.value for c in next(ws.iter_rows(max_row=1))]
        if "产品" not in header:
            wb.close()
            return jsonify({"products": []})
        pi = header.index("产品")
        products = set()
        for row in ws.iter_rows(min_row=2, values_only=True):
            if pi < len(row) and row[pi]:
                products.add(str(row[pi]))
        wb.close()
        return jsonify({"products": sorted(products)})
    except Exception as e:
        return jsonify({"products": [], "error": str(e)})

@app.route("/analyze", methods=["POST"])
def analyze_route():
    data = request.get_json(force=True) or {}
    p = _clean_path(data.get("excel_path") or "")
    if not p or not os.path.exists(p):
        return jsonify({"error": "文件不存在"}), 404
    dedup = data.get("dedup", True)
    products_filter = data.get("products") or []
    try:
        items, dup = ana.read_texts_from_excel(
            p,
            dedup_col="抖音链接" if dedup else None,
            product_filter=products_filter if products_filter else None,
        )
        res = ana.analyze_texts(items)
        out = os.path.join(os.path.dirname(p), f"文案分析_{time.strftime('%m%d_%H%M')}.xlsx")
        ana.save_analysis_excel(res, out)
        _analysis["path"] = out
        res["out_path"] = out
        res["deduped"] = dup
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _build_corpus(sentences, phrases):
    lines = ["【高频整句】（出现视频数 / 曝光总和）"]
    for s in sentences[:120]:
        lines.append(f"{s[1]}次 曝光{s[2]}　{s[0]}")
    lines.append("\n【高频话术片段】（出现视频数 / 曝光总和）")
    for p in phrases[:200]:
        lines.append(f"{p[2]}次 曝光{p[3]}　{p[0]}")
    return "\n".join(lines)

_AI_SYS = (
    "你是带货短视频文案分析专家。下面是从大量竞品带货视频文案中统计出的高频整句和高频话术片段，"
    "每条前面的数字是它出现在多少条视频里。请基于这些真实数据做分析。"
)
_AI_SUMMARY_TASK = (
    "请输出一份分析报告，用 Markdown，包含三部分：\n"
    "1. 话术分类：把高频话术按作用归类（开场钩子 / 痛点制造 / 卖点表达 / 信任背书 / 价格促单 / 催单逼单 等），"
    "每类列出最高频的几条代表话术（带大致频次）。\n"
    "2. 同义合并：把意思相同、说法不同的话术合并，指出每组里最高频的表达。\n"
    "3. 爆款套路总结：总结最常见的开场钩子套路、脚本结构、卖点表达公式，给出可直接套用的模板。\n"
    "简洁、可执行，不要复述原始数据。"
)

@app.route("/ai_summary", methods=["POST"])
def ai_summary():
    data = request.get_json(force=True) or {}
    sentences = data.get("sentences", [])
    phrases = data.get("phrases", [])
    question = (data.get("question") or "").strip()
    if not sentences and not phrases:
        return jsonify({"error": "请先在上方完成文案分析"}), 400
    if not DEEPSEEK_KEY:
        return jsonify({"error": "服务器未配置 DEEPSEEK_API_KEY，无法使用 AI 总结"}), 400
    corpus = _build_corpus(sentences, phrases)
    if question:
        user_content = f"{corpus}\n\n基于以上高频话术数据回答：{question}"
    else:
        user_content = f"{corpus}\n\n{_AI_SUMMARY_TASK}"
    try:
        resp = _req.post(
            "https://api.deepseek.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
            json={
                "model": DEEPSEEK_MODEL,
                "max_tokens": 10000,
                "messages": [
                    {"role": "system", "content": _AI_SYS},
                    {"role": "user", "content": user_content},
                ],
            },
            proxies=DEEPSEEK_PROXIES,
            timeout=120,
        )
        j = resp.json()
        if "choices" not in j:
            return jsonify({"error": f"DeepSeek 返回异常：{str(j)[:200]}"}), 500
        text = j["choices"][0]["message"]["content"].strip()
        finish = j["choices"][0].get("finish_reason")
        if finish == "length":
            text += "\n\n⚠️（内容较长被截断，可在追问里让它继续）"
        return jsonify({"text": text})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/download_analysis")
def download_analysis():
    p = _analysis.get("path")
    if not p or not os.path.exists(p):
        return "file not ready", 404
    return send_file(p, as_attachment=True, download_name=os.path.basename(p))

@app.route("/cover")
def cover():
    p = request.args.get("path", "")
    # 仅允许 covers 目录下的 jpg，防止任意文件读取
    if not p or "covers" not in p or not p.lower().endswith(".jpg") or not os.path.exists(p):
        return "not found", 404
    return send_file(p, mimetype="image/jpeg")

# ── HTML ──────────────────────────────────────────────────────────────────────
LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 - 视频文案提取</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0f1117;color:#e2e8f0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px}
  .login{width:100%;max-width:360px;background:#1e2130;border:1px solid #2d3348;border-radius:12px;padding:24px}
  h1{font-size:20px;margin-bottom:18px}
  label{font-size:12px;color:#94a3b8;display:block;margin:12px 0 6px}
  input{width:100%;background:#131620;border:1px solid #2d3348;border-radius:8px;padding:10px 12px;color:#e2e8f0;outline:none}
  input:focus{border-color:#6366f1}
  button{width:100%;margin-top:18px;padding:10px;border-radius:8px;border:none;background:#6366f1;color:white;font-weight:600;cursor:pointer}
  .err{color:#ef4444;font-size:12px;margin-top:10px;min-height:18px}
  .hint{color:#64748b;font-size:12px;margin-top:14px;line-height:1.6}
</style>
</head>
<body>
  <form class="login" method="post">
    <h1>视频文案提取平台</h1>
    <label>账号</label>
    <input name="username" autocomplete="username" autofocus>
    <label>密码</label>
    <input name="password" type="password" autocomplete="current-password">
    <button type="submit">登录</button>
    <div class="err">{{ error }}</div>
    <div class="hint">默认账号由服务器环境变量 PLATFORM_USERS 配置，例如 admin:密码,user1:密码。</div>
  </form>
</body>
</html>"""


HTML = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>视频文案提取</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  .cover-thumb{width:64px;height:auto;max-height:96px;border-radius:6px;object-fit:cover;display:block;cursor:pointer;transition:transform .15s}
  .cover-thumb:hover{transform:scale(1.05)}
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0f1117;color:#e2e8f0;min-height:100vh}
  .app{max-width:1200px;margin:0 auto;padding:24px 16px}
  h1{font-size:20px;font-weight:600;color:#f8fafc;margin-bottom:24px;display:flex;align-items:center;gap:8px}
  h1 span{font-size:22px}

  /* 设置面板 */
  .settings{background:#1e2130;border:1px solid #2d3348;border-radius:12px;padding:20px;margin-bottom:20px}
  .settings h2{font-size:13px;font-weight:600;color:#94a3b8;text-transform:uppercase;letter-spacing:.05em;margin-bottom:16px}
  .form-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  .form-group{display:flex;flex-direction:column;gap:6px}
  .form-group.full{grid-column:1/-1}
  label{font-size:12px;color:#94a3b8;font-weight:500}
  input,select{background:#131620;border:1px solid #2d3348;border-radius:8px;padding:9px 12px;color:#e2e8f0;font-size:13px;outline:none;transition:border-color .15s}
  input:focus,select:focus{border-color:#6366f1}
  select option{background:#1e2130}
  input[type=date]{color-scheme:dark;cursor:pointer}
  input[type=date]::-webkit-calendar-picker-indicator{filter:invert(.8);opacity:.8;cursor:pointer}

  /* 按钮 */
  .actions{display:flex;gap:10px;margin-bottom:20px}
  button{padding:10px 20px;border-radius:8px;border:none;font-size:13px;font-weight:600;cursor:pointer;transition:all .15s}
  #btn-start{background:#6366f1;color:#fff}
  #btn-start:hover{background:#5558e8}
  #btn-start:disabled{background:#2d3348;color:#64748b;cursor:default}
  #btn-stop{background:#1e2130;border:1px solid #ef4444;color:#ef4444;display:none}
  #btn-stop:hover{background:#ef44441a}
  #btn-download{background:#1e2130;border:1px solid #10b981;color:#10b981;display:none}
  #btn-download:hover{background:#10b9811a}

  /* 进度 */
  .progress-wrap{margin-bottom:8px}
  .progress-bar-bg{background:#1e2130;border-radius:99px;height:6px;overflow:hidden}
  .progress-bar{height:100%;background:linear-gradient(90deg,#6366f1,#8b5cf6);border-radius:99px;transition:width .3s;width:0%}
  .progress-text{font-size:12px;color:#64748b;margin-top:6px}

  /* 日志 */
  .log-box{background:#131620;border:1px solid #2d3348;border-radius:10px;padding:14px;height:200px;overflow-y:auto;font-family:'Cascadia Code','Fira Code',monospace;font-size:12px;line-height:1.7;margin-bottom:20px}
  .log-info{color:#94a3b8}
  .log-success{color:#10b981}
  .log-error{color:#ef4444}
  .log-warn{color:#f59e0b}

  /* 结果表格 */
  .result-header{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}
  .result-header h2{font-size:14px;font-weight:600;color:#e2e8f0}
  .result-count{font-size:12px;color:#64748b}
  .table-wrap{overflow-x:auto;border:1px solid #2d3348;border-radius:10px}
  table{width:100%;border-collapse:collapse;font-size:12px}
  th{background:#1e2130;padding:10px 12px;text-align:left;color:#94a3b8;font-weight:600;white-space:nowrap;border-bottom:1px solid #2d3348}
  td{padding:10px 12px;border-bottom:1px solid #1e2130;vertical-align:top;color:#cbd5e1}
  tr:last-child td{border-bottom:none}
  tr:hover td{background:#1a1f2e}
  .td-copy{color:#94a3b8}
  .td-transcript{max-width:500px;line-height:1.6;white-space:pre-wrap;word-break:break-all}
  .copy-btn{background:none;border:1px solid #2d3348;border-radius:4px;padding:2px 8px;font-size:11px;color:#64748b;cursor:pointer}
  .copy-btn:hover{border-color:#6366f1;color:#6366f1}
  a.douyin-link{color:#6366f1;text-decoration:none;font-size:11px}
  a.douyin-link:hover{text-decoration:underline}
  .empty{text-align:center;padding:48px;color:#334155;font-size:13px}
  .tabnav{display:flex;gap:8px;margin-bottom:18px;border-bottom:1px solid #2d3348}
  .tab-btn{background:none;border:none;border-bottom:2px solid transparent;border-radius:0;padding:10px 16px;font-size:14px;color:#64748b;cursor:pointer}
  .tab-btn.active{color:#6366f1;border-bottom-color:#6366f1;font-weight:600}
  .ai-result{white-space:pre-wrap;line-height:1.7;font-size:13px;color:#cbd5e1;background:#131620;border:1px solid #2d3348;border-radius:10px;padding:16px;min-height:40px;margin-top:6px}
  .ai-result:empty{display:none}
  #total-hint{font-size:12px;color:#6366f1;cursor:pointer;font-weight:normal}
  #total-hint:hover{text-decoration:underline}
  .upload-btn{font-size:12px;color:#6366f1;cursor:pointer;font-weight:normal;margin-left:8px}
  .upload-btn:hover{text-decoration:underline}
  .topbar{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:24px}
  .topbar h1{margin-bottom:0}
  .userbar{display:flex;align-items:center;gap:10px;color:#94a3b8;font-size:12px}
  .link-btn{background:none;border:1px solid #2d3348;color:#94a3b8;padding:6px 10px;border-radius:6px}
  .link-btn:hover{border-color:#6366f1;color:#e2e8f0}
  .status-pill{display:inline-flex;align-items:center;border:1px solid #334155;border-radius:999px;padding:2px 8px;font-size:11px;color:#94a3b8;background:#131620}
  .status-running{border-color:#6366f1;color:#a5b4fc}
  .status-queued{border-color:#f59e0b;color:#fbbf24}
  .status-done{border-color:#10b981;color:#34d399}
  .status-error{border-color:#ef4444;color:#f87171}
</style>
</head>
<body>
<div class="app">
  <div class="topbar">
    <h1><span>🎬</span> 竞品视频文案提取</h1>
    <div class="userbar">
      <span>{{ current_user }}</span>
      <form method="post" action="/logout"><button class="link-btn" type="submit">退出</button></form>
    </div>
  </div>

  <!-- Tab 导航 -->
  <div class="tabnav">
    <button id="tab-extract" class="tab-btn active" onclick="switchView('extract')">📝 文案提取</button>
    <button id="tab-tasks" class="tab-btn" onclick="switchView('tasks');loadTasks()">📋 我的任务</button>
    {% if is_admin %}<button id="tab-users" class="tab-btn" onclick="switchView('users');loadUsers()">👤 用户管理</button>{% endif %}
    <button id="tab-analyze" class="tab-btn" onclick="switchView('analyze')">📊 文案分析</button>
    {% if deepseek_enabled %}<button id="tab-structure" class="tab-btn" onclick="switchView('structure')">📐 文案结构化</button>{% endif %}
  </div>

  <!-- ===== 视图：文案提取 ===== -->
  <div id="view-extract">
  <!-- 设置 -->
  <div class="settings">
    <h2>配置</h2>
    <div class="form-grid">
      <div class="form-group full">
        <label>视频源类型</label>
        <select id="source-type" onchange="onSourceTypeChange()">
          <option value="direct">内网直链表（曝光/时间/类目 + 视频直链）</option>
          <option value="douyin" selected>抖音链接表（标题/抖音链接/关键词，用 f2 下载）</option>
        </select>
      </div>
      <div class="form-group full">
        <label>Excel 文件路径 <span style="font-size:11px;color:#64748b;font-weight:normal">（可上传，也可在服务器上复制完整路径）</span><span class="upload-btn" onclick="document.getElementById('excel-file').click()">上传 Excel</span></label>
        <input id="excel-file" type="file" accept=".xlsx,.xls" style="display:none" onchange="uploadExcel()">
        <input id="excel-path" type="text" value="{{ default_excel }}" placeholder="粘贴 Excel 完整路径（带引号也行）" title="鼠标悬停查看完整路径" oninput="this.value=this.value.replace(/^\\s*[&quot;&#39;]+|[&quot;&#39;]+\\s*$/g,'');excelPathReal=this.value.trim();this.title=excelPathReal;clearTimeout(_pathTimer);_pathTimer=setTimeout(()=>{loadExcelSheets(excelPathReal);detectTotal();},600)">
      </div>
      <div class="form-group full" id="cookie-row" style="display:none">
        <label>抖音 cookies.txt 路径 <span style="font-size:11px;color:#64748b;font-weight:normal">{% if has_server_cookie %}（服务器已配置，通常不用填写）{% else %}（服务器未配置时才需要填写）{% endif %}</span></label>
        <input id="cookie-path" type="text" placeholder="{% if has_server_cookie %}留空将使用服务器 cookies{% else %}例如 D:\\软件\\视频文案提取\\cookies.txt{% endif %}">
      </div>
      <div class="form-group full" id="sheet-select-wrap" style="display:none">
        <label>选择要提取的 Sheet（不勾选 = 全部）</label>
        <div id="sheet-select-list" style="display:flex;flex-wrap:wrap;gap:10px;margin-top:6px;padding:10px;background:#0f1623;border-radius:6px;border:1px solid #334155"></div>
        <div style="margin-top:6px;display:flex;gap:8px">
          <button type="button" onclick="sheetSelectAll(true)" style="font-size:12px;padding:3px 10px;background:#1e2130;border:1px solid #475569;color:#94a3b8;border-radius:4px;cursor:pointer">全选</button>
          <button type="button" onclick="sheetSelectAll(false)" style="font-size:12px;padding:3px 10px;background:#1e2130;border:1px solid #475569;color:#94a3b8;border-radius:4px;cursor:pointer">全不选</button>
        </div>
      </div>
      <div class="form-group full">
        <label>视频下载目录</label>
        <input id="out-dir" type="text" value="{{ default_outdir }}">
      </div>
      <div class="form-group date-filter">
        <label>起始日期 <span id="range-hint" style="font-size:11px;color:#64748b;font-weight:normal"></span></label>
        <input id="date-from" type="date"
               onchange="detectTotal()" onclick="this.showPicker&&this.showPicker()">
      </div>
      <div class="form-group date-filter">
        <label>结束日期</label>
        <input id="date-to" type="date"
               onchange="detectTotal()" onclick="this.showPicker&&this.showPicker()">
      </div>
      <div class="form-group full">
        <label>处理条数 <span id="total-hint" onclick="fillTotal()"></span></label>
        <input id="limit" type="number" placeholder="请输入条数" min="1" max="100000">
      </div>
      <div class="form-group">
        <label>标点模式</label>
        <select id="punct-mode">
          <option value="none">不加标点（原始）</option>
          <option value="simple" selected>简单标点（逗号句号）</option>
          {% if deepseek_enabled %}<option value="ai">AI 标点（DeepSeek）</option>{% endif %}
        </select>
      </div>
      <div class="form-group">
        <label>并发数</label>
        <input id="concurrency" type="number" value="3" min="1" max="10">
      </div>
    </div>
  </div>

  <!-- 操作按钮 -->
  <div class="actions">
    <button id="btn-start" onclick="startJob()">▶ 开始提取</button>
    <button id="btn-pause" onclick="togglePause()" style="display:none">⏸ 暂停</button>
    <button id="btn-stop"  onclick="stopJob()">■ 停止</button>
    <button id="btn-download" onclick="downloadExcel()">⬇ 下载 Excel</button>
    <button id="btn-clear" onclick="clearSession()" style="background:#1e2130;border:1px solid #475569;color:#64748b">✕ 清除记录</button>
  </div>

  <!-- 进度条 -->
  <div class="progress-wrap">
    <div class="progress-bar-bg"><div class="progress-bar" id="prog-bar"></div></div>
    <div class="progress-text" id="prog-text">等待开始</div>
  </div>

  <!-- 日志 -->
  <div class="log-box" id="log-box"></div>

  <!-- 结果 -->
  <div class="result-header">
    <h2>识别结果</h2>
    <span class="result-count" id="result-count">0 条</span>
  </div>
  <div class="table-wrap">
    <table id="result-table">
      <thead>
        <tr>
          <th>封面</th><th>曝光</th><th>时间</th><th>类目</th><th>抖音链接</th>
          <th>文案</th><th>操作</th>
        </tr>
      </thead>
      <tbody id="result-body">
        <tr><td colspan="7" class="empty">暂无数据，点击"开始提取"</td></tr>
      </tbody>
    </table>
  </div>
  </div><!-- /view-extract -->

  <!-- ===== 视图：我的任务 ===== -->
  <div id="view-tasks" style="display:none">
    <div class="actions">
      <button onclick="loadTasks()">刷新任务列表</button>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th>提交时间</th><th>用户</th><th>类型</th><th>来源</th><th>状态</th><th>进度</th><th>文件</th><th>操作</th>
        </tr></thead>
        <tbody id="task-body"><tr><td colspan="8" class="empty">暂无任务</td></tr></tbody>
      </table>
    </div>
  </div><!-- /view-tasks -->

  {% if is_admin %}
  <!-- ===== 视图：用户管理 ===== -->
  <div id="view-users" style="display:none">
    <div class="settings">
      <h2>用户表上传</h2>
      <div class="form-grid">
        <div class="form-group full">
          <label>用户表文件 <span style="font-size:11px;color:#64748b;font-weight:normal">（支持 xlsx/csv；表头用“账号”“密码”即可）</span></label>
          <input id="users-file" type="file" accept=".xlsx,.xls,.csv">
        </div>
      </div>
    </div>
    <div class="actions">
      <button onclick="uploadUsers()">上传并更新用户</button>
      <button onclick="loadUsers()" style="background:#1e2130;border:1px solid #475569;color:#94a3b8">刷新用户</button>
    </div>
    <div class="progress-text" id="users-status" style="margin:8px 0">上传后会合并到现有用户，不会删除旧账号。</div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>账号</th></tr></thead>
        <tbody id="users-body"><tr><td class="empty">暂无数据</td></tr></tbody>
      </table>
    </div>
  </div><!-- /view-users -->
  {% endif %}

  <!-- ===== 视图：文案分析 ===== -->
  <div id="view-analyze" style="display:none">
    <div class="settings">
      <h2>分析配置</h2>
      <div class="form-grid">
        <div class="form-group full">
          <label>结果 Excel 路径 <span style="font-size:11px;color:#64748b;font-weight:normal">（Shift+右键文件→复制为路径，粘贴进来）</span></label>
          <input id="ana-path" type="text" placeholder="粘贴结果 Excel 完整路径（带引号也行）" oninput="this.value=this.value.replace(/^\\s*[&quot;&#39;]+|[&quot;&#39;]+\\s*$/g,'')">
        </div>
        <div class="form-group full">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
            <input type="checkbox" id="ana-dedup" checked style="width:auto;cursor:pointer">
            按抖音链接去重（同一视频只算一次，建议勾选）
          </label>
        </div>
        <div class="form-group full" id="ana-product-wrap" style="display:none">
          <label>按产品筛选（不勾选 = 分析全部）</label>
          <div id="ana-product-list" style="display:flex;flex-wrap:wrap;gap:10px;margin-top:6px;padding:10px;background:#0f1623;border-radius:6px;border:1px solid #334155"></div>
          <div style="margin-top:6px;display:flex;gap:8px">
            <button type="button" onclick="anaSelectAll(true)" style="font-size:12px;padding:3px 10px;background:#1e2130;border:1px solid #475569;color:#94a3b8;border-radius:4px;cursor:pointer">全选</button>
            <button type="button" onclick="anaSelectAll(false)" style="font-size:12px;padding:3px 10px;background:#1e2130;border:1px solid #475569;color:#94a3b8;border-radius:4px;cursor:pointer">全不选</button>
          </div>
        </div>
      </div>
    </div>
    <div class="actions">
      <button id="btn-analyze" onclick="runAnalyze()">📊 开始分析</button>
      <button id="btn-ana-download" onclick="downloadAnalysis()">⬇ 下载分析 Excel</button>
    </div>
    <div class="progress-text" id="ana-status" style="margin:8px 0">选择一个「文案提取结果」Excel，点击开始分析</div>

    <div class="ana-tables">
      <div class="result-header"><h2>① 精确高频句</h2><span class="result-count" id="sent-count">—</span></div>
      <div class="table-wrap">
        <table><thead><tr><th style="width:70px">出现视频</th><th style="width:100px">曝光总和</th><th style="width:90px">曝光ARPU</th><th style="width:55px">占比</th><th>高频句</th></tr></thead>
          <tbody id="sent-body"><tr><td colspan="5" class="empty">暂无数据</td></tr></tbody>
        </table>
      </div>
      <div class="result-header" style="margin-top:18px"><h2>② 高频短语（话术片段）</h2><span class="result-count" id="phrase-count">—</span></div>
      <div class="table-wrap">
        <table><thead><tr><th style="width:70px">出现视频</th><th style="width:100px">曝光总和</th><th style="width:90px">曝光ARPU</th><th style="width:50px">字数</th><th>话术片段</th></tr></thead>
          <tbody id="phrase-body"><tr><td colspan="5" class="empty">暂无数据</td></tr></tbody>
        </table>
      </div>
    </div>

    {% if deepseek_enabled %}
    <!-- AI 总结 -->
    <div class="result-header" style="margin-top:22px">
      <h2>🤖 AI 话术总结（DeepSeek）</h2>
    </div>
    <div class="actions">
      <button id="btn-ai" onclick="aiSummary()">✨ 让 AI 总结话术套路</button>
    </div>
    <div style="display:flex;gap:8px;margin:10px 0">
      <input id="ai-question" type="text" placeholder="也可以直接追问，例如：护肤类最常用的开场钩子是什么？"
             style="flex:1" onkeydown="if(event.key==='Enter')aiAsk()">
      <button id="btn-ai-ask" onclick="aiAsk()" style="white-space:nowrap">提问</button>
    </div>
    <div id="ai-result" class="ai-result"></div>
    {% endif %}
  </div><!-- /view-analyze -->

  {% if deepseek_enabled %}
  <!-- ===== 视图：文案结构化 ===== -->
  <div id="view-structure" style="display:none">
    <div class="settings">
      <h2>结构化配置（DeepSeek 逐条拆解）</h2>
      <div class="form-grid">
        <div class="form-group full">
          <label>结果 Excel 路径 <span style="font-size:11px;color:#64748b;font-weight:normal">（Shift+右键文件→复制为路径，粘贴进来）</span></label>
          <input id="stru-path" type="text" placeholder="粘贴结果 Excel 完整路径（带引号也行）" oninput="this.value=this.value.replace(/^\\s*[&quot;&#39;]+|[&quot;&#39;]+\\s*$/g,'')">
        </div>
        <div class="form-group">
          <label>处理条数</label>
          <input id="stru-limit" type="number" placeholder="如 1000" min="1" max="100000">
        </div>
        <div class="form-group">
          <label>DeepSeek 并发数 <span style="font-size:11px;color:#64748b;font-weight:normal">(最高 100)</span></label>
          <input id="stru-conc" type="number" value="20" min="1" max="100">
        </div>
        <div class="form-group full">
          <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
            <input type="checkbox" id="stru-dedup" checked style="width:auto;cursor:pointer">
            按抖音链接去重（同一视频只算一次，建议勾选）
          </label>
        </div>
      </div>
    </div>
    <div class="actions">
      <button id="btn-stru-start" onclick="startStructure()">📐 开始结构化</button>
      <button id="btn-stru-stop" onclick="stopStructure()" style="display:none">■ 停止</button>
      <button onclick="downloadStructure()">⬇ 下载结构化 Excel</button>
      <button onclick="exportTraining()">📦 导出训练集 JSONL</button>
    </div>
    <div class="progress-wrap">
      <div class="progress-bar-bg"><div class="progress-bar" id="stru-bar"></div></div>
      <div class="progress-text" id="stru-text">选择一个「文案提取结果」Excel，点击开始结构化</div>
    </div>
    <div class="log-box" id="stru-log"></div>

    <div class="result-header"><h2>结构化结果</h2><span class="result-count" id="stru-count">0 条</span></div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th style="min-width:200px">原文案</th><th>钩子</th><th>痛点</th><th>金句</th><th>买点</th><th>促单</th><th>结构序列</th><th>备注</th>
        </tr></thead>
        <tbody id="stru-body"><tr><td colspan="8" class="empty">暂无数据，点击"开始结构化"</td></tr></tbody>
      </table>
    </div>

    <!-- 通用模板提炼 -->
    <div class="result-header" style="margin-top:22px"><h2>🧩 提炼通用脚本模板（DeepSeek）</h2></div>
    <div class="actions">
      <button id="btn-stru-tpl" onclick="structureTemplate()">✨ 从结构化结果提炼可复用模板</button>
    </div>
    <div id="stru-tpl-result" class="ai-result"></div>

    <!-- 历史 Excel 转训练集 -->
    <div class="result-header" style="margin-top:22px"><h2>📂 历史结构化 Excel → 训练集 JSONL</h2></div>
    <div class="settings" style="margin-top:0">
      <div class="form-group full">
        <label>结构化 Excel 路径 <span style="font-size:11px;color:#64748b;font-weight:normal">（支持新格式金句/买点，也支持旧格式卖点/背书）</span></label>
        <input id="train-excel-path" type="text" placeholder="粘贴已有的结构化结果 Excel 完整路径" oninput="this.value=this.value.replace(/^\s*[&quot;&#39;]+|[&quot;&#39;]+\s*$/g,'')">
      </div>
    </div>
    <div class="actions">
      <button id="btn-train-convert" onclick="convertExcelToJsonl()">🔄 转换并下载 JSONL</button>
      <span id="train-convert-status" style="font-size:13px;color:#64748b;margin-left:12px"></span>
    </div>
  </div><!-- /view-structure -->
  {% endif %}
</div>

<script>
let jobId = null;
let es = null;
let total = 0;
let resultCount = 0;
let _pathTimer = null;
let excelPathReal = '';   // 真实文件路径（输入框只显示文件名，提交用这个）
const hasServerCookie = {{ 'true' if has_server_cookie else 'false' }};

// 页面加载时恢复上次任务
let totalVideos = 0;
function loadExcelSheets(path) {
  const isDy = document.getElementById('source-type').value === 'douyin';
  if (!isDy || !path) { document.getElementById('sheet-select-wrap').style.display = 'none'; return; }
  fetch('/excel_sheets', { method: 'POST', headers: {'Content-Type':'application/json'},
                           body: JSON.stringify({ excel_path: path }) })
    .then(r => r.json())
    .then(d => {
      const wrap = document.getElementById('sheet-select-wrap');
      const list = document.getElementById('sheet-select-list');
      if (d.sheets && d.sheets.length > 1) {
        wrap.style.display = '';
        list.innerHTML = d.sheets.map(s =>
          `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;color:#cbd5e1;font-size:13px">
            <input type="checkbox" class="sheet-cb" value="${escHtml(s)}" checked style="width:auto;cursor:pointer" onchange="detectTotal()">
            ${escHtml(s)}
          </label>`).join('');
      } else {
        wrap.style.display = 'none';
      }
    })
    .catch(() => {});
}
function sheetSelectAll(checked) {
  document.querySelectorAll('.sheet-cb').forEach(cb => cb.checked = checked);
  detectTotal();
}
function onSourceTypeChange() {
  const t = document.getElementById('source-type').value;
  document.getElementById('cookie-row').style.display = (t === 'douyin') ? '' : 'none';
  document.querySelectorAll('.date-filter').forEach(e => e.style.display = (t === 'douyin') ? 'none' : '');
  if (t === 'douyin') {
    loadExcelSheets(excelPathReal);
  } else {
    document.getElementById('sheet-select-wrap').style.display = 'none';
  }
  detectTotal();
}
function detectTotal() {
  const path = excelPathReal;
  const hint = document.getElementById('total-hint');
  if (!path) { hint.textContent = ''; return; }
  const st = document.getElementById('source-type').value;
  const df = document.getElementById('date-from').value;
  const dt = document.getElementById('date-to').value;
  let sheetsParam = '';
  if (st === 'douyin') {
    const sel = [...document.querySelectorAll('.sheet-cb:checked')].map(cb => cb.value);
    const all = [...document.querySelectorAll('.sheet-cb')].map(cb => cb.value);
    if (sel.length > 0 && sel.length < all.length) sheetsParam = '&sheets=' + encodeURIComponent(sel.join('|'));
  }
  hint.textContent = '（检测中…）';
  fetch('/count?excel_path=' + encodeURIComponent(path)
        + '&source_type=' + st + '&date_from=' + df + '&date_to=' + dt + sheetsParam)
    .then(r => r.json())
    .then(d => {
      if (d.count !== undefined) {
        totalVideos = d.count;
        hint.textContent = `（共 ${d.count} 条，点击填入全部）`;
        applyDateRange(d.date_min, d.date_max);
      } else {
        hint.textContent = '（' + (d.error || '检测失败') + '）';
      }
    })
    .catch(() => { hint.textContent = '（检测失败）'; });
}
function applyDateRange(dmin, dmax) {
  const f = document.getElementById('date-from');
  const t = document.getElementById('date-to');
  if (dmin && dmax) {
    f.min = t.min = dmin;
    f.max = t.max = dmax;
    document.getElementById('range-hint').textContent = `可选 ${dmin} ~ ${dmax}`;
  } else {
    f.removeAttribute('min'); f.removeAttribute('max');
    t.removeAttribute('min'); t.removeAttribute('max');
    document.getElementById('range-hint').textContent = '';
  }
}
function fillTotal() {
  if (totalVideos > 0) document.getElementById('limit').value = totalVideos;
}
// ── 视图切换、任务列表 & 文案分析 ──
function switchView(v) {
  ['extract','tasks','users','analyze','structure'].forEach(name => {
    const view = document.getElementById('view-' + name);
    const tab = document.getElementById('tab-' + name);
    if (view) view.style.display = (v === name) ? '' : 'none';
    if (tab) tab.classList.toggle('active', v === name);
  });
}
function loadUsers() {
  const body = document.getElementById('users-body');
  if (!body) return;
  fetch('/users')
    .then(r => r.json())
    .then(d => {
      if (d.error) {
        body.innerHTML = `<tr><td class="empty">${escHtml(d.error)}</td></tr>`;
        return;
      }
      const users = d.users || [];
      body.innerHTML = users.length
        ? users.map(u => `<tr><td>${escHtml(u)}</td></tr>`).join('')
        : '<tr><td class="empty">暂无用户</td></tr>';
    });
}
function uploadUsers() {
  const fi = document.getElementById('users-file');
  const status = document.getElementById('users-status');
  if (!fi || !fi.files.length) { alert('请选择用户表'); return; }
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  status.textContent = '上传中...';
  fetch('/upload_users', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.error) {
        status.textContent = '失败：' + d.error;
        return;
      }
      status.textContent = `已更新 ${d.count} 个用户`;
      loadUsers();
    })
    .catch(e => { status.textContent = '失败：' + e; });
}
function loadTasks() {
  fetch('/tasks')
    .then(r => r.json())
    .then(d => {
      const body = document.getElementById('task-body');
      if (!body) return;
      const tasks = d.tasks || [];
      if (!tasks.length) {
        body.innerHTML = '<tr><td colspan="8" class="empty">暂无任务</td></tr>';
        return;
      }
      body.innerHTML = tasks.map(t => {
        const done = t.done || 0, total = t.total || 0;
        const progress = total ? `${done}/${total}` : '-';
        const st = escHtml(t.status || '');
        const canDownload = t.out_path && t.status === 'done';
        const canOpen = ['queued','running','stopping'].includes(t.status);
        return `<tr>
          <td>${escHtml(t.created_at || '')}</td>
          <td>${escHtml(t.user || '')}</td>
          <td>${escHtml(t.type || '')}</td>
          <td>${escHtml(t.source_type || '')}</td>
          <td><span class="status-pill status-${st}">${statusText(st)}</span></td>
          <td>${progress}</td>
          <td title="${escHtml(t.title || '')}">${escHtml(t.title || '-')}</td>
          <td>
            ${canOpen ? `<button class="copy-btn" onclick="resumeTask('${t.id}')">查看进度</button>` : ''}
            ${canDownload ? `<button class="copy-btn" onclick="location.href='/download/${t.id}'">下载</button>` : ''}
          </td>
        </tr>`;
      }).join('');
    });
}
function statusText(s) {
  return ({queued:'排队中', running:'处理中', stopping:'停止中', done:'已完成', error:'失败'})[s] || s;
}
function resumeTask(id) {
  jobId = id;
  localStorage.setItem('videoJobId', jobId);
  switchView('extract');
  clearLiveViewOnly();
  document.getElementById('btn-start').disabled = true;
  document.getElementById('btn-stop').style.display = 'inline-block';
  document.getElementById('btn-pause').style.display = 'inline-block';
  document.getElementById('prog-text').textContent = '连接任务进度...';
  connectStream();
}
function loadAnaProducts(path) {
  fetch('/analyze_products', { method: 'POST', headers: {'Content-Type':'application/json'},
                               body: JSON.stringify({ excel_path: path }) })
    .then(r => r.json())
    .then(d => {
      const wrap = document.getElementById('ana-product-wrap');
      const list = document.getElementById('ana-product-list');
      if (d.products && d.products.length > 0) {
        wrap.style.display = '';
        list.innerHTML = d.products.map(p =>
          `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;color:#cbd5e1;font-size:13px">
            <input type="checkbox" class="ana-prod-cb" value="${escHtml(p)}" checked style="width:auto;cursor:pointer">
            ${escHtml(p)}
          </label>`).join('');
      } else {
        wrap.style.display = 'none';
        list.innerHTML = '';
      }
    })
    .catch(() => {});
}
function anaSelectAll(checked) {
  document.querySelectorAll('.ana-prod-cb').forEach(cb => cb.checked = checked);
}
function uploadAnaFile() {
  const fi = document.getElementById('ana-file');
  if (!fi.files.length) return;
  const fd = new FormData(); fd.append('file', fi.files[0]);
  document.getElementById('ana-status').textContent = '上传中…';
  fetch('/upload_result', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.path) {
        document.getElementById('ana-path').value = d.path;
        document.getElementById('ana-status').textContent = '已上传，点击「开始分析」';
        loadAnaProducts(d.path);
      } else document.getElementById('ana-status').textContent = d.error || '上传失败';
    })
    .catch(() => document.getElementById('ana-status').textContent = '上传失败');
}
function runAnalyze() {
  const p = document.getElementById('ana-path').value.trim();
  if (!p) { alert('请填写或上传结果 Excel'); return; }
  const st = document.getElementById('ana-status');
  st.textContent = '分析中，请稍候…';
  document.getElementById('btn-analyze').disabled = true;
  const dedup = document.getElementById('ana-dedup').checked;
  const selProds = [...document.querySelectorAll('.ana-prod-cb:checked')].map(cb => cb.value);
  const allProds = [...document.querySelectorAll('.ana-prod-cb')].map(cb => cb.value);
  const products = (selProds.length > 0 && selProds.length < allProds.length) ? selProds : [];
  fetch('/analyze', { method: 'POST', headers: {'Content-Type':'application/json'},
                      body: JSON.stringify({ excel_path: p, dedup: dedup, products: products }) })
    .then(r => r.json())
    .then(d => {
      document.getElementById('btn-analyze').disabled = false;
      if (d.error) { st.textContent = '失败：' + d.error; return; }
      const dd = d.deduped ? `，已去除 ${d.deduped} 条重复` : '';
      const pf = products.length ? `，产品：${products.join('、')}` : '';
      st.textContent = `分析完成：共 ${d.total} 条文案${dd}${pf}`;
      _analysis_done = true;
      lastAnalysis = d;
      renderAna(d);
    })
    .catch(e => { document.getElementById('btn-analyze').disabled = false; st.textContent = '失败：' + e; });
}
function renderAna(d) {
  const nf = n => (n || 0).toLocaleString();
  const sb = document.getElementById('sent-body');
  document.getElementById('sent-count').textContent = d.sentences.length + ' 句';
  // sentences: [句0, 出现1, 曝光2, ARPU3, 占比4]
  sb.innerHTML = d.sentences.length ? d.sentences.map(r =>
    `<tr><td style="color:#10b981;font-weight:600">${r[1]}</td><td>${nf(r[2])}</td><td>${nf(r[3])}</td><td>${r[4]}%</td><td style="word-break:break-all">${escHtml(r[0])}</td></tr>`).join('')
    : '<tr><td colspan="5" class="empty">没有出现多次的完全相同句（正常，口播文案多为相似句式，看下方高频短语）</td></tr>';
  const pb = document.getElementById('phrase-body');
  document.getElementById('phrase-count').textContent = d.phrases.length + ' 条';
  // phrases: [片段0, 字数1, 出现2, 曝光3, ARPU4, 占比5]
  pb.innerHTML = d.phrases.length ? d.phrases.map(r =>
    `<tr><td style="color:#10b981;font-weight:600">${r[2]}</td><td>${nf(r[3])}</td><td>${nf(r[4])}</td><td>${r[1]}</td><td style="word-break:break-all">${escHtml(r[0])}</td></tr>`).join('')
    : '<tr><td colspan="5" class="empty">暂无数据</td></tr>';
}
function downloadAnalysis() {
  if (!_analysis_done) { alert('请先点「开始分析」'); return; }
  window.location = '/download_analysis';
}
let _analysis_done = false;
let lastAnalysis = null;

function _aiCall(question) {
  if (!lastAnalysis) { alert('请先点「开始分析」生成高频表'); return; }
  const box = document.getElementById('ai-result');
  box.textContent = 'AI 思考中，请稍候（约 10-30 秒）…';
  document.getElementById('btn-ai').disabled = true;
  document.getElementById('btn-ai-ask').disabled = true;
  fetch('/ai_summary', { method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ sentences: lastAnalysis.sentences, phrases: lastAnalysis.phrases, question: question }) })
    .then(r => r.json())
    .then(d => {
      document.getElementById('btn-ai').disabled = false;
      document.getElementById('btn-ai-ask').disabled = false;
      box.textContent = d.error ? ('失败：' + d.error) : d.text;
    })
    .catch(e => {
      document.getElementById('btn-ai').disabled = false;
      document.getElementById('btn-ai-ask').disabled = false;
      box.textContent = '失败：' + e;
    });
}
function aiSummary() { _aiCall(''); }
function aiAsk() {
  const q = document.getElementById('ai-question').value.trim();
  if (!q) { alert('请输入要问的问题'); return; }
  _aiCall(q);
}

// ── 文案结构化 ──
let struJobId = null, struEs = null, struCount = 0, struTotal = 0;
function uploadStruFile() {
  const fi = document.getElementById('stru-file');
  if (!fi.files.length) return;
  const fd = new FormData(); fd.append('file', fi.files[0]);
  document.getElementById('stru-text').textContent = '上传中…';
  fetch('/upload_result', { method: 'POST', body: fd }).then(r => r.json()).then(d => {
    if (d.path) { document.getElementById('stru-path').value = d.path;
      document.getElementById('stru-text').textContent = '已上传，填写条数后点「开始结构化」'; }
    else document.getElementById('stru-text').textContent = d.error || '上传失败';
  });
}
function startStructure() {
  const config = {
    excel_path: document.getElementById('stru-path').value.trim(),
    limit: document.getElementById('stru-limit').value,
    concurrency: document.getElementById('stru-conc').value,
    dedup: document.getElementById('stru-dedup').checked,
  };
  if (!config.excel_path) { alert('请填写或上传结果 Excel'); return; }
  if (!config.limit || config.limit < 1) { alert('请填写处理条数'); return; }
  document.getElementById('stru-body').innerHTML = '';
  document.getElementById('stru-log').innerHTML = '';
  document.getElementById('stru-bar').style.width = '0%';
  document.getElementById('stru-text').textContent = '初始化…';
  document.getElementById('btn-stru-start').disabled = true;
  document.getElementById('btn-stru-stop').style.display = 'inline-block';
  struCount = 0; struTotal = 0;
  document.getElementById('stru-count').textContent = '0 条';
  fetch('/start_structure', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(config) })
    .then(r => r.json())
    .then(data => {
      if (data.error || !data.job_id) {
        alert(data.error || '启动失败');
        document.getElementById('btn-stru-start').disabled = false;
        document.getElementById('btn-stru-stop').style.display = 'none';
        return;
      }
      struJobId = data.job_id;
      struEs = new EventSource('/stream/' + struJobId);
      struEs.onmessage = function(e) {
        const msg = JSON.parse(e.data);
        if (msg.type === 'log') {
          const div = document.createElement('div');
          div.className = 'log-' + (msg.level || 'info');
          div.textContent = msg.msg;
          const box = document.getElementById('stru-log');
          box.appendChild(div); box.scrollTop = box.scrollHeight;
        } else if (msg.type === 'total') {
          struTotal = msg.total;
        } else if (msg.type === 'result') {
          struAppend(msg.row);
          if (struTotal) document.getElementById('stru-bar').style.width = (msg.current / struTotal * 100) + '%';
          document.getElementById('stru-text').textContent = `结构化中 ${msg.current}/${struTotal}`;
        } else if (msg.type === 'done') {
          struEs.close();
          document.getElementById('btn-stru-start').disabled = false;
          document.getElementById('btn-stru-stop').style.display = 'none';
          document.getElementById('stru-bar').style.width = '100%';
          document.getElementById('stru-text').textContent = `结构化完成，共 ${struCount} 条`;
        }
      };
    });
}
function stopStructure() {
  if (struJobId) fetch('/stop/' + struJobId, { method: 'POST' });
  document.getElementById('stru-text').textContent = '正在停止…';
}
function struAppend(row) {
  const tbody = document.getElementById('stru-body');
  if (struCount === 0) tbody.innerHTML = '';
  struCount++;
  document.getElementById('stru-count').textContent = struCount + ' 条';
  const tr = document.createElement('tr');
  const td = v => `<td style="max-width:240px;word-break:break-all">${escHtml(v || '')}</td>`;
  tr.innerHTML = td(row['文案']) + td(row['钩子']) + td(row['痛点']) + td(row['金句'])
    + td(row['买点']) + td(row['促单']) + `<td style="white-space:nowrap;color:#6366f1">${escHtml(row['结构序列'] || '')}</td>`
    + `<td style="color:#dc2626;font-weight:500">${escHtml(row['备注'] || '')}</td>`;
  tbody.appendChild(tr);
}
function downloadStructure() {
  if (!struJobId) { alert('请先完成结构化'); return; }
  window.location = '/download/' + struJobId;
}
function exportTraining() {
  if (!struJobId) { alert('请先完成结构化'); return; }
  window.location = '/export_training/' + struJobId;
}
async function convertExcelToJsonl() {
  const path = document.getElementById('train-excel-path').value.trim();
  if (!path) { alert('请填写 Excel 路径'); return; }
  const btn = document.getElementById('btn-train-convert');
  const status = document.getElementById('train-convert-status');
  btn.disabled = true; btn.textContent = '转换中…'; status.textContent = '';
  try {
    const r = await fetch('/convert_excel_to_jsonl', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({excel_path: path})
    });
    if (!r.ok) { const d = await r.json(); alert(d.error || '转换失败'); return; }
    const count = r.headers.get('X-Row-Count') || '?';
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `训练集_${new Date().toISOString().slice(0,10)}.jsonl`;
    a.click(); URL.revokeObjectURL(url);
    status.textContent = `✓ 已转换 ${count} 条`;
  } catch(e) { alert('请求失败: ' + e); }
  finally { btn.disabled = false; btn.textContent = '🔄 转换并下载 JSONL'; }
}
function structureTemplate() {
  if (!struJobId) { alert('请先完成结构化'); return; }
  const box = document.getElementById('stru-tpl-result');
  box.textContent = 'AI 提炼中，请稍候…';
  document.getElementById('btn-stru-tpl').disabled = true;
  fetch('/structure_template', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ job_id: struJobId }) })
    .then(r => r.json())
    .then(d => {
      document.getElementById('btn-stru-tpl').disabled = false;
      if (d.error) { box.textContent = '失败：' + d.error; return; }
      let head = '';
      if (d.dist && d.dist.length) {
        head = '【结构分布 TOP】\\n' + d.dist.map(x => `  ${x[1]} 条　${x[0]}`).join('\\n') + '\\n\\n――――――\\n\\n';
      }
      box.textContent = head + d.text;
    })
    .catch(e => { document.getElementById('btn-stru-tpl').disabled = false; box.textContent = '失败：' + e; });
}

function uploadExcel() {
  const fi = document.getElementById('excel-file');
  if (!fi.files.length) return;
  const origName = fi.files[0].name;   // 用户电脑里的原始文件名
  const fd = new FormData();
  fd.append('file', fi.files[0]);
  fd.append('source_type', document.getElementById('source-type').value);
  const hint = document.getElementById('total-hint');
  hint.textContent = '（上传中…）';
  fetch('/upload', { method: 'POST', body: fd })
    .then(r => r.json())
    .then(d => {
      if (d.path) {
        excelPathReal = d.path;
        const inp = document.getElementById('excel-path');
        inp.value = origName;       // 只显示文件名
        inp.title = d.path;         // 悬停看真实路径
        document.getElementById('date-from').value = '';
        document.getElementById('date-to').value = '';
        loadExcelSheets(excelPathReal);
        detectTotal();
      } else {
        hint.textContent = '（' + (d.error || '上传失败') + '）';
      }
    })
    .catch(() => { hint.textContent = '（上传失败）'; });
}

window.addEventListener('DOMContentLoaded', () => {
  excelPathReal = document.getElementById('excel-path').value.trim();
  onSourceTypeChange();
  detectTotal();
  const saved = localStorage.getItem('videoJobId');
  if (!saved) return;
  fetch('/status/' + saved)
    .then(r => r.ok ? r.json() : null)
    .then(data => {
      if (!data || data.error) { localStorage.removeItem('videoJobId'); return; }
      jobId = saved;
      // 恢复结果
      if (data.results && data.results.length > 0) {
        document.getElementById('result-body').innerHTML = '';
        data.results.forEach(row => appendRow(row));
      }
      if (data.status === 'running') {
        document.getElementById('btn-start').disabled = true;
        document.getElementById('btn-stop').style.display = 'inline-block';
        document.getElementById('btn-pause').style.display = 'inline-block';
        paused = !!data.paused;
        document.getElementById('btn-pause').textContent = paused ? '▶ 继续' : '⏸ 暂停';
        document.getElementById('prog-text').textContent = paused ? '已暂停' : `处理中，已完成 ${resultCount} 条`;
        connectStream();
      } else {
        document.getElementById('prog-bar').style.width = '100%';
        document.getElementById('prog-text').textContent = `已完成，共 ${resultCount} 条`;
        if (data.out_path) {
          document.getElementById('btn-download').style.display = 'inline-block';
        }
      }
    })
    .catch(() => localStorage.removeItem('videoJobId'));
});

function startJob() {
  const selSheets = [...document.querySelectorAll('.sheet-cb:checked')].map(cb => cb.value);
  const allSheets = [...document.querySelectorAll('.sheet-cb')].map(cb => cb.value);
  const config = {
    excel_path: excelPathReal,
    out_dir:    document.getElementById('out-dir').value.trim(),
    limit:      document.getElementById('limit').value,
    punct_mode:  document.getElementById('punct-mode').value,
    concurrency: document.getElementById('concurrency').value,
    date_from:  document.getElementById('date-from').value,
    date_to:    document.getElementById('date-to').value,
    source_type: document.getElementById('source-type').value,
    cookie_path: document.getElementById('cookie-path').value.trim(),
    sheets_filter: (selSheets.length > 0 && selSheets.length < allSheets.length) ? selSheets : [],
  };
  if (!config.excel_path) { alert('请填写 Excel 路径'); return; }
  if (!config.limit || config.limit < 1) { alert('请填写处理条数'); return; }
  if (config.source_type === 'douyin' && !config.cookie_path && !hasServerCookie) {
    alert('抖音模式需要先在服务器配置 cookies.txt');
    return;
  }

  // 重置 UI
  document.getElementById('result-body').innerHTML = '';
  document.getElementById('log-box').innerHTML = '';
  document.getElementById('prog-bar').style.width = '0%';
  document.getElementById('prog-text').textContent = '初始化...';
  document.getElementById('btn-start').disabled = true;
  document.getElementById('btn-stop').style.display = 'inline-block';
  document.getElementById('btn-pause').style.display = 'inline-block';
  document.getElementById('btn-pause').textContent = '⏸ 暂停';
  paused = false;
  document.getElementById('btn-download').style.display = 'none';
  resultCount = 0;
  total = 0;
  updateCount();

  fetch('/start', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(config)
  })
  .then(r => r.json())
  .then(data => {
    if (data.error || !data.job_id) {
      alert(data.error || '启动失败');
      document.getElementById('btn-start').disabled = false;
      document.getElementById('btn-stop').style.display = 'none';
      document.getElementById('prog-text').textContent = '等待开始';
      return;
    }
    jobId = data.job_id;
    localStorage.setItem('videoJobId', jobId);
    document.getElementById('prog-text').textContent = data.status === 'queued' ? '已进入队列，等待前面的任务完成...' : '初始化...';
    loadTasks();
    connectStream();
  });
}

function connectStream() {
  es = new EventSource('/stream/' + jobId);
  es.onmessage = function(e) {
    const msg = JSON.parse(e.data);
    if (msg.type === 'ping') return;

    if (msg.type === 'log') {
      appendLog(msg.msg, msg.level);
    } else if (msg.type === 'total') {
      total = msg.total;
      setProgress(0, total);
    } else if (msg.type === 'result') {
      appendRow(msg.row);
      setProgress(msg.current, total);
    } else if (msg.type === 'done') {
      es.close();
      document.getElementById('btn-start').disabled = false;
      document.getElementById('btn-stop').style.display = 'none';
      document.getElementById('btn-pause').style.display = 'none';
      if (resultCount > 0) {
        document.getElementById('btn-download').style.display = 'inline-block';
      }
      document.getElementById('prog-text').textContent = `完成！共 ${resultCount} 条`;
      loadTasks();
    }
  };
}

let paused = false;
function togglePause() {
  if (!jobId) return;
  paused = !paused;
  fetch('/' + (paused ? 'pause' : 'resume') + '/' + jobId, {method: 'POST'});
  document.getElementById('btn-pause').textContent = paused ? '▶ 继续' : '⏸ 暂停';
  appendLog(paused ? '已暂停（在途的几条会先跑完，之后停住）' : '继续处理...', 'warn');
}

function stopJob() {
  if (!jobId) return;
  fetch('/stop/' + jobId, {method: 'POST'});
  document.getElementById('btn-pause').style.display = 'none';
  appendLog('正在停止...', 'warn');
}

function downloadExcel() {
  if (!jobId) return;
  window.location.href = '/download/' + jobId;
}

function appendLog(msg, level = 'info') {
  const box = document.getElementById('log-box');
  const line = document.createElement('div');
  line.className = `log-${level}`;
  line.textContent = msg;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
}

function setProgress(current, total) {
  const pct = total > 0 ? Math.round(current / total * 100) : 0;
  document.getElementById('prog-bar').style.width = pct + '%';
  document.getElementById('prog-text').textContent = `${current} / ${total}  (${pct}%)`;
}

function appendRow(row) {
  // 首次添加时清空"暂无数据"
  const tbody = document.getElementById('result-body');
  if (resultCount === 0) tbody.innerHTML = '';
  resultCount++;
  updateCount();

  const tr = document.createElement('tr');
  const douyin = row['抖音链接']
    ? `<a class="douyin-link" href="${row['抖音链接']}" target="_blank">查看</a>` : '-';
  const id = 'row-' + resultCount;
  const cover = row['cover_url']
    ? `<a href="${row['cover_url']}" target="_blank"><img class="cover-thumb" src="${row['cover_url']}" loading="lazy"></a>` : '-';
  // 抖音表行没有曝光/时间/类目，用标题/关键词兼容显示
  const col2 = row['曝光'] || row['标题'] || '-';
  const col3 = row['时间'] || '-';
  const col4 = row['三级类目'] || row['关键词'] || '-';
  tr.innerHTML = `
    <td>${cover}</td>
    <td>${escHtml(String(col2))}</td>
    <td>${escHtml(String(col3))}</td>
    <td>${escHtml(String(col4))}</td>
    <td>${douyin}</td>
    <td class="td-transcript" id="${id}">${escHtml(row['文案'] || '')}</td>
    <td><button class="copy-btn" onclick="copyText('${id}')">复制</button></td>
  `;
  tbody.appendChild(tr);
}

function updateCount() {
  document.getElementById('result-count').textContent = resultCount + ' 条';
}

function clearSession() {
  if (es) { es.close(); es = null; }
  localStorage.removeItem('videoJobId');
  jobId = null; total = 0; resultCount = 0;
  clearLiveViewOnly();
  updateCount();
}

function clearLiveViewOnly() {
  total = 0; resultCount = 0;
  document.getElementById('result-body').innerHTML = '<tr><td colspan="7" class="empty">暂无数据，点击"开始提取"</td></tr>';
  document.getElementById('log-box').innerHTML = '';
  document.getElementById('prog-bar').style.width = '0%';
  document.getElementById('prog-text').textContent = '等待开始';
  document.getElementById('btn-start').disabled = false;
  document.getElementById('btn-stop').style.display = 'none';
  document.getElementById('btn-download').style.display = 'none';
  updateCount();
}

function copyText(id) {
  const text = document.getElementById(id).textContent;
  navigator.clipboard.writeText(text).then(() => {
    const btn = document.querySelector(`#${id} ~ td .copy-btn`);
    if (btn) { btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); }
  });
}

function escHtml(s) {
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
</script>
</body>
</html>"""

if __name__ == "__main__":
    init_db()
    start_task_worker_once()
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "5678"))
    print(f"启动服务: http://{host}:{port}")
    app.run(debug=False, host=host, port=port, threaded=True)
