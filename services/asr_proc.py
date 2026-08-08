import os
import re
import sys
import time
import random
import shutil
import uuid
import urllib.request
import urllib.parse

import requests as _req

from config import BASE_DIR, DEEPSEEK_KEY, DEEPSEEK_MODEL, DEEPSEEK_PROXIES, VISUAL_REVIEW_KEEP_MEDIA
from db import update_task
from services.video import download_douyin

sys.path.insert(0, os.path.join(BASE_DIR, "AsrTools"))


def punct_simple(segments):
    parts = []
    segs = list(segments)
    for i, seg in enumerate(segs):
        text = seg.text.strip()
        if not text:
            continue
        if text[-1] in "，。！？,.!?":
            parts.append(text)
        elif i == len(segs) - 1:
            parts.append(text + "。")
        else:
            parts.append(text + "，")
    return "".join(parts)


def punct_ai(text):
    if not DEEPSEEK_KEY:
        return text
    resp = _req.post(
        "https://api.deepseek.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
        json={
            "model": DEEPSEEK_MODEL,
            "max_tokens": 10000,
            "messages": [
                {"role": "system", "content": "你是文案标点助手。给用户的语音识别文本加上中文标点符号，保持原文内容不变，不要添加或删除任何词语，直接输出加好标点的文本。"},
                {"role": "user", "content": text}
            ]
        },
        proxies=DEEPSEEK_PROXIES,
        timeout=30
    )
    return resp.json()["choices"][0]["message"]["content"].strip()


def process_one(item, idx, total, job, out_dir, punct_mode):
    from bk_asr import JianYingASR
    q = job["queue"]

    def log(msg, level="info"):
        q.put({"type": "log", "level": level, "msg": f"[{idx}/{total}] {msg}"})

    while job.get("paused") and not job.get("stop"):
        time.sleep(0.5)
    if job.get("stop"):
        return

    source_type = item.get("source_type", "direct")
    covers_dir = os.path.join(out_dir, "covers")
    os.makedirs(covers_dir, exist_ok=True)

    mp4_path = None
    if source_type == "douyin":
        url = item["url"]
        m = re.search(r"/video/(\d+)", url)
        aid = m.group(1) if m else f"row{idx}"
        safe_name = aid
        mp3_path = os.path.join(out_dir, aid + ".mp3")
        cover_path = os.path.join(covers_dir, aid + ".jpg")
        log((item.get("title") or url)[:45])
        t0 = time.time()
        mp4_path = download_douyin(url, out_dir, item.get("f2cfg"))
        if mp4_path:
            log(f"下载完成 {os.path.getsize(mp4_path)/1024/1024:.1f}MB  {time.time()-t0:.1f}s")
        else:
            log("抖音下载失败（cookie 可能过期或被风控）", "error")
    elif source_type == "local":
        mp4_path = item.get("local_path")
        raw_name = item.get("title") or os.path.basename(mp4_path or "") or f"video_{idx}.mp4"
        base_name = re.sub(r'[\\/:*?"<>|]', "_", raw_name)
        safe_name = os.path.splitext(base_name)[0]
        mp3_path = os.path.join(out_dir, safe_name + ".mp3")
        cover_path = os.path.join(covers_dir, safe_name + ".jpg")
        log(raw_name[:55])
        if not mp4_path or not os.path.exists(mp4_path):
            log("本地视频不存在或已被移动", "error")
            return
    elif source_type == "ygj":
        c_url = item["c_url"]
        video_id = item.get("video_id") or f"row{idx}"
        raw_name = item.get("title") or urllib.parse.unquote(c_url.split("/")[-1]) or f"{video_id}.mp4"
        if not os.path.splitext(raw_name)[1]:
            raw_name += ".mp4"
        base_name = re.sub(r'[\\/:*?"<>|]', "_", raw_name)
        safe_name = f"ygj_{video_id}_{base_name}"
        mp4_path = os.path.join(out_dir, safe_name)
        mp3_path = os.path.splitext(mp4_path)[0] + ".mp3"
        cover_path = os.path.join(covers_dir, os.path.splitext(safe_name)[0] + ".jpg")
        log((item.get("title") or c_url)[:55])
        if not os.path.exists(mp4_path):
            parsed = urllib.parse.urlparse(c_url)
            enc_url = parsed._replace(path=urllib.parse.quote(parsed.path, safe="/")).geturl()
            t0 = time.time()
            try:
                urllib.request.urlretrieve(enc_url, mp4_path)
                log(f"下载完成 {os.path.getsize(mp4_path)/1024/1024:.1f}MB  {time.time()-t0:.1f}s")
            except Exception as e:
                log(f"下载失败: {e}", "error")
                return
    else:
        c_url     = item["c_url"]
        raw_name  = urllib.parse.unquote(c_url.split("/")[-1])
        base_name = re.sub(r'[\\/:*?"<>|]', "_", raw_name)
        safe_name = f"{item['r_idx']}_{base_name}"
        mp4_path  = os.path.join(out_dir, safe_name)
        mp3_path  = os.path.splitext(mp4_path)[0] + ".mp3"
        cover_path = os.path.join(covers_dir, os.path.splitext(safe_name)[0] + ".jpg")
        log(base_name[:55])
        if not os.path.exists(mp4_path):
            parsed  = urllib.parse.urlparse(c_url)
            enc_url = parsed._replace(path=urllib.parse.quote(parsed.path, safe="/")).geturl()
            t0 = time.time()
            try:
                urllib.request.urlretrieve(enc_url, mp4_path)
                log(f"下载完成 {os.path.getsize(mp4_path)/1024/1024:.1f}MB  {time.time()-t0:.1f}s")
            except Exception as e:
                log(f"下载失败: {e}", "error")
                return

    transcript = ""
    asr_segments = []
    if mp4_path and os.path.exists(mp4_path):
        if not os.path.exists(mp3_path):
            os.system(f'ffmpeg -i "{mp4_path}" -vn -ar 16000 -ac 1 -ab 128k "{mp3_path}" -y -loglevel quiet')
        if not os.path.exists(mp3_path):
            log("ffmpeg 转换失败，请确认 ffmpeg 已安装并在 PATH 中", "error")
            return
        if not os.path.exists(cover_path):
            os.system(f'ffmpeg -i "{mp4_path}" -frames:v 1 -q:v 3 -vf scale=360:-1 "{cover_path}" -y -loglevel quiet')
        t0 = time.time()
        try:
            asr = JianYingASR(mp3_path)
            asr.tdid = str(random.randint(1000000000000000, 9999999999999999))
            asr_result = asr.run()
            asr_segments = [
                {
                    "text": str(seg.text or "").strip(),
                    "start_ms": int(float(seg.start_time)),
                    "end_ms": int(float(seg.end_time)),
                }
                for seg in asr_result
                if str(seg.text or "").strip()
            ]
            if punct_mode == "simple":
                transcript = punct_simple(asr_result)
                log(f"完成 {len(transcript)} 字（简单标点）{time.time()-t0:.1f}s")
            elif punct_mode == "ai":
                transcript = "".join(seg.text for seg in asr_result)
                log("识别完成，AI 加标点...")
                transcript = punct_ai(transcript)
                log(f"完成 {len(transcript)} 字  {time.time()-t0:.1f}s")
            else:
                transcript = "".join(seg.text for seg in asr_result)
                log(f"完成 {len(transcript)} 字  {time.time()-t0:.1f}s")
        except Exception as e:
            log(f"识别失败: {e}", "error")
            transcript = ""

    media_id = ""
    media_relpath = ""
    if VISUAL_REVIEW_KEEP_MEDIA and mp4_path and os.path.exists(mp4_path) and asr_segments:
        media_id = uuid.uuid4().hex
        extension = os.path.splitext(mp4_path)[1].lower()
        if extension not in {".mp4", ".mov", ".webm", ".m4v"}:
            extension = ".mp4"
        media_relpath = os.path.join("review_media", media_id + extension)
        retained_path = os.path.join(out_dir, media_relpath)
        os.makedirs(os.path.dirname(retained_path), exist_ok=True)
        shutil.move(mp4_path, retained_path)
        mp4_path = None

    has_cover = os.path.exists(cover_path)
    cover_url = ("/cover?path=" + urllib.parse.quote(cover_path)) if has_cover else ""
    if source_type == "douyin":
        row = {
            **(item.get("metadata") or {}),
            "素材ID":   media_id,
            "品牌":     item.get("brand", ""),
            "产品":     item.get("product", ""),
            "标题":     item.get("title", ""),
            "抖音链接": item["url"],
            "关键词":   item.get("keyword", ""),
            "文案":     transcript,
            "封面":     cover_path if has_cover else "",
            "cover_url": cover_url,
        }
    elif source_type == "local":
        row = {
            "素材ID":   media_id,
            "品牌":     "",
            "产品":     "",
            "标题":     item.get("title", ""),
            "抖音链接": "",
            "关键词":   "",
            "文案":     transcript,
            "封面":     cover_path if has_cover else "",
            "cover_url": cover_url,
        }
    elif source_type == "ygj":
        row = {
            "素材ID":   media_id,
            "标题":     item.get("title", ""),
            "抖音链接": item.get("detail_url", ""),
            "三级类目": item.get("type_name", ""),
            "二级类目": item.get("category", ""),
            "时长":     item.get("duration", ""),
            "文案":     transcript,
            "封面":     cover_path if has_cover else "",
            "cover_url": cover_url,
        }
    else:
        cells = item["cells"]
        row = {
            "素材ID":   media_id,
            "曝光":     cells.get("D", ""),
            "时间":     cells.get("E", ""),
            "三级类目": cells.get("F", ""),
            "二级类目": cells.get("G", ""),
            "一级类目": cells.get("H", ""),
            "抖音链接": item["b_url"],
            "文案":     transcript,
            "封面":     cover_path if has_cover else "",
            "cover_url": cover_url,
        }
    with job["lock"]:
        job["results"].append(row)
        if media_id:
            source_url = (
                item.get("url") if source_type == "douyin"
                else "" if source_type == "local"
                else item.get("detail_url") if source_type == "ygj"
                else item.get("b_url")
            ) or ""
            job.setdefault("media_records", []).append({
                "media_id": media_id,
                "row_order": idx,
                "source_type": source_type,
                "source_url": source_url,
                "title": row.get("标题") or source_url or f"视频 {idx}",
                "media_relpath": media_relpath.replace("\\", "/"),
                "transcript": transcript,
                "asr_segments": asr_segments,
            })
        done = len(job["results"])
    update_task(job.get("id", ""), done=done)
    q.put({"type": "result", "row": row, "current": done})

    for f in (mp4_path, mp3_path):
        try:
            if f and os.path.exists(f):
                os.remove(f)
        except Exception:
            pass
