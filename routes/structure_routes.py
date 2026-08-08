import os
import json
import time
import queue
import threading

from flask import Blueprint, request, session, jsonify, Response

from config import DEEPSEEK_KEY
from db import db_conn
from auth import user_can_access
from task_queue import _jobs
from services.structuring import run_structure
from services.excel_parser import _clean_path
import structure as stru

structure_bp = Blueprint("structure_bp", __name__)

_HOT_CLASSIFY_SYS = "你是带货短视频高频句归类助手。判断高频句在文案中的功能，只能归为：钩子、痛点、功效、买点、促单。严格只输出 JSON。"


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _jsonl(messages):
    return json.dumps({"messages": messages}, ensure_ascii=False)


def _hot_training_line(sentence, field, text=""):
    sentence = str(sentence or "").strip()
    field = str(field or "").strip()
    text = str(text or "").strip()
    if not sentence or field not in stru.FIELDS:
        return None
    user = f"高频句：{sentence}"
    if text:
        user += f"\n所在文案：{text}"
    assistant_out = {"高频句": sentence, "所属字段": field}
    return _jsonl([
        {"role": "system", "content": _HOT_CLASSIFY_SYS},
        {"role": "user", "content": user},
        {"role": "assistant", "content": json.dumps(assistant_out, ensure_ascii=False)},
    ])


@structure_bp.route("/start_structure", methods=["POST"])
def start_structure():
    if not DEEPSEEK_KEY:
        return jsonify({"error": "服务器未启用 DeepSeek，文案结构化不可用"}), 400
    config = request.json or {}
    input_path = _clean_path(config.get("excel_path", ""))
    for jid, j in _jobs.items():
        if j.get("status") == "running" and j.get("type") == "structure":
            return jsonify({"error": "已有结构化任务在运行，请先停止或等它跑完", "running_job": jid}), 409
    job_id = __import__("uuid").uuid4().hex[:8] + "-" + __import__("uuid").uuid4().hex[:4] + "-stru"
    import uuid
    job_id = str(uuid.uuid4())
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,input_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                job_id, session["user"], "structure", "文案结构化", "running", _now(), _now(),
                input_path, os.path.dirname(input_path) if input_path else "",
            ),
        )
    _jobs[job_id] = {"queue": queue.Queue(), "results": [], "status": "running", "stop": False, "paused": False, "lock": threading.Lock(), "type": "structure", "user": session["user"]}
    threading.Thread(target=run_structure, args=(job_id, config), daemon=True).start()
    return jsonify({"job_id": job_id})


@structure_bp.route("/structure_template", methods=["POST"])
def structure_template():
    if not DEEPSEEK_KEY:
        return jsonify({"error": "服务器未启用 DeepSeek，模板提炼不可用"}), 400
    data = request.get_json(force=True) or {}
    job = _jobs.get(data.get("job_id"))
    if not job or not job.get("results"):
        return jsonify({"error": "请先完成结构化"}), 400
    seqc = job.get("seq_counter") or []
    samples, seen = [], set()
    for r in job["results"]:
        s = r.get("结构序列")
        if s and s not in seen:
            seen.add(s); samples.append((s, r.get("文案", "")))
    try:
        return jsonify({"text": stru.summarize_templates(seqc, samples), "dist": seqc[:15]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@structure_bp.route("/export_training/<job_id>")
def export_training(job_id):
    if not user_can_access(job_id):
        return "not found", 404
    job = _jobs.get(job_id)
    if not job or not job.get("results"):
        return "no results", 404
    lines = []
    for row in job["results"]:
        text = row.get("文案", "").strip()
        if not text or row.get("_error"):
            continue
        hooks = [h for h in row.get("钩子", "").split("｜") if h.strip()]
        gongxiao = [g for g in row.get("功效", "").split("｜") if g.strip()]
        seq = [s for s in row.get("结构序列", "").split("→") if s.strip()]
        assistant_out = {
            "钩子": hooks, "痛点": row.get("痛点", ""),
            "功效": gongxiao, "买点": row.get("买点", ""),
            "促单": row.get("促单", ""), "结构序列": seq,
            "顺序拆解": row.get("顺序拆解", ""), "备注": row.get("备注", ""),
        }
        lines.append(_jsonl([
            {"role": "system", "content": stru._STRUCT_SYS.strip()},
            {"role": "user", "content": text},
            {"role": "assistant", "content": json.dumps(assistant_out, ensure_ascii=False)},
        ]))
        for hit in row.get("_高频句命中明细", []) or []:
            line = _hot_training_line(hit.get("句子"), hit.get("所属字段"), text)
            if line:
                lines.append(line)
    if not lines:
        return "no valid rows", 404
    content = "\n".join(lines)
    fname = f"训练集_{time.strftime('%m%d_%H%M')}.jsonl"
    return Response(content, mimetype="application/jsonl",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"})


@structure_bp.route("/convert_excel_to_jsonl", methods=["POST"])
def convert_excel_to_jsonl():
    import openpyxl
    data = request.get_json(force=True) or {}
    path = _clean_path(data.get("excel_path", ""))
    if not path or not os.path.exists(path):
        return jsonify({"error": "文件不存在"}), 400
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        headers = [str(c.value or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1))]
        def col(name):
            return headers.index(name) if name in headers else -1
        lines = []
        struct_count = 0
        hot_count = 0
        if col("文案") >= 0:
            for row in ws.iter_rows(min_row=2, values_only=True):
                text = str(row[col("文案")] or "").strip()
                if not text:
                    continue
                def get(name, fallback=None):
                    i = col(name)
                    v = str(row[i] or "").strip() if i >= 0 else ""
                    if not v and fallback:
                        i2 = col(fallback)
                        v = str(row[i2] or "").strip() if i2 >= 0 else ""
                    return v
                gx_str = get("功效") or get("金句", "卖点")
                bei_shu = get("背书") if col("功效") < 0 and col("金句") < 0 else ""
                if bei_shu:
                    gx_str = "｜".join(filter(None, [gx_str, bei_shu]))
                hooks = [h for h in get("钩子").split("｜") if h.strip()]
                gongxiao = [g for g in gx_str.split("｜") if g.strip()]
                seq = [s for s in get("结构序列").split("→") if s.strip()]
                assistant_out = {
                    "钩子": hooks, "痛点": get("痛点"),
                    "功效": gongxiao, "买点": get("买点"),
                    "促单": get("促单"), "结构序列": seq,
                    "顺序拆解": get("顺序拆解"), "备注": get("备注"),
                }
                lines.append(_jsonl([
                    {"role": "system", "content": stru._STRUCT_SYS.strip()},
                    {"role": "user", "content": text},
                    {"role": "assistant", "content": json.dumps(assistant_out, ensure_ascii=False)},
                ]))
                struct_count += 1

        if "高频句命中明细" in wb.sheetnames:
            ws_hot = wb["高频句命中明细"]
            hot_headers = [str(c.value or "").strip() for c in next(ws_hot.iter_rows(min_row=1, max_row=1))]
            def hcol(name):
                return hot_headers.index(name) if name in hot_headers else -1
            si, fi, ti = hcol("高频句"), hcol("所属字段"), hcol("文案")
            if si >= 0 and fi >= 0:
                for row in ws_hot.iter_rows(min_row=2, values_only=True):
                    line = _hot_training_line(
                        row[si] if si < len(row) else "",
                        row[fi] if fi < len(row) else "",
                        row[ti] if ti >= 0 and ti < len(row) else "",
                    )
                    if line:
                        lines.append(line)
                        hot_count += 1
        elif "高频句归类" in wb.sheetnames:
            ws_hot = wb["高频句归类"]
            hot_headers = [str(c.value or "").strip() for c in next(ws_hot.iter_rows(min_row=1, max_row=1))]
            def hcol(name):
                return hot_headers.index(name) if name in hot_headers else -1
            si, fi = hcol("高频句"), hcol("主要归类")
            if si >= 0 and fi >= 0:
                for row in ws_hot.iter_rows(min_row=2, values_only=True):
                    line = _hot_training_line(
                        row[si] if si < len(row) else "",
                        row[fi] if fi < len(row) else "",
                    )
                    if line:
                        lines.append(line)
                        hot_count += 1
        wb.close()
        if not lines:
            return jsonify({"error": "没有可转换的行（文案列全为空，也没有高频句归类数据）"}), 400
        fname = f"训练集_{time.strftime('%m%d_%H%M')}.jsonl"
        return Response("\n".join(lines), mimetype="application/jsonl",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}",
                                 "X-Row-Count": str(len(lines)),
                                 "X-Struct-Row-Count": str(struct_count),
                                 "X-Hot-Row-Count": str(hot_count)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
