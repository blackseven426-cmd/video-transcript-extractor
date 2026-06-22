import json
import os
import re

import openpyxl

import structure as stru


_PUNCT_RE = re.compile(r"[\s，。！？、,.!?；;：:\"'“”‘’（）()\[\]【】《》<>|｜\-—_]+")


def _norm_text(text):
    return _PUNCT_RE.sub("", str(text or "").lower())


def _features(text):
    s = _norm_text(text)
    chars = set(s)
    bigrams = {s[i:i + 2] for i in range(max(0, len(s) - 1))}
    return chars | bigrams


def _score(query_features, item_features):
    if not query_features or not item_features:
        return 0.0
    inter = len(query_features & item_features)
    return inter / max(1, min(len(query_features), len(item_features)))


def _assistant_from_row(get):
    gx_str = get("功效") or get("金句") or get("卖点")
    if get("背书") and not get("功效") and not get("金句"):
        gx_str = "｜".join(x for x in (gx_str, get("背书")) if x)
    seq = [s for s in get("结构序列").split("→") if s.strip()]
    return {
        "钩子": [h for h in get("钩子").split("｜") if h.strip()],
        "痛点": get("痛点"),
        "功效": [g for g in gx_str.split("｜") if g.strip()],
        "买点": get("买点"),
        "促单": get("促单"),
        "结构序列": seq,
        "顺序拆解": get("顺序拆解"),
        "备注": get("备注"),
    }


def _add_case(cases, text, assistant):
    text = str(text or "").strip()
    if not text or not isinstance(assistant, dict):
        return
    if not any(k in assistant for k in stru.FIELDS):
        return
    cases.append({
        "text": text,
        "assistant": assistant,
        "features": _features(text),
    })


def _read_jsonl_cases(path, max_items):
    cases = []
    with open(path, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                messages = item.get("messages") or []
                user_msg = next((m for m in messages if m.get("role") == "user"), {})
                assistant_msg = next((m for m in reversed(messages) if m.get("role") == "assistant"), {})
                text = str(user_msg.get("content") or "").strip()
                assistant_raw = assistant_msg.get("content") or "{}"
                assistant = json.loads(assistant_raw) if isinstance(assistant_raw, str) else assistant_raw
                _add_case(cases, text, assistant)
            except Exception:
                continue
            if len(cases) >= max_items:
                break
    return cases


def _read_excel_cases(path, max_items):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    cases = []
    try:
        ws = wb["结构化"] if "结构化" in wb.sheetnames else wb.active
        rows = ws.iter_rows(values_only=True)
        try:
            headers = [str(c or "").strip() for c in next(rows)]
        except StopIteration:
            return cases

        def col(name):
            return headers.index(name) if name in headers else -1

        if col("文案") < 0:
            return cases

        for row in rows:
            text = str(row[col("文案")] or "").strip()
            if not text:
                continue

            def get(name):
                i = col(name)
                return str(row[i] or "").strip() if i >= 0 and i < len(row) else ""

            _add_case(cases, text, _assistant_from_row(get))
            if len(cases) >= max_items:
                break
        return cases
    finally:
        wb.close()


def load_case_library(path, max_items=1000):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".jsonl":
        return _read_jsonl_cases(path, max_items)
    if ext in (".xlsx", ".xlsm"):
        return _read_excel_cases(path, max_items)
    raise ValueError("案例库仅支持 .jsonl/.xlsx 文件")


def select_similar_cases(text, cases, k=3):
    if not cases or k <= 0:
        return []
    qf = _features(text)
    ranked = []
    for case in cases:
        score = _score(qf, case.get("features") or set())
        if score > 0:
            ranked.append((score, case))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return [{"text": c["text"], "assistant": c["assistant"], "score": round(score, 4)}
            for score, c in ranked[:k]]
