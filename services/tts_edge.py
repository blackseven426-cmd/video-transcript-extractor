"""Edge TTS 封装 — 文案转语音"""
import os
import json
import asyncio
import subprocess

import edge_tts


DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"


def _get_duration_ms(path):
    r = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
        capture_output=True, text=True,
    )
    data = json.loads(r.stdout)
    return int(float(data["format"]["duration"]) * 1000)


async def _generate_one(text, output_path, voice):
    c = edge_tts.Communicate(text, voice)
    await c.save(output_path)
    return _get_duration_ms(output_path)


def generate_tts(text, output_path, voice=DEFAULT_VOICE):
    """生成单段 TTS 音频，返回时长 (ms)"""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_generate_one(text, output_path, voice))
    finally:
        loop.close()


def generate_all_segments(segments, out_dir, voice=DEFAULT_VOICE, log_fn=None):
    """批量生成。
    segments: [{"环节":"钩子","内容":"..."}, ...]
    返回: [{"path", "duration_ms", "text", "label"}, ...]
    """
    os.makedirs(out_dir, exist_ok=True)
    results = []
    for i, seg in enumerate(segments):
        text = seg["内容"]
        if not text.strip():
            continue
        path = os.path.join(out_dir, f"tts_{i:03d}.mp3")
        dur = generate_tts(text, path, voice)
        results.append({
            "path": os.path.abspath(path),
            "duration_ms": dur,
            "text": text,
            "label": seg["环节"],
            "index": i,
        })
        if log_fn:
            log_fn(f"TTS [{i+1}/{len(segments)}] {seg['环节']}（{dur}ms）")
    return results


def list_voices():
    """列出可用中文语音"""
    loop = asyncio.new_event_loop()
    try:
        voices = loop.run_until_complete(edge_tts.list_voices())
    finally:
        loop.close()
    return [v for v in voices if v["Locale"].startswith("zh-")]
