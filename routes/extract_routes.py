import os
import json
import re
import uuid
import queue
import shutil
import threading
import time

from flask import Blueprint, request, session, jsonify, Response, send_file, send_from_directory, redirect

from config import BASE_DIR, DB_PATH, JOBS_DIR, UPLOAD_DIR, DEEPSEEK_KEY, REMIX_MEDIA_DIR, REMIX_OUTPUT_DIR, REMIX_SPLIT_DIR
from db import db_conn, get_task, update_task
from auth import REMIX_TASK_TYPES, is_remix_only, user_can_access
from task_queue import _jobs, _task_queue
from services.excel_parser import _clean_path

extract_bp = Blueprint("extract_bp", __name__)
_storage_cache = {"updated_at": 0, "payload": None}


def _now():
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _job_dir(job_id):
    return os.path.join(JOBS_DIR, job_id)


def _sanitize_dirname(name):
    s = re.sub(r'[\\/:*?"<>|]', "_", str(name or "")).strip()
    return s[:80] or "任务"


def _make_readable_jobdir(src_excel_path):
    import time
    base = os.path.splitext(os.path.basename(src_excel_path))[0]
    base = _sanitize_dirname(base)
    folder = f"{base}_{time.strftime('%m%d_%H%M')}"
    path = os.path.join(JOBS_DIR, folder)
    suffix = 2
    while os.path.exists(path):
        path = os.path.join(JOBS_DIR, f"{folder}_{suffix}")
        suffix += 1
    os.makedirs(path, exist_ok=True)
    return path


def _attach_visual_review_state(rows):
    from services.visual_review import load_json, pending_human_review_count

    for row in rows:
        if row.get("type") != "visual_review":
            continue
        row["review_pending"] = None
        row["review_ready"] = False
        if row.get("status") != "done":
            continue
        review_path = row.get("out_path") or ""
        if not review_path or not os.path.isfile(review_path):
            continue
        try:
            document = load_json(review_path)
            pending = pending_human_review_count(document)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        row["review_pending"] = pending
        row["review_ready"] = pending == 0 and bool(document.get("segments"))
    return rows


def _copy_input_to_jobdir(job_dir, path):
    src = _clean_path(path)
    if not src or not os.path.exists(src):
        raise FileNotFoundError("Excel 文件不存在")
    os.makedirs(job_dir, exist_ok=True)
    ext = os.path.splitext(src)[1] or ".xlsx"
    dst = os.path.join(job_dir, "input" + ext)
    if os.path.abspath(src) != os.path.abspath(dst):
        shutil.copy2(src, dst)
    return dst


def _copy_local_inputs_to_jobdir(job_dir, files):
    allowed = {".mp4", ".mov", ".m4v", ".webm"}
    source_dir = os.path.join(job_dir, "source_videos")
    os.makedirs(source_dir, exist_ok=True)
    copied = []
    for index, item in enumerate(files or [], 1):
        src = _clean_path(item.get("path") if isinstance(item, dict) else item)
        original_name = os.path.basename(
            (item.get("name") if isinstance(item, dict) else "") or src
        )
        extension = os.path.splitext(src)[1].lower()
        if not src or not os.path.isfile(src) or extension not in allowed:
            continue
        safe_name = _sanitize_dirname(os.path.splitext(original_name)[0]) + extension
        dst = os.path.join(source_dir, f"{index:04d}_{safe_name}")
        shutil.copy2(src, dst)
        copied.append({"path": dst, "name": original_name})
    if not copied:
        raise FileNotFoundError("没有找到可处理的本地视频")
    return copied


def _folder_size(path):
    total = 0
    if not os.path.exists(path):
        return total
    if os.path.isfile(path):
        return os.path.getsize(path)
    for root, _dirs, files in os.walk(path):
        for filename in files:
            file_path = os.path.join(root, filename)
            try:
                if not os.path.islink(file_path):
                    total += os.path.getsize(file_path)
            except OSError:
                continue
    return total


@extract_bp.route("/api/workspace-storage")
def workspace_storage():
    now = time.time()
    if _storage_cache["payload"] and now - _storage_cache["updated_at"] < 60:
        return jsonify(_storage_cache["payload"])

    disk = shutil.disk_usage(BASE_DIR)
    roots = (JOBS_DIR, UPLOAD_DIR, REMIX_MEDIA_DIR, REMIX_OUTPUT_DIR, REMIX_SPLIT_DIR, DB_PATH)
    workspace_bytes = sum(_folder_size(path) for path in roots)
    free = disk.free
    payload = {
        "total_bytes": disk.total,
        "used_bytes": disk.used,
        "free_bytes": free,
        "workspace_bytes": workspace_bytes,
        "status": "danger" if free < 5 * 1024 ** 3 else "warning" if free < 20 * 1024 ** 3 else "normal",
    }
    _storage_cache.update(updated_at=now, payload=payload)
    return jsonify(payload)


@extract_bp.route("/")
def index():
    if is_remix_only():
        return redirect("/remix")
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "index.html"
    )


@extract_bp.route("/web/<path:filename>")
def serve_web(filename):
    if is_remix_only() and filename not in {
        "app.css", "remix-list.html", "remix-list.js", "remix-project.html",
        "remix-splitter.html", "remix.js", "remix-splitter.js",
    }:
        return jsonify({"error": "该账号仅可使用混剪工作台"}), 403
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        filename
    )


@extract_bp.route("/start", methods=["POST"])
def start():
    config = request.json or {}
    job_id = str(uuid.uuid4())
    source_type = config.get("source_type", "direct")
    try:
        if source_type == "douyin_links":
            urls = []
            for value in config.get("douyin_urls") or []:
                match = re.search(r"https?://[^\s]+", str(value or ""))
                if match and "douyin.com" in match.group(0).lower():
                    url = match.group(0).rstrip("，。,.）)")
                    if url not in urls:
                        urls.append(url)
            if not urls:
                return jsonify({"error": "没有识别到有效的抖音链接"}), 400
            job_dir = _make_readable_jobdir("抖音链接")
            input_path = os.path.join(job_dir, "input_links.json")
            with open(input_path, "w", encoding="utf-8") as handle:
                json.dump(urls, handle, ensure_ascii=False, indent=2)
            config["douyin_urls"] = urls
            title = f"抖音链接_{len(urls)}条"
        elif source_type == "local":
            local_files = config.get("local_files") or []
            label = (local_files[0].get("name") if local_files and isinstance(local_files[0], dict) else "本地视频")
            job_dir = _make_readable_jobdir(label)
            config["local_files"] = _copy_local_inputs_to_jobdir(job_dir, local_files)
            input_path = os.path.join(job_dir, "source_videos")
            title = f"本地视频_{len(config['local_files'])}条"
        else:
            src_excel = _clean_path(config.get("excel_path", ""))
            if not src_excel or not os.path.exists(src_excel):
                return jsonify({"error": "Excel 文件不存在"}), 400
            job_dir = _make_readable_jobdir(src_excel)
            input_path = _copy_input_to_jobdir(job_dir, src_excel)
            config["excel_path"] = input_path
            title = os.path.basename(input_path)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    config["out_dir"] = job_dir
    with db_conn() as conn:
        conn.execute("""
            INSERT INTO tasks(id,user,type,title,source_type,status,created_at,updated_at,input_path,job_dir)
            VALUES(?,?,?,?,?,?,?,?,?,?)
        """, (job_id, session["user"], "extract", title, config.get("source_type", ""), "queued", _now(), _now(), input_path, job_dir))
    _jobs[job_id] = {
        "id": job_id, "queue": queue.Queue(), "results": [], "media_records": [], "status": "queued",
        "stop": False, "paused": False, "lock": threading.Lock(), "type": "extract",
        "config": config, "user": session["user"],
    }
    _task_queue.put(job_id)
    return jsonify({"job_id": job_id, "status": "queued"})


@extract_bp.route("/stream/<job_id>")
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
            except queue.Empty:
                yield 'data: {"type":"ping"}\n\n'
    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@extract_bp.route("/status/<job_id>")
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
            "out_paths": [],
            "total": task.get("total", 0),
            "done": task.get("done", 0),
            "paused": False,
        })
    return jsonify({
        "status":   job["status"],
        "results":  job["results"],
        "out_path": job.get("out_path", "") or task.get("out_path", ""),
        "out_paths": job.get("out_paths", []),
        "total":    len(job["results"]),
        "done":     len(job["results"]),
        "paused":   job.get("paused", False),
    })


@extract_bp.route("/stop/<job_id>", methods=["POST"])
def stop_job(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    if job_id in _jobs:
        _jobs[job_id]["stop"] = True
        _jobs[job_id]["paused"] = False
        update_task(job_id, status="stopping")
    return jsonify({"ok": True})


@extract_bp.route("/pause/<job_id>", methods=["POST"])
def pause_job(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    if job_id in _jobs:
        _jobs[job_id]["paused"] = True
    return jsonify({"ok": True})


@extract_bp.route("/resume/<job_id>", methods=["POST"])
def resume_job(job_id):
    if not user_can_access(job_id):
        return jsonify({"error": "not found"}), 404
    if job_id in _jobs:
        _jobs[job_id]["paused"] = False
    return jsonify({"ok": True})


@extract_bp.route("/download/<job_id>")
def download(job_id):
    if not user_can_access(job_id):
        return "not found", 404
    task = get_task(job_id) or {}
    job = _jobs.get(job_id) or {}
    paths = job.get("out_paths") or []
    if not paths:
        p = job.get("out_path") or task.get("out_path")
        if p:
            paths = [p]
    if not paths:
        jd = task.get("job_dir") or os.path.dirname(job.get("out_path") or task.get("out_path") or "")
        if jd and os.path.isdir(jd):
            import glob
            paths = sorted(
                p for p in glob.glob(os.path.join(jd, "*.xlsx"))
                if not os.path.basename(p).startswith("input")
                and "-分析" not in os.path.basename(p)
            )
    paths = [p for p in paths if p and os.path.exists(p)]
    if not paths:
        return "file not ready", 404
    if len(paths) == 1:
        p = paths[0]
        return send_file(p, as_attachment=True, download_name=os.path.basename(p))
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in paths:
            zf.write(p, arcname=os.path.basename(p))
    buf.seek(0)
    folder_name = os.path.basename(os.path.dirname(paths[0])) or "文案提取结果"
    return send_file(buf, mimetype="application/zip",
                     as_attachment=True, download_name=f"{folder_name}.zip")


@extract_bp.route("/tasks")
def tasks():
    if is_remix_only():
        placeholders = ",".join("?" for _ in REMIX_TASK_TYPES)
        sql = f"SELECT * FROM tasks WHERE user=? AND type IN ({placeholders}) ORDER BY created_at DESC LIMIT 100"
        params = (session["user"], *sorted(REMIX_TASK_TYPES))
        with db_conn() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        _attach_visual_review_state(rows)
        for row in rows:
            row.pop("input_path", None)
            row.pop("out_path", None)
            row.pop("job_dir", None)
        return jsonify({"tasks": rows})
    params = () if session.get("user") == "admin" else (session["user"],)
    sql = "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100" if session.get("user") == "admin" else "SELECT * FROM tasks WHERE user=? ORDER BY created_at DESC LIMIT 100"
    with db_conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    _attach_visual_review_state(rows)
    return jsonify({"tasks": rows})


@extract_bp.route("/download_artifact")
def download_artifact():
    from config import BASE_DIR
    p = _clean_path(request.args.get("path", ""))
    if not p or not os.path.isfile(p):
        return "file not found", 404
    real = os.path.realpath(p)
    allowed = [os.path.realpath(d) for d in (JOBS_DIR, UPLOAD_DIR, BASE_DIR)]
    if not any(real.startswith(a + os.sep) or real == a for a in allowed):
        return "forbidden", 403
    return send_file(real, as_attachment=True, download_name=os.path.basename(real))


@extract_bp.route("/app_config")
def app_config():
    from config import DEFAULT_EXCEL, DEFAULT_OUTDIR, DOUYIN_COOKIE_PATH, YGJ_TOKEN, SCRIPT_GEN_KEY, KIMI_API_KEY, KIMI_VISION_MODEL
    from routes.cookie_routes import COOKIE_FILE
    browser_cookie = os.path.exists(COOKIE_FILE) and os.path.getsize(COOKIE_FILE) > 0
    return jsonify({
        "default_excel": DEFAULT_EXCEL,
        "default_outdir": DEFAULT_OUTDIR,
        "deepseek_enabled": bool(DEEPSEEK_KEY),
        "script_gen_enabled": bool(SCRIPT_GEN_KEY),
        "kimi_visual_enabled": bool(KIMI_API_KEY),
        "kimi_visual_model": KIMI_VISION_MODEL,
        "has_server_cookie": bool(DOUYIN_COOKIE_PATH),
        "has_browser_cookie": browser_cookie,
        "has_ygj_token": bool(YGJ_TOKEN),
        "current_user": session.get("user", ""),
        "is_admin": session.get("user") == "admin",
    })
