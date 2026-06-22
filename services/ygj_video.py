import re

import requests


DETAIL_API = "https://ygj-api.chicmax.net/api/video/detail"


def extract_ygj_video_id(value):
    text = str(value or "").strip()
    if not text:
        return ""
    m = re.search(r"video-detail/(\d+)", text)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d{6,})\b", text)
    return m.group(1) if m else ""


def fetch_ygj_detail(video_id, token, timeout=20):
    if not token:
        raise ValueError("云管家模式需要填写 token")
    vid = extract_ygj_video_id(video_id)
    if not vid:
        raise ValueError(f"无法识别云管家视频 id: {video_id}")

    resp = requests.post(
        DETAIL_API,
        headers={
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": "https://ygj.chicmax.net",
            "Referer": "https://ygj.chicmax.net/",
            "isinner": "1",
            "token": token.strip(),
        },
        data={"isZyb": "", "id": vid, "isPubArea": "0"},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("success"):
        raise RuntimeError(data.get("info") or f"接口返回失败: {data}")
    detail = data.get("data") or {}
    if not detail.get("videoUrl"):
        raise RuntimeError(f"接口未返回 videoUrl，id={vid}")
    return detail
