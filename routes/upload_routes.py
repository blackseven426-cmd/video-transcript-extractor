import os
import time
import uuid

from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename

from config import UPLOAD_DIR
from services.excel_parser import (
    _clean_path, count_douyin, count_ygj, detect_excel_source_type,
    excel_summary, get_sheet_names,
)

upload_bp = Blueprint("upload_bp", __name__)


@upload_bp.route("/upload", methods=["POST"])
def upload():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".xlsx", ".xls")):
        return jsonify({"error": "请上传 xlsx 文件"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    save_path = os.path.join(UPLOAD_DIR, f"素材_{time.strftime('%m%d_%H%M%S')}.xlsx")
    f.save(save_path)
    source_type = request.form.get("source_type", "auto")
    try:
        if source_type == "auto":
            source_type = detect_excel_source_type(save_path)
        if source_type in {"douyin", "feigua"}:
            info = {"count": count_douyin(save_path), "date_min": "", "date_max": ""}
        elif source_type == "ygj":
            info = {"count": count_ygj(save_path), "date_min": "", "date_max": ""}
        else:
            info = excel_summary(save_path)
    except Exception as e:
        os.remove(save_path)
        return jsonify({"error": f"解析失败: {e}"}), 400
    info.update(path=save_path, source_type=source_type)
    return jsonify(info)


@upload_bp.route("/upload_local_videos", methods=["POST"])
def upload_local_videos():
    files = request.files.getlist("files")
    allowed = {".mp4", ".mov", ".m4v", ".webm"}
    prepared = []
    for file in files:
        original_name = os.path.basename(file.filename or "")
        extension = os.path.splitext(original_name)[1].lower()
        if original_name and extension in allowed:
            prepared.append((file, original_name, extension))
    if not prepared:
        return jsonify({"error": "请上传 MP4、MOV、M4V 或 WebM 视频"}), 400

    batch_dir = os.path.join(UPLOAD_DIR, "local_videos", uuid.uuid4().hex)
    os.makedirs(batch_dir, exist_ok=True)
    saved = []
    for index, (file, original_name, extension) in enumerate(prepared, 1):
        safe_stem = secure_filename(os.path.splitext(original_name)[0]) or f"video_{index}"
        target = os.path.join(batch_dir, f"{index:04d}_{safe_stem}{extension}")
        file.save(target)
        saved.append({"path": target, "name": original_name})
    return jsonify({"count": len(saved), "files": saved})


@upload_bp.route("/upload_result", methods=["POST"])
def upload_result():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".xlsx"):
        return jsonify({"error": "请上传 xlsx 文件"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    save_path = os.path.join(UPLOAD_DIR, f"结果_{time.strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.xlsx")
    f.save(save_path)
    return jsonify({"path": save_path})


@upload_bp.route("/upload_case_library", methods=["POST"])
def upload_case_library():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".jsonl", ".xlsx", ".xlsm")):
        return jsonify({"error": "请上传 jsonl/xlsx 案例库文件"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = os.path.splitext(f.filename)[1].lower()
    save_path = os.path.join(UPLOAD_DIR, f"案例库_{time.strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}{ext}")
    f.save(save_path)
    return jsonify({"path": save_path})


@upload_bp.route("/count")
def count():
    p = _clean_path(request.args.get("excel_path", ""))
    if not p or not os.path.exists(p):
        return jsonify({"error": "文件不存在"}), 404
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    source_type = request.args.get("source_type", "direct")
    try:
        if source_type in {"douyin", "feigua"}:
            sheets_raw = request.args.get("sheets", "").strip()
            sheets_filter = [s for s in sheets_raw.split("|") if s] if sheets_raw else None
            return jsonify({"count": count_douyin(p, sheets_filter), "date_min": "", "date_max": ""})
        if source_type == "ygj":
            return jsonify({"count": count_ygj(p), "date_min": "", "date_max": ""})
        return jsonify(excel_summary(p, date_from, date_to))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@upload_bp.route("/excel_sheets", methods=["POST"])
def excel_sheets_route():
    data = request.get_json(force=True) or {}
    p = _clean_path(data.get("excel_path") or "")
    if not p or not os.path.exists(p):
        return jsonify({"sheets": []})
    try:
        return jsonify({"sheets": get_sheet_names(p)})
    except Exception as e:
        return jsonify({"sheets": [], "error": str(e)})


@upload_bp.route("/cover")
def cover():
    p = request.args.get("path", "")
    if not p or "covers" not in p or not p.lower().endswith(".jpg") or not os.path.exists(p):
        return "not found", 404
    return send_file(p, mimetype="image/jpeg")
