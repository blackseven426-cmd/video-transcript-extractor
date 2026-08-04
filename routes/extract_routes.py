import os
import json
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
    import re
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
    src_excel = _clean_path(config.get("excel_path", ""))
    if not src_excel or not os.path.exists(src_excel):
        return jsonify({"error": "Excel 文件不存在"}), 400
    job_dir = _make_readable_jobdir(src_excel)
    try:
        input_path = _copy_input_to_jobdir(job_dir, config.get("excel_path", ""))
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    config["excel_path"] = input_path
    title = os.path.basename(input_path)
    config["out_dir"] = job_dir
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
            except:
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
        for row in rows:
            row.pop("input_path", None)
            row.pop("out_path", None)
            row.pop("job_dir", None)
        return jsonify({"tasks": rows})
    params = () if session.get("user") == "admin" else (session["user"],)
    sql = "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100" if session.get("user") == "admin" else "SELECT * FROM tasks WHERE user=? ORDER BY created_at DESC LIMIT 100"
    with db_conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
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
    from config import DEFAULT_EXCEL, DEFAULT_OUTDIR, DOUYIN_COOKIE_PATH, YGJ_TOKEN, SCRIPT_GEN_KEY
    from routes.cookie_routes import COOKIE_FILE
    browser_cookie = os.path.exists(COOKIE_FILE) and os.path.getsize(COOKIE_FILE) > 0
    return jsonify({
        "default_excel": DEFAULT_EXCEL,
        "default_outdir": DEFAULT_OUTDIR,
        "deepseek_enabled": bool(DEEPSEEK_KEY),
        "script_gen_enabled": bool(SCRIPT_GEN_KEY),
        "has_server_cookie": bool(DOUYIN_COOKIE_PATH),
        "has_browser_cookie": browser_cookie,
        "has_ygj_token": bool(YGJ_TOKEN),
        "current_user": session.get("display_name") or session.get("user", ""),
        "is_admin": session.get("user") == "admin",
    })
