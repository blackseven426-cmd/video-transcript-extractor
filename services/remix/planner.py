"""结构驱动的混剪组合规划。"""
from __future__ import annotations

import math
import random


def _enabled(items):
    return [item for item in items or [] if item.get("enabled", True)]


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _slot_mode(slot):
    return "smart" if slot.get("edit_mode") == "smart" else "single"


def _uses_original(slot):
    if "use_original" in slot:
        return bool(slot.get("use_original"))
    return slot.get("sound_mode") == "original"


def _slot_pick_count(slot):
    return max(2, _int(slot.get("shot_count", slot.get("pick_count", 2)), 2))


def _slot_capacity(slot):
    clip_count = len(_enabled(slot.get("clip_assets")))
    if _slot_mode(slot) == "smart":
        shot_count = _slot_pick_count(slot)
        base = math.perm(clip_count, shot_count) if clip_count >= shot_count else 0
    else:
        base = clip_count
    return base + (1 if slot.get("required", True) is False else 0)


def _audio_groups(spec, slot_count):
    """按结构区间建立 BGM 候选组；每条成片从每组选择一条。"""
    tracks = _enabled(spec.get("audio_assets"))
    if not tracks or slot_count <= 0:
        return []
    if spec.get("audio_type") == "bgm_global":
        return [{
            "start_slot": 1,
            "end_slot": slot_count,
            "tracks": [{**track, "start_slot": 1, "end_slot": slot_count} for track in tracks],
        }]

    groups = {}
    no_explicit_ranges = not any(
        track.get("start_slot") is not None or track.get("end_slot") is not None
        for track in tracks
    )
    for track in tracks:
        start = 1 if no_explicit_ranges else _int(track.get("start_slot"), 1)
        end = slot_count if no_explicit_ranges else _int(track.get("end_slot"), slot_count)
        if start < 1 or end < start or end > slot_count:
            raise ValueError(f"BGM「{track.get('name', '未命名音轨')}」的结构范围无效")
        key = (start, end)
        groups.setdefault(key, {
            "start_slot": start,
            "end_slot": end,
            "tracks": [],
        })["tracks"].append({**track, "start_slot": start, "end_slot": end})
    return list(groups.values())


def validate_spec(spec):
    slots = [slot for slot in spec.get("slots", []) if slot.get("enabled", True)]
    if not slots:
        raise ValueError("请先创建至少一个结构段")
    for slot in slots:
        clips = _enabled(slot.get("clip_assets"))
        if not clips and slot.get("required", True):
            raise ValueError(f"结构「{slot.get('name', '未命名结构')}」还没有可用素材")
        if _slot_mode(slot) == "smart":
            shot_count = _slot_pick_count(slot)
            if shot_count > len(clips):
                raise ValueError(
                    f"结构「{slot.get('name', '未命名结构')}」需要 {shot_count} 个镜头，"
                    f"但只有 {len(clips)} 个启用素材"
                )

    groups = _audio_groups(spec, len(slots))
    coverage = [[] for _ in slots]
    for group in groups:
        for index in range(group["start_slot"] - 1, group["end_slot"]):
            coverage[index].append(group)
    for index, assigned in enumerate(coverage):
        if len(assigned) > 1:
            ranges = "、".join(
                f"结构 {group['start_slot']}–{group['end_slot']}"
                for group in assigned
            )
            raise ValueError(f"结构 {index + 1} 的 BGM 候选组区间重叠：{ranges}")
        if not _uses_original(slots[index]) and not assigned:
            raise ValueError(f"结构 {index + 1} 使用 BGM，但没有分配音轨")
    return slots, groups


def calculate_capacity(spec):
    """返回画面组合与 BGM 候选组合相乘后的唯一组合上限。"""
    slots = [slot for slot in spec.get("slots", []) if slot.get("enabled", True)]
    if not slots:
        return 0
    capacity = 1
    for slot in slots:
        choices = _slot_capacity(slot)
        if choices <= 0:
            return 0
        capacity *= choices
    try:
        _, groups = validate_spec(spec)
    except ValueError:
        return 0
    capacity *= math.prod(len(group["tracks"]) for group in groups) if groups else 1
    return capacity


def _decode_permutation(items, count, rank):
    remaining = list(items)
    selected = []
    for position in range(count):
        block = math.perm(len(remaining) - 1, count - position - 1)
        choice_index, rank = divmod(rank, block)
        selected.append(remaining.pop(choice_index))
    return selected


def _decode_slot_choice(slot, rank):
    clips = _enabled(slot.get("clip_assets"))
    if slot.get("required", True) is False:
        if rank == 0:
            return []
        rank -= 1
    if _slot_mode(slot) == "smart":
        return _decode_permutation(clips, _slot_pick_count(slot), rank)
    return [clips[rank]]


def _make_item(index, slots, clip_groups, tracks):
    segments = []
    signature_parts = []
    for slot_index, (slot, clips) in enumerate(zip(slots, clip_groups), 1):
        if not clips:
            signature_parts.append(f"{slot.get('id')}:-")
            continue
        use_original = _uses_original(slot)
        shot_rows = [{
            "clip_id": clip.get("id"),
            "clip_name": clip.get("name", "未命名片段"),
            "clip_volume": clip.get("volume", 1.0),
            # 原声结构允许单条素材不混入 BGM；非原声结构仍必须使用 BGM。
            "use_bgm": bool(clip.get("use_bgm", True)) if use_original else True,
            # 原声必须跟随当前选中的画面片段，不参与独立随机组合。
            "original_audio_clip_id": clip.get("id") if use_original else None,
        } for clip in clips]
        signature_parts.append(f"{slot.get('id')}:" + ",".join(row["clip_id"] for row in shot_rows))
        segments.append({
            "slot_id": slot.get("id"),
            "slot_index": slot_index,
            "slot_name": slot.get("name", "未命名结构"),
            "edit_mode": _slot_mode(slot),
            "shot_count": len(shot_rows),
            "use_original": use_original,
            "sound_mode": "original" if use_original else "main",
            "duration_strategy": slot.get("duration_strategy", "auto"),
            "original_volume": slot.get("original_volume", 1.0),
            "clips": shot_rows,
            # 首镜头字段保留给旧前端/旧任务读取。
            "clip_id": shot_rows[0]["clip_id"],
            "clip_name": shot_rows[0]["clip_name"],
        })
    layout = [{
        "audio_id": track.get("id"),
        "audio_name": track.get("name", "未命名 BGM"),
        "start_slot": _int(track.get("start_slot"), 1),
        "end_slot": _int(track.get("end_slot"), len(slots)),
        "volume": track.get("volume", 1.0),
    } for track in tracks]
    signature_parts.extend(
        f"audio:{track['start_slot']}-{track['end_slot']}:{track['audio_id']}"
        for track in layout
    )
    return {
        "index": index,
        "signature": "|".join(signature_parts),
        "segments": segments,
        "audio_layout": layout,
        "audio_name": " / ".join(track["audio_name"] for track in layout) or "仅结构原声",
        "original_sound_slots": [segment["slot_name"] for segment in segments if segment["use_original"]],
        "validation": "ready",
    }


def _visual_distance(left, right):
    """按结构和镜头位置比较素材 ID；音频字段不参与。"""
    def clip_ids(segment):
        clips = segment.get("clips") or []
        if clips:
            return [clip.get("clip_id") for clip in clips]
        return [segment.get("clip_id")] if segment.get("clip_id") else []

    left_slots = {
        segment.get("slot_id"): clip_ids(segment)
        for segment in left.get("segments", [])
    }
    right_slots = {
        segment.get("slot_id"): clip_ids(segment)
        for segment in right.get("segments", [])
    }
    differences = 0
    positions = 0
    for slot_id in set(left_slots) | set(right_slots):
        left_clips = left_slots.get(slot_id, [])
        right_clips = right_slots.get(slot_id, [])
        for index in range(max(len(left_clips), len(right_clips))):
            left_id = left_clips[index] if index < len(left_clips) else None
            right_id = right_clips[index] if index < len(right_clips) else None
            positions += 1
            differences += left_id != right_id
    return differences / positions if positions else 0.0


def score_video_differences(items):
    """写入相对当前预览批次的平均视频差异度百分比。"""
    if len(items) < 2:
        for item in items:
            item["video_difference_score"] = 0.0
        return items
    totals = [0.0] * len(items)
    for left_index, left in enumerate(items):
        for right_index in range(left_index + 1, len(items)):
            distance = _visual_distance(left, items[right_index])
            totals[left_index] += distance
            totals[right_index] += distance
    divisor = len(items) - 1
    for index, item in enumerate(items):
        item["video_difference_score"] = round(totals[index] / divisor * 100, 1)
    return items


def build_plan(spec, target_count, seed):
    """按种子抽样镜头与 BGM 候选组合，不静默产生重复成片。"""
    slots, audio_groups = validate_spec(spec)
    slot_capacities = [_slot_capacity(slot) for slot in slots]
    audio_capacities = [len(group["tracks"]) for group in audio_groups]
    capacities = [*slot_capacities, *audio_capacities]
    capacity = math.prod(capacities)
    target_count = int(target_count)
    if target_count < 1:
        raise ValueError("生成数量必须大于 0")
    if target_count > capacity:
        raise ValueError(f"最多只能生成 {capacity} 个唯一组合，请减少数量或增加素材")

    rng = random.Random(int(seed))
    sampled_indexes = rng.sample(range(capacity), target_count)
    items = []
    for item_index, flat_index in enumerate(sampled_indexes, 1):
        indexes = []
        value = flat_index
        for radix in reversed(capacities):
            indexes.append(value % radix)
            value //= radix
        indexes.reverse()
        clip_groups = [_decode_slot_choice(slot, indexes[i]) for i, slot in enumerate(slots)]
        audio_indexes = indexes[len(slots):]
        tracks = [group["tracks"][audio_indexes[i]] for i, group in enumerate(audio_groups)]
        items.append(_make_item(item_index, slots, clip_groups, tracks))
    return {"capacity": capacity, "items": score_video_differences(items)}
