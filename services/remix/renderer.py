"""FFmpeg 混剪渲染器：多镜头结构、单条/多段 BGM 与可选原声混合。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

from config import REMIX_PREVIEW_WORKERS, REMIX_RENDER_WORKERS
from db import db_conn
from services.remix.media_probe import probe_media
from services.remix.video_encoder import run_video_encode, video_codec_args


_PREVIEW_RENDER_LIMITER = threading.BoundedSemaphore(REMIX_PREVIEW_WORKERS)
_FINAL_RENDER_LIMITER = threading.BoundedSemaphore(REMIX_RENDER_WORKERS)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _safe_output_name(name, fallback="混剪项目"):
    safe_name = re.sub(r'[\\/:*?"<>|]', "_", str(name or fallback)).strip()
    safe_name = safe_name[:60] or "混剪项目"
    return safe_name


def _archive_name(project_name, count):
    safe_name = _safe_output_name(project_name)
    return f"{safe_name}_高清成片_{time.strftime('%Y%m%d_%H%M')}_{count}条.zip"


def _build_final_archive(batch_id, output_dir, export_name=None):
    with db_conn() as connection:
        batch = connection.execute(
            "SELECT b.project_id,p.name AS project_name FROM mix_render_batches b "
            "JOIN mix_projects p ON p.id=b.project_id WHERE b.id=?",
            (batch_id,),
        ).fetchone()
        outputs = connection.execute(
            "SELECT file_path FROM mix_outputs "
            "WHERE batch_id=? AND kind='final' AND status='done' ORDER BY created_at,id",
            (batch_id,),
        ).fetchall()
    paths = [row["file_path"] for row in outputs if row["file_path"] and os.path.isfile(row["file_path"])]
    if not paths:
        raise RuntimeError("没有可打包的高清成片")
    archive_path = os.path.join(
        output_dir,
        _archive_name(export_name or (batch["project_name"] if batch else "混剪项目"), len(paths)),
    )
    temp_path = archive_path + ".tmp"
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for path in paths:
                archive.write(path, arcname=os.path.basename(path))
        os.replace(temp_path, archive_path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
    return archive_path


def _run(command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)
    if result.returncode != 0:
        lines = (result.stderr or "FFmpeg 执行失败").strip().splitlines()
        raise RuntimeError((lines[-1] if lines else "FFmpeg 执行失败")[:500])


def _volume(value, default=1.0):
    try:
        return max(0.0, min(2.0, float(value)))
    except (TypeError, ValueError):
        return default


def _resolution(spec, kind):
    try:
        width, height = [int(value) for value in str(spec.get("resolution", "1080x1920")).lower().split("x", 1)]
    except (TypeError, ValueError):
        width, height = 1080, 1920
    width, height = max(2, width // 2 * 2), max(2, height // 2 * 2)
    if kind == "preview":
        scale = min(1.0, 640 / max(width, height))
        width = max(2, int(width * scale) // 2 * 2)
        height = max(2, int(height * scale) // 2 * 2)
    return width, height


def _asset_values(spec):
    slots = {slot.get("id"): slot for slot in spec.get("slots", [])}
    clips = {}
    for slot in spec.get("slots", []):
        for clip in slot.get("clip_assets", []):
            clips[clip.get("id")] = clip
    audio = {item.get("id"): item for item in spec.get("audio_assets", [])}
    return slots, clips, audio


def _fade_filter(duration, volume):
    fade = min(0.04, max(0.01, duration / 10))
    fade_out = max(0.0, duration - fade)
    return (
        f"volume={volume:.5f},aresample=48000,"
        f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={fade_out:.3f}:d={fade:.3f}"
    )


def _make_video_segment(source, target, duration, width, height, fps, kind):
    preset = "p1" if kind == "preview" else "p4"
    crf = "31" if kind == "preview" else "20"
    def command(encoder):
        cpu_preset = "ultrafast" if kind == "preview" else "medium"
        return [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", source, "-t", f"{duration:.3f}",
            "-vf", (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},fps={fps},format=yuv420p"
            ),
            "-an", *video_codec_args(encoder, preset if encoder == "h264_nvenc" else cpu_preset, crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", target,
        ]
    return run_video_encode(command, label=f"{kind} 分段")


def _make_bgm_audio(source, target, offset, duration, volume):
    _run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-ss", f"{offset:.3f}", "-i", source,
        "-t", f"{duration:.3f}", "-vn", "-af", _fade_filter(duration, volume),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", target,
    ])


def _make_original_audio(source, target, duration, volume):
    _run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-i", source,
        "-t", f"{duration:.3f}", "-vn", "-af", _fade_filter(duration, volume),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", target,
    ])


def _make_silent_audio(target, duration):
    _run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", f"{duration:.3f}", "-c:a", "pcm_s16le", target,
    ])


def _make_bgm_original_audio(audio_source, clip_source, target, offset, duration, bgm_volume, original_volume):
    fade = min(0.04, max(0.01, duration / 10))
    fade_out = max(0.0, duration - fade)
    graph = (
        f"[0:a]volume={bgm_volume:.5f},aresample=48000[bgm];"
        f"[1:a]volume={original_volume:.5f},aresample=48000[original];"
        f"[bgm][original]amix=inputs=2:duration=first:normalize=0,"
        f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={fade_out:.3f}:d={fade:.3f},"
        "alimiter=limit=0.95[mixed]"
    )
    _run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-ss", f"{offset:.3f}", "-i", audio_source,
        "-stream_loop", "-1", "-i", clip_source, "-t", f"{duration:.3f}",
        "-filter_complex", graph, "-map", "[mixed]",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", target,
    ])


def _write_concat_list(paths, target):
    with open(target, "w", encoding="utf-8") as handle:
        for path in paths:
            handle.write(f"file '{path}'\n")


def _segment_shots(segment):
    if segment.get("clips"):
        return segment["clips"]
    if segment.get("clip_id"):
        return [{
            "clip_id": segment["clip_id"],
            "clip_name": segment.get("clip_name", "未命名片段"),
            "clip_volume": segment.get("clip_volume", 1.0),
        }]
    return []


def _uses_original(segment):
    if "use_original" in segment:
        return bool(segment.get("use_original"))
    return segment.get("sound_mode") == "original"


def _uses_bgm(segment, shot):
    """BGM 可在原声结构中按素材关闭；非原声结构始终使用 BGM。"""
    return not _uses_original(segment) or bool(shot.get("use_bgm", True))


def _original_audio_row(shot, visual_row, media):
    """返回与当前画面镜头绑定的原声音频来源。"""
    audio_clip_id = shot.get("original_audio_clip_id") or shot.get("clip_id")
    if audio_clip_id != shot.get("clip_id"):
        raise ValueError(f"原声绑定与画面不一致：{shot.get('clip_name', '')}")
    return media.get(audio_clip_id) or visual_row


def _audio_layout(item, spec, slot_count):
    if item.get("audio_layout") is not None:
        return item["audio_layout"]
    # 兼容旧任务：单条 audio_id 覆盖全片。
    if item.get("audio_id"):
        return [{"audio_id": item["audio_id"], "start_slot": 1, "end_slot": slot_count}]
    all_tracks = spec.get("audio_assets", [])
    if spec.get("audio_type") == "bgm_global":
        selected = next((track for track in all_tracks if track.get("enabled", True)), None)
        return [{"audio_id": selected.get("id"), "start_slot": 1, "end_slot": slot_count}] if selected else []
    tracks = [track for track in all_tracks if track.get("enabled", True)]
    explicit = [track for track in tracks if track.get("start_slot") is not None or track.get("end_slot") is not None]
    if explicit:
        return [{
            "audio_id": track.get("id"),
            "start_slot": int(track.get("start_slot") or 1),
            "end_slot": int(track.get("end_slot") or slot_count),
        } for track in explicit]
    return [{"audio_id": tracks[0].get("id"), "start_slot": 1, "end_slot": slot_count}] if tracks else []


def _watermark_config(spec, media):
    watermark = spec.get("watermark")
    if not isinstance(watermark, dict) or not watermark.get("enabled"):
        return None
    asset_id = watermark.get("asset_id")
    row = media.get(asset_id)
    if not asset_id or not row or not os.path.isfile(row.get("stored_path", "")):
        raise ValueError("水印图片不存在，请重新上传")
    return watermark, row["stored_path"]


def _watermark_position(position, margin):
    positions = {
        "top_left": (str(margin), str(margin)),
        "top_right": (f"W-w-{margin}", str(margin)),
        "bottom_left": (str(margin), f"H-h-{margin}"),
        "bottom_right": (f"W-w-{margin}", f"H-h-{margin}"),
        "center": ("(W-w)/2", "(H-h)/2"),
    }
    return positions.get(position, positions["bottom_right"])


def _apply_watermark(source, watermark_path, target, width, height, kind, config):
    try:
        scale = max(0.05, min(0.6, float(config.get("scale", 0.15))))
        opacity = max(0.05, min(1.0, float(config.get("opacity", 1.0))))
    except (TypeError, ValueError):
        scale, opacity = 0.15, 1.0
    watermark_width = max(16, int(width * scale) // 2 * 2)
    margin = max(8, int(min(width, height) * 0.025))
    x, y = _watermark_position(config.get("position"), margin)
    preset = "p1" if kind == "preview" else "p4"
    crf = "31" if kind == "preview" else "20"
    graph = (
        f"[1:v]format=rgba,colorchannelmixer=aa={opacity:.4f},scale={watermark_width}:-2[watermark];"
        f"[0:v][watermark]overlay={x}:{y}:format=auto[video]"
    )
    def command(encoder):
        cpu_preset = "ultrafast" if kind == "preview" else "medium"
        return [
            "ffmpeg", "-y", "-i", source, "-loop", "1", "-i", watermark_path,
            "-filter_complex", graph, "-map", "[video]", "-map", "0:a:0?",
            *video_codec_args(encoder, preset if encoder == "h264_nvenc" else cpu_preset, crf), "-pix_fmt", "yuv420p",
            "-c:a", "copy", "-shortest", "-movflags", "+faststart", target,
        ]
    return run_video_encode(command, label=f"{kind} 水印")


def render_item(item, spec, media, output_path, kind="preview"):
    slots, clip_assets, audio_assets = _asset_values(spec)
    width, height = _resolution(spec, kind)
    fps = 24 if kind == "preview" else max(1, min(60, int(spec.get("fps") or 30)))
    segments = item.get("segments", [])
    layout = _audio_layout(item, spec, len(segments))
    track_by_slot = {}
    for track in layout:
        for slot_index in range(int(track.get("start_slot") or 1), int(track.get("end_slot") or len(segments)) + 1):
            if slot_index in track_by_slot:
                raise ValueError(f"结构 {slot_index} 分配了重叠 BGM")
            track_by_slot[slot_index] = track.get("audio_id")

    prepared = []
    audio_rows = {}
    for track in layout:
        audio_id = track.get("audio_id")
        row = media.get(audio_id)
        if not row or not os.path.isfile(row["stored_path"]):
            raise ValueError(f"BGM 不存在：{track.get('audio_name', audio_id or '')}")
        info = probe_media(row["stored_path"])
        if not info["has_audio"]:
            raise ValueError(f"文件不包含音轨：{track.get('audio_name', audio_id or '')}")
        audio_rows[audio_id] = row

    for fallback_index, segment in enumerate(segments, 1):
        slot_index = int(segment.get("slot_index") or fallback_index)
        shots = _segment_shots(segment)
        if not shots:
            continue
        for shot in shots:
            row = media.get(shot.get("clip_id"))
            if not row or not os.path.isfile(row["stored_path"]):
                raise ValueError(f"片段不存在：{shot.get('clip_name', '')}")
            info = probe_media(row["stored_path"])
            if not info["has_video"]:
                raise ValueError(f"文件不是视频：{shot.get('clip_name', '')}")
            original_row = None
            if _uses_original(segment):
                original_row = _original_audio_row(shot, row, media)
                if not original_row or not os.path.isfile(original_row["stored_path"]):
                    raise ValueError(f"原声片段不存在：{shot.get('clip_name', '')}")
                original_info = probe_media(original_row["stored_path"])
                if not original_info["has_audio"]:
                    raise ValueError(f"原声结构缺少可用音轨：{shot.get('clip_name', '')}")
            prepared.append((slot_index, segment, shot, row, original_row, info))

    with tempfile.TemporaryDirectory(prefix="aihub-remix-") as temp_dir:
        video_segments = []
        audio_segments = []
        track_offsets = {audio_id: 0.0 for audio_id in audio_rows}
        total_duration = 0.0
        for index, (slot_index, segment, shot, row, original_row, info) in enumerate(prepared):
            slot = slots.get(segment.get("slot_id"), {})
            clip = clip_assets.get(shot.get("clip_id"), {})
            duration = max(0.1, info["duration"])
            video_target = os.path.join(temp_dir, f"video-{index:03d}.mp4")
            audio_target = os.path.join(temp_dir, f"audio-{index:03d}.wav")
            _make_video_segment(row["stored_path"], video_target, duration, width, height, fps, kind)

            audio_id = track_by_slot.get(slot_index)
            audio_row = audio_rows.get(audio_id)
            audio_asset = audio_assets.get(audio_id, {})
            bgm_volume = _volume(audio_asset.get("volume"), 1.0)
            if _uses_original(segment):
                original_volume = (
                    _volume(slot.get("original_volume", segment.get("original_volume")), 1.0)
                    * _volume(clip.get("volume", shot.get("clip_volume")), 1.0)
                )
                if _uses_bgm(segment, shot) and audio_row:
                    _make_bgm_original_audio(
                        audio_row["stored_path"], original_row["stored_path"], audio_target,
                        track_offsets[audio_id], duration, bgm_volume, original_volume,
                    )
                else:
                    _make_original_audio(original_row["stored_path"], audio_target, duration, original_volume)
            elif audio_row:
                _make_bgm_audio(audio_row["stored_path"], audio_target, track_offsets[audio_id], duration, bgm_volume)
            else:
                _make_silent_audio(audio_target, duration)

            if audio_id:
                track_offsets[audio_id] += duration
            video_segments.append(video_target)
            audio_segments.append(audio_target)
            total_duration += duration

        if not video_segments:
            raise ValueError("当前组合没有可渲染镜头")
        video_list = os.path.join(temp_dir, "videos.txt")
        audio_list = os.path.join(temp_dir, "audios.txt")
        video_concat = os.path.join(temp_dir, "video.mp4")
        audio_concat = os.path.join(temp_dir, "audio.wav")
        _write_concat_list(video_segments, video_list)
        _write_concat_list(audio_segments, audio_list)
        _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", video_list, "-c", "copy", video_concat])
        _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", audio_list, "-c", "copy", audio_concat])
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        audio_bitrate = "128k" if kind == "preview" else "192k"
        staged_output = os.path.join(temp_dir, "muxed.mp4")
        _run([
            "ffmpeg", "-y", "-i", video_concat, "-i", audio_concat,
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-af", "alimiter=limit=0.95",
            "-c:a", "aac", "-b:a", audio_bitrate, "-shortest", "-movflags", "+faststart",
            staged_output,
        ])
        watermark = _watermark_config(spec, media)
        if watermark:
            config, watermark_path = watermark
            _apply_watermark(staged_output, watermark_path, output_path, width, height, kind, config)
        else:
            shutil.move(staged_output, output_path)
    return round(total_duration, 3)


def _render_worker_count(kind, job_count):
    limit = REMIX_PREVIEW_WORKERS if kind == "preview" else REMIX_RENDER_WORKERS
    return max(1, min(job_count, limit))


def run_render_batch(batch_id, spec, output_jobs, media, output_dir, kind, export_name=None):
    with db_conn() as connection:
        started = connection.execute(
            "UPDATE mix_render_batches SET status='running',updated_at=? WHERE id=? AND status='queued'",
            (_now(), batch_id),
        ).rowcount
        if not started:
            return
        if kind == "final":
            connection.execute(
                "UPDATE tasks SET status='running',updated_at=? "
                "WHERE id=? AND type='remix_final' AND status='queued'",
                (_now(), batch_id),
            )
    limiter = _PREVIEW_RENDER_LIMITER if kind == "preview" else _FINAL_RENDER_LIMITER

    def render_one(index, job):
        output_id = job["output_id"]
        item = job["item"]
        prefix = _safe_output_name(export_name) if kind == "final" and export_name else kind
        extension_name = f"{prefix}_{item.get('index', index):03d}_{output_id[:8]}.mp4"
        output_path = os.path.join(output_dir, extension_name)
        try:
            with db_conn() as connection:
                started = connection.execute(
                    "UPDATE mix_outputs SET status='running',updated_at=? "
                    "WHERE id=? AND status='queued' AND EXISTS ("
                    "SELECT 1 FROM mix_render_batches WHERE id=? AND status='running')",
                    (_now(), output_id, batch_id),
                ).rowcount
                if not started:
                    return None
            with limiter:
                duration = render_item(item, spec, media, output_path, kind=kind)
            with db_conn() as connection:
                saved = connection.execute(
                    "UPDATE mix_outputs SET status='done',file_path=?,duration=?,updated_at=? "
                    "WHERE id=? AND status='running'",
                    (output_path, duration, _now(), output_id),
                ).rowcount
            if not saved:
                if os.path.exists(output_path):
                    os.remove(output_path)
                return None
            return True
        except Exception as exc:
            if os.path.exists(output_path):
                os.remove(output_path)
            with db_conn() as connection:
                failed = connection.execute(
                    "UPDATE mix_outputs SET status='error',error=?,updated_at=? "
                    "WHERE id=? AND status='running'",
                    (str(exc)[:500], _now(), output_id),
                ).rowcount
            return False if failed else None

    success = 0
    failed = 0
    worker_count = _render_worker_count(kind, len(output_jobs))
    with ThreadPoolExecutor(max_workers=max(1, worker_count), thread_name_prefix=f"remix-{kind}") as executor:
        futures = [executor.submit(render_one, index, job) for index, job in enumerate(output_jobs, 1)]
        for done, future in enumerate(as_completed(futures), 1):
            try:
                result = future.result()
                if result is True:
                    success += 1
                elif result is False:
                    failed += 1
            except Exception:
                failed += 1
            with db_conn() as connection:
                connection.execute(
                    "UPDATE mix_render_batches SET done=?,updated_at=? WHERE id=? AND status='running'",
                    (done, _now(), batch_id),
                )
                if kind == "final":
                    connection.execute(
                        "UPDATE tasks SET done=?,updated_at=? "
                        "WHERE id=? AND type='remix_final' AND status='running'",
                        (done, _now(), batch_id),
                    )
    with db_conn() as connection:
        batch_status = connection.execute(
            "SELECT status FROM mix_render_batches WHERE id=?", (batch_id,)
        ).fetchone()
    if not batch_status or batch_status["status"] == "cancelled":
        return
    status = "done" if failed == 0 else ("partial" if success else "error")
    error = f"{failed} 条生成失败" if failed else None
    archive_path = None
    if kind == "final" and success:
        with db_conn() as connection:
            connection.execute(
                "UPDATE tasks SET status='packing',updated_at=? "
                "WHERE id=? AND type='remix_final' AND status='running'",
                (_now(), batch_id),
            )
        try:
            archive_path = _build_final_archive(batch_id, output_dir, export_name=export_name)
        except Exception as exc:
            status = "error"
            error = f"成片已生成，但打包失败：{exc}"
    with db_conn() as connection:
        completed = connection.execute(
            "UPDATE mix_render_batches SET status=?,error=?,updated_at=? "
            "WHERE id=? AND status='running'",
            (status, error, _now(), batch_id),
        ).rowcount
        if kind == "final" and completed:
            task_status = status if status in {"done", "partial"} and archive_path else "error"
            connection.execute(
                "UPDATE tasks SET status=?,done=?,out_path=?,error=?,updated_at=? "
                "WHERE id=? AND type='remix_final' AND status IN ('running','packing')",
                (task_status, len(output_jobs), archive_path, error, _now(), batch_id),
            )
    if archive_path and not completed and os.path.exists(archive_path):
        os.remove(archive_path)
