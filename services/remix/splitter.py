"""人工画面拆分的预处理与精确导出服务。"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time

from db import db_conn


_PREPARE_BATCH_LOCK = threading.Lock()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _run(command, timeout=1800):
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        lines = (result.stderr or "FFmpeg 执行失败").strip().splitlines()
        detail = "\n".join(lines[-18:]) if lines else "FFmpeg 执行失败"
        raise RuntimeError(detail[-1800:])


def _mark_task(task_id, **fields):
    if not task_id:
        return
    fields["updated_at"] = _now()
    columns = ", ".join(f"{key}=?" for key in fields)
    with db_conn() as conn:
        conn.execute(f"UPDATE tasks SET {columns} WHERE id=?", [*fields.values(), task_id])


def prepare_split_project(split_project_id, task_id, proxy_path, thumbnails_dir):
    """生成可快速浏览的代理视频和固定数量的时间轴缩略图。"""
    _mark_task(task_id, status="running", done=0)
    try:
        with db_conn() as conn:
            project = conn.execute("SELECT * FROM split_projects WHERE id=?", (split_project_id,)).fetchone()
        if not project:
            raise RuntimeError("拆分项目不存在")
        os.makedirs(os.path.dirname(proxy_path), exist_ok=True)
        _run([
            "ffmpeg", "-y", "-i", project["source_path"],
            "-vf", "scale=trunc(min(960\\,iw)/2)*2:-2", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", proxy_path,
        ])
        os.makedirs(thumbnails_dir, exist_ok=True)
        duration = max(0.01, float(project["duration"] or 0))
        fps = max(1.0, float(project["fps"] or 30))
        thumbnail_count = 12
        thumbnails = []
        for index in range(thumbnail_count):
            seconds = min(max(0.0, duration - 1 / fps), duration * index / max(1, thumbnail_count - 1))
            target = os.path.join(thumbnails_dir, f"{index:02d}.jpg")
            _run([
                "ffmpeg", "-y", "-ss", f"{seconds:.3f}", "-i", project["source_path"],
                "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "4", target,
            ], timeout=180)
            thumbnails.append({"time": round(seconds, 3), "path": target})
        with db_conn() as conn:
            conn.execute(
                "UPDATE split_projects SET status='ready',proxy_path=?,thumbnails_json=?,error=NULL,updated_at=? WHERE id=?",
                (proxy_path, json.dumps(thumbnails, ensure_ascii=False), _now(), split_project_id),
            )
        _mark_task(task_id, status="done", total=1, done=1, out_path=proxy_path)
    except Exception as exc:
        with db_conn() as conn:
            conn.execute(
                "UPDATE split_projects SET status='error',error=?,updated_at=? WHERE id=?",
                (str(exc)[:1800], _now(), split_project_id),
            )
        _mark_task(task_id, status="error", error=str(exc)[:1800])


def prepare_split_batch(jobs):
    """全局串行预处理，避免多个批次或重试同时占满 CPU。"""
    with _PREPARE_BATCH_LOCK:
        for job in jobs:
            prepare_split_project(
                job["split_project_id"],
                job["task_id"],
                job["proxy_path"],
                job["thumbnails_dir"],
            )


def export_split_clips(split_project_id, task_id, source_path, clip_jobs):
    """按用户确认的帧边界重新编码导出，保证切点精确。"""
    _mark_task(task_id, status="running", done=0)
    completed = 0
    failed = 0
    for index, clip in enumerate(clip_jobs, 1):
        try:
            os.makedirs(os.path.dirname(clip["stored_path"]), exist_ok=True)
            duration = max(0.01, float(clip["end_seconds"]) - float(clip["start_seconds"]))
            _run([
                "ffmpeg", "-y", "-i", source_path,
                "-ss", f"{float(clip['start_seconds']):.6f}", "-t", f"{duration:.6f}",
                "-map", "0:v:0", "-map", "0:a?", "-vf", "format=yuv420p",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", clip["stored_path"],
            ])
            with db_conn() as conn:
                conn.execute(
                    "UPDATE split_clips SET status='done',stored_path=?,error=NULL,updated_at=? WHERE id=?",
                    (clip["stored_path"], _now(), clip["id"]),
                )
            completed += 1
        except Exception as exc:
            if os.path.isfile(clip["stored_path"]):
                os.remove(clip["stored_path"])
            with db_conn() as conn:
                conn.execute(
                    "UPDATE split_clips SET status='error',error=?,updated_at=? WHERE id=?",
                    (str(exc)[:500], _now(), clip["id"]),
                )
            failed += 1
        _mark_task(task_id, done=index)
    status = "done" if not failed else ("partial" if completed else "error")
    error = f"{failed} 个片段导出失败" if failed else None
    _mark_task(task_id, status=status, total=len(clip_jobs), done=len(clip_jobs), error=error)
