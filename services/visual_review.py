import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import openpyxl
import requests
from openpyxl.drawing.image import Image as SpreadsheetImage
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from config import (
    KIMI_API_KEY,
    KIMI_API_BASE,
    KIMI_VISION_MODEL,
    VISUAL_REVIEW_AUDIO_AI_THRESHOLD,
    VISUAL_REVIEW_AUDIO_COMMAND,
    VISUAL_REVIEW_AUDIO_REAL_THRESHOLD,
    VISUAL_REVIEW_WORKERS,
)
from db import db_conn, update_task
from services.excel_format import beautify_worksheet
from task_queue import _jobs


SOURCE_MANIFEST_NAME = "visual_review_sources.json"
REVIEW_DIR_NAME = "visual_review"
NON_AI_THRESHOLD = 0.80
AUTO_AI_THRESHOLD = 0.30
PROMPT_VERSION = 2
AI_DECISION_LABELS = {
    "clear_non_ai": "明确无 AI",
    "suspected_ai": "疑似 AI",
    "uncertain": "无法确认",
}
HUMAN_DECISION_LABELS = {
    "confirmed_ai": "确认有 AI",
    "confirmed_no_ai": "确认无 AI",
    "uncertain": "暂时待定",
}

_document_locks = {}
_document_locks_guard = threading.Lock()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _document_lock(path):
    real = os.path.realpath(path)
    with _document_locks_guard:
        return _document_locks.setdefault(real, threading.Lock())


def _write_json_atomic(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)


def write_source_manifest(out_dir, records):
    path = os.path.join(out_dir, SOURCE_MANIFEST_NAME)
    payload = {
        "version": 1,
        "created_at": _now(),
        "records": sorted(records, key=lambda item: item.get("row_order", 0)),
    }
    _write_json_atomic(path, payload)
    return path


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def list_ai_type_labels(include_disabled=False, selectable_only=False):
    clauses = []
    if not include_disabled:
        clauses.append("enabled=1")
    if selectable_only:
        clauses.append("selectable=1")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with db_conn() as connection:
        rows = connection.execute(
            "SELECT id,name,description,sort_order,enabled,selectable,system_key "
            f"FROM ai_review_labels{where} ORDER BY sort_order,id"
        ).fetchall()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"] or "",
            "sort_order": int(row["sort_order"] or 0),
            "enabled": bool(row["enabled"]),
            "selectable": bool(row["selectable"]),
            "system_key": row["system_key"] or "",
        }
        for row in rows
    ]


def _label_maps(include_disabled=True):
    labels = list_ai_type_labels(include_disabled=include_disabled)
    by_id = {item["id"]: item for item in labels}
    by_name = {item["name"].strip().lower(): item for item in labels}
    return labels, by_id, by_name


def _normalize_label_ids(value, selectable_only=True):
    raw_values = value or []
    if isinstance(raw_values, str):
        raw_values = re.split(r"[,，、｜|\n]", raw_values)
    if not isinstance(raw_values, (list, tuple)):
        raise ValueError("AI 类型格式无效")
    _labels, by_id, by_name = _label_maps(include_disabled=True)
    normalized = []
    for raw in raw_values:
        text = str(raw or "").strip()
        item = by_id.get(text) or by_name.get(text.lower())
        if not item or not item["enabled"] or (selectable_only and not item["selectable"]):
            continue
        if item["id"] not in normalized:
            normalized.append(item["id"])
    return normalized


def _label_names(label_ids):
    _labels, by_id, _by_name = _label_maps(include_disabled=True)
    return [by_id[label_id]["name"] for label_id in label_ids or [] if label_id in by_id]


def _audio_label():
    return next(
        (item for item in list_ai_type_labels(include_disabled=True) if item["system_key"] == "ai_audio"),
        None,
    )


def source_manifest_path(excel_path):
    return os.path.join(os.path.dirname(os.path.abspath(excel_path)), SOURCE_MANIFEST_NAME)


def resolve_job_file(job_dir, relative_path):
    root = os.path.realpath(job_dir)
    target = os.path.realpath(os.path.join(root, str(relative_path or "")))
    if target != root and not target.startswith(root + os.sep):
        raise ValueError("媒体路径越界")
    return target


def normalize_text(value):
    return "".join(char.lower() for char in str(value or "") if char.isalnum())


def parse_ordered_segments(value):
    text = str(value or "").strip()
    if not text:
        return []
    pattern = re.compile(
        r"(?:^|｜)(钩子|痛点|功效|买点|促单)：(.*?)(?=｜(?:钩子|痛点|功效|买点|促单)：|$)",
        re.S,
    )
    return [
        {"label": match.group(1), "text": match.group(2).strip()}
        for match in pattern.finditer(text)
        if match.group(2).strip()
    ]


def map_segments_to_timeline(ordered_segments, timeline):
    clean_timeline = []
    flat_chars = []
    char_segment_indexes = []
    for raw in timeline or []:
        text = str(raw.get("text") or "").strip()
        normalized = normalize_text(text)
        if not normalized:
            continue
        try:
            start_ms = max(0, int(float(raw.get("start_ms", 0))))
            end_ms = max(start_ms + 1, int(float(raw.get("end_ms", start_ms + 1))))
        except (TypeError, ValueError):
            continue
        clean_timeline.append({"text": text, "start_ms": start_ms, "end_ms": end_ms})
        index = len(clean_timeline) - 1
        flat_chars.extend(normalized)
        char_segment_indexes.extend([index] * len(normalized))

    flat = "".join(flat_chars)
    cursor = 0
    mapped = []
    for index, segment in enumerate(ordered_segments):
        needle = normalize_text(segment.get("text"))
        position = flat.find(needle, cursor) if needle else -1
        if position < 0 and needle:
            position = flat.find(needle)
        if position < 0 or not char_segment_indexes:
            mapped.append({
                **segment,
                "segment_order": index,
                "start_ms": 0,
                "end_ms": clean_timeline[-1]["end_ms"] if clean_timeline else 0,
                "mapping_status": "unmapped",
            })
            continue
        first = char_segment_indexes[position]
        last = char_segment_indexes[min(len(char_segment_indexes) - 1, position + len(needle) - 1)]
        cursor = position + len(needle)
        mapped.append({
            **segment,
            "segment_order": index,
            "start_ms": clean_timeline[first]["start_ms"],
            "end_ms": clean_timeline[last]["end_ms"],
            "mapping_status": "mapped",
        })
    return mapped


def _iter_structure_rows(path):
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for worksheet in workbook.worksheets:
            rows = worksheet.iter_rows(values_only=True)
            try:
                headers = [str(value or "").strip() for value in next(rows)]
            except StopIteration:
                continue
            if "文案" not in headers or "顺序拆解" not in headers:
                continue
            for row_order, row in enumerate(rows):
                values = {
                    headers[index]: (row[index] if index < len(row) else "")
                    for index in range(len(headers))
                }
                values["_sheet_name"] = worksheet.title
                values["_row_order"] = row_order
                yield values
    finally:
        workbook.close()


def prepare_review_segments(structure_path, manifest_path):
    manifest = load_json(manifest_path)
    records = manifest.get("records") or []
    by_id = {str(record.get("media_id")): record for record in records if record.get("media_id")}
    by_url = {
        str(record.get("source_url")): record
        for record in records
        if str(record.get("source_url") or "").strip()
    }
    by_text = {
        normalize_text(record.get("transcript")): record
        for record in records
        if normalize_text(record.get("transcript"))
    }
    prepared = []
    missing_media = 0
    unmapped = 0
    for row_index, row in enumerate(_iter_structure_rows(structure_path)):
        media_id = str(row.get("素材ID") or "").strip()
        source_url = str(row.get("抖音链接") or "").strip()
        record = by_id.get(media_id) or by_url.get(source_url) or by_text.get(normalize_text(row.get("文案")))
        if not record:
            missing_media += 1
            continue
        ordered = parse_ordered_segments(row.get("顺序拆解"))
        if not ordered:
            continue
        timed = map_segments_to_timeline(ordered, record.get("asr_segments") or [])
        for segment in timed:
            stable_key = "|".join([
                str(record.get("media_id") or ""),
                str(row_index),
                str(segment.get("segment_order", 0)),
                normalize_text(segment.get("text")),
            ])
            segment_id = hashlib.sha1(stable_key.encode("utf-8")).hexdigest()[:20]
            mapping_status = segment.get("mapping_status") or "unmapped"
            if mapping_status != "mapped":
                unmapped += 1
            prepared.append({
                "id": segment_id,
                "source_row": row_index,
                "sheet_name": row.get("_sheet_name", ""),
                "media_id": record.get("media_id", ""),
                "brand": row.get("品牌", ""),
                "product": row.get("产品", ""),
                "title": row.get("视频标题") or row.get("标题") or record.get("title") or source_url or f"视频 {row_index + 1}",
                "source_url": source_url or record.get("source_url", ""),
                "full_text": row.get("完整文案") or row.get("文案", ""),
                "ordered_structure": row.get("顺序拆解", ""),
                "media_relpath": record.get("media_relpath", ""),
                "label": segment.get("label", ""),
                "text": segment.get("text", ""),
                "start_ms": segment.get("start_ms", 0),
                "end_ms": segment.get("end_ms", 0),
                "mapping_status": mapping_status,
                "segment_order": segment.get("segment_order", 0),
            })
    return prepared, {"missing_media_rows": missing_media, "unmapped_segments": unmapped}


def contact_sheet_path(job_dir, segment):
    fingerprint = hashlib.sha1(
        f"{segment['media_id']}|{segment['start_ms']}|{segment['end_ms']}".encode("utf-8")
    ).hexdigest()[:16]
    relative = os.path.join(REVIEW_DIR_NAME, "contact_sheets", str(segment["media_id"]), fingerprint + ".jpg")
    return relative, resolve_job_file(job_dir, relative)


def generate_contact_sheet(video_path, start_ms, end_ms, output_path):
    if os.path.exists(output_path) and os.path.getsize(output_path) > 0:
        return output_path
    start = max(0.0, float(start_ms) / 1000.0)
    duration = max(0.35, (float(end_ms) - float(start_ms)) / 1000.0)
    frame_rate = 6.0 / duration
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", video_path,
        "-vf", f"fps={frame_rate:.8f},scale=240:-2,tile=3x2:padding=4:margin=4:color=black",
        "-frames:v", "1", "-q:v", "3", output_path,
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=90)
    if completed.returncode != 0 or not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        detail = (completed.stderr or "FFmpeg 未生成拼图").strip()[-500:]
        raise RuntimeError(detail)
    return output_path


def parse_kimi_result(content, labels=None):
    match = re.search(r"\{.*\}", str(content or ""), re.S)
    if not match:
        raise ValueError("Kimi 返回内容不是 JSON")
    data = json.loads(match.group())
    try:
        confidence = float(data.get("non_ai_confidence", data.get("confidence", 0)))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence > 1:
        confidence /= 100.0
    confidence = max(0.0, min(1.0, confidence))
    recognizable_value = data.get("frame_recognizable", data.get("recognizable", True))
    if isinstance(recognizable_value, str):
        recognizable = recognizable_value.strip().lower() not in {"0", "false", "no", "无法识别", "不可用"}
    else:
        recognizable = bool(recognizable_value)
    quality = "sufficient" if recognizable else "insufficient"
    evidence = data.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence]
    evidence = [str(item).strip() for item in evidence if str(item).strip()][:3]

    labels = labels or []
    by_name = {str(item.get("name") or "").strip().lower(): item for item in labels}
    suggested_name = str(data.get("suggested_ai_type") or "").strip()
    alternate_name = str(data.get("alternate_ai_type") or "").strip()
    suggested = by_name.get(suggested_name.lower())
    alternate = by_name.get(alternate_name.lower())
    try:
        type_confidence = float(data.get("type_confidence", 0))
    except (TypeError, ValueError):
        type_confidence = 0.0
    if type_confidence > 1:
        type_confidence /= 100.0
    type_confidence = max(0.0, min(1.0, type_confidence))

    if not recognizable:
        decision = "uncertain"
        review_status = "unrecognized"
    elif confidence >= NON_AI_THRESHOLD:
        decision = "clear_non_ai"
        review_status = "auto_passed"
    elif confidence < AUTO_AI_THRESHOLD:
        decision = "suspected_ai"
        review_status = "auto_ai"
    else:
        decision = "uncertain"
        review_status = "needs_review"
    return {
        "ai_decision": decision,
        "non_ai_confidence": round(confidence, 4),
        "frame_quality": quality,
        "evidence": evidence,
        "ai_reason": str(data.get("reason") or "").strip(),
        "review_status": review_status,
        "suggested_type_id": suggested["id"] if suggested else "",
        "alternate_type_id": alternate["id"] if alternate else "",
        "type_confidence": round(type_confidence, 4),
        "type_reason": str(data.get("type_reason") or "").strip(),
    }


def call_kimi(contact_sheet, segment, labels=None):
    if not KIMI_API_KEY:
        raise RuntimeError("服务器未配置 KIMI_API_KEY 或 MOONSHOT_API_KEY")
    labels = labels or list_ai_type_labels(selectable_only=True)
    with open(contact_sheet, "rb") as handle:
        image_url = "data:image/jpeg;base64," + base64.b64encode(handle.read()).decode("ascii")
    label_lines = "\n".join(
        f"- {item['name']}：{item['description'] or '按标签名称判断'}"
        for item in labels
    )
    system_prompt = """你是短视频 AI 素材审核员。画面是一段视频按时间顺序抽取的 6 帧拼图。
你的任务是判断这些画面是否包含 AI 生成素材。不要把普通美颜、滤镜、压缩噪点、字幕或常规剪辑误判为 AI。
无法清楚看到主体、画面严重模糊或证据不足时，frame_recognizable 必须为 false。
non_ai_confidence 表示“这些画面明确没有使用 AI 生成素材”的置信度，0 表示强烈疑似 AI，1 表示明确真人实拍。
AI 类型只能从用户提供的业务标签中选择；不确定时留空，禁止创造新标签。类型建议仅供人工参考。
严格输出 JSON：
{"frame_recognizable":true,"non_ai_confidence":0到1,"suggested_ai_type":"标签原名或空字符串","alternate_ai_type":"标签原名或空字符串","type_confidence":0到1,"type_reason":"类型建议依据","evidence":["最多3条可见证据"],"reason":"AI画面判断依据"}。"""
    user_text = (
        f"可选 AI 类型：\n{label_lines or '- 暂无可选标签'}\n\n"
        f"文案结构：{segment.get('label') or '未分类'}\n"
        f"对应文案：{str(segment.get('text') or '')[:800]}\n"
        f"整条结构：{str(segment.get('ordered_structure') or '')[:1200]}\n"
        "请只根据画面证据完成审核。"
    )
    payload = {
        "model": KIMI_VISION_MODEL,
        "max_tokens": 512,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": image_url}},
                {"type": "text", "text": user_text},
            ]},
        ],
    }
    endpoint = KIMI_API_BASE.rstrip("/") + "/chat/completions"
    last_error = ""
    for attempt in range(3):
        try:
            response = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {KIMI_API_KEY}", "Content-Type": "application/json"},
                json=payload,
                timeout=(10, 90),
            )
            if response.status_code == 200:
                content = response.json()["choices"][0]["message"]["content"]
                return parse_kimi_result(content, labels)
            last_error = f"HTTP {response.status_code}"
            if response.status_code not in {429, 500, 502, 503, 504}:
                break
        except Exception as error:
            last_error = str(error)
        if attempt < 2:
            time.sleep(2 ** attempt)
    raise RuntimeError(last_error or "Kimi 请求失败")


def _classify_segment(job_dir, segment):
    result = dict(segment)
    result.update({
        "human_decision": "",
        "human_types": [],
        "human_note": "",
        "reviewed_by": "",
        "reviewed_at": "",
    })
    if segment.get("mapping_status") != "mapped":
        result.update({
            "ai_decision": "uncertain",
            "non_ai_confidence": 0,
            "frame_quality": "insufficient",
            "evidence": [],
            "ai_reason": "结构化文案未能准确映射到 ASR 时间戳，请人工查看完整视频",
            "review_status": "unrecognized",
            "review_error": "时间戳映射失败",
            "contact_sheet_relpath": "",
            "suggested_type_id": "", "alternate_type_id": "", "type_confidence": 0,
            "type_reason": "",
        })
        return result
    video_path = resolve_job_file(job_dir, segment.get("media_relpath"))
    if not os.path.isfile(video_path):
        raise FileNotFoundError("原视频不存在")
    relative_sheet, sheet_path = contact_sheet_path(job_dir, segment)
    generate_contact_sheet(video_path, segment["start_ms"], segment["end_ms"], sheet_path)
    cache_path = sheet_path + ".kimi.json"
    cached = None
    if os.path.exists(cache_path):
        try:
            candidate = load_json(cache_path)
            if candidate.get("model") == KIMI_VISION_MODEL and candidate.get("prompt_version") == PROMPT_VERSION:
                cached = candidate.get("result")
        except Exception:
            cached = None
    try:
        classification = cached or call_kimi(sheet_path, segment)
    except Exception as error:
        result.update({
            "ai_decision": "uncertain",
            "non_ai_confidence": 0,
            "frame_quality": "insufficient",
            "evidence": [],
            "ai_reason": "Kimi 审核失败，未计入 AI 或无 AI",
            "review_status": "unrecognized",
            "review_error": str(error),
            "contact_sheet_relpath": relative_sheet,
            "from_cache": False,
            "suggested_type_id": "", "alternate_type_id": "", "type_confidence": 0,
            "type_reason": "",
        })
        return result
    if not cached:
        _write_json_atomic(cache_path, {
            "model": KIMI_VISION_MODEL,
            "prompt_version": PROMPT_VERSION,
            "created_at": _now(),
            "result": classification,
        })
    result.update(classification)
    result["contact_sheet_relpath"] = relative_sheet
    result["from_cache"] = bool(cached)
    return result


def _audio_sample_ranges(segments, limit=3):
    candidates = sorted(
        (
            {
                "start_ms": max(0, int(item.get("start_ms") or 0)),
                "end_ms": max(0, int(item.get("end_ms") or 0)),
            }
            for item in segments
            if item.get("mapping_status") == "mapped"
        ),
        key=lambda item: item["start_ms"],
    )
    candidates = [item for item in candidates if item["end_ms"] - item["start_ms"] >= 1000]
    if len(candidates) <= limit:
        selected = candidates
    else:
        indexes = [round(index * (len(candidates) - 1) / (limit - 1)) for index in range(limit)]
        selected = [candidates[index] for index in indexes]
    return [
        {
            "start_ms": item["start_ms"],
            "end_ms": min(item["end_ms"], item["start_ms"] + 8000),
        }
        for item in selected
    ]


def _extract_audio_sample(video_path, sample, output_path):
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    duration = max(1.0, (sample["end_ms"] - sample["start_ms"]) / 1000.0)
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{sample['start_ms'] / 1000.0:.3f}", "-t", f"{duration:.3f}",
        "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        output_path,
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if completed.returncode != 0 or not os.path.isfile(output_path):
        raise RuntimeError((completed.stderr or "音频样本提取失败").strip()[-500:])


def _run_audio_detector(audio_path):
    if not VISUAL_REVIEW_AUDIO_COMMAND:
        raise RuntimeError("本地 AI 音频检测模型未配置")
    parts = shlex.split(VISUAL_REVIEW_AUDIO_COMMAND)
    if not parts:
        raise RuntimeError("本地 AI 音频检测命令为空")
    if any("{audio}" in part for part in parts):
        command = [part.replace("{audio}", audio_path) for part in parts]
    else:
        command = [*parts, audio_path]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "音频检测失败").strip()[-500:])
    output = (completed.stdout or "").strip()
    try:
        parsed = json.loads(output)
        score = float(parsed.get("ai_probability", parsed.get("score")))
    except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
        try:
            score = float(output)
        except ValueError as error:
            raise RuntimeError("音频检测器必须输出 ai_probability JSON 或 0-1 数值") from error
    if score > 1:
        score /= 100.0
    return max(0.0, min(1.0, score))


def build_audio_reviews(job_dir, segments):
    grouped = {}
    for segment in segments:
        media_id = str(segment.get("media_id") or "").strip()
        if media_id:
            grouped.setdefault(media_id, []).append(segment)
    reviews = []
    for media_id, media_segments in grouped.items():
        first = media_segments[0]
        samples = _audio_sample_ranges(media_segments)
        review = {
            "media_id": media_id,
            "title": first.get("title", ""),
            "media_relpath": first.get("media_relpath", ""),
            "samples": samples,
            "status": "not_configured" if not VISUAL_REVIEW_AUDIO_COMMAND else "unrecognized",
            "ai_probability": None,
            "sample_scores": [],
            "reason": "本地 AI 音频检测模型未配置" if not VISUAL_REVIEW_AUDIO_COMMAND else "没有足够的有效人声",
            "human_decision": "",
            "human_note": "",
            "reviewed_by": "",
            "reviewed_at": "",
        }
        if not VISUAL_REVIEW_AUDIO_COMMAND or not samples:
            reviews.append(review)
            continue
        try:
            video_path = resolve_job_file(job_dir, first.get("media_relpath"))
            scores = []
            for index, sample in enumerate(samples, start=1):
                relative_path = os.path.join(REVIEW_DIR_NAME, "audio_samples", media_id, f"sample-{index}.wav")
                audio_path = resolve_job_file(job_dir, relative_path)
                _extract_audio_sample(video_path, sample, audio_path)
                scores.append(_run_audio_detector(audio_path))
            probability = max(scores)
            if probability >= VISUAL_REVIEW_AUDIO_AI_THRESHOLD:
                status = "suspected_ai"
                reason = "本地模型检测到疑似 AI 配音，需人工试听确认"
            elif scores and all(score <= VISUAL_REVIEW_AUDIO_REAL_THRESHOLD for score in scores):
                status = "auto_passed"
                reason = "抽样人声均倾向真人音频"
            else:
                status = "uncertain"
                reason = "不同音频样本结果不一致，需人工试听确认"
            review.update({
                "status": status,
                "ai_probability": round(probability, 4),
                "sample_scores": [round(score, 4) for score in scores],
                "reason": reason,
            })
        except Exception as error:
            review.update({"status": "unrecognized", "reason": str(error)[:500]})
        reviews.append(review)
    return reviews


def _audio_review_summary(document):
    reviews = document.get("audio_reviews") or []
    return {
        "total": len(reviews),
        "auto_passed": sum(item.get("status") == "auto_passed" for item in reviews),
        "needs_review": sum(
            item.get("status") in {"suspected_ai", "uncertain"}
            and item.get("human_decision") not in {"confirmed_ai", "confirmed_no_ai"}
            for item in reviews
        ),
        "confirmed_ai": sum(item.get("human_decision") == "confirmed_ai" for item in reviews),
        "unrecognized": sum(item.get("status") in {"unrecognized", "not_configured"} for item in reviews),
    }


def summarize_review_document(document):
    segments = document.get("segments") or []
    auto_passed = sum(item.get("review_status") == "auto_passed" for item in segments)
    auto_ai = sum(item.get("review_status") == "auto_ai" for item in segments)
    unrecognized = sum(item.get("review_status") == "unrecognized" for item in segments)
    needs_review = sum(item.get("review_status") == "needs_review" for item in segments)
    reviewed = sum(
        item.get("review_status") in {"needs_review", "auto_ai"}
        and item.get("human_decision") in {"confirmed_ai", "confirmed_no_ai"}
        for item in segments
    )
    pending_decision = sum(
        item.get("review_status") == "needs_review"
        and item.get("human_decision") not in {"confirmed_ai", "confirmed_no_ai"}
        for item in segments
    )
    pending_type = sum(
        item.get("review_status") == "auto_ai"
        and not (
            item.get("human_decision") == "confirmed_no_ai"
            or (
                item.get("human_decision") == "confirmed_ai"
                and bool(item.get("human_types"))
            )
        )
        for item in segments
    )
    return {
        "total": len(segments),
        "auto_passed": auto_passed,
        "auto_ai": auto_ai,
        "unrecognized": unrecognized,
        "needs_review": needs_review,
        "reviewed": reviewed,
        "pending_decision": pending_decision,
        "pending_type": pending_type,
        "pending": pending_decision + pending_type,
        "audio": _audio_review_summary(document),
    }


def pending_human_review_count(document):
    summary = summarize_review_document(document)
    return int(summary.get("pending") or 0) + int((summary.get("audio") or {}).get("needs_review") or 0)


def _unique_values(values):
    result = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _segment_final_types(segment):
    if segment.get("human_decision") == "confirmed_no_ai":
        return []
    if segment.get("human_decision") == "confirmed_ai":
        return _unique_values(_label_names(segment.get("human_types") or []))
    return []


def _segment_review_state(segment):
    human_decision = segment.get("human_decision")
    if human_decision:
        return HUMAN_DECISION_LABELS.get(human_decision, human_decision)
    if segment.get("review_status") == "auto_passed":
        return "自动判定无 AI"
    if segment.get("review_status") == "auto_ai":
        return "自动判定有 AI" if segment.get("human_types") else "自动有 AI·待选类型"
    if segment.get("review_status") == "unrecognized":
        return "无法识别"
    return "待人工审核"


def _aggregate_review_segments(segments):
    pending = sum(
        item.get("review_status") == "needs_review" and not item.get("human_decision")
        for item in segments
    )
    confirmed_ai = sum(
        item.get("human_decision") == "confirmed_ai" or item.get("review_status") == "auto_ai"
        for item in segments
    )
    suspected_ai = sum(
        not item.get("human_decision") and item.get("ai_decision") == "suspected_ai"
        for item in segments
    )
    uncertain = any(item.get("human_decision") == "uncertain" for item in segments)
    if pending:
        status = "待人工审核"
    elif confirmed_ai:
        status = "确认有 AI"
    elif uncertain:
        status = "人工待定"
    else:
        status = "无 AI"
    return {
        "画面审核状态": status,
        "疑似/确认 AI 片段数": f"疑似 {suspected_ai}｜确认 {confirmed_ai}",
        "AI类型": "、".join(_unique_values(
            value for item in segments for value in _segment_final_types(item)
        )),
        "审核人": "、".join(_unique_values(item.get("reviewed_by") for item in segments)),
        "审核时间": max(
            (str(item.get("reviewed_at") or "") for item in segments),
            default="",
        ),
    }


def _format_review_time(milliseconds):
    total_ms = max(0, int(float(milliseconds or 0)))
    minutes, remainder = divmod(total_ms, 60000)
    seconds, millis = divmod(remainder, 1000)
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def _segment_ai_result(segment):
    decision = segment.get("human_decision")
    if decision == "confirmed_ai":
        return "确认有 AI"
    if decision == "confirmed_no_ai":
        return "确认无 AI"
    if decision == "uncertain":
        return "人工待定"
    status = segment.get("review_status")
    return {
        "auto_ai": "自动判定有 AI",
        "auto_passed": "自动判定无 AI",
        "unrecognized": "无法识别",
        "needs_review": "待人工确认",
    }.get(status, "待处理")


def _audio_review_state(review):
    if not review:
        return "无音频审核数据"
    human = review.get("human_decision")
    if human == "confirmed_ai":
        return "确认 AI 音频"
    if human == "confirmed_no_ai":
        return "确认真人音频"
    if human == "uncertain":
        return "暂时待定"
    return {
        "auto_passed": "自动通过",
        "suspected_ai": "疑似 AI 音频",
        "uncertain": "无法确认",
        "unrecognized": "无法识别",
        "not_configured": "本地模型未配置",
    }.get(review.get("status"), "待处理")


def _material_final_types(segments, audio_review):
    names = _unique_values(
        name for segment in segments for name in _segment_final_types(segment)
    )
    audio_label = _audio_label()
    if (
        audio_review
        and audio_review.get("human_decision") == "confirmed_ai"
        and audio_label
        and audio_label["enabled"]
        and audio_label["name"] not in names
    ):
        names.append(audio_label["name"])
    return names


def export_review_workbook(structure_path, review_path, job_dir):
    document = load_json(review_path)
    segments = document.get("segments") or []
    if not segments:
        raise ValueError("没有可导出的画面审核结果")
    workbook = openpyxl.load_workbook(structure_path)
    segments_by_source_row = {}
    for segment in segments:
        segments_by_source_row.setdefault(int(segment.get("source_row") or 0), []).append(segment)
    audio_by_media = {
        str(item.get("media_id") or ""): item
        for item in document.get("audio_reviews") or []
    }
    source_rows = list(_iter_structure_rows(structure_path))
    old_structure_sheets = []
    for worksheet in workbook.worksheets:
        headers = [str(cell.value or "").strip() for cell in worksheet[1]]
        if "文案" in headers and "顺序拆解" in headers:
            old_structure_sheets.append(worksheet)

    main = workbook.create_sheet("文案_合并", 0)
    headers = [
        "品牌", "产品", "视频标题", "抖音链接", "完整文案", "结构", "对应文案",
        "语音时间段", "六帧画面", "片段是否 AI", "AI类型", "审核状态",
        "AI音频判断", "AI类型（整条素材汇总）",
    ]
    main.append(headers)
    material_rows = []
    for source_index, source in enumerate(source_rows):
        row_segments = sorted(
            segments_by_source_row.get(source_index) or [],
            key=lambda item: int(item.get("segment_order") or 0),
        )
        media_id = str((row_segments[0].get("media_id") if row_segments else source.get("素材ID")) or "")
        audio_review = audio_by_media.get(media_id)
        final_types = _material_final_types(row_segments, audio_review)
        start_row = main.max_row + 1
        if not row_segments:
            main.append([
                source.get("品牌", ""), source.get("产品", ""),
                source.get("视频标题") or source.get("标题", ""), source.get("抖音链接", ""),
                source.get("完整文案") or source.get("文案", ""), "未生成结构画面", "", "", "",
                "无法识别", "", "无审核数据", _audio_review_state(audio_review), "",
            ])
        else:
            for segment in row_segments:
                main.append([
                    source.get("品牌", segment.get("brand", "")),
                    source.get("产品", segment.get("product", "")),
                    source.get("视频标题") or source.get("标题") or segment.get("title", ""),
                    source.get("抖音链接") or segment.get("source_url", ""),
                    source.get("完整文案") or source.get("文案") or segment.get("full_text", ""),
                    segment.get("label", ""), segment.get("text", ""),
                    f"{_format_review_time(segment.get('start_ms'))}–{_format_review_time(segment.get('end_ms'))}",
                    "", _segment_ai_result(segment), "、".join(_segment_final_types(segment)),
                    _segment_review_state(segment), _audio_review_state(audio_review), "、".join(final_types),
                ])
                row_number = main.max_row
                relative_image = segment.get("contact_sheet_relpath")
                if relative_image:
                    try:
                        image_path = resolve_job_file(job_dir, relative_image)
                        if os.path.isfile(image_path):
                            image = SpreadsheetImage(image_path)
                            scale = min(300 / image.width, 150 / image.height, 1)
                            image.width = int(image.width * scale)
                            image.height = int(image.height * scale)
                            image.anchor = main.cell(row_number, 9).coordinate
                            main.add_image(image)
                    except Exception:
                        main.cell(row_number, 9, "拼图文件不可用")
        end_row = main.max_row
        material_rows.append((start_row, end_row, row_segments, audio_review, final_types))

    beautify_worksheet(main, header_centered=True)
    main.freeze_panes = "F2"
    main.auto_filter.ref = main.dimensions
    widths = {1: 14, 2: 16, 3: 28, 4: 34, 5: 48, 6: 12, 7: 42, 8: 20, 9: 46, 10: 18, 11: 22, 12: 20, 13: 20, 14: 34}
    for column, width in widths.items():
        main.column_dimensions[openpyxl.utils.get_column_letter(column)].width = width
    for row_number in range(2, main.max_row + 1):
        main.row_dimensions[row_number].height = 118
        for column in (1, 2, 3, 4, 6, 8, 10, 11, 12, 13, 14):
            main.cell(row_number, column).alignment = Alignment(wrap_text=True, vertical="center")
    for start_row, end_row, _row_segments, _audio_review, _final_types in material_rows:
        if end_row > start_row:
            for column in (1, 2, 3, 4, 5, 13, 14):
                main.merge_cells(start_row=start_row, start_column=column, end_row=end_row, end_column=column)
                main.cell(start_row, column).alignment = Alignment(wrap_text=True, vertical="center")
    main.conditional_formatting.add(
        f"J2:J{main.max_row}",
        FormulaRule(formula=["ISNUMBER(SEARCH(\"有 AI\",J2))"], fill=PatternFill("solid", fgColor="FCE7E3")),
    )

    dictionary = workbook.create_sheet("_AI类型字典")
    selectable_labels = list_ai_type_labels(selectable_only=True)
    for item in selectable_labels:
        dictionary.append([item["name"]])
    dictionary.sheet_state = "veryHidden"
    if selectable_labels and main.max_row >= 2:
        validation = DataValidation(
            type="list",
            formula1=f"'_AI类型字典'!$A$1:$A${len(selectable_labels)}",
            allow_blank=True,
        )
        validation.promptTitle = "AI类型"
        validation.prompt = "请选择管理员维护的 AI 类型"
        main.add_data_validation(validation)
        validation.add(f"K2:K{main.max_row}")

    stats = workbook.create_sheet("AI类型统计", 1)
    total_materials = len(material_rows)
    confirmed_ai = 0
    pending = 0
    unrecognized = 0
    type_counts = {item["name"]: 0 for item in list_ai_type_labels(include_disabled=True)}
    confirmed_without_type = 0
    for _start, _end, row_segments, audio_review, final_types in material_rows:
        has_ai = any(
            item.get("human_decision") == "confirmed_ai" or item.get("review_status") == "auto_ai"
            for item in row_segments
        ) or bool(audio_review and audio_review.get("human_decision") == "confirmed_ai")
        has_pending = any(
            item.get("review_status") == "needs_review" and not item.get("human_decision")
            for item in row_segments
        ) or bool(audio_review and audio_review.get("status") in {"suspected_ai", "uncertain"} and not audio_review.get("human_decision"))
        has_unrecognized = bool(row_segments) and all(item.get("review_status") == "unrecognized" for item in row_segments)
        confirmed_ai += int(has_ai)
        pending += int(not has_ai and has_pending)
        unrecognized += int(not has_ai and not has_pending and has_unrecognized)
        if has_ai and not final_types:
            confirmed_without_type += 1
        for type_name in final_types:
            type_counts[type_name] = type_counts.get(type_name, 0) + 1
    stats.append(["指标", "数量", "占全部素材"])
    stats.append(["素材总数", total_materials, 1 if total_materials else 0])
    stats.append(["确认有 AI", confirmed_ai, confirmed_ai / total_materials if total_materials else 0])
    stats.append(["待人工/待确认", pending, pending / total_materials if total_materials else 0])
    stats.append(["无法识别", unrecognized, unrecognized / total_materials if total_materials else 0])
    stats.append(["确认有 AI 但未标类型", confirmed_without_type, confirmed_without_type / total_materials if total_materials else 0])
    stats.append([])
    stats.append(["AI类型", "素材数", "占全部素材", "占确认有 AI"])
    for type_name, count in sorted(type_counts.items(), key=lambda item: (-item[1], item[0])):
        stats.append([
            type_name, count, count / total_materials if total_materials else 0,
            count / confirmed_ai if confirmed_ai else 0,
        ])
    beautify_worksheet(stats, header_centered=True)
    stats.freeze_panes = "A2"
    for row in stats.iter_rows(min_row=2):
        for cell in row[2:]:
            cell.number_format = "0.0%"
    stats.column_dimensions["A"].width = 28
    stats.column_dimensions["B"].width = 12
    stats.column_dimensions["C"].width = 16
    stats.column_dimensions["D"].width = 18

    for worksheet in old_structure_sheets:
        workbook.remove(worksheet)
    main.title = "文案"

    base_name = os.path.splitext(os.path.basename(structure_path))[0]
    suffix = "-画面审核.xlsx" if base_name.endswith("-结构化") else "-结构化-画面审核.xlsx"
    output_path = os.path.join(os.path.dirname(os.path.abspath(structure_path)), base_name + suffix)
    temp_path = output_path + ".tmp.xlsx"
    lock = _document_lock(output_path)
    with lock:
        try:
            workbook.save(temp_path)
            os.replace(temp_path, output_path)
        finally:
            workbook.close()
            if os.path.exists(temp_path):
                os.remove(temp_path)
    return output_path


def run_visual_review(job_id, config):
    job = _jobs[job_id]
    queue = job["queue"]
    segments = config["segments"]
    job_dir = config["job_dir"]
    review_path = config["review_path"]
    document = load_json(review_path) if config.get("resume") and os.path.isfile(review_path) else {}
    current_ids = {str(segment.get("id") or "") for segment in segments}
    saved_by_id = {}
    for item in document.get("segments") or []:
        item_id = str(item.get("id") or "")
        if item_id and item_id in current_ids:
            saved_by_id[item_id] = item
    saved_results = list(saved_by_id.values())
    pending_segments = [segment for segment in segments if str(segment.get("id") or "") not in saved_by_id]
    document.update({
        "version": 2,
        "job_id": job_id,
        "structure_job_id": config["structure_job_id"],
        "owner": job["user"],
        "model": KIMI_VISION_MODEL,
        "non_ai_threshold": NON_AI_THRESHOLD,
        "auto_ai_threshold": AUTO_AI_THRESHOLD,
        "status": "running",
        "updated_at": _now(),
        "segments": saved_results,
        "audio_reviews": document.get("audio_reviews") or [],
    })
    document.setdefault("created_at", _now())
    document.pop("summary", None)
    job["results"] = list(saved_results)
    _write_json_atomic(review_path, document)
    completed = len(saved_results)
    remaining = len(pending_segments)
    update_task(job_id, status="running", total=len(segments), done=completed, out_path=review_path, error=None)
    queue.put({
        "type": "total", "total": len(segments), "done": completed,
        "estimated_cost_min": round(remaining * 0.016, 2),
        "estimated_cost_max": round(remaining * 0.029, 2),
    })
    queue.put({
        "type": "log", "level": "info",
        "msg": f"共 {len(segments)} 个语义段，已保留 {completed} 段，继续审核剩余 {remaining} 段",
    })
    workers = max(1, min(int(VISUAL_REVIEW_WORKERS), 8))
    executor = ThreadPoolExecutor(max_workers=workers)
    future_segments = {
        executor.submit(_classify_segment, job_dir, segment): segment
        for segment in pending_segments
    }
    pending = set(future_segments)
    stopped = False
    try:
        while pending:
            if job.get("stop"):
                stopped = True
                for future in pending:
                    future.cancel()
                executor.shutdown(wait=False, cancel_futures=True)
                queue.put({"type": "log", "level": "warn", "msg": "已停止，已完成结果已保留"})
                break
            finished, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in finished:
                source = future_segments[future]
                try:
                    result = future.result()
                except Exception as error:
                    result = dict(source)
                    result.update({
                        "ai_decision": "uncertain", "non_ai_confidence": 0,
                        "frame_quality": "insufficient", "evidence": [],
                        "ai_reason": "AI 审核或取帧失败，未计入 AI 或无 AI",
                        "review_status": "unrecognized", "review_error": str(error),
                        "contact_sheet_relpath": "", "human_decision": "", "human_types": [],
                        "human_note": "", "reviewed_by": "", "reviewed_at": "",
                        "suggested_type_id": "", "alternate_type_id": "", "type_confidence": 0,
                        "type_reason": "",
                    })
                document["segments"].append(result)
                job["results"].append(result)
                completed += 1
                update_task(job_id, done=completed)
                queue.put({"type": "result", "current": completed, "row": {
                    "id": result.get("id"), "review_status": result.get("review_status"),
                }})
                if completed % 5 == 0:
                    document["segments"].sort(key=lambda item: (item.get("source_row", 0), item.get("segment_order", 0)))
                    document["updated_at"] = _now()
                    _write_json_atomic(review_path, document)
    finally:
        if not stopped:
            executor.shutdown(wait=True)
    document["segments"].sort(key=lambda item: (item.get("source_row", 0), item.get("segment_order", 0)))
    if document.get("audio_reviews"):
        queue.put({"type": "log", "level": "info", "msg": "已保留原有音频审核结果"})
    else:
        queue.put({"type": "log", "level": "info", "msg": "开始按整条素材进行本地 AI 音频初筛"})
        document["audio_reviews"] = build_audio_reviews(job_dir, segments)
    document["status"] = "partial" if stopped else "done"
    document["updated_at"] = _now()
    document["summary"] = summarize_review_document(document)
    _write_json_atomic(review_path, document)
    job["status"] = document["status"]
    update_task(job_id, status=job["status"], done=completed, out_path=review_path)
    queue.put({"type": "done", "status": job["status"], "summary": document["summary"]})


def update_human_review(review_path, segment_id, payload, reviewer):
    decision = str(payload.get("human_decision") or "").strip()
    if decision not in {"confirmed_ai", "confirmed_no_ai", "uncertain"}:
        raise ValueError("人工结论无效")
    human_types = _normalize_label_ids(payload.get("human_types"), selectable_only=True)
    if decision == "confirmed_ai" and not human_types:
        raise ValueError("确认有 AI 时请至少选择一种管理员维护的 AI 类型")
    if decision != "confirmed_ai":
        human_types = []
    lock = _document_lock(review_path)
    with lock:
        document = load_json(review_path)
        if document.get("status") == "running":
            raise ValueError("请等待 AI 初筛完成后再进行人工复核")
        target = next((item for item in document.get("segments", []) if item.get("id") == segment_id), None)
        if not target or target.get("review_status") not in {"needs_review", "auto_ai"}:
            raise KeyError("待审核片段不存在")
        target.update({
            "human_decision": decision,
            "human_types": human_types,
            "human_note": str(payload.get("human_note") or "").strip()[:1000],
            "type_action": str(payload.get("type_action") or "manual").strip()[:30],
            "reviewed_by": reviewer,
            "reviewed_at": _now(),
        })
        document["summary"] = summarize_review_document(document)
        document["updated_at"] = _now()
        _write_json_atomic(review_path, document)
    return target, document["summary"]


def update_audio_review(review_path, media_id, payload, reviewer):
    decision = str(payload.get("human_decision") or "").strip()
    if decision not in {"confirmed_ai", "confirmed_no_ai", "uncertain"}:
        raise ValueError("音频人工结论无效")
    lock = _document_lock(review_path)
    with lock:
        document = load_json(review_path)
        if document.get("status") == "running":
            raise ValueError("请等待 AI 初筛完成后再进行人工复核")
        target = next(
            (item for item in document.get("audio_reviews") or [] if str(item.get("media_id")) == str(media_id)),
            None,
        )
        if not target:
            raise KeyError("音频审核记录不存在")
        target.update({
            "human_decision": decision,
            "human_note": str(payload.get("human_note") or "").strip()[:1000],
            "reviewed_by": reviewer,
            "reviewed_at": _now(),
        })
        document["summary"] = summarize_review_document(document)
        document["updated_at"] = _now()
        _write_json_atomic(review_path, document)
    return target, document["summary"]
