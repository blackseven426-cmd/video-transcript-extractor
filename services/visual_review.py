import base64
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import openpyxl
import requests
from openpyxl.drawing.image import Image as SpreadsheetImage

from config import (
    KIMI_API_KEY,
    KIMI_API_BASE,
    KIMI_VISION_MODEL,
    VISUAL_REVIEW_WORKERS,
)
from db import update_task
from services.excel_format import beautify_worksheet
from task_queue import _jobs


SOURCE_MANIFEST_NAME = "visual_review_sources.json"
REVIEW_DIR_NAME = "visual_review"
NON_AI_THRESHOLD = 0.80
PROMPT_VERSION = 1
AI_TYPE_LABELS = {
    "ai_image": "AI 图片",
    "ai_video": "AI 生成视频",
    "digital_human": "数字人",
    "face_swap": "AI 换脸",
    "ai_effect": "AI 特效/局部生成",
    "other": "其他",
}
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
MAX_HUMAN_CUSTOM_TAGS = 8
MAX_HUMAN_CUSTOM_TAG_LENGTH = 20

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
                "title": record.get("title") or source_url or f"视频 {row_index + 1}",
                "source_url": source_url or record.get("source_url", ""),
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


def _normalize_ai_type(value):
    raw = str(value or "").strip().lower()
    aliases = {
        "ai图片": "ai_image", "ai 图片": "ai_image", "ai_image": "ai_image",
        "ai生成视频": "ai_video", "ai 生成视频": "ai_video", "ai_video": "ai_video",
        "数字人": "digital_human", "digital_human": "digital_human",
        "ai换脸": "face_swap", "ai 换脸": "face_swap", "face_swap": "face_swap",
        "ai特效": "ai_effect", "ai 特效/局部生成": "ai_effect", "ai_effect": "ai_effect",
        "其他": "other", "other": "other",
    }
    return aliases.get(raw, raw if raw in AI_TYPE_LABELS else "")


def _normalize_human_custom_tags(value):
    raw_tags = value or []
    if isinstance(raw_tags, str):
        raw_tags = re.split(r"[,，、｜|\n]", raw_tags)
    if not isinstance(raw_tags, (list, tuple)):
        raise ValueError("自定义标签格式无效")
    tags = []
    for item in raw_tags:
        tag = re.sub(r"\s+", " ", str(item or "")).strip()
        if not tag or tag in tags:
            continue
        if len(tag) > MAX_HUMAN_CUSTOM_TAG_LENGTH:
            raise ValueError(f"自定义标签“{tag}”超过 {MAX_HUMAN_CUSTOM_TAG_LENGTH} 个字符")
        tags.append(tag)
    if len(tags) > MAX_HUMAN_CUSTOM_TAGS:
        raise ValueError(f"自定义标签最多填写 {MAX_HUMAN_CUSTOM_TAGS} 个")
    return tags


def parse_kimi_result(content):
    match = re.search(r"\{.*\}", str(content or ""), re.S)
    if not match:
        raise ValueError("Kimi 返回内容不是 JSON")
    data = json.loads(match.group())
    decision_raw = str(data.get("decision") or data.get("status") or "").strip().lower()
    decision_aliases = {
        "clear_non_ai": "clear_non_ai", "no_ai": "clear_non_ai", "确认无ai": "clear_non_ai",
        "suspected_ai": "suspected_ai", "suspected": "suspected_ai", "疑似ai": "suspected_ai",
        "uncertain": "uncertain", "无法确认": "uncertain",
    }
    decision = decision_aliases.get(decision_raw, "uncertain")
    try:
        confidence = float(data.get("non_ai_confidence", data.get("confidence", 0)))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence > 1:
        confidence /= 100.0
    confidence = max(0.0, min(1.0, confidence))
    raw_types = data.get("ai_types") or []
    if isinstance(raw_types, str):
        raw_types = re.split(r"[,，、｜|]", raw_types)
    ai_types = []
    for item in raw_types:
        normalized = _normalize_ai_type(item)
        if normalized and normalized not in ai_types:
            ai_types.append(normalized)
    quality = str(data.get("frame_quality") or "sufficient").strip().lower()
    if quality not in {"sufficient", "insufficient"}:
        quality = "insufficient" if quality in {"差", "不足", "模糊", "不可用"} else "sufficient"
    evidence = data.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence]
    evidence = [str(item).strip() for item in evidence if str(item).strip()][:3]
    auto_passed = (
        decision == "clear_non_ai"
        and confidence >= NON_AI_THRESHOLD
        and not ai_types
        and quality == "sufficient"
    )
    return {
        "ai_decision": decision,
        "non_ai_confidence": round(confidence, 4),
        "ai_types": ai_types,
        "frame_quality": quality,
        "evidence": evidence,
        "ai_reason": str(data.get("reason") or "").strip(),
        "review_status": "auto_passed" if auto_passed else "needs_review",
    }


def call_kimi(contact_sheet, segment):
    if not KIMI_API_KEY:
        raise RuntimeError("服务器未配置 KIMI_API_KEY 或 MOONSHOT_API_KEY")
    with open(contact_sheet, "rb") as handle:
        image_url = "data:image/jpeg;base64," + base64.b64encode(handle.read()).decode("ascii")
    system_prompt = """你是短视频 AI 素材审核员。画面是一段视频按时间顺序抽取的 6 帧拼图。
你的任务是判断这些画面是否包含 AI 生成素材。不要把普通美颜、滤镜、压缩噪点、字幕或常规剪辑误判为 AI。
只有当全部画面自然、清晰、没有任何 AI 痕迹时才输出 clear_non_ai；有可疑迹象输出 suspected_ai；画面不足或无法可靠判断输出 uncertain。
AI 类型只能使用：ai_image、ai_video、digital_human、face_swap、ai_effect、other。
严格输出 JSON：
{"decision":"clear_non_ai/suspected_ai/uncertain","non_ai_confidence":0到1,"ai_types":[],"frame_quality":"sufficient/insufficient","evidence":["最多3条可见证据"],"reason":"简短结论"}。"""
    user_text = (
        f"文案结构：{segment.get('label') or '未分类'}\n"
        f"对应文案：{str(segment.get('text') or '')[:800]}\n"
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
                return parse_kimi_result(content)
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
        "human_custom_tags": [],
        "human_note": "",
        "reviewed_by": "",
        "reviewed_at": "",
    })
    if segment.get("mapping_status") != "mapped":
        result.update({
            "ai_decision": "uncertain",
            "non_ai_confidence": 0,
            "ai_types": [],
            "frame_quality": "insufficient",
            "evidence": [],
            "ai_reason": "结构化文案未能准确映射到 ASR 时间戳，请人工查看完整视频",
            "review_status": "needs_review",
            "review_error": "时间戳映射失败",
            "contact_sheet_relpath": "",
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
            "ai_types": [],
            "frame_quality": "sufficient",
            "evidence": [],
            "ai_reason": "Kimi 审核失败，已转人工审核",
            "review_status": "needs_review",
            "review_error": str(error),
            "contact_sheet_relpath": relative_sheet,
            "from_cache": False,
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


def summarize_review_document(document):
    segments = document.get("segments") or []
    auto_passed = sum(item.get("review_status") == "auto_passed" for item in segments)
    needs_review = sum(item.get("review_status") == "needs_review" for item in segments)
    reviewed = sum(
        item.get("review_status") == "needs_review" and bool(item.get("human_decision"))
        for item in segments
    )
    return {
        "total": len(segments),
        "auto_passed": auto_passed,
        "needs_review": needs_review,
        "reviewed": reviewed,
        "pending": max(0, needs_review - reviewed),
    }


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
        return _unique_values([
            *(AI_TYPE_LABELS.get(value, value) for value in segment.get("human_types") or []),
            *(segment.get("human_custom_tags") or []),
        ])
    return _unique_values(
        AI_TYPE_LABELS.get(value, value) for value in segment.get("ai_types") or []
    )


def _segment_review_state(segment):
    human_decision = segment.get("human_decision")
    if human_decision:
        return HUMAN_DECISION_LABELS.get(human_decision, human_decision)
    if segment.get("review_status") == "auto_passed":
        return "自动通过"
    return "待人工审核"


def _aggregate_review_segments(segments):
    pending = sum(
        item.get("review_status") == "needs_review" and not item.get("human_decision")
        for item in segments
    )
    confirmed_ai = sum(item.get("human_decision") == "confirmed_ai" for item in segments)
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
        "AI 素材类型": "、".join(_unique_values(
            value for item in segments for value in _segment_final_types(item)
        )),
        "人工自定义标签": "、".join(_unique_values(
            value for item in segments for value in item.get("human_custom_tags") or []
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


def export_review_workbook(structure_path, review_path, job_dir):
    document = load_json(review_path)
    segments = document.get("segments") or []
    if not segments:
        raise ValueError("没有可导出的画面审核结果")
    workbook = openpyxl.load_workbook(structure_path)
    segments_by_media = {}
    segments_by_source_row = {}
    for segment in segments:
        media_id = str(segment.get("media_id") or "").strip()
        if media_id:
            segments_by_media.setdefault(media_id, []).append(segment)
        segments_by_source_row.setdefault(int(segment.get("source_row") or 0), []).append(segment)

    summary_columns = [
        "画面审核状态", "疑似/确认 AI 片段数", "AI 素材类型",
        "人工自定义标签", "审核人", "审核时间",
    ]
    source_row_index = 0
    for worksheet in workbook.worksheets:
        headers = [str(cell.value or "").strip() for cell in worksheet[1]]
        if "文案" not in headers or "顺序拆解" not in headers:
            continue
        existing_columns = {header: index + 1 for index, header in enumerate(headers) if header}
        column_indexes = {}
        for header in summary_columns:
            if header not in existing_columns:
                existing_columns[header] = worksheet.max_column + 1
                worksheet.cell(1, existing_columns[header], header)
            column_indexes[header] = existing_columns[header]
            worksheet.column_dimensions[openpyxl.utils.get_column_letter(existing_columns[header])].width = 20
        media_column = existing_columns.get("素材ID")
        for row_number in range(2, worksheet.max_row + 1):
            media_id = str(worksheet.cell(row_number, media_column).value or "").strip() if media_column else ""
            row_segments = segments_by_media.get(media_id) or segments_by_source_row.get(source_row_index) or []
            summary = _aggregate_review_segments(row_segments) if row_segments else {
                "画面审核状态": "无审核数据",
                "疑似/确认 AI 片段数": "疑似 0｜确认 0",
                "AI 素材类型": "",
                "人工自定义标签": "",
                "审核人": "",
                "审核时间": "",
            }
            for header, column_index in column_indexes.items():
                worksheet.cell(row_number, column_index, summary[header])
            source_row_index += 1
        beautify_worksheet(worksheet)
        worksheet.auto_filter.ref = worksheet.dimensions
        if media_column:
            worksheet.column_dimensions[openpyxl.utils.get_column_letter(media_column)].hidden = True

    detail_title = "结构画面审核"
    suffix = 2
    while detail_title in workbook.sheetnames:
        detail_title = f"结构画面审核_{suffix}"
        suffix += 1
    detail = workbook.create_sheet(detail_title)
    detail_headers = [
        "原工作表", "视频名称", "抖音链接", "素材ID", "结构类型", "对应文案",
        "开始时间", "结束时间", "六帧画面", "Kimi 初筛结论", "无 AI 置信度",
        "Kimi 疑似类型", "Kimi 判断依据", "人工审核结论", "人工固定标签",
        "人工自定义标签", "补充说明", "审核人", "审核时间", "审核状态",
    ]
    detail.append(detail_headers)
    image_column = detail_headers.index("六帧画面") + 1
    confidence_column = detail_headers.index("无 AI 置信度") + 1
    image_row_heights = {}
    sorted_segments = sorted(
        segments,
        key=lambda item: (int(item.get("source_row") or 0), int(item.get("segment_order") or 0)),
    )
    for segment in sorted_segments:
        detail.append([
            segment.get("sheet_name", ""),
            segment.get("title", ""),
            segment.get("source_url", ""),
            segment.get("media_id", ""),
            segment.get("label", ""),
            segment.get("text", ""),
            _format_review_time(segment.get("start_ms")),
            _format_review_time(segment.get("end_ms")),
            "",
            AI_DECISION_LABELS.get(segment.get("ai_decision"), segment.get("ai_decision", "")),
            float(segment.get("non_ai_confidence") or 0),
            "、".join(AI_TYPE_LABELS.get(value, value) for value in segment.get("ai_types") or []),
            "；".join(segment.get("evidence") or []) or segment.get("ai_reason", ""),
            HUMAN_DECISION_LABELS.get(segment.get("human_decision"), "未人工审核"),
            "、".join(AI_TYPE_LABELS.get(value, value) for value in segment.get("human_types") or []),
            "、".join(segment.get("human_custom_tags") or []),
            segment.get("human_note", ""),
            segment.get("reviewed_by", ""),
            segment.get("reviewed_at", ""),
            _segment_review_state(segment),
        ])
        row_number = detail.max_row
        detail.cell(row_number, confidence_column).number_format = "0%"
        relative_image = segment.get("contact_sheet_relpath")
        if relative_image:
            try:
                image_path = resolve_job_file(job_dir, relative_image)
                if os.path.isfile(image_path):
                    image = SpreadsheetImage(image_path)
                    scale = min(320 / image.width, 180 / image.height, 1)
                    image.width = int(image.width * scale)
                    image.height = int(image.height * scale)
                    image.anchor = detail.cell(row_number, image_column).coordinate
                    detail.add_image(image)
                    image_row_heights[row_number] = max(90, image.height * 0.75 + 6)
            except Exception:
                detail.cell(row_number, image_column, "拼图文件不可用")
    beautify_worksheet(detail, header_centered=True)
    detail.freeze_panes = "D2"
    detail.auto_filter.ref = detail.dimensions
    detail.column_dimensions[openpyxl.utils.get_column_letter(image_column)].width = 46
    detail.column_dimensions[openpyxl.utils.get_column_letter(detail_headers.index("素材ID") + 1)].hidden = True
    for row_number, row_height in image_row_heights.items():
        detail.row_dimensions[row_number].height = row_height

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
    document = {
        "version": 1,
        "job_id": job_id,
        "structure_job_id": config["structure_job_id"],
        "owner": job["user"],
        "model": KIMI_VISION_MODEL,
        "non_ai_threshold": NON_AI_THRESHOLD,
        "status": "running",
        "created_at": _now(),
        "updated_at": _now(),
        "segments": [],
    }
    _write_json_atomic(review_path, document)
    update_task(job_id, status="running", total=len(segments), done=0, out_path=review_path)
    queue.put({"type": "total", "total": len(segments), "estimated_cost_min": round(len(segments) * 0.016, 2), "estimated_cost_max": round(len(segments) * 0.029, 2)})
    queue.put({"type": "log", "level": "info", "msg": f"共 {len(segments)} 个语义段，开始 Kimi 画面初筛"})
    workers = max(1, min(int(VISUAL_REVIEW_WORKERS), 8))
    executor = ThreadPoolExecutor(max_workers=workers)
    future_segments = {
        executor.submit(_classify_segment, job_dir, segment): segment
        for segment in segments
    }
    pending = set(future_segments)
    completed = 0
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
                        "ai_decision": "uncertain", "non_ai_confidence": 0, "ai_types": [],
                        "frame_quality": "insufficient", "evidence": [],
                        "ai_reason": "AI 审核或取帧失败，已转人工审核",
                        "review_status": "needs_review", "review_error": str(error),
                        "contact_sheet_relpath": "", "human_decision": "", "human_types": [],
                        "human_custom_tags": [],
                        "human_note": "", "reviewed_by": "", "reviewed_at": "",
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
    raw_types = payload.get("human_types") or []
    if isinstance(raw_types, str):
        raw_types = re.split(r"[,，、｜|]", raw_types)
    human_types = []
    for item in raw_types:
        normalized = _normalize_ai_type(item)
        if normalized and normalized not in human_types:
            human_types.append(normalized)
    human_custom_tags = _normalize_human_custom_tags(payload.get("human_custom_tags"))
    if decision == "confirmed_ai" and not human_types and not human_custom_tags:
        raise ValueError("确认有 AI 时请至少选择一种 AI 素材类型或填写自定义标签")
    if decision != "confirmed_ai":
        human_types = []
        human_custom_tags = []
    lock = _document_lock(review_path)
    with lock:
        document = load_json(review_path)
        if document.get("status") == "running":
            raise ValueError("请等待 AI 初筛完成后再进行人工复核")
        target = next((item for item in document.get("segments", []) if item.get("id") == segment_id), None)
        if not target or target.get("review_status") != "needs_review":
            raise KeyError("待审核片段不存在")
        target.update({
            "human_decision": decision,
            "human_types": human_types,
            "human_custom_tags": human_custom_tags,
            "human_note": str(payload.get("human_note") or "").strip()[:1000],
            "reviewed_by": reviewer,
            "reviewed_at": _now(),
        })
        document["summary"] = summarize_review_document(document)
        document["updated_at"] = _now()
        _write_json_atomic(review_path, document)
    return target, document["summary"]
