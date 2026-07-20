"""结构驱动的混剪组合规划。"""
from __future__ import annotations

import random


def _enabled(items):
    return [item for item in items or [] if item.get("enabled", True)]


def calculate_capacity(spec):
    """返回当前启用素材可形成的唯一组合理论上限。"""
    slots = [slot for slot in spec.get("slots", []) if slot.get("enabled", True)]
    if not slots:
        return 0

    capacity = 1
    uses_main_track = False
    for slot in slots:
        clips = _enabled(slot.get("clip_assets"))
        if not clips and slot.get("required", True):
            return 0
        choices = len(clips) + (0 if slot.get("required", True) else 1)
        capacity *= max(choices, 1)
        uses_main_track = uses_main_track or slot.get("sound_mode", "main") == "main"

    audio = _enabled(spec.get("audio_assets"))
    uses_audio = uses_main_track or spec.get("audio_type") == "bgm"
    if uses_audio and not audio:
        return 0
    if uses_audio:
        capacity *= len(audio)
    return capacity


def _choice_rows(spec):
    slots = [slot for slot in spec.get("slots", []) if slot.get("enabled", True)]
    rows = []
    for slot in slots:
        clips = _enabled(slot.get("clip_assets"))
        if not slot.get("required", True):
            clips = [None, *clips]
        rows.append((slot, clips))
    uses_audio = any(slot.get("sound_mode", "main") == "main" for slot in slots) or spec.get("audio_type") == "bgm"
    audio = (_enabled(spec.get("audio_assets")) if uses_audio else []) or [None]
    return rows, audio


def _make_item(index, slots, clip_choices, audio):
    segments = []
    for slot, clip in zip(slots, clip_choices):
        if clip is None:
            continue
        segments.append({
            "slot_id": slot.get("id"),
            "slot_name": slot.get("name", "未命名结构"),
            "clip_id": clip.get("id"),
            "clip_name": clip.get("name", "未命名片段"),
            "sound_mode": slot.get("sound_mode", "main"),
            "duration_strategy": slot.get("duration_strategy", "auto"),
            "main_volume": slot.get("main_volume", 1.0),
            "original_volume": slot.get("original_volume", 1.0),
            "clip_volume": clip.get("volume", 1.0),
        })
    audio_id = audio.get("id") if audio else None
    signature = "|".join(
        [f"{seg['slot_id']}:{seg['clip_id']}" for seg in segments] + [f"audio:{audio_id or '-'}"]
    )
    return {
        "index": index,
        "signature": signature,
        "audio_id": audio_id,
        "audio_name": audio.get("name") if audio else "无主音轨",
        "audio_volume": audio.get("volume", 1.0) if audio else 0,
        "segments": segments,
        "original_sound_slots": [
            seg["slot_name"] for seg in segments if seg["sound_mode"] == "original"
        ],
        "estimated_duration": audio.get("duration") if audio else None,
        "validation": "ready",
    }


def build_plan(spec, target_count, seed):
    """按种子生成同批次不重复的组合，不静默超出容量。"""
    capacity = calculate_capacity(spec)
    if capacity <= 0:
        raise ValueError("当前素材不足：必选结构需要片段，主音轨结构需要至少一条音轨")
    target_count = int(target_count)
    if target_count < 1:
        raise ValueError("生成数量必须大于 0")
    if target_count > capacity:
        raise ValueError(f"最多只能生成 {capacity} 个唯一组合，请减少数量或增加素材")

    rows, audio = _choice_rows(spec)
    slots = [row[0] for row in rows]
    choices = [row[1] for row in rows]
    rng = random.Random(int(seed))

    # 中小规模直接建立索引并抽样，保证绝对去重；大规模用混合进制索引解码。
    sampled_indexes = rng.sample(range(capacity), target_count)
    radixes = [len(options) for options in choices] + [len(audio)]
    items = []
    for item_index, flat_index in enumerate(sampled_indexes, 1):
        indexes = []
        value = flat_index
        for radix in reversed(radixes):
            indexes.append(value % radix)
            value //= radix
        indexes.reverse()
        clip_choices = [options[indexes[i]] for i, options in enumerate(choices)]
        selected_audio = audio[indexes[-1]]
        items.append(_make_item(item_index, slots, clip_choices, selected_audio))
    return {"capacity": capacity, "items": items}
