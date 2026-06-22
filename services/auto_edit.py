"""自动剪辑编排 — 解析分段 + TTS + capcut-mate 拼装"""
import os
import re
import json
import time
import shutil

import requests
import openpyxl

from config import CAPCUT_MATE_URL, EDIT_ASSETS_DIR, TTS_DEFAULT_VOICE
from services.tts_edge import generate_all_segments
from db import update_task
from task_queue import _jobs

FIELDS = ["钩子", "痛点", "功效", "买点", "促单"]


def parse_segments_from_text(segment_text):
    """解析分段字符串 → [{"环节":"钩子","内容":"..."}, ...]
    格式: '钩子：xxx｜痛点：xxx｜功效：xxx'
    """
    segments = []
    for part in str(segment_text or "").split("｜"):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"(钩子|痛点|功效|买点|促单)[：:](.+)", part)
        if m:
            segments.append({"环节": m.group(1), "内容": m.group(2).strip()})
    return segments


def list_scripts_from_excel(path):
    """列出 Excel 中所有脚本行"""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    header = [str(c or "").strip() for c in next(rows_iter)]
    idx = {h: i for i, h in enumerate(header)}
    scripts = []
    for i, row in enumerate(rows_iter):
        def cell(name):
            j = idx.get(name)
            return str(row[j] or "") if j is not None and j < len(row) else ""
        scripts.append({
            "index": i,
            "序号": cell("序号") or str(i + 1),
            "结构序列": cell("结构序列"),
            "脚本": cell("脚本")[:200],
            "字数": cell("字数"),
            "分段": cell("分段"),
        })
    wb.close()
    return scripts


def _capcut_post(endpoint, payload, base_url=None):
    base = base_url or CAPCUT_MATE_URL
    url = f"{base}/openapi/capcut-mate/v1/{endpoint}"
    r = requests.post(url, json=payload, timeout=60)
    r.raise_for_status()
    return r.json()


def _serve_url(local_path):
    """将本地路径转为 capcut-mate 可访问的 URL。
    同机部署时直接用 file:// 协议；如需跨机改用 HTTP。"""
    return "file://" + os.path.abspath(local_path)


def run_auto_edit(job_id, config):
    """后台执行自动剪辑任务。

    config = {
        "segments": [{"环节":"钩子","内容":"...","asset_path":"/path/to.mp4"}, ...],
        "voice": "zh-CN-XiaoxiaoNeural",
        "canvas": {"width": 1080, "height": 1920},
    }
    """
    job = _jobs[job_id]
    q = job["queue"]

    def log(msg, level="info"):
        q.put({"type": "log", "level": level, "msg": msg})

    def fail(msg):
        log(msg, "error")
        job["status"] = "error"
        update_task(job_id, status="error", error=msg)
        q.put({"type": "done"})

    try:
        segments = config["segments"]
        voice = config.get("voice", TTS_DEFAULT_VOICE)
        canvas = config.get("canvas", {"width": 1080, "height": 1920})
        capcut_url = config.get("capcut_url") or CAPCUT_MATE_URL

        if not segments:
            fail("没有可用的分段"); return

        missing = [s for s in segments if not s.get("asset_path") or not os.path.exists(s["asset_path"])]
        if missing:
            names = ", ".join(s["环节"] for s in missing[:3])
            fail(f"以下环节缺少素材: {names}"); return

        total_steps = len(segments) + 2  # TTS + create draft + per-segment
        done_steps = 0

        # ── 1. TTS ──
        log("生成 TTS 音频...")
        tts_dir = os.path.join(EDIT_ASSETS_DIR, job_id, "tts")
        tts_results = generate_all_segments(
            segments, tts_dir, voice,
            log_fn=lambda msg: log(msg),
        )
        if len(tts_results) != len(segments):
            fail(f"TTS 生成不完整: 期望 {len(segments)} 段，实际 {len(tts_results)} 段"); return
        done_steps += 1
        q.put({"type": "progress", "current": done_steps, "total": total_steps})

        # ── 2. 创建剪映草稿 ──
        log("创建剪映草稿...")
        try:
            draft_resp = _capcut_post("create_draft", {
                "width": canvas["width"],
                "height": canvas["height"],
            }, base_url=capcut_url)
        except Exception as e:
            fail(f"连接 capcut-mate 失败（{capcut_url}）: {e}"); return

        draft_url = draft_resp.get("draft_url") or draft_resp.get("data", {}).get("draft_url", "")
        if not draft_url:
            fail(f"创建草稿失败: {json.dumps(draft_resp, ensure_ascii=False)}"); return
        log("草稿已创建")
        done_steps += 1
        q.put({"type": "progress", "current": done_steps, "total": total_steps})

        # ── 3. 逐段添加素材 ──
        timeline_us = 0
        for i, (seg, tts) in enumerate(zip(segments, tts_results)):
            dur_us = tts["duration_ms"] * 1000

            # 视频轨
            asset_url = _serve_url(seg["asset_path"])
            _capcut_post("add_videos", {
                "draft_url": draft_url,
                "video_infos": json.dumps([{
                    "video_url": asset_url,
                    "start": timeline_us,
                    "end": timeline_us + dur_us,
                }]),
            }, base_url=capcut_url)

            # 音频轨
            audio_url = _serve_url(tts["path"])
            _capcut_post("add_audios", {
                "draft_url": draft_url,
                "audio_infos": json.dumps([{
                    "audio_url": audio_url,
                    "start": timeline_us,
                    "end": timeline_us + dur_us,
                }]),
            }, base_url=capcut_url)

            # 字幕轨
            _capcut_post("add_text", {
                "draft_url": draft_url,
                "text": tts["text"],
                "start": timeline_us,
                "end": timeline_us + dur_us,
            }, base_url=capcut_url)

            timeline_us += dur_us
            done_steps += 1
            log(f"[{i+1}/{len(segments)}] {seg['环节']} 已添加（{tts['duration_ms']}ms）")
            q.put({"type": "progress", "current": done_steps, "total": total_steps})

        # ── 4. 保存草稿 ──
        log("保存草稿...")
        save_resp = _capcut_post("save_draft", {"draft_url": draft_url}, base_url=capcut_url)
        draft_path = (
            save_resp.get("draft_path")
            or save_resp.get("data", {}).get("draft_path", "")
        )

        total_ms = timeline_us // 1000
        log(f"✓ 草稿生成完成，总时长 {total_ms // 1000}s", "success")

        job["draft_path"] = draft_path
        job["draft_url"] = draft_url
        job["total_duration_ms"] = total_ms
        job["status"] = "done"
        update_task(job_id, status="done", out_path=draft_path,
                    total=len(segments), done=len(segments))
        q.put({"type": "done"})

    except Exception as e:
        fail(f"任务出错: {e}")
