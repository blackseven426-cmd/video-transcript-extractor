import os
import mimetypes
import queue
import sqlite3
import threading
import time
import uuid

from flask import Blueprint, jsonify, request, send_file, session

from auth import user_can_access
from config import KIMI_API_KEY, KIMI_VISION_MODEL
from db import db_conn, get_task
from services.visual_review import (
    AUTO_AI_THRESHOLD,
    NON_AI_THRESHOLD,
    export_review_workbook,
    list_ai_type_labels,
    load_json,
    prepare_review_segments,
    pending_human_review_count,
    resolve_job_file,
    run_visual_review,
    source_manifest_path,
    summarize_review_document,
    update_audio_review,
    update_human_review,
)
from task_queue import _jobs


visual_review_bp = Blueprint("visual_review_bp", __name__)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _review_task(job_id):
    task = get_task(job_id)
    if not task or task.get("type") != "visual_review" or not user_can_access(job_id):
        return None
    return task


def _review_path(task, job_id):
    job = _jobs.get(job_id) or {}
    return job.get("review_path") or task.get("out_path") or ""


def _public_document(document, job_id):
    all_labels = list_ai_type_labels(include_disabled=True)
    audio_type_label = next(
        (item["name"] for item in all_labels if item.get("system_key") == "ai_audio"),
        "AI音频",
    )
    public_segments = []
    for segment in document.get("segments") or []:
        public = {
            key: value for key, value in segment.items()
            if key not in {"media_relpath", "contact_sheet_relpath"}
        }
        public["media_url"] = f"/api/visual-review/{job_id}/media/{segment.get('media_id')}"
        public["contact_sheet_url"] = (
            f"/api/visual-review/{job_id}/contact/{segment.get('id')}"
            if segment.get("contact_sheet_relpath") else ""
        )
        public_segments.append(public)
    public_audio_reviews = []
    for review in document.get("audio_reviews") or []:
        public = {key: value for key, value in review.items() if key != "media_relpath"}
        public["media_url"] = f"/api/visual-review/{job_id}/media/{review.get('media_id')}"
        public_audio_reviews.append(public)
    return {
        "job_id": job_id,
        "status": document.get("status", "unknown"),
        "error": document.get("error", ""),
        "model": document.get("model", ""),
        "non_ai_threshold": document.get("non_ai_threshold", NON_AI_THRESHOLD),
        "auto_ai_threshold": document.get("auto_ai_threshold", AUTO_AI_THRESHOLD),
        "summary": summarize_review_document(document),
        "ai_type_labels": [item for item in all_labels if item["enabled"] and item["selectable"]],
        "audio_type_label": audio_type_label,
        "segments": public_segments,
        "audio_reviews": public_audio_reviews,
        "is_admin": session.get("user") == "admin",
    }


@visual_review_bp.route("/api/visual-review/labels")
def visual_review_labels():
    return jsonify({
        "labels": list_ai_type_labels(include_disabled=session.get("user") == "admin"),
        "is_admin": session.get("user") == "admin",
    })


@visual_review_bp.route("/api/visual-review/labels", methods=["POST"])
def create_visual_review_label():
    if session.get("user") != "admin":
        return jsonify({"error": "仅管理员可维护 AI 类型"}), 403
    data = request.get_json(force=True) or {}
    name = str(data.get("name") or "").strip()
    description = str(data.get("description") or "").strip()
    if not name or len(name) > 30:
        return jsonify({"error": "标签名称不能为空且最多 30 个字符"}), 400
    label_id = uuid.uuid4().hex
    try:
        with db_conn() as connection:
            next_order = connection.execute(
                "SELECT COALESCE(MAX(sort_order),0)+10 AS value FROM ai_review_labels"
            ).fetchone()["value"]
            connection.execute(
                "INSERT INTO ai_review_labels("
                "id,name,description,sort_order,enabled,selectable,created_at,updated_at"
                ") VALUES(?,?,?,?,1,1,?,?)",
                (label_id, name, description[:200], int(data.get("sort_order") or next_order), _now(), _now()),
            )
    except sqlite3.IntegrityError:
        return jsonify({"error": "AI 类型名称已存在"}), 409
    return jsonify({"ok": True, "labels": list_ai_type_labels(include_disabled=True)})


@visual_review_bp.route("/api/visual-review/labels/<label_id>", methods=["PATCH"])
def update_visual_review_label(label_id):
    if session.get("user") != "admin":
        return jsonify({"error": "仅管理员可维护 AI 类型"}), 403
    data = request.get_json(force=True) or {}
    fields = {}
    if "name" in data:
        name = str(data.get("name") or "").strip()
        if not name or len(name) > 30:
            return jsonify({"error": "标签名称不能为空且最多 30 个字符"}), 400
        fields["name"] = name
    if "description" in data:
        fields["description"] = str(data.get("description") or "").strip()[:200]
    if "sort_order" in data:
        try:
            fields["sort_order"] = int(data.get("sort_order"))
        except (TypeError, ValueError):
            return jsonify({"error": "排序必须是整数"}), 400
    if "enabled" in data:
        fields["enabled"] = 1 if data.get("enabled") else 0
    if not fields:
        return jsonify({"error": "没有可更新的内容"}), 400
    fields["updated_at"] = _now()
    assignments = ",".join(f"{key}=?" for key in fields)
    try:
        with db_conn() as connection:
            cursor = connection.execute(
                f"UPDATE ai_review_labels SET {assignments} WHERE id=?",
                (*fields.values(), label_id),
            )
            if not cursor.rowcount:
                return jsonify({"error": "AI 类型不存在"}), 404
    except sqlite3.IntegrityError:
        return jsonify({"error": "AI 类型名称已存在"}), 409
    return jsonify({"ok": True, "labels": list_ai_type_labels(include_disabled=True)})


@visual_review_bp.route("/api/visual-review/start", methods=["POST"])
def start_visual_review():
    if not KIMI_API_KEY:
        return jsonify({"error": "服务器未配置 KIMI_API_KEY 或 MOONSHOT_API_KEY"}), 400
    data = request.get_json(force=True) or {}
    structure_job_id = str(data.get("structure_job_id") or "").strip()
    if not structure_job_id or not user_can_access(structure_job_id):
        return jsonify({"error": "结构化任务不存在"}), 404
    structure_task = get_task(structure_job_id) or {}
    if structure_task.get("type") != "structure" or structure_task.get("status") not in {"done", "partial"}:
        return jsonify({"error": "请先完成文案结构化"}), 400
    structure_job = _jobs.get(structure_job_id) or {}
    structure_path = structure_job.get("out_path") or structure_task.get("out_path") or ""
    if not structure_path or not os.path.isfile(structure_path):
        return jsonify({"error": "结构化结果文件不存在"}), 404
    source_path = structure_task.get("input_path") or structure_path
    manifest_path = source_manifest_path(source_path)
    if not os.path.isfile(manifest_path):
        return jsonify({"error": "该任务没有保存原视频和 ASR 时间轴，请使用新版本重新执行文案提取"}), 400

    owner = structure_task.get("user") or session["user"]
    with db_conn() as connection:
        existing = connection.execute(
            "SELECT * FROM tasks WHERE user=? AND type='visual_review' AND input_path=? "
            "AND status IN ('running','done','partial','error') ORDER BY created_at DESC LIMIT 1",
            (owner, structure_path),
        ).fetchone()
    if existing:
        existing = dict(existing)
        existing_path = existing.get("out_path") or ""
        live_job = _jobs.get(existing["id"])
        if existing["status"] == "running" and live_job and live_job.get("status") == "running":
            return jsonify({
                "job_id": existing["id"],
                "status": existing["status"],
                "reused": True,
                "total": existing.get("total", 0),
            })
        if existing["status"] == "done" and existing_path and os.path.isfile(existing_path):
            return jsonify({
                "job_id": existing["id"],
                "status": existing["status"],
                "reused": True,
                "total": existing.get("total", 0),
            })

    try:
        segments, warnings = prepare_review_segments(structure_path, manifest_path)
    except Exception as error:
        return jsonify({"error": f"审核素材准备失败：{error}"}), 400
    if not segments:
        return jsonify({"error": "结构化结果中没有可审核的语义段"}), 400

    job_dir = os.path.dirname(os.path.abspath(manifest_path))
    resumed = bool(
        existing and existing.get("out_path") and os.path.isfile(existing["out_path"])
        and existing.get("status") in {"running", "partial", "error"}
    )
    if resumed:
        job_id = existing["id"]
        review_path = existing["out_path"]
        try:
            saved_document = load_json(review_path)
        except Exception as error:
            return jsonify({"error": f"读取已有审核进度失败：{error}"}), 500
        current_ids = {str(item.get("id") or "") for item in segments}
        saved_by_id = {
            str(item.get("id") or ""): item
            for item in saved_document.get("segments") or []
            if str(item.get("id") or "") in current_ids
        }
        saved_results = list(saved_by_id.values())
        saved_count = len(saved_results)
        with db_conn() as connection:
            connection.execute(
                "UPDATE tasks SET status='running',updated_at=?,total=?,done=?,error=NULL,out_path=?,job_dir=? "
                "WHERE id=?",
                (_now(), len(segments), saved_count, review_path, job_dir, job_id),
            )
    else:
        job_id = str(uuid.uuid4())
        review_path = os.path.join(job_dir, "visual_review", f"review_{structure_job_id}.json")
        saved_results = []
        saved_count = 0
        with db_conn() as connection:
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,total,done,input_path,out_path,job_dir) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id, owner, "visual_review", "AI 画面审核", "running", _now(), _now(),
                    len(segments), 0, structure_path, review_path, job_dir,
                ),
            )
    _jobs[job_id] = {
        "id": job_id,
        "queue": queue.Queue(),
        "results": list(saved_results),
        "status": "running",
        "stop": False,
        "paused": False,
        "lock": threading.Lock(),
        "type": "visual_review",
        "user": owner,
        "review_path": review_path,
    }
    config = {
        "segments": segments,
        "job_dir": job_dir,
        "review_path": review_path,
        "structure_job_id": structure_job_id,
        "resume": resumed,
    }
    threading.Thread(target=run_visual_review, args=(job_id, config), daemon=True).start()
    remaining = max(0, len(segments) - saved_count)
    return jsonify({
        "job_id": job_id,
        "status": "running",
        "reused": False,
        "resumed": resumed,
        "done": saved_count,
        "remaining": remaining,
        "total": len(segments),
        "estimated_cost_min": round(remaining * 0.016, 2),
        "estimated_cost_max": round(remaining * 0.029, 2),
        "warnings": warnings,
        "model": KIMI_VISION_MODEL,
    })


@visual_review_bp.route("/api/visual-review/<job_id>")
def visual_review_detail(job_id):
    task = _review_task(job_id)
    if not task:
        return jsonify({"error": "审核任务不存在"}), 404
    path = _review_path(task, job_id)
    if not path or not os.path.isfile(path):
        return jsonify({
            "job_id": job_id,
            "status": task.get("status", "running"),
            "error": task.get("error") or "",
            "done": int(task.get("done") or 0),
            "total": int(task.get("total") or 0),
            "summary": {"total": task.get("total", 0), "auto_passed": 0, "needs_review": 0, "reviewed": 0, "pending": 0},
            "segments": [],
            "audio_reviews": [],
            "ai_type_labels": list_ai_type_labels(selectable_only=True),
        })
    try:
        document = load_json(path)
        document["status"] = task.get("status") or document.get("status", "unknown")
        document["error"] = task.get("error") or ""
        payload = _public_document(document, job_id)
        payload["done"] = int(task.get("done") or 0)
        payload["total"] = int(task.get("total") or 0)
        return jsonify(payload)
    except Exception as error:
        return jsonify({"error": f"读取审核结果失败：{error}"}), 500


@visual_review_bp.route("/api/visual-review/<job_id>/media/<media_id>")
def visual_review_media(job_id, media_id):
    task = _review_task(job_id)
    if not task:
        return "not found", 404
    path = _review_path(task, job_id)
    if not path or not os.path.isfile(path):
        return "not found", 404
    document = load_json(path)
    segment = next(
        (item for item in document.get("segments", []) if str(item.get("media_id")) == str(media_id)),
        None,
    )
    if not segment:
        return "not found", 404
    try:
        media_path = resolve_job_file(task["job_dir"], segment.get("media_relpath"))
    except ValueError:
        return "forbidden", 403
    if not os.path.isfile(media_path):
        return "not found", 404
    mime_type = mimetypes.guess_type(media_path)[0] or "video/mp4"
    return send_file(media_path, conditional=True, mimetype=mime_type)


@visual_review_bp.route("/api/visual-review/<job_id>/contact/<segment_id>")
def visual_review_contact(job_id, segment_id):
    task = _review_task(job_id)
    if not task:
        return "not found", 404
    path = _review_path(task, job_id)
    if not path or not os.path.isfile(path):
        return "not found", 404
    document = load_json(path)
    segment = next((item for item in document.get("segments", []) if item.get("id") == segment_id), None)
    if not segment or not segment.get("contact_sheet_relpath"):
        return "not found", 404
    try:
        contact_path = resolve_job_file(task["job_dir"], segment["contact_sheet_relpath"])
    except ValueError:
        return "forbidden", 403
    if not os.path.isfile(contact_path):
        return "not found", 404
    return send_file(contact_path, conditional=True, mimetype="image/jpeg")


@visual_review_bp.route("/api/visual-review/<job_id>/export")
def export_visual_review(job_id):
    task = _review_task(job_id)
    if not task:
        return jsonify({"error": "审核任务不存在"}), 404
    review_path = _review_path(task, job_id)
    structure_path = task.get("input_path") or ""
    if not review_path or not os.path.isfile(review_path):
        return jsonify({"error": "审核结果不存在"}), 404
    if not structure_path or not os.path.isfile(structure_path):
        return jsonify({"error": "原结构化结果文件不存在"}), 404
    try:
        document = load_json(review_path)
        if document.get("status") == "running":
            return jsonify({"error": "请等待画面初筛结束后再导出"}), 409
        pending = pending_human_review_count(document)
        if pending:
            return jsonify({"error": f"还有 {pending} 项待人工校对，完成后才能下载"}), 409
        output_path = export_review_workbook(
            structure_path,
            review_path,
            task.get("job_dir") or os.path.dirname(review_path),
        )
        return send_file(
            output_path,
            as_attachment=True,
            download_name=os.path.basename(output_path),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except Exception as error:
        return jsonify({"error": f"导出失败：{error}"}), 500


@visual_review_bp.route("/api/visual-review/<job_id>/segments/<segment_id>", methods=["POST"])
def save_visual_review(job_id, segment_id):
    task = _review_task(job_id)
    if not task:
        return jsonify({"error": "审核任务不存在"}), 404
    path = _review_path(task, job_id)
    if not path or not os.path.isfile(path):
        return jsonify({"error": "审核结果不存在"}), 404
    try:
        segment, summary = update_human_review(
            path,
            segment_id,
            request.get_json(force=True) or {},
            session.get("user", ""),
        )
        return jsonify({"ok": True, "segment": segment, "summary": summary})
    except KeyError as error:
        return jsonify({"error": str(error)}), 404
    except ValueError as error:
        return jsonify({"error": str(error)}), 400


@visual_review_bp.route("/api/visual-review/<job_id>/audio/<media_id>", methods=["POST"])
def save_visual_audio_review(job_id, media_id):
    task = _review_task(job_id)
    if not task:
        return jsonify({"error": "审核任务不存在"}), 404
    path = _review_path(task, job_id)
    if not path or not os.path.isfile(path):
        return jsonify({"error": "审核结果不存在"}), 404
    try:
        audio_review, summary = update_audio_review(
            path,
            media_id,
            request.get_json(force=True) or {},
            session.get("user", ""),
        )
        return jsonify({"ok": True, "audio_review": audio_review, "summary": summary})
    except KeyError as error:
        return jsonify({"error": str(error)}), 404
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
