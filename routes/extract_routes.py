import os
import json
import uuid
import queue
import shutil
import threading

from flask import Blueprint, request, session, jsonify, Response, send_file, send_from_directory

from config import JOBS_DIR, DEEPSEEK_KEY
from db import db_conn, get_task, update_task
from auth import user_can_access
from task_queue import _jobs, _task_queue
from services.excel_parser import _clean_path

extract_bp = Blueprint("extract_bp", __name__)


def _now():
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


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


@extract_bp.route("/")
def index():
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "index.html"
    )


@extract_bp.route("/web/<path:filename>")
def serve_web(filename):
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        filename
    )


@extract_bp.route("/start", methods=["POST"])
def start():
    config = request.json or {}
    job_id = str(uuid.uuid4())
    job_dir = _job_dir(job_id)
    os.makedirs(job_dir, exist_ok=True)
    try:
        input_path = _copy_input_to_job(job_id, config.get("excel_path", ""))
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
    p = (_jobs.get(job_id) or {}).get("out_path") or task.get("out_path")
    if not p or not os.path.exists(p):
        return "file not ready", 404
    return send_file(p, as_attachment=True, download_name=os.path.basename(p))


@extract_bp.route("/tasks")
def tasks():
    params = () if session.get("user") == "admin" else (session["user"],)
    sql = "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100" if session.get("user") == "admin" else "SELECT * FROM tasks WHERE user=? ORDER BY created_at DESC LIMIT 100"
    with db_conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return jsonify({"tasks": rows})


@extract_bp.route("/app_config")
def app_config():
    from config import DEFAULT_EXCEL, DEFAULT_OUTDIR, DOUYIN_COOKIE_PATH, YGJ_TOKEN, SCRIPT_GEN_KEY
    return jsonify({
        "default_excel": DEFAULT_EXCEL,
        "default_outdir": DEFAULT_OUTDIR,
        "deepseek_enabled": bool(DEEPSEEK_KEY),
        "script_gen_enabled": bool(SCRIPT_GEN_KEY),
        "has_server_cookie": bool(DOUYIN_COOKIE_PATH),
        "has_ygj_token": bool(YGJ_TOKEN),
        "current_user": session.get("user", ""),
        "is_admin": session.get("user") == "admin",
    })
