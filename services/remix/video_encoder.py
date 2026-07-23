"""混剪视频编码器选择：优先 NVENC，并在 auto 模式下安全回退到 libx264。"""
from __future__ import annotations

import subprocess

from config import REMIX_VIDEO_ENCODER


def encoder_candidates():
    mode = REMIX_VIDEO_ENCODER
    if mode == "auto":
        return ("h264_nvenc", "libx264")
    if mode in {"h264_nvenc", "libx264"}:
        return (mode,)
    return ("h264_nvenc", "libx264")


def video_codec_args(encoder, preset, quality):
    """返回视频编码参数；quality 是 NVENC CQ / x264 CRF 的统一质量刻度。"""
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", preset, "-rc", "vbr", "-cq", str(quality), "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(quality)]


def _error_message(result):
    lines = (result.stderr or "FFmpeg 执行失败").strip().splitlines()
    return "\n".join(lines[-18:])[-1800:] if lines else "FFmpeg 执行失败"


def run_video_encode(command_factory, *, timeout=900, label="视频"):
    """执行一个视频编码命令，auto 模式中的 NVENC 失败会自动用 libx264 重试。"""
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
                print(f"[混剪编码] {label} 的 h264_nvenc 失败，已自动回退到 {encoder}")
            return encoder
        errors.append(f"{encoder}：{_error_message(result)}")
    raise RuntimeError("视频编码失败：" + "\n".join(errors)[-1800:])
