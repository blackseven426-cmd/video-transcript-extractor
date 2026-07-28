"""人工画面拆分的预处理与精确导出服务。"""
from __future__ import annotations

import json
import math
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import REMIX_SPLIT_WORKERS
from db import db_conn
from services.remix.video_encoder import run_video_encode, video_codec_args


_PREPARE_BATCH_LOCK = threading.Lock()
_FRAME_CACHE_LOCK = threading.Lock()
_SPLIT_LIMITER = threading.BoundedSemaphore(REMIX_SPLIT_WORKERS)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _split_worker_count(job_count):
    return max(1, min(job_count, REMIX_SPLIT_WORKERS))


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


def _build_proxy(source_path, proxy_path):
    def proxy_command(encoder):
        return [
            "ffmpeg", "-y", "-i", source_path,
            "-vf", "scale=trunc(min(960\\,iw)/2)*2:-2",
            *video_codec_args(encoder, "p1" if encoder == "h264_nvenc" else "ultrafast", "28"),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", proxy_path,
        ]
    with _SPLIT_LIMITER:
        run_video_encode(proxy_command, timeout=1800, label="画面拆分预处理")


def _build_timeline_thumbnails(source_path, duration, thumbnails_dir):
    os.makedirs(thumbnails_dir, exist_ok=True)
    thumbnail_count = min(180, max(12, int(math.ceil(duration * 4))))
    sample_rate = max(1 / duration, (thumbnail_count - 1) / duration)
    target_pattern = os.path.join(thumbnails_dir, "%04d.jpg")
    _run([
        "ffmpeg", "-y", "-i", source_path, "-map", "0:v:0",
        "-vf", f"fps={sample_rate:.9f},scale=160:-2", "-frames:v", str(thumbnail_count),
        "-c:v", "mjpeg", "-q:v", "4", "-threads", "1", "-start_number", "0", target_pattern,
    ], timeout=600)
    thumbnails = []
    for index in range(thumbnail_count):
        target = os.path.join(thumbnails_dir, f"{index:04d}.jpg")
        if os.path.isfile(target):
            thumbnails.append({
                "time": round(min(duration, duration * index / max(1, thumbnail_count - 1)), 3),
                "path": target,
            })
    if not thumbnails:
        raise RuntimeError("时间轴缩略图未生成")
    return thumbnails


def _build_continuous_frames(source_path, duration, fps, frames_dir):
    """生成低分辨率逐帧图，供连续帧拆分轨道直接展示。"""
    os.makedirs(frames_dir, exist_ok=True)
    frame_count = max(1, int(round(float(duration or 0) * max(1.0, float(fps or 30)))))
    if os.path.isfile(os.path.join(frames_dir, "000000000.jpg")):
        return frame_count
    _run([
        "ffmpeg", "-y", "-i", source_path, "-map", "0:v:0",
        "-vf", f"fps={float(fps):.9f},scale=80:-2", "-frames:v", str(frame_count),
        "-c:v", "mjpeg", "-q:v", "7", "-threads", "1", "-start_number", "0",
        os.path.join(frames_dir, "%09d.jpg"),
    ], timeout=1800)
    return frame_count


def prepare_split_project(split_project_id, task_id, proxy_path, thumbnails_dir, continuous_frames_dir=None):
    """生成代理视频、总览图和可直接操作的低分辨率连续帧。"""
    _mark_task(task_id, status="running", done=0)
    try:
        with db_conn() as conn:
            project = conn.execute("SELECT * FROM split_projects WHERE id=?", (split_project_id,)).fetchone()
        if not project:
            raise RuntimeError("拆分项目不存在")
        os.makedirs(os.path.dirname(proxy_path), exist_ok=True)
        duration = max(0.01, float(project["duration"] or 0))
        continuous_frames_dir = continuous_frames_dir or os.path.join(os.path.dirname(proxy_path), "continuous_frames")
        # 代理视频主要受编码器限制；两种时间轴图均使用低分辨率 JPEG，避免占用显存。
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="remix-split-prepare") as executor:
            proxy_future = executor.submit(_build_proxy, project["source_path"], proxy_path)
            thumbnail_future = executor.submit(_build_timeline_thumbnails, project["source_path"], duration, thumbnails_dir)
            continuous_future = executor.submit(_build_continuous_frames, project["source_path"], duration, project["fps"], continuous_frames_dir)
            proxy_future.result()
            thumbnails = thumbnail_future.result()
            continuous_future.result()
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
    """按配置并发预处理源成片，同时保持进程级拆分上限。"""
    with _PREPARE_BATCH_LOCK:
        worker_count = _split_worker_count(len(jobs))
        with ThreadPoolExecutor(max_workers=max(1, worker_count), thread_name_prefix="remix-split") as executor:
            futures = [executor.submit(
                prepare_split_project,
                job["split_project_id"], job["task_id"], job["proxy_path"], job["thumbnails_dir"], job.get("continuous_frames_dir"),
            ) for job in jobs]
            for future in as_completed(futures):
                future.result()


def generate_frame_strip(source_path, duration, fps, center_frame, output_dir, radius=6):
    """缓存当前定位点附近的真实连续帧，供帧级切点调整使用。"""
    fps = max(1.0, float(fps or 30))
    total_frames = max(1, int(math.ceil(float(duration or 0) * fps)))
    center_frame = min(max(0, int(center_frame)), total_frames - 1)
    start_frame = max(0, center_frame - max(1, int(radius)))
    end_frame = min(total_frames - 1, center_frame + max(1, int(radius)))
    frame_numbers = list(range(start_frame, end_frame + 1))
    os.makedirs(output_dir, exist_ok=True)
    targets = [os.path.join(output_dir, f"{frame_number:09d}.png") for frame_number in frame_numbers]
    if not all(os.path.isfile(path) for path in targets):
        with _FRAME_CACHE_LOCK:
            missing = [frame_number for frame_number, path in zip(frame_numbers, targets) if not os.path.isfile(path)]
            range_start = None
            for frame_number in [*missing, None]:
                if range_start is None:
                    range_start = frame_number
                    range_end = frame_number
                    continue
                if frame_number is not None and frame_number == range_end + 1:
                    range_end = frame_number
                    continue
                if range_start is not None:
                    frame_count = range_end - range_start + 1
                    _run([
                        "ffmpeg", "-y", "-ss", f"{range_start / fps:.6f}", "-i", source_path,
                        "-map", "0:v:0", "-frames:v", str(frame_count),
                        "-vf", "scale=160:-2", "-c:v", "png", "-threads", "1",
                        "-start_number", str(range_start), os.path.join(output_dir, "%09d.png"),
                    ], timeout=300)
                range_start = frame_number
                range_end = frame_number
    return [{"frame_number": frame_number, "time_seconds": round(frame_number / fps, 6), "path": path}
            for frame_number, path in zip(frame_numbers, targets)]


def ensure_clip_poster(media_path, poster_path):
    """为已导出片段生成可稳定展示的 PNG 封面。"""
    if os.path.isfile(poster_path):
        return poster_path
    with _FRAME_CACHE_LOCK:
        if not os.path.isfile(poster_path):
            os.makedirs(os.path.dirname(poster_path), exist_ok=True)
            _run([
                "ffmpeg", "-y", "-ss", "0", "-i", media_path, "-map", "0:v:0",
                "-frames:v", "1", "-vf", "scale=320:-2", "-c:v", "png", "-threads", "1", poster_path,
            ], timeout=180)
    return poster_path


def export_split_clips(split_project_id, task_id, source_path, clip_jobs):
    """按用户确认的帧边界重新编码导出，保证切点精确。"""
    _mark_task(task_id, status="running", done=0)
    def export_one(clip):
        try:
            os.makedirs(os.path.dirname(clip["stored_path"]), exist_ok=True)
            duration = max(0.01, float(clip["end_seconds"]) - float(clip["start_seconds"]))
            def export_command(encoder):
                return [
                    "ffmpeg", "-y", "-i", source_path,
                    "-ss", f"{float(clip['start_seconds']):.6f}", "-t", f"{duration:.6f}",
                    "-map", "0:v:0", "-map", "0:a?", "-vf", "format=yuv420p",
                    *video_codec_args(encoder, "p4" if encoder == "h264_nvenc" else "medium", "20"),
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", clip["stored_path"],
                ]
            with _SPLIT_LIMITER:
                run_video_encode(export_command, timeout=1800, label="画面拆分导出")
            with db_conn() as conn:
                conn.execute(
                    "UPDATE split_clips SET status='done',stored_path=?,error=NULL,updated_at=? WHERE id=?",
                    (clip["stored_path"], _now(), clip["id"]),
                )
            return True
        except Exception as exc:
            if os.path.isfile(clip["stored_path"]):
                os.remove(clip["stored_path"])
            with db_conn() as conn:
                conn.execute(
                    "UPDATE split_clips SET status='error',error=?,updated_at=? WHERE id=?",
                    (str(exc)[:500], _now(), clip["id"]),
                )
            return False

    completed = 0
    failed = 0
    worker_count = _split_worker_count(len(clip_jobs))
    with ThreadPoolExecutor(max_workers=max(1, worker_count), thread_name_prefix="remix-split-export") as executor:
        futures = [executor.submit(export_one, clip) for clip in clip_jobs]
        for done, future in enumerate(as_completed(futures), 1):
            try:
                if future.result():
                    completed += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
            _mark_task(task_id, done=done)
    status = "done" if not failed else ("partial" if completed else "error")
    error = f"{failed} 个片段导出失败" if failed else None
    _mark_task(task_id, status=status, total=len(clip_jobs), done=len(clip_jobs), error=error)
