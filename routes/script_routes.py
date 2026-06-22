import os
import json
import time
import uuid
import queue
import threading

from flask import Blueprint, request, session, jsonify

from config import SCRIPT_GEN_KEY, PRODUCT_PROFILES_FILE
from db import db_conn
from task_queue import _jobs
from services.script_gen import FIELDS, register_library, run_script_gen
from services.excel_parser import _clean_path

script_bp = Blueprint("script_bp", __name__)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


@script_bp.route("/script_materials", methods=["POST"])
def script_materials():
    data = request.get_json(force=True) or {}
    path = _clean_path(data.get("excel_path", ""))
    if not path or not os.path.exists(path):
        return jsonify({"error": "结构化 Excel 不存在"}), 400
    try:
        lib_id, lib = register_library(path)
    except Exception as e:
        return jsonify({"error": f"解析失败: {e}"}), 500
    fields = {
        f: [
            {"id": s["id"], "text": s["text"], "count": s["count"], "exposure": s["exposure"], "hot": s["hot"]}
            for s in lib["fields"].get(f, [])[:400]
        ]
        for f in FIELDS
    }
    if not any(fields.values()):
        return jsonify({"error": "没有解析到素材，请确认是「文案结构化」导出的 Excel"}), 400
    return jsonify({
        "lib_id": lib_id,
        "fields": fields,
        "sequences": lib["sequences"][:15],
        "rows": lib["rows"],
    })


# ── 产品信息卡存档 ──

def _load_profiles():
    if os.path.exists(PRODUCT_PROFILES_FILE):
        try:
            with open(PRODUCT_PROFILES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_profiles(profiles):
    os.makedirs(os.path.dirname(PRODUCT_PROFILES_FILE), exist_ok=True)
    with open(PRODUCT_PROFILES_FILE, "w", encoding="utf-8") as f:
        json.dump(profiles, f, ensure_ascii=False, indent=2)


@script_bp.route("/product_profiles")
def product_profiles():
    return jsonify({"profiles": _load_profiles()})


@script_bp.route("/product_profiles", methods=["POST"])
def save_product_profile():
    data = request.get_json(force=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "请填写产品名称"}), 400
    profiles = _load_profiles()
    profiles[name] = data.get("profile") or {}
    _save_profiles(profiles)
    return jsonify({"ok": True, "profiles": profiles})


@script_bp.route("/product_profiles/delete", methods=["POST"])
def delete_product_profile():
    data = request.get_json(force=True) or {}
    name = str(data.get("name") or "").strip()
    profiles = _load_profiles()
    if name in profiles:
        profiles.pop(name)
        _save_profiles(profiles)
    return jsonify({"ok": True, "profiles": profiles})


# ── 生成任务 ──

@script_bp.route("/start_script_gen", methods=["POST"])
def start_script_gen():
    if not SCRIPT_GEN_KEY:
        return jsonify({"error": "服务器未配置脚本生成 API Key（SCRIPT_GEN_API_KEY 或 DEEPSEEK_API_KEY）"}), 400
    config = request.json or {}
    for jid, j in _jobs.items():
        if j.get("status") == "running" and j.get("type") == "script_gen":
            return jsonify({"error": "已有脚本生成任务在运行，请先停止或等它跑完", "running_job": jid}), 409
    job_id = str(uuid.uuid4())
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (job_id, session["user"], "script_gen", "脚本生成", "running", _now(), _now()),
        )
    _jobs[job_id] = {
        "queue": queue.Queue(), "results": [], "status": "running", "stop": False,
        "paused": False, "lock": threading.Lock(), "type": "script_gen", "user": session["user"],
    }
    threading.Thread(target=run_script_gen, args=(job_id, config), daemon=True).start()
    return jsonify({"job_id": job_id})
