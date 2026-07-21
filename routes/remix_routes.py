"""独立混剪工作台 API。"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime

from flask import Blueprint, jsonify, request, send_file, send_from_directory, session

from config import REMIX_MEDIA_DIR, REMIX_OUTPUT_DIR
from db import db_conn
from services.remix.media_probe import probe_image, probe_media
from services.remix.planner import build_plan, calculate_capacity, score_video_differences
from services.remix.renderer import run_render_batch


remix_bp = Blueprint("remix_bp", __name__)
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")


def _safe_component(value):
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value or ""))[:80] or "user"


def _media_dir(user, project_id):
    return os.path.join(REMIX_MEDIA_DIR, _safe_component(user), project_id)


def _output_dir(user, project_id, batch_id):
    return os.path.join(REMIX_OUTPUT_DIR, _safe_component(user), project_id, batch_id)


def _default_spec():
    return {
        "version": 1,
        "canvas_ratio": "9:16",
        "resolution": "1080x1920",
        "fps": 30,
        "audio_type": "bgm_timeline",
        "notes": "",
        "slots": [],
        "audio_assets": [],
        "watermark": {
            "enabled": False,
            "asset_id": None,
            "name": "",
            "url": "",
            "position": "bottom_right",
            "scale": 0.15,
            "opacity": 1.0,
        },
        "target_count": 10,
        "seed": 2026,
        "dedupe": True,
    }


def _project_row(project_id):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM mix_projects WHERE id=? AND user=?",
            (project_id, session["user"]),
        ).fetchone()
    return dict(row) if row else None


def _serialize_project(row):
    spec = json.loads(row.pop("spec_json") or "{}")
    row["spec"] = spec
    row["structure_count"] = len(spec.get("slots", []))
    row["clip_count"] = sum(len(slot.get("clip_assets", [])) for slot in spec.get("slots", []))
    row["audio_count"] = len(spec.get("audio_assets", []))
    row["capacity"] = calculate_capacity(spec)
    with db_conn() as conn:
        counts = conn.execute(
            "SELECT kind,COUNT(*) AS count FROM mix_outputs "
            "WHERE project_id=? AND user=? AND status='done' GROUP BY kind",
            (row["id"], row["user"]),
        ).fetchall()
    output_counts = {item["kind"]: item["count"] for item in counts}
    row["preview_count"] = output_counts.get("preview", 0)
    row["output_count"] = output_counts.get("final", 0)
    return row


@remix_bp.route("/remix/projects/<project_id>")
def remix_editor_page(project_id):
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "remix-project.html",
    )


@remix_bp.route("/api/remix/projects", methods=["GET"])
def remix_projects():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM mix_projects WHERE user=? ORDER BY updated_at DESC",
            (session["user"],),
        ).fetchall()
    return jsonify({"projects": [_serialize_project(dict(row)) for row in rows]})


@remix_bp.route("/api/remix/projects", methods=["POST"])
def remix_create_project():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "未命名混剪项目").strip()[:80]
    project_id = uuid.uuid4().hex
    now = _now()
    spec = _default_spec()
    spec.update({key: data[key] for key in ("canvas_ratio", "resolution", "fps", "audio_type", "notes") if key in data})
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO mix_projects(id,user,name,status,spec_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (project_id, session["user"], name, "draft", json.dumps(spec, ensure_ascii=False), now, now),
        )
    return jsonify({"project": _serialize_project(_project_row(project_id))}), 201


@remix_bp.route("/api/remix/projects/<project_id>", methods=["GET", "PUT", "DELETE"])
def remix_project(project_id):
    row = _project_row(project_id)
    if not row:
        return jsonify({"error": "项目不存在或无权访问"}), 404
    if request.method == "GET":
        return jsonify({"project": _serialize_project(row)})
    if request.method == "DELETE":
        with db_conn() as conn:
            batch_ids = [item["id"] for item in conn.execute(
                "SELECT id FROM mix_render_batches WHERE project_id=? AND user=?",
                (project_id, session["user"]),
            ).fetchall()]
            media_paths = [item["stored_path"] for item in conn.execute(
                "SELECT stored_path FROM mix_media WHERE project_id=? AND user=?",
                (project_id, session["user"]),
            ).fetchall()]
            output_paths = [item["file_path"] for item in conn.execute(
                "SELECT file_path FROM mix_outputs WHERE project_id=? AND user=? AND file_path IS NOT NULL",
                (project_id, session["user"]),
            ).fetchall()]
            conn.execute("DELETE FROM mix_outputs WHERE project_id=? AND user=?", (project_id, session["user"]))
            conn.execute("DELETE FROM mix_render_batches WHERE project_id=? AND user=?", (project_id, session["user"]))
            conn.execute("DELETE FROM mix_plans WHERE project_id=? AND user=?", (project_id, session["user"]))
            conn.execute("DELETE FROM mix_media WHERE project_id=? AND user=?", (project_id, session["user"]))
            conn.execute("DELETE FROM mix_projects WHERE id=? AND user=?", (project_id, session["user"]))
            if batch_ids:
                placeholders = ",".join("?" for _ in batch_ids)
                conn.execute(
                    f"UPDATE tasks SET out_path=NULL WHERE type='remix_final' AND id IN ({placeholders})",
                    batch_ids,
                )
        for path in [*media_paths, *output_paths]:
            if path and os.path.isfile(path):
                os.remove(path)
        shutil.rmtree(_media_dir(session["user"], project_id), ignore_errors=True)
        shutil.rmtree(os.path.join(REMIX_OUTPUT_DIR, _safe_component(session["user"]), project_id), ignore_errors=True)
        return jsonify({"ok": True})

    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or row["name"]).strip()[:80]
    spec = data.get("spec")
    if not isinstance(spec, dict):
        return jsonify({"error": "缺少有效的项目配置"}), 400
    spec["version"] = 1
    now = _now()
    with db_conn() as conn:
        conn.execute(
            "UPDATE mix_projects SET name=?,spec_json=?,updated_at=? WHERE id=? AND user=?",
            (name, json.dumps(spec, ensure_ascii=False), now, project_id, session["user"]),
        )
    return jsonify({"project": _serialize_project(_project_row(project_id))})


@remix_bp.route("/api/remix/projects/<project_id>/media", methods=["POST"])
def remix_upload_media(project_id):
    if not _project_row(project_id):
        return jsonify({"error": "项目不存在或无权访问"}), 404
    kind = request.form.get("kind", "clip")
    slot_id = request.form.get("slot_id") or None
    allowed_extensions = {
        "clip": VIDEO_EXTENSIONS,
        "audio": AUDIO_EXTENSIONS,
        "watermark": IMAGE_EXTENSIONS,
    }
    if kind not in allowed_extensions:
        return jsonify({"error": "无效的素材类型"}), 400
    allowed = allowed_extensions[kind]
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "请选择文件"}), 400
    if kind == "watermark" and len(files) != 1:
        return jsonify({"error": "一次只能上传一张水印图片"}), 400

    prepared_files = []
    for uploaded in files:
        original_name = os.path.basename(uploaded.filename or "")
        ext = os.path.splitext(original_name)[1].lower()
        if ext not in allowed:
            return jsonify({"error": f"不支持的文件格式：{original_name}"}), 400
        prepared_files.append((uploaded, original_name, ext))

    save_dir = _media_dir(session["user"], project_id)
    os.makedirs(save_dir, exist_ok=True)
    assets = []
    saved_files = []
    try:
        for uploaded, original_name, ext in prepared_files:
            asset_id = uuid.uuid4().hex
            stored_path = os.path.join(save_dir, f"{asset_id}{ext}")
            uploaded.save(stored_path)
            saved_files.append((asset_id, stored_path, original_name, uploaded.mimetype, None))
            metadata = probe_image(stored_path) if kind == "watermark" else probe_media(stored_path)
            if kind == "clip" and not metadata["has_video"]:
                raise ValueError(f"{original_name} 不是可用视频")
            if kind == "audio" and not metadata["has_audio"]:
                raise ValueError(f"{original_name} 不包含可用音轨")
            saved_files[-1] = (asset_id, stored_path, original_name, uploaded.mimetype, metadata)
    except Exception as exc:
        for _, path, *_ in saved_files:
            if os.path.isfile(path):
                os.remove(path)
        return jsonify({"error": f"媒体检测失败：{exc}"}), 400

    for asset_id, stored_path, original_name, mime_type, metadata in saved_files:
        size = os.path.getsize(stored_path)
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO mix_media(id,project_id,user,kind,slot_id,original_name,stored_path,mime_type,size_bytes,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (asset_id, project_id, session["user"], kind, slot_id, original_name, stored_path, mime_type, size, _now()),
            )
        assets.append({
            "id": asset_id,
            "name": original_name,
            "kind": kind,
            "slot_id": slot_id,
            "size": size,
            "duration": metadata.get("duration", 0),
            "has_audio": metadata.get("has_audio", False),
            "width": metadata["width"],
            "height": metadata["height"],
            "fps": metadata.get("fps"),
            "enabled": True,
            "weight": 1,
            "volume": 1.0,
            "max_uses": None,
            "url": f"/api/remix/media/{asset_id}",
        })
    if kind != "watermark":
        return jsonify({"assets": assets}), 201

    asset = assets[0]
    spec = json.loads(_project_row(project_id)["spec_json"] or "{}")
    old_watermark = spec.get("watermark") if isinstance(spec.get("watermark"), dict) else {}
    old_asset_id = old_watermark.get("asset_id")
    watermark = {
        **old_watermark,
        "enabled": True,
        "asset_id": asset["id"],
        "name": asset["name"],
        "url": asset["url"],
        "position": old_watermark.get("position", "bottom_right"),
        "scale": old_watermark.get("scale", 0.15),
        "opacity": old_watermark.get("opacity", 1.0),
    }
    spec["watermark"] = watermark
    old_path = None
    with db_conn() as conn:
        if old_asset_id and old_asset_id != asset["id"]:
            old_row = conn.execute(
                "SELECT stored_path FROM mix_media WHERE id=? AND project_id=? AND user=? AND kind='watermark'",
                (old_asset_id, project_id, session["user"]),
            ).fetchone()
            old_path = old_row["stored_path"] if old_row else None
            conn.execute(
                "DELETE FROM mix_media WHERE id=? AND project_id=? AND user=? AND kind='watermark'",
                (old_asset_id, project_id, session["user"]),
            )
        conn.execute(
            "UPDATE mix_projects SET spec_json=?,updated_at=? WHERE id=? AND user=?",
            (json.dumps(spec, ensure_ascii=False), _now(), project_id, session["user"]),
        )
    if old_path and os.path.isfile(old_path):
        os.remove(old_path)
    return jsonify({"assets": assets, "watermark": watermark}), 201


@remix_bp.route("/api/remix/media/<asset_id>")
def remix_media(asset_id):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM mix_media WHERE id=? AND user=?",
            (asset_id, session["user"]),
        ).fetchone()
    if not row or not os.path.isfile(row["stored_path"]):
        return jsonify({"error": "素材不存在或无权访问"}), 404
    return send_file(row["stored_path"], download_name=row["original_name"], conditional=True)


@remix_bp.route("/api/remix/projects/<project_id>/media/<asset_id>", methods=["DELETE"])
def remix_delete_media(project_id, asset_id):
    project = _project_row(project_id)
    if not project:
        return jsonify({"error": "项目不存在或无权访问"}), 404
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM mix_media WHERE id=? AND project_id=? AND user=?",
            (asset_id, project_id, session["user"]),
        ).fetchone()
    if not row:
        return jsonify({"error": "素材不存在或无权访问"}), 404

    spec = json.loads(project["spec_json"])
    if row["kind"] == "audio":
        spec["audio_assets"] = [item for item in spec.get("audio_assets", []) if item.get("id") != asset_id]
    elif row["kind"] == "watermark":
        watermark = spec.get("watermark") if isinstance(spec.get("watermark"), dict) else {}
        if watermark.get("asset_id") == asset_id:
            spec["watermark"] = {
                **watermark,
                "enabled": False,
                "asset_id": None,
                "name": "",
                "url": "",
            }
    else:
        for slot in spec.get("slots", []):
            slot["clip_assets"] = [item for item in slot.get("clip_assets", []) if item.get("id") != asset_id]
    with db_conn() as conn:
        conn.execute("DELETE FROM mix_media WHERE id=? AND project_id=? AND user=?", (asset_id, project_id, session["user"]))
        conn.execute(
            "UPDATE mix_projects SET spec_json=?,updated_at=? WHERE id=? AND user=?",
            (json.dumps(spec, ensure_ascii=False), _now(), project_id, session["user"]),
        )
    if os.path.isfile(row["stored_path"]):
        os.remove(row["stored_path"])
    return jsonify({"ok": True, "project": _serialize_project(_project_row(project_id))})


@remix_bp.route("/api/remix/projects/<project_id>/slots/<slot_id>", methods=["DELETE"])
def remix_delete_slot(project_id, slot_id):
    project = _project_row(project_id)
    if not project:
        return jsonify({"error": "项目不存在或无权访问"}), 404
    spec = json.loads(project["spec_json"])
    slot = next((item for item in spec.get("slots", []) if item.get("id") == slot_id), None)
    if not slot:
        return jsonify({"error": "结构段不存在"}), 404
    asset_ids = [item.get("id") for item in slot.get("clip_assets", []) if item.get("id")]
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT stored_path FROM mix_media WHERE project_id=? AND user=? AND slot_id=?",
            (project_id, session["user"], slot_id),
        ).fetchall()
        conn.execute(
            "DELETE FROM mix_media WHERE project_id=? AND user=? AND slot_id=?",
            (project_id, session["user"], slot_id),
        )
        spec["slots"] = [item for item in spec.get("slots", []) if item.get("id") != slot_id]
        conn.execute(
            "UPDATE mix_projects SET spec_json=?,updated_at=? WHERE id=? AND user=?",
            (json.dumps(spec, ensure_ascii=False), _now(), project_id, session["user"]),
        )
    for row in rows:
        if os.path.isfile(row["stored_path"]):
            os.remove(row["stored_path"])
    return jsonify({"ok": True, "deleted_assets": len(asset_ids), "project": _serialize_project(_project_row(project_id))})


@remix_bp.route("/api/remix/projects/<project_id>/plan", methods=["POST"])
def remix_plan(project_id):
    row = _project_row(project_id)
    if not row:
        return jsonify({"error": "项目不存在或无权访问"}), 404
    data = request.get_json(silent=True) or {}
    spec = json.loads(row["spec_json"])
    try:
        target_count = int(data.get("target_count") or spec.get("target_count") or 1)
        seed = int(data.get("seed") or spec.get("seed") or 2026)
        planned = build_plan(spec, target_count, seed)
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc), "capacity": calculate_capacity(spec)}), 400

    plan_id = uuid.uuid4().hex
    now = _now()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO mix_plans(id,project_id,user,seed,target_count,capacity,items_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (plan_id, project_id, session["user"], seed, target_count, planned["capacity"], json.dumps(planned["items"], ensure_ascii=False), now),
        )
        conn.execute(
            "UPDATE mix_projects SET last_planned_at=?,updated_at=? WHERE id=? AND user=?",
            (now, now, project_id, session["user"]),
        )
    return jsonify({"plan_id": plan_id, **planned})


def _serialize_batch(row):
    batch = dict(row)
    with db_conn() as conn:
        outputs = conn.execute(
            "SELECT id,signature,kind,status,duration,error,created_at,updated_at "
            "FROM mix_outputs WHERE batch_id=? AND user=? ORDER BY created_at,id",
            (batch["id"], session["user"]),
        ).fetchall()
    batch["outputs"] = [
        {
            **dict(output),
            "url": f"/api/remix/outputs/{output['id']}/file" if output["status"] == "done" else None,
        }
        for output in outputs
    ]
    return batch


@remix_bp.route("/api/remix/projects/<project_id>/latest-plan")
def remix_latest_plan(project_id):
    project = _project_row(project_id)
    if not project:
        return jsonify({"error": "项目不存在或无权访问"}), 404
    if project.get("last_planned_at") and project["updated_at"] > project["last_planned_at"]:
        return jsonify({"plan": None, "batches": []})
    with db_conn() as conn:
        plan = conn.execute(
            "SELECT * FROM mix_plans WHERE project_id=? AND user=? ORDER BY created_at DESC LIMIT 1",
            (project_id, session["user"]),
        ).fetchone()
    if not plan:
        return jsonify({"plan": None, "batches": []})
    plan_data = dict(plan)
    plan_data["items"] = score_video_differences(json.loads(plan_data.pop("items_json") or "[]"))
    with db_conn() as conn:
        batches = conn.execute(
            "SELECT * FROM mix_render_batches WHERE plan_id=? AND user=? ORDER BY created_at DESC",
            (plan_data["id"], session["user"]),
        ).fetchall()
    return jsonify({
        "plan": {
            "plan_id": plan_data["id"],
            "capacity": plan_data["capacity"],
            "items": plan_data["items"],
        },
        "batches": [_serialize_batch(row) for row in batches],
    })


@remix_bp.route("/api/remix/projects/<project_id>/plans/<plan_id>/review", methods=["PUT"])
def remix_review_plan_item(project_id, plan_id):
    if not _project_row(project_id):
        return jsonify({"error": "项目不存在或无权访问"}), 404
    data = request.get_json(silent=True) or {}
    signature = str(data.get("signature") or "")
    review_tag = str(data.get("review_tag") or "")
    if review_tag not in {"", "favorite", "candidate", "reject"}:
        return jsonify({"error": "无效的预览标签"}), 400
    with db_conn() as conn:
        plan = conn.execute(
            "SELECT items_json FROM mix_plans WHERE id=? AND project_id=? AND user=?",
            (plan_id, project_id, session["user"]),
        ).fetchone()
        if not plan:
            return jsonify({"error": "组合方案不存在或无权访问"}), 404
        items = json.loads(plan["items_json"] or "[]")
        item = next((row for row in items if row.get("signature") == signature), None)
        if not item:
            return jsonify({"error": "组合不存在"}), 404
        if review_tag:
            item["review_tag"] = review_tag
        else:
            item.pop("review_tag", None)
        conn.execute(
            "UPDATE mix_plans SET items_json=? WHERE id=? AND project_id=? AND user=?",
            (json.dumps(items, ensure_ascii=False), plan_id, project_id, session["user"]),
        )
    return jsonify({"signature": signature, "review_tag": review_tag})


@remix_bp.route("/api/remix/projects/<project_id>/plans/<plan_id>/render", methods=["POST"])
def remix_start_render(project_id, plan_id):
    project = _project_row(project_id)
    if not project:
        return jsonify({"error": "项目不存在或无权访问"}), 404
    with db_conn() as conn:
        plan = conn.execute(
            "SELECT * FROM mix_plans WHERE id=? AND project_id=? AND user=?",
            (plan_id, project_id, session["user"]),
        ).fetchone()
    if not plan:
        return jsonify({"error": "组合方案不存在或无权访问"}), 404
    data = request.get_json(silent=True) or {}
    kind = data.get("kind", "preview")
    if kind not in {"preview", "final"}:
        return jsonify({"error": "无效的渲染类型"}), 400
    all_items = json.loads(plan["items_json"] or "[]")
    signatures = data.get("signatures") or [item.get("signature") for item in all_items]
    signatures = list(dict.fromkeys(str(item) for item in signatures if item))
    selected = [item for item in all_items if item.get("signature") in signatures]
    if not selected:
        return jsonify({"error": "请选择至少一个组合"}), 400
    if len(selected) > 100:
        return jsonify({"error": "单批次最多生成 100 条"}), 400
    with db_conn() as conn:
        running = conn.execute(
            "SELECT id FROM mix_render_batches WHERE project_id=? AND user=? AND status IN ('queued','running') LIMIT 1",
            (project_id, session["user"]),
        ).fetchone()
    if running:
        return jsonify({"error": "当前项目已有渲染任务进行中", "batch_id": running["id"]}), 409

    batch_id = uuid.uuid4().hex
    now = _now()
    output_dir = _output_dir(session["user"], project_id, batch_id)
    output_jobs = []
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO mix_render_batches(id,project_id,plan_id,user,kind,status,total,done,selected_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (batch_id, project_id, plan_id, session["user"], kind, "queued", len(selected), 0, json.dumps(signatures, ensure_ascii=False), now, now),
        )
        if kind == "final":
            conn.execute(
                "INSERT INTO tasks(id,user,type,title,source_type,status,created_at,updated_at,total,done,job_dir) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    batch_id,
                    session["user"],
                    "remix_final",
                    f"混剪成片｜{project['name']}｜{len(selected)}条",
                    "混剪工作台",
                    "queued",
                    now,
                    now,
                    len(selected),
                    0,
                    output_dir,
                ),
            )
        for item in selected:
            output_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO mix_outputs(id,batch_id,project_id,plan_id,user,signature,kind,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (output_id, batch_id, project_id, plan_id, session["user"], item["signature"], kind, "queued", now, now),
            )
            output_jobs.append({"output_id": output_id, "item": item})
        media_rows = conn.execute(
            "SELECT * FROM mix_media WHERE project_id=? AND user=?",
            (project_id, session["user"]),
        ).fetchall()
    media = {row["id"]: dict(row) for row in media_rows}
    spec = json.loads(project["spec_json"])
    threading.Thread(
        target=run_render_batch,
        args=(batch_id, spec, output_jobs, media, output_dir, kind),
        daemon=True,
    ).start()
    with db_conn() as conn:
        batch = conn.execute("SELECT * FROM mix_render_batches WHERE id=?", (batch_id,)).fetchone()
    return jsonify({"batch": _serialize_batch(batch)}), 202


@remix_bp.route("/api/remix/artifacts")
def remix_artifacts():
    params = () if session.get("user") == "admin" else (session["user"],)
    user_filter = "" if session.get("user") == "admin" else " AND user=?"
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id,user,title,status,out_path,created_at,updated_at FROM tasks "
            "WHERE type='remix_final' AND status IN ('done','partial') AND out_path IS NOT NULL"
            f"{user_filter} ORDER BY created_at DESC LIMIT 100",
            params,
        ).fetchall()
    artifacts = []
    for row in rows:
        item = dict(row)
        if not item["out_path"] or not os.path.isfile(item["out_path"]):
            continue
        artifacts.append({
            "id": item["id"],
            "user": item["user"],
            "title": item["title"],
            "name": os.path.basename(item["out_path"]),
            "status": item["status"],
            "size": os.path.getsize(item["out_path"]),
            "created_at": item["created_at"],
            "updated_at": item["updated_at"],
            "download_url": f"/download/{item['id']}",
        })
    return jsonify({"artifacts": artifacts})


@remix_bp.route("/api/remix/artifacts/<task_id>", methods=["DELETE"])
def remix_delete_artifact(task_id):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT id,user,out_path FROM tasks WHERE id=? AND type='remix_final'",
            (task_id,),
        ).fetchone()
    if not row or (row["user"] != session.get("user") and session.get("user") != "admin"):
        return jsonify({"error": "产物不存在或无权访问"}), 404
    path = row["out_path"]
    if path:
        real_path = os.path.realpath(path)
        output_root = os.path.realpath(REMIX_OUTPUT_DIR)
        if not (real_path == output_root or real_path.startswith(output_root + os.sep)):
            return jsonify({"error": "产物路径无效"}), 400
        if os.path.isfile(real_path):
            os.remove(real_path)
    with db_conn() as conn:
        conn.execute(
            "UPDATE tasks SET out_path=NULL,updated_at=? WHERE id=? AND type='remix_final'",
            (_now(), task_id),
        )
    return jsonify({"ok": True})


@remix_bp.route("/api/remix/render-batches/<batch_id>")
def remix_render_batch(batch_id):
    with db_conn() as conn:
        batch = conn.execute(
            "SELECT * FROM mix_render_batches WHERE id=? AND user=?",
            (batch_id, session["user"]),
        ).fetchone()
    if not batch:
        return jsonify({"error": "渲染批次不存在或无权访问"}), 404
    return jsonify({"batch": _serialize_batch(batch)})


@remix_bp.route("/api/remix/outputs/<output_id>/file")
def remix_output_file(output_id):
    with db_conn() as conn:
        output = conn.execute(
            "SELECT * FROM mix_outputs WHERE id=? AND user=? AND status='done'",
            (output_id, session["user"]),
        ).fetchone()
    if not output or not output["file_path"] or not os.path.isfile(output["file_path"]):
        return jsonify({"error": "成片不存在或无权访问"}), 404
    return send_file(
        output["file_path"],
        mimetype="video/mp4",
        download_name=os.path.basename(output["file_path"]),
        conditional=True,
    )
