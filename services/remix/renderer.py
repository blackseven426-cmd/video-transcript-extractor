"""FFmpeg 混剪渲染器：低清代理预览与高清正式成片。"""
from __future__ import annotations

import os
import subprocess
import tempfile
import time

from db import db_conn
from services.remix.media_probe import probe_media


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _run(command):
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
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
    preset = "ultrafast" if kind == "preview" else "medium"
    crf = "31" if kind == "preview" else "20"
    _run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-i", source,
        "-t", f"{duration:.3f}",
        "-vf", (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},format=yuv420p"
        ),
        "-an", "-c:v", "libx264", "-preset", preset, "-crf", crf,
        "-movflags", "+faststart", target,
    ])


def _make_main_audio(source, target, offset, duration, volume, loop=False):
    command = ["ffmpeg", "-y"]
    if loop:
        command += ["-stream_loop", "-1"]
    command += [
        "-ss", f"{offset:.3f}", "-i", source, "-t", f"{duration:.3f}",
        "-vn", "-af", _fade_filter(duration, volume),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", target,
    ]
    _run(command)


def _make_original_audio(source, target, duration, volume):
    _run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-i", source,
        "-t", f"{duration:.3f}", "-vn", "-af", _fade_filter(duration, volume),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", target,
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


def render_item(item, spec, media, output_path, kind="preview"):
    slots, clip_assets, audio_assets = _asset_values(spec)
    audio_row = media.get(item.get("audio_id")) if item.get("audio_id") else None
    audio_asset = audio_assets.get(item.get("audio_id"), {})
    audio_probe = probe_media(audio_row["stored_path"]) if audio_row else None
    width, height = _resolution(spec, kind)
    fps = 24 if kind == "preview" else max(1, min(60, int(spec.get("fps") or 30)))

    prepared = []
    original_total = 0.0
    main_count = 0
    for segment in item.get("segments", []):
        row = media.get(segment.get("clip_id"))
        if not row or not os.path.isfile(row["stored_path"]):
            raise ValueError(f"片段不存在：{segment.get('clip_name', '')}")
        info = probe_media(row["stored_path"])
        if not info["has_video"]:
            raise ValueError(f"文件不是视频：{segment.get('clip_name', '')}")
        if segment.get("sound_mode") == "original":
            if not info["has_audio"]:
                raise ValueError(f"原声结构缺少可用音轨：{segment.get('clip_name', '')}")
            original_total += info["duration"]
        else:
            main_count += 1
        prepared.append((segment, row, info))

    if main_count and not audio_row:
        raise ValueError("包含主音轨结构，但当前组合没有独立音轨")

    audio_type = spec.get("audio_type", "voiceover")
    if main_count:
        if audio_type == "bgm":
            main_duration = max(0.5, (audio_probe["duration"] - original_total) / main_count)
        else:
            main_duration = max(0.5, audio_probe["duration"] / main_count)
    else:
        main_duration = 0.0

    master_volume = _volume(spec.get("master_volume"), 1.0)
    project_main_volume = _volume(spec.get("main_track_volume"), 1.0)
    project_original_volume = _volume(spec.get("original_volume"), 1.0)
    duck_volume = _volume(spec.get("bgm_duck_volume"), 0.2)
    audio_volume = _volume(audio_asset.get("volume"), 1.0)

    with tempfile.TemporaryDirectory(prefix="aihub-remix-") as temp_dir:
        video_segments = []
        audio_segments = []
        main_offset = 0.0
        bgm_offset = 0.0
        total_duration = 0.0
        for index, (segment, row, info) in enumerate(prepared):
            slot = slots.get(segment.get("slot_id"), {})
            clip = clip_assets.get(segment.get("clip_id"), {})
            is_original = segment.get("sound_mode") == "original"
            duration = info["duration"] if is_original else main_duration
            duration = max(0.1, duration)
            video_target = os.path.join(temp_dir, f"video-{index:03d}.mp4")
            audio_target = os.path.join(temp_dir, f"audio-{index:03d}.wav")
            _make_video_segment(row["stored_path"], video_target, duration, width, height, fps, kind)

            if is_original:
                original_volume = (
                    project_original_volume
                    * _volume(slot.get("original_volume"), 1.0)
                    * _volume(clip.get("volume"), 1.0)
                )
                if audio_type == "bgm" and audio_row:
                    _make_bgm_original_audio(
                        audio_row["stored_path"], row["stored_path"], audio_target,
                        bgm_offset, duration, project_main_volume * audio_volume * duck_volume,
                        original_volume,
                    )
                    bgm_offset += duration
                else:
                    _make_original_audio(row["stored_path"], audio_target, duration, original_volume)
            else:
                main_volume = (
                    project_main_volume
                    * audio_volume
                    * _volume(slot.get("main_volume"), 1.0)
                )
                offset = bgm_offset if audio_type == "bgm" else main_offset
                _make_main_audio(
                    audio_row["stored_path"], audio_target, offset, duration, main_volume,
                    loop=audio_type == "bgm",
                )
                if audio_type == "bgm":
                    bgm_offset += duration
                else:
                    main_offset += duration

            video_segments.append(video_target)
            audio_segments.append(audio_target)
            total_duration += duration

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
        _run([
            "ffmpeg", "-y", "-i", video_concat, "-i", audio_concat,
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-af", f"volume={master_volume:.5f},alimiter=limit=0.95",
            "-c:a", "aac", "-b:a", audio_bitrate, "-shortest", "-movflags", "+faststart",
            output_path,
        ])
    return round(total_duration, 3)


def run_render_batch(batch_id, spec, output_jobs, media, output_dir, kind):
    with db_conn() as connection:
        connection.execute(
            "UPDATE mix_render_batches SET status='running',updated_at=? WHERE id=?",
            (_now(), batch_id),
        )
    success = 0
    failed = 0
    for index, job in enumerate(output_jobs, 1):
        output_id = job["output_id"]
        item = job["item"]
        extension_name = f"{kind}_{item.get('index', index):03d}_{output_id[:8]}.mp4"
        output_path = os.path.join(output_dir, extension_name)
        try:
            with db_conn() as connection:
                connection.execute(
                    "UPDATE mix_outputs SET status='running',updated_at=? WHERE id=?",
                    (_now(), output_id),
                )
            duration = render_item(item, spec, media, output_path, kind=kind)
            with db_conn() as connection:
                connection.execute(
                    "UPDATE mix_outputs SET status='done',file_path=?,duration=?,updated_at=? WHERE id=?",
                    (output_path, duration, _now(), output_id),
                )
            success += 1
        except Exception as exc:
            if os.path.exists(output_path):
                os.remove(output_path)
            with db_conn() as connection:
                connection.execute(
                    "UPDATE mix_outputs SET status='error',error=?,updated_at=? WHERE id=?",
                    (str(exc)[:500], _now(), output_id),
                )
            failed += 1
        with db_conn() as connection:
            connection.execute(
                "UPDATE mix_render_batches SET done=?,updated_at=? WHERE id=?",
                (index, _now(), batch_id),
            )
    status = "done" if failed == 0 else ("partial" if success else "error")
    error = f"{failed} 条生成失败" if failed else None
    with db_conn() as connection:
        connection.execute(
            "UPDATE mix_render_batches SET status=?,error=?,updated_at=? WHERE id=?",
            (status, error, _now(), batch_id),
        )
