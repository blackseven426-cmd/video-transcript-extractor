"""使用 ffprobe 安全检测混剪媒体信息。"""
from __future__ import annotations

import json
import subprocess


def _fraction(value):
    if not value or value == "0/0":
        return None
    try:
        numerator, denominator = value.split("/", 1)
        return round(float(numerator) / float(denominator), 3) if float(denominator) else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def probe_media(path):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_streams", "-show_format",
            "-of", "json", path,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        message = (result.stderr or "无法解析媒体文件").strip().splitlines()[-1]
        raise ValueError(message[:240])
    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams") or []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    duration = payload.get("format", {}).get("duration")
    if duration is None:
        duration = (video or audio or {}).get("duration")
    try:
        duration = round(float(duration), 3)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ValueError("媒体时长无效")
    return {
        "duration": duration,
        "has_video": bool(video),
        "has_audio": bool(audio),
        "width": int(video.get("width") or 0) if video else None,
        "height": int(video.get("height") or 0) if video else None,
        "fps": _fraction(video.get("avg_frame_rate")) if video else None,
        "video_codec": video.get("codec_name") if video else None,
        "audio_codec": audio.get("codec_name") if audio else None,
    }


def probe_image(path):
    """验证图片水印可被 FFmpeg 读取，并返回其尺寸。"""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_streams",
            "-of", "json", path,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        message = (result.stderr or "无法解析图片文件").strip().splitlines()[-1]
        raise ValueError(message[:240])
    payload = json.loads(result.stdout or "{}")
    image = next((item for item in payload.get("streams") or [] if item.get("codec_type") == "video"), None)
    width = int((image or {}).get("width") or 0)
    height = int((image or {}).get("height") or 0)
    if not image or width <= 0 or height <= 0:
        raise ValueError("文件不是可用图片")
    return {"width": width, "height": height}
