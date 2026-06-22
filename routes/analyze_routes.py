import os
import time

import requests as _req
from flask import Blueprint, request, jsonify, send_file

from config import DEEPSEEK_KEY, DEEPSEEK_MODEL, DEEPSEEK_PROXIES
import analyze as ana
from services.excel_parser import _clean_path

analyze_bp = Blueprint("analyze_bp", __name__)

_analysis = {"path": None}

_AI_SYS = (
    "你是带货短视频文案分析专家。下面是从大量竞品带货视频文案中统计出的高频整句和高频话术片段，"
    "每条前面的数字是它出现在多少条视频里。请基于这些真实数据做分析。"
)
_AI_SUMMARY_TASK = (
    "请输出一份分析报告，用 Markdown，包含三部分：\n"
    "1. 话术分类：把高频话术按作用归类（开场钩子 / 痛点制造 / 卖点表达 / 信任背书 / 价格促单 / 催单逼单 等），"
    "每类列出最高频的几条代表话术（带大致频次）。\n"
    "2. 同义合并：把意思相同、说法不同的话术合并，指出每组里最高频的表达。\n"
    "3. 爆款套路总结：总结最常见的开场钩子套路、脚本结构、卖点表达公式，给出可直接套用的模板。\n"
    "简洁、可执行，不要复述原始数据。"
)


def _build_corpus(sentences, phrases):
    lines = ["【高频整句】（出现视频数 / 曝光总和）"]
    for s in sentences[:120]:
        lines.append(f"{s[1]}次 曝光{s[2]}　{s[0]}")
    lines.append("\n【高频话术片段】（出现视频数 / 曝光总和）")
    for p in phrases[:200]:
        lines.append(f"{p[2]}次 曝光{p[3]}　{p[0]}")
    return "\n".join(lines)


@analyze_bp.route("/analyze", methods=["POST"])
def analyze_route():
    data = request.get_json(force=True) or {}
    p = _clean_path(data.get("excel_path") or "")
    if not p or not os.path.exists(p):
        return jsonify({"error": "文件不存在"}), 404
    dedup = data.get("dedup", True)
    products_filter = data.get("products") or []
    try:
        items, dup = ana.read_texts_from_excel(
            p,
            dedup_col="抖音链接" if dedup else None,
            product_filter=products_filter if products_filter else None,
        )
        res = ana.analyze_texts(items)
        base = os.path.splitext(os.path.basename(p))[0]
        out = os.path.join(os.path.dirname(p), f"{base}-分析.xlsx")
        ana.save_analysis_excel(res, out)
        _analysis["path"] = out
        res["out_path"] = out
        res["deduped"] = dup
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@analyze_bp.route("/ai_summary", methods=["POST"])
def ai_summary():
    data = request.get_json(force=True) or {}
    sentences = data.get("sentences", [])
    phrases = data.get("phrases", [])
    question = (data.get("question") or "").strip()
    if not sentences and not phrases:
        return jsonify({"error": "请先在上方完成文案分析"}), 400
    if not DEEPSEEK_KEY:
        return jsonify({"error": "服务器未配置 DEEPSEEK_API_KEY，无法使用 AI 总结"}), 400
    corpus = _build_corpus(sentences, phrases)
    if question:
        user_content = f"{corpus}\n\n基于以上高频话术数据回答：{question}"
    else:
        user_content = f"{corpus}\n\n{_AI_SUMMARY_TASK}"
    try:
        resp = _req.post(
            "https://api.deepseek.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
            json={
                "model": DEEPSEEK_MODEL,
                "max_tokens": 10000,
                "messages": [
                    {"role": "system", "content": _AI_SYS},
                    {"role": "user", "content": user_content},
                ],
            },
            proxies=DEEPSEEK_PROXIES,
            timeout=120,
        )
        j = resp.json()
        if "choices" not in j:
            return jsonify({"error": f"DeepSeek 返回异常：{str(j)[:200]}"}), 500
        text = j["choices"][0]["message"]["content"].strip()
        finish = j["choices"][0].get("finish_reason")
        if finish == "length":
            text += "\n\n⚠️（内容较长被截断，可在追问里让它继续）"
        return jsonify({"text": text})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@analyze_bp.route("/download_analysis")
def download_analysis():
    p = _analysis.get("path")
    if not p or not os.path.exists(p):
        return "file not ready", 404
    return send_file(p, as_attachment=True, download_name=os.path.basename(p))


@analyze_bp.route("/analyze_products", methods=["POST"])
def analyze_products_route():
    import openpyxl
    data = request.get_json(force=True) or {}
    p = _clean_path(data.get("excel_path") or "")
    if not p or not os.path.exists(p):
        return jsonify({"products": []})
    try:
        wb = openpyxl.load_workbook(p, read_only=True)
        products = set()
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            try:
                header = [c for c in next(rows)]
            except StopIteration:
                continue
            if "文案" not in header:
                continue
            if "产品" in header:
                pi = header.index("产品")
                for row in rows:
                    if pi < len(row) and row[pi]:
                        products.add(str(row[pi]))
            else:
                products.add(ws.title)
        wb.close()
        return jsonify({"products": sorted(products)})
    except Exception as e:
        return jsonify({"products": [], "error": str(e)})
