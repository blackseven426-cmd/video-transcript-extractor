"""混剪视频编码器选择：优先硬件编码，并在 auto 模式下安全回退到 libx264。"""
from __future__ import annotations

import subprocess
import threading

from config import REMIX_VIDEO_ENCODER


_ENCODER_CACHE = None
_ENCODER_CACHE_LOCK = threading.Lock()


def available_h264_encoders():
    """读取当前 FFmpeg 可用的 H.264 编码器，并在进程内缓存结果。"""
    global _ENCODER_CACHE
    if _ENCODER_CACHE is not None:
        return _ENCODER_CACHE
    with _ENCODER_CACHE_LOCK:
        if _ENCODER_CACHE is not None:
            return _ENCODER_CACHE
        try:
            result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-encoders"],
                capture_output=True, text=True, timeout=8, check=False,
            )
            listing = f"{result.stdout or ''}\n{result.stderr or ''}"
            known = {"h264_nvenc", "h264_amf", "libx264"}
            _ENCODER_CACHE = tuple(
                encoder for encoder in ("h264_nvenc", "h264_amf", "libx264")
                if encoder in known and any(line.split()[1:2] == [encoder] for line in listing.splitlines())
            )
        except (OSError, subprocess.SubprocessError):
            _ENCODER_CACHE = ()
    return _ENCODER_CACHE


def encoder_candidates():
    mode = REMIX_VIDEO_ENCODER
    if mode in {"h264_nvenc", "h264_amf", "libx264"}:
        return (mode,)
    detected = available_h264_encoders()
    if detected:
        return detected
    return ("h264_nvenc", "h264_amf", "libx264")


def video_codec_args(encoder, preset, quality):
    """返回视频编码参数；quality 是 NVENC CQ / x264 CRF 的统一质量刻度。"""
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", preset, "-rc", "vbr", "-cq", str(quality), "-b:v", "0"]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", str(quality), "-qp_p", str(quality)]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(quality)]


def _error_message(result):
    lines = (result.stderr or "FFmpeg 执行失败").strip().splitlines()
    return "\n".join(lines[-18:])[-1800:] if lines else "FFmpeg 执行失败"


def run_video_encode(command_factory, *, timeout=900, label="视频"):
    """执行一个视频编码命令，硬件编码不可用时自动回退到下一候选项。"""
    errors = []
    candidates = encoder_candidates()
    for index, encoder in enumerate(candidates):
        try:
            result = subprocess.run(
                command_factory(encoder), capture_output=True, text=True, timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            errors.append(f"{encoder} 超时：{exc}")
            continue
        if result.returncode == 0:
            if index:
                print(f"[混剪编码] {label} 已自动回退到 {encoder}")
            return encoder
        errors.append(f"{encoder}：{_error_message(result)}")
    raise RuntimeError("视频编码失败：" + "\n".join(errors)[-1800:])
