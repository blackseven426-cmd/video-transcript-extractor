"""自动剪辑路由"""
import os
import uuid
import queue
import time
import threading

from flask import Blueprint, request, session, jsonify, send_file

from config import EDIT_ASSETS_DIR, TTS_DEFAULT_VOICE
from db import db_conn
from task_queue import _jobs
from services.auto_edit import (
    parse_segments_from_text,
    list_scripts_from_excel,
    run_auto_edit,
)
from services.tts_edge import list_voices

edit_bp = Blueprint("edit_bp", __name__)

ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


@edit_bp.route("/edit_parse", methods=["POST"])
def edit_parse():
    """解析脚本 Excel，返回脚本列表"""
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".xlsx", ".xls")):
        return jsonify({"error": "请上传 xlsx 文件"}), 400
    os.makedirs(EDIT_ASSETS_DIR, exist_ok=True)
    save_path = os.path.join(EDIT_ASSETS_DIR, f"脚本_{time.strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.xlsx")
    f.save(save_path)
    try:
        scripts = list_scripts_from_excel(save_path)
    except Exception as e:
        os.remove(save_path)
        return jsonify({"error": f"解析失败: {e}"}), 400
    return jsonify({"path": save_path, "scripts": scripts})


@edit_bp.route("/edit_segments", methods=["POST"])
def edit_segments():
    """获取指定脚本行的分段列表"""
    data = request.get_json(force=True) or {}
    segment_text = data.get("segment_text", "")
    if not segment_text:
        return jsonify({"error": "缺少分段文本"}), 400
    segments = parse_segments_from_text(segment_text)
    if not segments:
        return jsonify({"error": "未能解析出分段，请检查格式（钩子：xxx｜痛点：xxx｜...）"}), 400
    return jsonify({"segments": segments})


@edit_bp.route("/edit_upload_asset", methods=["POST"])
def edit_upload_asset():
    """上传某个环节的视频素材"""
    f = request.files.get("file")
    session_id = request.form.get("session_id", "")
    label = request.form.get("label", "")
    seg_index = request.form.get("index", "0")

    if not f:
        return jsonify({"error": "缺少文件"}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED_VIDEO_EXT:
        return jsonify({"error": f"不支持的格式 {ext}，请上传 mp4/mov/avi/mkv/webm"}), 400
    if not session_id:
        session_id = uuid.uuid4().hex[:12]

    save_dir = os.path.join(EDIT_ASSETS_DIR, session_id, "assets")
    os.makedirs(save_dir, exist_ok=True)
    filename = f"{seg_index}_{label}{ext}"
    save_path = os.path.join(save_dir, filename)
    f.save(save_path)

    return jsonify({
        "session_id": session_id,
        "path": os.path.abspath(save_path),
        "filename": f.filename,
    })


@edit_bp.route("/edit_start", methods=["POST"])
def edit_start():
    """启动自动剪辑任务"""
    data = request.get_json(force=True) or {}
    segments = data.get("segments", [])
    if not segments:
        return jsonify({"error": "没有分段数据"}), 400

    for s in segments:
        if not s.get("asset_path"):
            return jsonify({"error": f"「{s.get('环节', '?')}」缺少素材"}), 400

    for jid, j in _jobs.items():
        if j.get("status") == "running" and j.get("type") == "auto_edit":
            return jsonify({"error": "已有剪辑任务在运行", "running_job": jid}), 409

    job_id = str(uuid.uuid4())
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (job_id, session["user"], "auto_edit", "自动剪辑", "running", _now(), _now()),
        )

    config = {
        "segments": segments,
        "voice": data.get("voice", TTS_DEFAULT_VOICE),
        "canvas": data.get("canvas", {"width": 1080, "height": 1920}),
    }
    if data.get("capcut_url"):
        config["capcut_url"] = data["capcut_url"]

    _jobs[job_id] = {
        "queue": queue.Queue(),
        "results": [],
        "status": "running",
        "stop": False,
        "paused": False,
        "lock": threading.Lock(),
        "type": "auto_edit",
        "user": session["user"],
    }
    threading.Thread(target=run_auto_edit, args=(job_id, config), daemon=True).start()
    return jsonify({"job_id": job_id})


@edit_bp.route("/edit_voices")
def edit_voices():
    """列出可用 TTS 声音"""
    try:
        voices = list_voices()
        return jsonify({"voices": [
            {"name": v["ShortName"], "gender": v["Gender"], "locale": v["Locale"]}
            for v in voices
        ]})
    except Exception as e:
        return jsonify({"voices": [], "error": str(e)})
