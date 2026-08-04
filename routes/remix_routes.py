"""独立混剪工作台 API。"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import threading
import uuid
from datetime import datetime

from flask import Blueprint, jsonify, request, send_file, send_from_directory, session

from config import MAX_MEDIA_FILES_PER_REQUEST, MAX_SOURCE_FILES_PER_REQUEST, REMIX_MEDIA_DIR, REMIX_OUTPUT_DIR, REMIX_SPLIT_DIR
from db import db_conn
from services.remix.media_probe import probe_image, probe_media
from services.remix.planner import build_plan, calculate_capacity, score_video_differences
from services.remix.renderer import run_render_batch
from services.remix.splitter import (
    ensure_clip_poster,
    export_split_clips,
    generate_frame_strip,
    prepare_split_batch,
    prepare_split_project,
)


remix_bp = Blueprint("remix_bp", __name__)
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
SPLIT_LIBRARY_OWNER = "__asset_library__"


@remix_bp.route("/remix")
def remix_list_page():
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "remix-list.html",
    )


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")


def _safe_component(value):
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value or ""))[:80] or "user"


def _media_dir(user, project_id):
    return os.path.join(REMIX_MEDIA_DIR, _safe_component(user), project_id)


def _output_dir(user, project_id, batch_id):
    return os.path.join(REMIX_OUTPUT_DIR, _safe_component(user), project_id, batch_id)


def _split_project_dir(user, project_id, split_project_id):
    owner = project_id or SPLIT_LIBRARY_OWNER
    return os.path.join(REMIX_SPLIT_DIR, _safe_component(user), _safe_component(owner), split_project_id)


def _split_project_row(split_project_id):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM split_projects WHERE id=? AND user=?",
            (split_project_id, session["user"]),
        ).fetchone()
    return dict(row) if row else None


def _split_boundaries(row, markers):
    fps = max(1.0, float(row.get("fps") or 30))
    final_frame = max(1, round(float(row.get("duration") or 0) * fps))
    frames = [0, *[int(marker["frame_number"]) for marker in markers], final_frame]
    return [(frames[index], frames[index + 1]) for index in range(len(frames) - 1) if frames[index + 1] > frames[index]]


def _timecode(seconds, fps):
    seconds = max(0.0, float(seconds))
    whole = int(seconds)
    frame = min(max(0, int(round((seconds - whole) * fps))), max(0, int(fps) - 1))
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}:{frame:02d}"


def _serialize_split_project(row):
    data = dict(row)
    try:
        thumbnails = json.loads(data.pop("thumbnails_json") or "[]")
    except json.JSONDecodeError:
        thumbnails = []
    with db_conn() as conn:
        markers = [dict(item) for item in conn.execute(
            "SELECT * FROM split_markers WHERE split_project_id=? AND user=? ORDER BY frame_number",
            (data["id"], data["user"]),
        ).fetchall()]
        clips = [dict(item) for item in conn.execute(
            "SELECT c.*,COUNT(DISTINCT r.id) AS ref_count,COUNT(DISTINCT a.id) AS structure_count FROM split_clips c "
            "LEFT JOIN split_clip_refs r ON r.split_clip_id=c.id "
            "LEFT JOIN remix_asset_structure_clips a ON a.split_clip_id=c.id "
            "WHERE c.split_project_id=? AND c.user=? GROUP BY c.id ORDER BY c.start_frame",
            (data["id"], data["user"]),
        ).fetchall()]
        prepare_task = conn.execute(
            "SELECT id,status,error FROM tasks WHERE user=? AND type='split_prepare' AND input_path=? "
            "ORDER BY created_at DESC LIMIT 1",
            (data["user"], data["source_path"]),
        ).fetchone()
    data["proxy_url"] = f"/api/remix/split-projects/{data['id']}/proxy" if data.get("proxy_path") else None
    data["thumbnails"] = [
        {"time": item.get("time", 0), "url": f"/api/remix/split-projects/{data['id']}/thumbnails/{index}"}
        for index, item in enumerate(thumbnails)
    ]
    data["continuous_frame_count"] = max(1, int(round(float(data.get("duration") or 0) * max(1.0, float(data.get("fps") or 30)))))
    workspace = _split_project_dir(data["user"], data["mix_project_id"], data["id"])
    data["continuous_frames_ready"] = os.path.isfile(os.path.join(workspace, "continuous_frames", "000000000.jpg"))
    data["markers"] = markers
    data["clips"] = [{
        **clip,
        "url": f"/api/remix/split-clips/{clip['id']}/file" if clip.get("status") == "done" else None,
        "start_timecode": _timecode(clip["start_seconds"], data.get("fps") or 30),
        "end_timecode": _timecode(clip["end_seconds"], data.get("fps") or 30),
    } for clip in clips]
    data["library_owned"] = data.get("mix_project_id") == SPLIT_LIBRARY_OWNER
    data["prepare_task"] = dict(prepare_task) if prepare_task else None
    data["segments"] = [{
        "start_frame": start_frame,
        "end_frame": end_frame,
        "start_seconds": round(start_frame / max(1.0, float(data.get("fps") or 30)), 6),
        "end_seconds": round(end_frame / max(1.0, float(data.get("fps") or 30)), 6),
    } for start_frame, end_frame in _split_boundaries(data, markers)]
    return data


def _serialize_asset_structures(rows):
    structures = []
    with db_conn() as conn:
        for row in rows:
            data = dict(row)
            clips = [dict(item) for item in conn.execute(
                "SELECT c.id,c.name,c.duration,c.status,c.stored_path "
                "FROM remix_asset_structure_clips a JOIN split_clips c ON c.id=a.split_clip_id "
                "WHERE a.structure_id=? AND a.user=? ORDER BY a.created_at DESC",
                (data["id"], data["user"]),
            ).fetchall()]
            data["clip_count"] = len(clips)
            data["clips"] = [{
                **clip,
                "url": f"/api/remix/split-clips/{clip['id']}/file" if clip.get("status") == "done" else None,
            } for clip in clips]
            structures.append(data)
    return structures


def _default_asset_project_id(user):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT id FROM remix_asset_projects WHERE user=? AND name='未归类素材项目'", (user,)
        ).fetchone()
        if row:
            return row["id"]
        asset_project_id, now = uuid.uuid4().hex, _now()
        conn.execute(
            "INSERT INTO remix_asset_projects(id,user,name,created_at,updated_at) VALUES(?,?,?,?,?)",
            (asset_project_id, user, "未归类素材项目", now, now),
        )
    return asset_project_id


def _asset_project_row(asset_project_id):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM remix_asset_projects WHERE id=? AND user=?", (asset_project_id, session["user"])
        ).fetchone()
    return dict(row) if row else None


def _serialize_unclassified_clips(asset_project_id, user):
    with db_conn() as conn:
        clips = [dict(item) for item in conn.execute(
            "SELECT c.id,c.name,c.duration,c.status,c.stored_path,p.width,p.height,p.fps "
            "FROM split_clips c JOIN split_projects p ON p.id=c.split_project_id "
            "LEFT JOIN remix_asset_structure_clips a ON a.split_clip_id=c.id "
            "WHERE p.asset_project_id=? AND p.user=? AND c.user=? AND c.status='done' "
            "GROUP BY c.id HAVING COUNT(a.id)=0 ORDER BY c.created_at DESC",
            (asset_project_id, user, user),
        ).fetchall()]
    return [{**clip, "url": f"/api/remix/split-clips/{clip['id']}/file"} for clip in clips]


def _serialize_asset_projects(rows):
    projects = []
    with db_conn() as conn:
        for row in rows:
            data = dict(row)
            structures = conn.execute(
                "SELECT * FROM remix_asset_structures WHERE asset_project_id=? AND user=? "
                "ORDER BY updated_at DESC,created_at DESC",
                (data["id"], data["user"]),
            ).fetchall()
            data["structures"] = _serialize_asset_structures(structures)
            data["unclassified_clips"] = _serialize_unclassified_clips(data["id"], data["user"])
            projects.append(data)
    return projects


def _serialize_asset_project_summaries(rows):
    """素材项目列表只返回文件夹摘要，避免一次传输所有片段。"""
    projects = [dict(row) for row in rows]
    if not projects:
        return projects
    project_ids = [project["id"] for project in projects]
    placeholders = ",".join("?" for _ in project_ids)
    user = projects[0]["user"]
    with db_conn() as conn:
        structure_rows = conn.execute(
            f"SELECT asset_project_id,COUNT(*) AS count FROM remix_asset_structures "
            f"WHERE user=? AND asset_project_id IN ({placeholders}) GROUP BY asset_project_id",
            [user, *project_ids],
        ).fetchall()
        unclassified_rows = conn.execute(
            f"SELECT p.asset_project_id,COUNT(*) AS count FROM split_clips c "
            f"JOIN split_projects p ON p.id=c.split_project_id "
            f"WHERE p.user=? AND c.user=? AND c.status='done' "
            f"AND p.asset_project_id IN ({placeholders}) "
            f"AND NOT EXISTS (SELECT 1 FROM remix_asset_structure_clips a WHERE a.split_clip_id=c.id) "
            f"GROUP BY p.asset_project_id",
            [user, user, *project_ids],
        ).fetchall()
    structure_counts = {row["asset_project_id"]: row["count"] for row in structure_rows}
    unclassified_counts = {row["asset_project_id"]: row["count"] for row in unclassified_rows}
    for project in projects:
        project["structure_count"] = structure_counts.get(project["id"], 0)
        project["unclassified_count"] = unclassified_counts.get(project["id"], 0)
    return projects


def _create_split_projects(files, source_project_id=None, asset_project_id=None):
    if not files:
        raise ValueError("请选择至少一条源成片")
    if len(files) > MAX_SOURCE_FILES_PER_REQUEST:
        raise ValueError(f"一次最多导入 {MAX_SOURCE_FILES_PER_REQUEST} 条源成片")
    created, jobs = [], []
    owner_id = source_project_id or SPLIT_LIBRARY_OWNER
    asset_project_id = asset_project_id or _default_asset_project_id(session["user"])
    for uploaded in files:
        source_name = os.path.basename(uploaded.filename or "")
        extension = os.path.splitext(source_name)[1].lower()
        if extension not in VIDEO_EXTENSIONS:
            raise ValueError(f"源成片仅支持 MP4、MOV、WebM：{source_name or '未命名文件'}")
        split_project_id = uuid.uuid4().hex
        workspace = _split_project_dir(session["user"], owner_id, split_project_id)
        source_path = os.path.join(workspace, f"source{extension}")
        os.makedirs(workspace, exist_ok=True)
        try:
            uploaded.save(source_path)
            metadata = probe_media(source_path)
            if not metadata["has_video"]:
                raise ValueError("文件不是可用视频")
        except Exception as exc:
            shutil.rmtree(workspace, ignore_errors=True)
            raise ValueError(f"{source_name} 检测失败：{exc}") from exc
        now, task_id = _now(), uuid.uuid4().hex
        name = os.path.splitext(source_name)[0].strip()[:80] or "未命名拆分项目"
        proxy_path = os.path.join(workspace, "proxy.mp4")
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO split_projects(id,mix_project_id,user,name,source_name,source_path,status,duration,width,height,fps,created_at,updated_at,asset_project_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (split_project_id, owner_id, session["user"], name, source_name, source_path, "preparing",
                 metadata["duration"], metadata["width"], metadata["height"], metadata["fps"] or 30, now, now, asset_project_id),
            )
            conn.execute(
                "INSERT INTO tasks(id,user,type,title,source_type,status,created_at,updated_at,total,done,input_path,job_dir) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, session["user"], "split_prepare", f"画面拆分预处理｜{name}", "素材工作台", "queued", now, now, 1, 0, source_path, workspace),
            )
        created_item = _serialize_split_project(_split_project_row(split_project_id))
        created_item["task_id"] = task_id
        created.append(created_item)
        jobs.append({"split_project_id": split_project_id, "task_id": task_id, "proxy_path": proxy_path,
                     "thumbnails_dir": os.path.join(workspace, "thumbnails"),
                     "continuous_frames_dir": os.path.join(workspace, "continuous_frames")})
    threading.Thread(target=prepare_split_batch, args=(jobs,), daemon=True).start()
    return created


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


@remix_bp.route("/remix/projects/<project_id>/splitter")
def remix_splitter_page(project_id):
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "remix-splitter.html",
    )


@remix_bp.route("/remix/splitter")
def remix_asset_workbench_page():
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "remix-splitter.html",
    )


@remix_bp.route("/api/remix/asset-projects", methods=["GET", "POST"])
def remix_asset_projects():
    if request.method == "GET":
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM remix_asset_projects WHERE user=? ORDER BY updated_at DESC,created_at DESC",
                (session["user"],),
            ).fetchall()
        return jsonify({"asset_projects": _serialize_asset_project_summaries(rows)})
    name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:80]
    if not name:
        return jsonify({"error": "请输入素材项目名称"}), 400
    asset_project_id, now = uuid.uuid4().hex, _now()
    try:
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO remix_asset_projects(id,user,name,created_at,updated_at) VALUES(?,?,?,?,?)",
                (asset_project_id, session["user"], name, now, now),
            )
    except Exception:
        return jsonify({"error": "已存在同名素材项目"}), 409
    return jsonify({"asset_project": _serialize_asset_projects([_asset_project_row(asset_project_id)])[0]}), 201


@remix_bp.route("/api/remix/asset-projects/<asset_project_id>", methods=["GET", "PUT", "DELETE"])
def remix_asset_project(asset_project_id):
    asset_project = _asset_project_row(asset_project_id)
    if not asset_project:
        return jsonify({"error": "素材项目不存在或无权访问"}), 404
    if request.method == "GET":
        return jsonify({"asset_project": _serialize_asset_projects([asset_project])[0]})
    if request.method == "PUT":
        name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:80]
        if not name:
            return jsonify({"error": "请输入素材项目名称"}), 400
        try:
            with db_conn() as conn:
                conn.execute(
                    "UPDATE remix_asset_projects SET name=?,updated_at=? WHERE id=? AND user=?",
                    (name, _now(), asset_project_id, session["user"]),
                )
        except Exception:
            return jsonify({"error": "已存在同名素材项目"}), 409
        return jsonify({"asset_project": _serialize_asset_projects([_asset_project_row(asset_project_id)])[0]})
    if asset_project["name"] == "未归类素材项目":
        return jsonify({"error": "未归类素材项目用于保护未归档资产，不能删除"}), 409
    fallback_id = _default_asset_project_id(session["user"])
    now = _now()
    with db_conn() as conn:
        conn.execute(
            "UPDATE remix_asset_structures SET asset_project_id=? WHERE asset_project_id=? AND user=?",
            (fallback_id, asset_project_id, session["user"]),
        )
        conn.execute(
            "UPDATE split_projects SET asset_project_id=? WHERE asset_project_id=? AND user=?",
            (fallback_id, asset_project_id, session["user"]),
        )
        conn.execute("UPDATE remix_asset_projects SET updated_at=? WHERE id=?", (now, fallback_id))
        conn.execute("DELETE FROM remix_asset_projects WHERE id=? AND user=?", (asset_project_id, session["user"]))
    return jsonify({"ok": True, "moved_to": fallback_id})


@remix_bp.route("/api/remix/asset-structures", methods=["GET", "POST"])
def remix_asset_structures():
    if request.method == "GET":
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM remix_asset_structures WHERE user=? ORDER BY updated_at DESC,created_at DESC",
                (session["user"],),
            ).fetchall()
        return jsonify({"structures": _serialize_asset_structures(rows)})
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()[:80]
    if not name:
        return jsonify({"error": "请输入素材结构名称"}), 400
    asset_project_id = str(data.get("asset_project_id") or "").strip() or _default_asset_project_id(session["user"])
    if not _asset_project_row(asset_project_id):
        return jsonify({"error": "素材项目不存在或无权访问"}), 404
    structure_id, now = uuid.uuid4().hex, _now()
    try:
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO remix_asset_structures(id,user,name,created_at,updated_at,asset_project_id) VALUES(?,?,?,?,?,?)",
                (structure_id, session["user"], name, now, now, asset_project_id),
            )
            conn.execute("UPDATE remix_asset_projects SET updated_at=? WHERE id=?", (now, asset_project_id))
    except Exception:
        return jsonify({"error": "已存在同名素材结构"}), 409
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM remix_asset_structures WHERE id=?", (structure_id,)).fetchone()
    return jsonify({"structure": _serialize_asset_structures([row])[0]}), 201


@remix_bp.route("/api/remix/asset-structures/<structure_id>/clips", methods=["POST"])
def remix_upload_asset_structure_clips(structure_id):
    """直接把已包装的视频片段沉淀到可复用的素材结构。"""
    with db_conn() as conn:
        structure = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (structure_id, session["user"])
        ).fetchone()
    if not structure:
        return jsonify({"error": "素材结构不存在或无权访问"}), 404
    files = [item for item in request.files.getlist("files") if item and item.filename]
    if not files:
        return jsonify({"error": "请选择至少一个视频片段"}), 400

    prepared, workspaces = [], []
    try:
        for uploaded in files:
            original_name = os.path.basename(uploaded.filename or "")
            extension = os.path.splitext(original_name)[1].lower()
            if extension not in VIDEO_EXTENSIONS:
                raise ValueError(f"仅支持 MP4、MOV、WebM：{original_name or '未命名文件'}")
            split_project_id, clip_id = uuid.uuid4().hex, uuid.uuid4().hex
            workspace = _split_project_dir(session["user"], SPLIT_LIBRARY_OWNER, split_project_id)
            stored_path = os.path.join(workspace, f"clip{extension}")
            os.makedirs(workspace, exist_ok=True)
            workspaces.append(workspace)
            uploaded.save(stored_path)
            metadata = probe_media(stored_path)
            if not metadata["has_video"]:
                raise ValueError(f"{original_name} 不是可用视频")
            prepared.append({
                "split_project_id": split_project_id,
                "clip_id": clip_id,
                "workspace": workspace,
                "stored_path": stored_path,
                "original_name": original_name,
                "name": os.path.splitext(original_name)[0].strip()[:120] or "未命名素材",
                "metadata": metadata,
            })
    except Exception as exc:
        for workspace in workspaces:
            shutil.rmtree(workspace, ignore_errors=True)
        return jsonify({"error": f"素材检测失败：{exc}"}), 400

    now = _now()
    with db_conn() as conn:
        for item in prepared:
            metadata = item["metadata"]
            duration = max(0.01, float(metadata.get("duration") or 0.01))
            fps = max(1.0, float(metadata.get("fps") or 30))
            conn.execute(
                "INSERT INTO split_projects(id,mix_project_id,user,name,source_name,source_path,status,duration,width,height,fps,created_at,updated_at,asset_project_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item["split_project_id"], SPLIT_LIBRARY_OWNER, session["user"], item["name"], item["original_name"],
                 item["stored_path"], "library", duration, metadata.get("width"), metadata.get("height"), fps, now, now,
                 structure["asset_project_id"]),
            )
            conn.execute(
                "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item["clip_id"], item["split_project_id"], session["user"], 0, max(1, round(duration * fps)), 0,
                 duration, item["name"], item["stored_path"], duration, "done", now, now),
            )
            conn.execute(
                "INSERT INTO remix_asset_structure_clips(id,structure_id,split_clip_id,user,created_at) VALUES(?,?,?,?,?)",
                (uuid.uuid4().hex, structure_id, item["clip_id"], session["user"], now),
            )
        conn.execute(
            "UPDATE remix_asset_structures SET updated_at=? WHERE id=? AND user=?", (now, structure_id, session["user"])
        )
        conn.execute(
            "UPDATE remix_asset_projects SET updated_at=? WHERE id=? AND user=?",
            (now, structure["asset_project_id"], session["user"]),
        )
    return jsonify({"uploaded": len(prepared), "structure": _serialize_asset_structures([structure])[0]}), 201


@remix_bp.route("/api/remix/asset-structures/<structure_id>", methods=["DELETE"])
def remix_asset_structure(structure_id):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (structure_id, session["user"])
        ).fetchone()
        if not row:
            return jsonify({"error": "素材结构不存在或无权访问"}), 404
        ref_count = conn.execute(
            "SELECT COUNT(*) FROM remix_asset_structure_clips WHERE structure_id=?", (structure_id,)
        ).fetchone()[0]
        conn.execute("DELETE FROM remix_asset_structure_clips WHERE structure_id=?", (structure_id,))
        conn.execute("DELETE FROM remix_asset_structures WHERE id=? AND user=?", (structure_id, session["user"]))
    return jsonify({"ok": True, "removed_clips": ref_count})


@remix_bp.route("/api/remix/split-projects", methods=["GET", "POST"])
def remix_library_split_projects():
    asset_project_id = str(request.args.get("asset_project_id") or request.form.get("asset_project_id") or "").strip()
    if request.method == "GET":
        if not asset_project_id:
            return jsonify({"split_projects": []})
        if not _asset_project_row(asset_project_id):
            return jsonify({"error": "素材项目不存在或无权访问"}), 404
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM split_projects WHERE user=? AND asset_project_id=? "
                "AND status NOT IN ('library','archived') ORDER BY created_at DESC", (session["user"], asset_project_id)
            ).fetchall()
        return jsonify({"split_projects": [_serialize_split_project(row) for row in rows]})
    asset_project_id = asset_project_id or _default_asset_project_id(session["user"])
    if not _asset_project_row(asset_project_id):
        return jsonify({"error": "素材项目不存在或无权访问"}), 404
    files = [item for item in request.files.getlist("sources") if item and item.filename]
    if not files:
        files = [item for item in request.files.getlist("source") if item and item.filename]
    try:
        created = _create_split_projects(files, asset_project_id=asset_project_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"split_projects": created, "queued": len(created)}), 202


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
            media_rows = [dict(item) for item in conn.execute(
                "SELECT id,stored_path,split_clip_id FROM mix_media WHERE project_id=? AND user=?",
                (project_id, session["user"]),
            ).fetchall()]
            output_paths = [item["file_path"] for item in conn.execute(
                "SELECT file_path FROM mix_outputs WHERE project_id=? AND user=? AND file_path IS NOT NULL",
                (project_id, session["user"]),
            ).fetchall()]
            split_rows = [dict(item) for item in conn.execute(
                "SELECT id,source_path,proxy_path FROM split_projects WHERE mix_project_id=? AND user=?",
                (project_id, session["user"]),
            ).fetchall()]
            split_ids = [item["id"] for item in split_rows]
            split_paths = []
            if split_ids:
                placeholders = ",".join("?" for _ in split_ids)
                split_paths = [item["stored_path"] for item in conn.execute(
                    f"SELECT stored_path FROM split_clips WHERE split_project_id IN ({placeholders}) AND user=?",
                    [*split_ids, session["user"]],
                ).fetchall()]
                conn.execute(f"DELETE FROM split_clip_refs WHERE split_clip_id IN (SELECT id FROM split_clips WHERE split_project_id IN ({placeholders}))", split_ids)
                conn.execute(f"DELETE FROM remix_asset_structure_clips WHERE split_clip_id IN (SELECT id FROM split_clips WHERE split_project_id IN ({placeholders}))", split_ids)
                conn.execute(f"DELETE FROM split_clips WHERE split_project_id IN ({placeholders})", split_ids)
                conn.execute(f"DELETE FROM split_markers WHERE split_project_id IN ({placeholders})", split_ids)
                conn.execute(f"DELETE FROM split_projects WHERE id IN ({placeholders})", split_ids)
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
        for path in [*[item["stored_path"] for item in media_rows if not item.get("split_clip_id")], *output_paths, *split_paths]:
            if path and os.path.isfile(path):
                os.remove(path)
        shutil.rmtree(_media_dir(session["user"], project_id), ignore_errors=True)
        shutil.rmtree(os.path.join(REMIX_OUTPUT_DIR, _safe_component(session["user"]), project_id), ignore_errors=True)
        shutil.rmtree(os.path.join(REMIX_SPLIT_DIR, _safe_component(session["user"]), project_id), ignore_errors=True)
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
    # 编辑页已在浏览器中持有完整 spec，保存后只返回版本时间，避免把全部素材元数据回传一次。
    return jsonify({"updated_at": now})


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
    if len(files) > MAX_MEDIA_FILES_PER_REQUEST:
        return jsonify({"error": f"一次最多上传 {MAX_MEDIA_FILES_PER_REQUEST} 个素材"}), 400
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
        if row["split_clip_id"]:
            conn.execute(
                "DELETE FROM split_clip_refs WHERE mix_media_id=? AND user=?",
                (asset_id, session["user"]),
            )
        conn.execute(
            "UPDATE mix_projects SET spec_json=?,updated_at=? WHERE id=? AND user=?",
            (json.dumps(spec, ensure_ascii=False), _now(), project_id, session["user"]),
        )
    if not row["split_clip_id"] and os.path.isfile(row["stored_path"]):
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
            "SELECT id,stored_path,split_clip_id FROM mix_media WHERE project_id=? AND user=? AND slot_id=?",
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
        if row["split_clip_id"]:
            with db_conn() as conn:
                conn.execute("DELETE FROM split_clip_refs WHERE mix_media_id=? AND user=?", (row["id"], session["user"]))
        elif os.path.isfile(row["stored_path"]):
            os.remove(row["stored_path"])
    return jsonify({"ok": True, "deleted_assets": len(asset_ids), "project": _serialize_project(_project_row(project_id))})


@remix_bp.route("/api/remix/projects/<project_id>/split-projects", methods=["GET", "POST"])
def remix_split_projects(project_id):
    project = _project_row(project_id)
    if not project:
        return jsonify({"error": "混剪项目不存在或无权访问"}), 404
    if request.method == "GET":
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM split_projects WHERE mix_project_id=? AND user=? ORDER BY created_at DESC",
                (project_id, session["user"]),
            ).fetchall()
        return jsonify({"split_projects": [_serialize_split_project(row) for row in rows]})

    files = [item for item in request.files.getlist("sources") if item and item.filename]
    if not files:
        files = [item for item in request.files.getlist("source") if item and item.filename]
    try:
        created = _create_split_projects(files, project_id, _default_asset_project_id(session["user"]))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"split_project": created[0], "split_projects": created, "task_id": created[0]["task_id"], "queued": len(created)}), 202


def _remove_source_project(split_project):
    """删除源视频与拆分预处理文件，保留已归档或已导入项目的片段。"""
    split_project_id = split_project["id"]
    with db_conn() as conn:
        clips = [dict(item) for item in conn.execute(
            "SELECT c.*,COUNT(DISTINCT r.id) AS project_refs,COUNT(DISTINCT a.id) AS library_refs FROM split_clips c "
            "LEFT JOIN split_clip_refs r ON r.split_clip_id=c.id "
            "LEFT JOIN remix_asset_structure_clips a ON a.split_clip_id=c.id "
            "WHERE c.split_project_id=? GROUP BY c.id",
            (split_project_id,),
        ).fetchall()]
        retained = [item for item in clips if item["project_refs"] or item["library_refs"]]
        disposable = [item for item in clips if not item["project_refs"] and not item["library_refs"]]
        for clip in disposable:
            if clip.get("stored_path") and os.path.isfile(clip["stored_path"]):
                os.remove(clip["stored_path"])
        conn.execute(
            "DELETE FROM split_clips WHERE split_project_id=? AND id IN (SELECT id FROM split_clips WHERE split_project_id=?) "
            "AND id NOT IN (SELECT split_clip_id FROM split_clip_refs) "
            "AND id NOT IN (SELECT split_clip_id FROM remix_asset_structure_clips)",
            (split_project_id, split_project_id),
        )
        conn.execute("DELETE FROM split_markers WHERE split_project_id=?", (split_project_id,))
        if retained:
            conn.execute(
                "UPDATE split_projects SET status='archived',source_path='',proxy_path=NULL,thumbnails_json='[]',error=NULL,updated_at=? WHERE id=? AND user=?",
                (_now(), split_project_id, session["user"]),
            )
        else:
            conn.execute("DELETE FROM split_projects WHERE id=? AND user=?", (split_project_id, session["user"]))
    for path in [split_project.get("source_path"), split_project.get("proxy_path")]:
        if path and os.path.isfile(path):
            os.remove(path)
    thumbnail_dir = os.path.join(_split_project_dir(session["user"], split_project["mix_project_id"], split_project_id), "thumbnails")
    shutil.rmtree(thumbnail_dir, ignore_errors=True)
    continuous_frames_dir = os.path.join(_split_project_dir(session["user"], split_project["mix_project_id"], split_project_id), "continuous_frames")
    shutil.rmtree(continuous_frames_dir, ignore_errors=True)
    if not retained:
        shutil.rmtree(_split_project_dir(session["user"], split_project["mix_project_id"], split_project_id), ignore_errors=True)
    return {"retained_clips": len(retained), "removed_clips": len(disposable)}


@remix_bp.route("/api/remix/split-projects/<split_project_id>", methods=["GET", "DELETE"])
def remix_split_project(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    if request.method == "GET":
        return jsonify({"split_project": _serialize_split_project(split_project)})
    return jsonify({"ok": True, **_remove_source_project(split_project)})


@remix_bp.route("/api/remix/split-projects/batch-delete", methods=["POST"])
def remix_batch_delete_split_projects():
    data = request.get_json(silent=True) or {}
    ids = list(dict.fromkeys(str(item) for item in data.get("ids", []) if item))
    if not ids:
        return jsonify({"error": "请选择至少一条源成片"}), 400
    placeholders = ",".join("?" for _ in ids)
    with db_conn() as conn:
        rows = [dict(item) for item in conn.execute(
            f"SELECT * FROM split_projects WHERE id IN ({placeholders}) AND user=? AND status NOT IN ('library','archived')",
            [*ids, session["user"]],
        ).fetchall()]
    results = [_remove_source_project(item) for item in rows]
    return jsonify({
        "deleted": len(rows),
        "missing": len(ids) - len(rows),
        "retained_clips": sum(item["retained_clips"] for item in results),
        "removed_clips": sum(item["removed_clips"] for item in results),
    })


@remix_bp.route("/api/remix/split-projects/<split_project_id>/retry", methods=["POST"])
def remix_retry_split_prepare(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    if split_project["status"] not in {"error", "ready"}:
        return jsonify({"error": "当前源成片暂时不能重新预处理"}), 409
    with db_conn() as conn:
        running = conn.execute(
            "SELECT id FROM tasks WHERE user=? AND type='split_prepare' AND input_path=? AND status IN ('queued','running')",
            (session["user"], split_project["source_path"]),
        ).fetchone()
        if running:
            return jsonify({"error": "该源成片已有预处理任务进行中", "task_id": running["id"]}), 409
    workspace = _split_project_dir(session["user"], split_project["mix_project_id"], split_project_id)
    proxy_path = os.path.join(workspace, "proxy.mp4")
    thumbnails_dir = os.path.join(workspace, "thumbnails")
    task_id, now = uuid.uuid4().hex, _now()
    with db_conn() as conn:
        conn.execute(
            "UPDATE split_projects SET status='preparing',error=NULL,proxy_path=NULL,thumbnails_json='[]',updated_at=? WHERE id=? AND user=?",
            (now, split_project_id, session["user"]),
        )
        conn.execute(
            "INSERT INTO tasks(id,user,type,title,source_type,status,created_at,updated_at,total,done,input_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, session["user"], "split_prepare", f"画面拆分预处理重试｜{split_project['name']}", "素材工作台", "queued", now, now, 1, 0, split_project["source_path"], workspace),
        )
    threading.Thread(
        target=prepare_split_batch,
        args=([{"split_project_id": split_project_id, "task_id": task_id, "proxy_path": proxy_path, "thumbnails_dir": thumbnails_dir,
                "continuous_frames_dir": os.path.join(workspace, "continuous_frames")}],),
        daemon=True,
    ).start()
    return jsonify({"task_id": task_id, "split_project": _serialize_split_project(_split_project_row(split_project_id))}), 202


@remix_bp.route("/api/remix/split-projects/<split_project_id>/proxy")
def remix_split_proxy(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project or not split_project.get("proxy_path") or not os.path.isfile(split_project["proxy_path"]):
        return jsonify({"error": "代理视频尚未准备完成"}), 404
    return send_file(split_project["proxy_path"], conditional=True)


@remix_bp.route("/api/remix/split-projects/<split_project_id>/thumbnails/<int:index>")
def remix_split_thumbnail(split_project_id, index):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    try:
        thumbnails = json.loads(split_project.get("thumbnails_json") or "[]")
        path = thumbnails[index]["path"]
    except (IndexError, KeyError, TypeError, json.JSONDecodeError):
        return jsonify({"error": "缩略图不存在"}), 404
    if not os.path.isfile(path):
        return jsonify({"error": "缩略图不存在"}), 404
    return send_file(path, conditional=True)


@remix_bp.route("/api/remix/split-projects/<split_project_id>/continuous-frames/<int:frame_number>")
def remix_split_continuous_frame(split_project_id, frame_number):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    total_frames = max(1, int(round(float(split_project.get("duration") or 0) * max(1.0, float(split_project.get("fps") or 30)))))
    if frame_number < 0 or frame_number >= total_frames:
        return jsonify({"error": "连续帧不存在"}), 404
    workspace = _split_project_dir(session["user"], split_project["mix_project_id"], split_project_id)
    path = os.path.join(workspace, "continuous_frames", f"{frame_number:09d}.jpg")
    if not os.path.isfile(path):
        return jsonify({"error": "连续帧尚未准备完成，请重试预处理"}), 409
    return send_file(path, mimetype="image/jpeg", conditional=True)


@remix_bp.route("/api/remix/split-projects/<split_project_id>/markers", methods=["POST"])
def remix_create_split_marker(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    if split_project["status"] != "ready":
        return jsonify({"error": "代理视频尚未准备完成"}), 409
    data = request.get_json(silent=True) or {}
    try:
        seconds = float(data.get("time_seconds"))
        fps = max(1.0, float(split_project.get("fps") or 30))
        frame = int(round(seconds * fps))
        final_frame = int(round(float(split_project["duration"]) * fps))
    except (TypeError, ValueError):
        return jsonify({"error": "切点时间无效"}), 400
    if frame <= 0 or frame >= final_frame:
        return jsonify({"error": "首尾边界固定，无需重复打点"}), 400
    marker_id = uuid.uuid4().hex
    now = _now()
    try:
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO split_markers(id,split_project_id,user,frame_number,time_seconds,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (marker_id, split_project_id, session["user"], frame, round(frame / fps, 6), now, now),
            )
    except Exception:
        return jsonify({"error": "该帧已有正式切点"}), 409
    return jsonify({"marker": {"id": marker_id, "frame_number": frame, "time_seconds": round(frame / fps, 6)}}), 201


@remix_bp.route("/api/remix/split-projects/<split_project_id>/markers/<marker_id>", methods=["PUT", "DELETE"])
def remix_split_marker(split_project_id, marker_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    with db_conn() as conn:
        marker = conn.execute(
            "SELECT * FROM split_markers WHERE id=? AND split_project_id=? AND user=?",
            (marker_id, split_project_id, session["user"]),
        ).fetchone()
    if not marker:
        return jsonify({"error": "正式切点不存在"}), 404
    if request.method == "DELETE":
        with db_conn() as conn:
            conn.execute("DELETE FROM split_markers WHERE id=? AND user=?", (marker_id, session["user"]))
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    try:
        seconds = float(data.get("time_seconds"))
        fps = max(1.0, float(split_project.get("fps") or 30))
        frame = int(round(seconds * fps))
        final_frame = int(round(float(split_project["duration"]) * fps))
    except (TypeError, ValueError):
        return jsonify({"error": "切点时间无效"}), 400
    if frame <= 0 or frame >= final_frame:
        return jsonify({"error": "首尾边界固定，无需重复打点"}), 400
    try:
        with db_conn() as conn:
            conn.execute(
                "UPDATE split_markers SET frame_number=?,time_seconds=?,updated_at=? WHERE id=? AND user=?",
                (frame, round(frame / fps, 6), _now(), marker_id, session["user"]),
            )
    except Exception:
        return jsonify({"error": "该帧已有正式切点"}), 409
    return jsonify({"marker": {"id": marker_id, "frame_number": frame, "time_seconds": round(frame / fps, 6)}})


@remix_bp.route("/api/remix/split-projects/<split_project_id>/export", methods=["POST"])
def remix_export_split_clips(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    if split_project["status"] != "ready":
        return jsonify({"error": "源成片尚未准备完成"}), 409
    data = request.get_json(silent=True) or {}
    has_start = "start_frame" in data
    has_end = "end_frame" in data
    if has_start != has_end:
        return jsonify({"error": "请同时提供片段起始帧和结束帧"}), 400

    with db_conn() as conn:
        running = conn.execute(
            "SELECT id FROM tasks WHERE user=? AND type IN ('split_prepare','split_export') AND input_path=? AND status IN ('queued','running')",
            (session["user"], split_project["source_path"]),
        ).fetchone()
        if running:
            return jsonify({"error": "当前拆分项目已有处理任务进行中", "task_id": running["id"]}), 409
        markers = [dict(item) for item in conn.execute(
            "SELECT * FROM split_markers WHERE split_project_id=? AND user=? ORDER BY frame_number",
            (split_project_id, session["user"]),
        ).fetchall()]
        all_boundaries = _split_boundaries(split_project, markers)
        if not all_boundaries:
            return jsonify({"error": "至少需要有效的片段边界"}), 400
        old_paths = []
        if has_start:
            try:
                requested_boundary = (int(data["start_frame"]), int(data["end_frame"]))
            except (TypeError, ValueError):
                return jsonify({"error": "片段帧范围无效"}), 400
            if requested_boundary not in all_boundaries:
                return jsonify({"error": "该候选片段已过期，请刷新时间轴后重试"}), 409
            existing = conn.execute(
                "SELECT id,status FROM split_clips WHERE split_project_id=? AND start_frame=? AND end_frame=?",
                (split_project_id, *requested_boundary),
            ).fetchone()
            if existing:
                return jsonify({"error": "该片段已在导出或已完成，请直接预览"}), 409
            boundaries = [requested_boundary]
        else:
            boundaries = all_boundaries
            old_refs = conn.execute(
                "SELECT COUNT(*) FROM split_clip_refs WHERE split_clip_id IN (SELECT id FROM split_clips WHERE split_project_id=?)",
                (split_project_id,),
            ).fetchone()[0] + conn.execute(
                "SELECT COUNT(*) FROM remix_asset_structure_clips WHERE split_clip_id IN (SELECT id FROM split_clips WHERE split_project_id=?)",
                (split_project_id,),
            ).fetchone()[0]
            if old_refs:
                return jsonify({"error": "已有导出片段被结构素材池引用，不能覆盖导出；请新建拆分项目或先解除引用"}), 409
            old_paths = [item["stored_path"] for item in conn.execute(
                "SELECT stored_path FROM split_clips WHERE split_project_id=?", (split_project_id,)
            ).fetchall()]
            conn.execute("DELETE FROM split_clips WHERE split_project_id=?", (split_project_id,))

    for path in old_paths:
        if path and os.path.isfile(path):
            os.remove(path)

    fps = max(1.0, float(split_project.get("fps") or 30))
    clips_dir = os.path.join(_split_project_dir(session["user"], split_project["mix_project_id"], split_project_id), "clips")
    task_id = uuid.uuid4().hex
    now = _now()
    jobs = []
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO tasks(id,user,type,title,source_type,status,created_at,updated_at,total,done,input_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, session["user"], "split_export", f"画面拆分导出｜{split_project['name']}｜{len(boundaries)}段", "混剪工作台", "queued", now, now, len(boundaries), 0, split_project["source_path"], clips_dir),
        )
        for index, (start_frame, end_frame) in enumerate(boundaries, 1):
            clip_id = uuid.uuid4().hex
            start_seconds, end_seconds = start_frame / fps, end_frame / fps
            segment_index = all_boundaries.index((start_frame, end_frame)) + 1
            name = f"片段 {segment_index:02d}｜{_timecode(start_seconds, fps)}–{_timecode(end_seconds, fps)}"
            path = os.path.join(clips_dir, f"clip_{segment_index:02d}_{clip_id[:8]}.mp4")
            conn.execute(
                "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clip_id, split_project_id, session["user"], start_frame, end_frame, start_seconds, end_seconds, name, path, end_seconds - start_seconds, "queued", now, now),
            )
            jobs.append({"id": clip_id, "start_seconds": start_seconds, "end_seconds": end_seconds, "stored_path": path})
    threading.Thread(
        target=export_split_clips,
        args=(split_project_id, task_id, split_project["source_path"], jobs),
        daemon=True,
    ).start()
    return jsonify({"task_id": task_id, "total": len(jobs)}), 202


@remix_bp.route("/api/remix/split-clips/<clip_id>", methods=["PUT", "DELETE"])
def remix_split_clip(clip_id):
    with db_conn() as conn:
        clip = conn.execute("SELECT * FROM split_clips WHERE id=? AND user=?", (clip_id, session["user"])).fetchone()
    if not clip:
        return jsonify({"error": "拆分片段不存在或无权访问"}), 404
    if request.method == "PUT":
        name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:120]
        if not name:
            return jsonify({"error": "片段名称不能为空"}), 400
        with db_conn() as conn:
            conn.execute("UPDATE split_clips SET name=?,updated_at=? WHERE id=? AND user=?", (name, _now(), clip_id, session["user"]))
        return jsonify({"ok": True, "name": name})
    with db_conn() as conn:
        refs = conn.execute("SELECT COUNT(*) FROM split_clip_refs WHERE split_clip_id=?", (clip_id,)).fetchone()[0] + conn.execute(
            "SELECT COUNT(*) FROM remix_asset_structure_clips WHERE split_clip_id=?", (clip_id,)
        ).fetchone()[0]
        if refs:
            return jsonify({"error": "该片段正在被结构素材池引用，不能删除"}), 409
        conn.execute("DELETE FROM split_clips WHERE id=? AND user=?", (clip_id, session["user"]))
    if clip["stored_path"] and os.path.isfile(clip["stored_path"]):
        os.remove(clip["stored_path"])
    return jsonify({"ok": True})


@remix_bp.route("/api/remix/split-clips/<clip_id>/file")
def remix_split_clip_file(clip_id):
    with db_conn() as conn:
        clip = conn.execute("SELECT * FROM split_clips WHERE id=? AND user=? AND status='done'", (clip_id, session["user"])).fetchone()
    if not clip or not clip["stored_path"] or not os.path.isfile(clip["stored_path"]):
        return jsonify({"error": "拆分片段不存在或尚未导出"}), 404
    return send_file(clip["stored_path"], download_name=f"{clip['name']}.mp4", conditional=True)


@remix_bp.route("/api/remix/split-clips/<clip_id>/poster")
def remix_split_clip_poster(clip_id):
    with db_conn() as conn:
        clip = conn.execute(
            "SELECT * FROM split_clips WHERE id=? AND user=? AND status='done'", (clip_id, session["user"])
        ).fetchone()
    if not clip or not clip["stored_path"] or not os.path.isfile(clip["stored_path"]):
        return jsonify({"error": "拆分片段不存在或尚未导出"}), 404
    poster_path = os.path.splitext(clip["stored_path"])[0] + ".poster.png"
    try:
        ensure_clip_poster(clip["stored_path"], poster_path)
    except Exception as exc:
        return jsonify({"error": f"片段封面生成失败：{str(exc)[:500]}"}), 500
    return send_file(poster_path, mimetype="image/png", conditional=True)


@remix_bp.route("/api/remix/split-projects/<split_project_id>/frame-strip")
def remix_split_frame_strip(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    if split_project["status"] != "ready" or not os.path.isfile(split_project["source_path"]):
        return jsonify({"error": "源成片尚未准备完成"}), 409
    fps = max(1.0, float(split_project["fps"] or 30))
    total_frames = max(1, int(math.ceil(float(split_project["duration"] or 0) * fps)))
    center_frame = request.args.get("center_frame", type=int)
    if center_frame is None:
        center_frame = 0
    radius = min(10, max(2, request.args.get("radius", default=6, type=int)))
    workspace = _split_project_dir(session["user"], split_project["mix_project_id"], split_project_id)
    try:
        frames = generate_frame_strip(
            split_project["source_path"], split_project["duration"], fps, center_frame,
            os.path.join(workspace, "frame_cache"), radius,
        )
    except Exception as exc:
        return jsonify({"error": f"精准帧读取失败：{str(exc)[:500]}"}), 500
    return jsonify({
        "center_frame": min(max(0, center_frame), total_frames - 1),
        "frames": [{
            "frame_number": frame["frame_number"],
            "time_seconds": frame["time_seconds"],
            "url": f"/api/remix/split-projects/{split_project_id}/frames/{frame['frame_number']}",
        } for frame in frames],
    })


@remix_bp.route("/api/remix/split-projects/<split_project_id>/frames/<int:frame_number>")
def remix_split_frame_file(split_project_id, frame_number):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    workspace = _split_project_dir(session["user"], split_project["mix_project_id"], split_project_id)
    frame_path = os.path.join(workspace, "frame_cache", f"{frame_number:09d}.png")
    if not os.path.isfile(frame_path):
        return jsonify({"error": "精准帧尚未缓存"}), 404
    return send_file(frame_path, mimetype="image/png", conditional=True)


@remix_bp.route("/api/remix/split-projects/<split_project_id>/archive", methods=["POST"])
def remix_archive_split_clips(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    data = request.get_json(silent=True) or {}
    structure_id = str(data.get("structure_id") or "")
    clip_ids = list(dict.fromkeys(str(item) for item in data.get("clip_ids", []) if item))
    if not structure_id or not clip_ids:
        return jsonify({"error": "请选择片段和存储结构"}), 400
    placeholders = ",".join("?" for _ in clip_ids)
    with db_conn() as conn:
        structure = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (structure_id, session["user"])
        ).fetchone()
        if not structure:
            return jsonify({"error": "素材结构不存在或无权访问"}), 404
        if split_project.get("asset_project_id") and structure["asset_project_id"] != split_project.get("asset_project_id"):
            return jsonify({"error": "片段只能保存到同一素材项目内的结构"}), 400
        clips = [dict(item) for item in conn.execute(
            f"SELECT id FROM split_clips WHERE id IN ({placeholders}) AND split_project_id=? AND user=? AND status='done'",
            [*clip_ids, split_project_id, session["user"]],
        ).fetchall()]
        archived = 0
        for clip in clips:
            try:
                conn.execute(
                    "INSERT INTO remix_asset_structure_clips(id,structure_id,split_clip_id,user,created_at) VALUES(?,?,?,?,?)",
                    (uuid.uuid4().hex, structure_id, clip["id"], session["user"], _now()),
                )
                archived += 1
            except Exception:
                pass
        conn.execute(
            "UPDATE remix_asset_structures SET updated_at=? WHERE id=? AND user=?",
            (_now(), structure_id, session["user"]),
        )
    return jsonify({"archived": archived, "skipped": len(clip_ids) - archived})


@remix_bp.route("/api/remix/asset-structures/<structure_id>/archive", methods=["POST"])
def remix_archive_unclassified_clips(structure_id):
    data = request.get_json(silent=True) or {}
    clip_ids = list(dict.fromkeys(str(item) for item in data.get("clip_ids", []) if item))
    if not clip_ids:
        return jsonify({"error": "请选择至少一个未分类片段"}), 400
    placeholders = ",".join("?" for _ in clip_ids)
    with db_conn() as conn:
        structure = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (structure_id, session["user"])
        ).fetchone()
        if not structure:
            return jsonify({"error": "素材结构不存在或无权访问"}), 404
        clips = [dict(item) for item in conn.execute(
            f"SELECT c.id FROM split_clips c JOIN split_projects p ON p.id=c.split_project_id "
            f"WHERE c.id IN ({placeholders}) AND c.user=? AND c.status='done' AND p.asset_project_id=?",
            [*clip_ids, session["user"], structure["asset_project_id"]],
        ).fetchall()]
        archived = 0
        for clip in clips:
            try:
                conn.execute(
                    "INSERT INTO remix_asset_structure_clips(id,structure_id,split_clip_id,user,created_at) VALUES(?,?,?,?,?)",
                    (uuid.uuid4().hex, structure_id, clip["id"], session["user"], _now()),
                )
                archived += 1
            except Exception:
                pass
        now = _now()
        conn.execute("UPDATE remix_asset_structures SET updated_at=? WHERE id=?", (now, structure_id))
        conn.execute("UPDATE remix_asset_projects SET updated_at=? WHERE id=?", (now, structure["asset_project_id"]))
    return jsonify({"archived": archived, "skipped": len(clip_ids) - archived})


@remix_bp.route("/api/remix/asset-structures/<structure_id>/clips/<clip_id>", methods=["DELETE"])
def remix_remove_asset_structure_clip(structure_id, clip_id):
    """只解除片段在当前素材结构中的归类，不删除视频文件。"""
    with db_conn() as conn:
        structure = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (structure_id, session["user"])
        ).fetchone()
        if not structure:
            return jsonify({"error": "素材结构不存在或无权访问"}), 404
        reference = conn.execute(
            "SELECT id FROM remix_asset_structure_clips WHERE structure_id=? AND split_clip_id=? AND user=?",
            (structure_id, clip_id, session["user"]),
        ).fetchone()
        if not reference:
            return jsonify({"error": "该片段不在当前素材结构中"}), 404
        now = _now()
        conn.execute("DELETE FROM remix_asset_structure_clips WHERE id=?", (reference["id"],))
        conn.execute("UPDATE remix_asset_structures SET updated_at=? WHERE id=?", (now, structure_id))
        conn.execute("UPDATE remix_asset_projects SET updated_at=? WHERE id=?", (now, structure["asset_project_id"]))
    return jsonify({"ok": True, "removed": True})


@remix_bp.route("/api/remix/asset-structures/<source_structure_id>/clips/<clip_id>/move", methods=["POST"])
def remix_move_asset_structure_clip(source_structure_id, clip_id):
    """在同一素材项目内移动片段归类，仅调整引用关系。"""
    target_structure_id = str((request.get_json(silent=True) or {}).get("target_structure_id") or "")
    if not target_structure_id or target_structure_id == source_structure_id:
        return jsonify({"error": "请选择其他目标结构"}), 400
    with db_conn() as conn:
        source = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (source_structure_id, session["user"])
        ).fetchone()
        target = conn.execute(
            "SELECT * FROM remix_asset_structures WHERE id=? AND user=?", (target_structure_id, session["user"])
        ).fetchone()
        if not source or not target:
            return jsonify({"error": "源结构或目标结构不存在"}), 404
        if source["asset_project_id"] != target["asset_project_id"]:
            return jsonify({"error": "片段只能移动到同一素材项目内的结构"}), 400
        reference = conn.execute(
            "SELECT id FROM remix_asset_structure_clips WHERE structure_id=? AND split_clip_id=? AND user=?",
            (source_structure_id, clip_id, session["user"]),
        ).fetchone()
        if not reference:
            return jsonify({"error": "该片段不在当前素材结构中"}), 404
        duplicate = conn.execute(
            "SELECT id FROM remix_asset_structure_clips WHERE structure_id=? AND split_clip_id=? AND user=?",
            (target_structure_id, clip_id, session["user"]),
        ).fetchone()
        now = _now()
        if not duplicate:
            conn.execute(
                "INSERT INTO remix_asset_structure_clips(id,structure_id,split_clip_id,user,created_at) VALUES(?,?,?,?,?)",
                (uuid.uuid4().hex, target_structure_id, clip_id, session["user"], now),
            )
        conn.execute("DELETE FROM remix_asset_structure_clips WHERE id=?", (reference["id"],))
        conn.execute(
            "UPDATE remix_asset_structures SET updated_at=? WHERE id IN (?,?)",
            (now, source_structure_id, target_structure_id),
        )
        conn.execute("UPDATE remix_asset_projects SET updated_at=? WHERE id=?", (now, source["asset_project_id"]))
    return jsonify({"ok": True, "moved": True, "already_in_target": bool(duplicate)})


@remix_bp.route("/api/remix/library-clips/<clip_id>", methods=["DELETE"])
def remix_delete_library_clip(clip_id):
    """永久删除素材库视频及全部归类；已被混剪项目引用时保留。"""
    with db_conn() as conn:
        clip = conn.execute("SELECT * FROM split_clips WHERE id=? AND user=?", (clip_id, session["user"])).fetchone()
        if not clip:
            return jsonify({"error": "素材片段不存在或无权访问"}), 404
        project_refs = conn.execute(
            "SELECT COUNT(*) FROM split_clip_refs WHERE split_clip_id=?", (clip_id,)
        ).fetchone()[0]
        if project_refs:
            return jsonify({"error": "该视频已被混剪项目使用，不能永久删除"}), 409
        structure_ids = [row["structure_id"] for row in conn.execute(
            "SELECT structure_id FROM remix_asset_structure_clips WHERE split_clip_id=? AND user=?", (clip_id, session["user"])
        ).fetchall()]
        conn.execute("DELETE FROM remix_asset_structure_clips WHERE split_clip_id=? AND user=?", (clip_id, session["user"]))
        conn.execute("DELETE FROM split_clips WHERE id=? AND user=?", (clip_id, session["user"]))
        now = _now()
        if structure_ids:
            placeholders = ",".join("?" for _ in structure_ids)
            conn.execute(
                f"UPDATE remix_asset_structures SET updated_at=? WHERE id IN ({placeholders})",
                [now, *structure_ids],
            )
    for path in (clip["stored_path"], os.path.splitext(clip["stored_path"])[0] + ".poster.png"):
        if path and os.path.isfile(path):
            os.remove(path)
    return jsonify({"ok": True, "deleted": True})


@remix_bp.route("/api/remix/projects/<project_id>/asset-structures/<structure_id>/import", methods=["POST"])
def remix_import_asset_structure(project_id, structure_id):
    project = _project_row(project_id)
    if not project:
        return jsonify({"error": "目标混剪项目不存在或无权访问"}), 404
    data = request.get_json(silent=True) or {}
    slot_id = str(data.get("slot_id") or "")
    spec = json.loads(project["spec_json"] or "{}")
    slot = next((item for item in spec.get("slots", []) if item.get("id") == slot_id), None)
    if not slot:
        return jsonify({"error": "请选择目标结构"}), 400
    with db_conn() as conn:
        clips = [dict(item) for item in conn.execute(
            "SELECT c.*,p.width,p.height,p.fps FROM remix_asset_structure_clips a "
            "JOIN split_clips c ON c.id=a.split_clip_id JOIN split_projects p ON p.id=c.split_project_id "
            "WHERE a.structure_id=? AND a.user=? AND c.status='done' ORDER BY a.created_at DESC",
            (structure_id, session["user"]),
        ).fetchall()]
        imported = 0
        for clip in clips:
            duplicate = conn.execute(
                "SELECT id FROM split_clip_refs WHERE split_clip_id=? AND mix_project_id=? AND slot_id=?",
                (clip["id"], project_id, slot_id),
            ).fetchone()
            if duplicate:
                continue
            media_id = uuid.uuid4().hex
            has_audio = bool(probe_media(clip["stored_path"]).get("has_audio")) if clip.get("stored_path") else False
            conn.execute(
                "INSERT INTO mix_media(id,project_id,user,kind,slot_id,original_name,stored_path,mime_type,size_bytes,created_at,split_clip_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (media_id, project_id, session["user"], "clip", slot_id, f"{clip['name']}.mp4", clip["stored_path"], "video/mp4", os.path.getsize(clip["stored_path"]), _now(), clip["id"]),
            )
            conn.execute(
                "INSERT INTO split_clip_refs(id,split_clip_id,mix_project_id,slot_id,user,mix_media_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, clip["id"], project_id, slot_id, session["user"], media_id, _now()),
            )
            slot.setdefault("clip_assets", []).append({
                "id": media_id, "name": clip["name"], "kind": "clip", "slot_id": slot_id,
                "size": os.path.getsize(clip["stored_path"]), "duration": clip["duration"], "has_audio": has_audio,
                "width": clip["width"], "height": clip["height"], "fps": clip["fps"], "enabled": True,
                "weight": 1, "volume": 1.0, "max_uses": None,
                "url": f"/api/remix/media/{media_id}", "split_clip_id": clip["id"],
            })
            imported += 1
        conn.execute(
            "UPDATE mix_projects SET spec_json=?,updated_at=? WHERE id=? AND user=?",
            (json.dumps(spec, ensure_ascii=False), _now(), project_id, session["user"]),
        )
    return jsonify({"project": _serialize_project(_project_row(project_id)), "imported": imported, "skipped": len(clips) - imported})


@remix_bp.route("/api/remix/split-projects/<split_project_id>/import", methods=["POST"])
def remix_import_split_clips(split_project_id):
    split_project = _split_project_row(split_project_id)
    if not split_project:
        return jsonify({"error": "拆分项目不存在或无权访问"}), 404
    project = _project_row(split_project["mix_project_id"])
    if not project:
        return jsonify({"error": "目标混剪项目不存在或无权访问"}), 404
    data = request.get_json(silent=True) or {}
    clip_ids = list(dict.fromkeys(str(item) for item in data.get("clip_ids", []) if item))
    slot_id = str(data.get("slot_id") or "")
    spec = json.loads(project["spec_json"] or "{}")
    slot = next((item for item in spec.get("slots", []) if item.get("id") == slot_id), None)
    if not clip_ids or not slot:
        return jsonify({"error": "请选择片段和目标结构"}), 400
    placeholders = ",".join("?" for _ in clip_ids)
    with db_conn() as conn:
        clips = [dict(item) for item in conn.execute(
            f"SELECT * FROM split_clips WHERE id IN ({placeholders}) AND split_project_id=? AND user=? AND status='done'",
            [*clip_ids, split_project_id, session["user"]],
        ).fetchall()]
        imported = []
        skipped = 0
        for clip in clips:
            duplicate = conn.execute(
                "SELECT id FROM split_clip_refs WHERE split_clip_id=? AND mix_project_id=? AND slot_id=?",
                (clip["id"], project["id"], slot_id),
            ).fetchone()
            if duplicate:
                skipped += 1
                continue
            media_id = uuid.uuid4().hex
            has_audio = False
            try:
                has_audio = bool(probe_media(clip["stored_path"])["has_audio"])
            except Exception:
                pass
            conn.execute(
                "INSERT INTO mix_media(id,project_id,user,kind,slot_id,original_name,stored_path,mime_type,size_bytes,created_at,split_clip_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (media_id, project["id"], session["user"], "clip", slot_id, f"{clip['name']}.mp4", clip["stored_path"], "video/mp4", os.path.getsize(clip["stored_path"]), _now(), clip["id"]),
            )
            conn.execute(
                "INSERT INTO split_clip_refs(id,split_clip_id,mix_project_id,slot_id,user,mix_media_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, clip["id"], project["id"], slot_id, session["user"], media_id, _now()),
            )
            asset = {
                "id": media_id, "name": clip["name"], "kind": "clip", "slot_id": slot_id,
                "size": os.path.getsize(clip["stored_path"]), "duration": clip["duration"], "has_audio": has_audio,
                "width": split_project["width"], "height": split_project["height"], "fps": split_project["fps"],
                "enabled": True, "weight": 1, "volume": 1.0, "max_uses": None,
                "url": f"/api/remix/media/{media_id}", "split_clip_id": clip["id"],
            }
            slot.setdefault("clip_assets", []).append(asset)
            imported.append(clip["id"])
        skipped += max(0, len(clip_ids) - len(clips))
        conn.execute(
            "UPDATE mix_projects SET spec_json=?,updated_at=? WHERE id=? AND user=?",
            (json.dumps(spec, ensure_ascii=False), _now(), project["id"], session["user"]),
        )
    return jsonify({"project": _serialize_project(_project_row(project["id"])), "imported": len(imported), "skipped": skipped})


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
    export_name = str(data.get("export_name") or project["name"]).strip()[:60] or project["name"]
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
                    f"混剪成片｜{export_name}｜{len(selected)}条",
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
        args=(batch_id, spec, output_jobs, media, output_dir, kind, export_name),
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


@remix_bp.route("/api/remix/split-tasks/<task_id>")
def remix_split_task(task_id):
    with db_conn() as conn:
        task = conn.execute(
            "SELECT * FROM tasks WHERE id=? AND user=? AND type IN ('split_prepare','split_export')",
            (task_id, session["user"]),
        ).fetchone()
        if not task:
            return jsonify({"error": "拆分任务不存在或无权访问"}), 404
        split_project = conn.execute(
            "SELECT * FROM split_projects WHERE source_path=? AND user=? ORDER BY created_at DESC LIMIT 1",
            (task["input_path"], session["user"]),
        ).fetchone()
    if not split_project:
        return jsonify({"error": "拆分项目已删除"}), 404
    return jsonify({
        "split_project_id": split_project["id"],
        "project_id": None if split_project["mix_project_id"] == SPLIT_LIBRARY_OWNER else split_project["mix_project_id"],
    })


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


@remix_bp.route("/api/remix/render-batches/<batch_id>/cancel", methods=["POST"])
def remix_cancel_render_batch(batch_id):
    with db_conn() as conn:
        batch = conn.execute(
            "SELECT * FROM mix_render_batches WHERE id=? AND user=?",
            (batch_id, session["user"]),
        ).fetchone()
        if not batch:
            return jsonify({"error": "渲染批次不存在或无权访问"}), 404
        cancelled = conn.execute(
            "UPDATE mix_render_batches SET status='cancelled',error='用户已终止任务',updated_at=? "
            "WHERE id=? AND user=? AND status IN ('queued','running')",
            (_now(), batch_id, session["user"]),
        ).rowcount
        if cancelled:
            conn.execute(
                "UPDATE mix_outputs SET status='cancelled',error='用户已终止任务',updated_at=? "
                "WHERE batch_id=? AND user=? AND status IN ('queued','running')",
                (_now(), batch_id, session["user"]),
            )
            conn.execute(
                "UPDATE tasks SET status='cancelled',error='用户已终止任务',updated_at=? "
                "WHERE id=? AND user=? AND type='remix_final' "
                "AND status IN ('queued','running','packing')",
                (_now(), batch_id, session["user"]),
            )
        batch = conn.execute(
            "SELECT * FROM mix_render_batches WHERE id=? AND user=?",
            (batch_id, session["user"]),
        ).fetchone()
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
