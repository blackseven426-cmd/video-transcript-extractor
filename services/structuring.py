import os
import time
import threading

import openpyxl
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from collections import Counter, defaultdict

import structure as stru
from db import update_task
from task_queue import _jobs
from services.case_library import load_case_library, select_similar_cases
from services.excel_format import beautify_worksheet
from services.excel_parser import _clean_path


_DEFAULT_STRUCTURE_CONCURRENCY = 4
_MAX_STRUCTURE_CONCURRENCY = 20


def _normalize_header(v):
    return str(v or "").strip().replace(" ", "").replace("\n", "")


def _read_hot_sentences(path, max_items=500):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out, seen = [], set()
    preferred = ["高频句", "句子", "高频整句", "话术", "话术片段", "高频短语"]
    try:
        sheet_order = sorted(
            wb.worksheets,
            key=lambda ws: 0 if any(k in ws.title for k in ("精确高频句", "高频句", "整句")) else 1,
        )
        for ws in sheet_order:
            rows = ws.iter_rows(values_only=True)
            try:
                headers = [_normalize_header(c) for c in next(rows)]
            except StopIteration:
                continue
            col_idx = None
            for name in preferred:
                if name in headers:
                    col_idx = headers.index(name)
                    break
            if col_idx is None:
                for i, h in enumerate(headers):
                    if any(k in h for k in ("句", "话术", "短语")):
                        col_idx = i
                        break
            if col_idx is None:
                continue
            for row in rows:
                if col_idx >= len(row):
                    continue
                s = str(row[col_idx] or "").strip()
                if not s or s in seen:
                    continue
                seen.add(s)
                out.append(s)
                if len(out) >= max_items:
                    return out
        return out
    finally:
        wb.close()


def _read_result_rows(path, dedup_col="抖音链接"):
    wb = openpyxl.load_workbook(path, read_only=True)
    out, seen = [], set()
    try:
        for ws in wb.worksheets:
            it = ws.iter_rows(values_only=True)
            try:
                header = list(next(it))
            except StopIteration:
                continue
            if "文案" not in header:
                continue
            di = header.index(dedup_col) if (dedup_col and dedup_col in header) else None
            for row in it:
                d = {header[i]: (row[i] if i < len(row) else "") for i in range(len(header))}
                d["_sheet_name"] = ws.title
                d["_row_order"] = len(out)
                if not d.get("文案"):
                    continue
                if di is not None and di < len(row) and row[di]:
                    if row[di] in seen:
                        continue
                    seen.add(row[di])
                out.append(d)
    finally:
        wb.close()
    return out


def _structure_one_job(d, total, job):
    q = job["queue"]
    while job.get("paused") and not job.get("stop"):
        time.sleep(0.5)
    if job.get("stop"):
        return
    text = d.get("文案", "")
    case_examples = select_similar_cases(text, job.get("case_library"), job.get("case_k", 3))
    res = stru.structure_one(
        text,
        hot_sentences=job.get("hot_sentences"),
        case_examples=case_examples,
        is_cancelled=lambda: job.get("stop", False),
        on_retry=lambda message: q.put({"type": "log", "level": "warn", "msg": message}),
    )
    if job.get("stop"):
        return
    row = {
        key: d.get(key, "")
        for key in ["品牌", "产品", "标题", "抖音链接", "文案", "素材ID"]
    }
    row["_sheet_name"] = d.get("_sheet_name", "结构化")
    row["_row_order"] = d.get("_row_order", 0)
    row.update({f: res.get(f, "") for f in stru.FIELDS})
    row["结构序列"] = res.get("结构序列", "")
    row["顺序拆解"] = res.get("顺序拆解", "")
    row["备注"] = res.get("备注", "")
    row["_error"] = res.get("_error", "")
    row["_notice"] = res.get("_notice", "")
    if "高频句命中" in res:
        row["高频句命中"] = res["高频句命中"]
        row["_高频句命中明细"] = res.get("_高频句命中明细", [])
    with job["lock"]:
        job["results"].append(row)
        done = len(job["results"])
    if row["_error"]:
        message, level = f"[{done}/{total}] 结构化失败：{row['_error']}", "error"
    else:
        suffix = f"（{row['_notice']}）" if row["_notice"] else ""
        message, level = f"[{done}/{total}] {row['结构序列']}{suffix}", "info"
    q.put({"type": "log", "level": level, "msg": message})
    q.put({"type": "result", "row": row, "current": done})


def run_structure(job_id, config):
    job = _jobs[job_id]
    q = job["queue"]
    def log(m, l="info"):
        q.put({"type": "log", "level": l, "msg": m})
    try:
        path = _clean_path(config["excel_path"])
        limit = int(config["limit"])
        requested_conc = int(config.get("concurrency") or _DEFAULT_STRUCTURE_CONCURRENCY)
        conc = max(1, min(requested_conc, _MAX_STRUCTURE_CONCURRENCY))
        dedup = config.get("dedup", True)
        if not os.path.exists(path):
            log("结果文件不存在", "error"); job["status"] = "error"; q.put({"type": "done"}); return
        rows = _read_result_rows(path, "抖音链接" if dedup else None)[:limit]
        hot = config.get("hot_sentences") or []
        hot_path = _clean_path(config.get("hot_sentences_path", ""))
        if hot_path:
            if not os.path.exists(hot_path):
                log("高频句表文件不存在", "error"); job["status"] = "error"; q.put({"type": "done"}); return
            hot = _read_hot_sentences(hot_path)
            if not hot:
                log("高频句表中没有识别到高频句列", "error"); job["status"] = "error"; q.put({"type": "done"}); return
        job["hot_sentences"] = hot if hot else None
        if hot:
            log(f"已加载 {len(hot)} 条高频句参考")
        case_path = _clean_path(config.get("case_library_path", ""))
        case_k = int(config.get("case_k") or 3)
        job["case_library"] = None
        job["case_k"] = max(0, min(case_k, 5))
        if case_path:
            if not os.path.exists(case_path):
                log("案例库文件不存在", "error"); job["status"] = "error"; q.put({"type": "done"}); return
            try:
                cases = load_case_library(case_path)
            except Exception as e:
                log(f"案例库读取失败: {e}", "error"); job["status"] = "error"; q.put({"type": "done"}); return
            if not cases:
                log("案例库中没有识别到可用结构化样本", "error"); job["status"] = "error"; q.put({"type": "done"}); return
            job["case_library"] = cases
            log(f"已加载 {len(cases)} 条案例库样本，每条文案参考 TOP {job['case_k']}")
        if requested_conc != conc:
            log(f"结构化并发已限制为 {conc}，避免 DeepSeek 服务繁忙", "warn")
        log(f"共 {len(rows)} 条文案，并发 {conc}，开始结构化（DeepSeek）")
        q.put({"type": "total", "total": len(rows)})
        executor = ThreadPoolExecutor(max_workers=conc)
        pending = {executor.submit(_structure_one_job, d, len(rows), job) for d in rows}
        stopped = False
        while pending:
            if job.get("stop"):
                stopped = True
                for future in pending:
                    future.cancel()
                executor.shutdown(wait=False, cancel_futures=True)
                log("已停止，未开始的文案已取消", "warn")
                break
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                try:
                    future.result()
                except Exception as e:
                    log(f"异常: {e}", "error")
        if not stopped:
            executor.shutdown(wait=True)
        job["seq_counter"] = Counter(r["结构序列"] for r in job["results"] if r.get("结构序列")).most_common()
        if job["results"]:
            base = os.path.splitext(os.path.basename(path))[0]
            out = os.path.join(os.path.dirname(path), f"{base}-结构化.xlsx")
            wb = openpyxl.Workbook()
            cols = ["品牌", "产品", "标题", "抖音链接", "文案", "顺序拆解"] + stru.FIELDS + ["结构序列", "备注", "素材ID"]
            if any(r.get("高频句命中") for r in job["results"]):
                cols.append("高频句命中")
            if any(r.get("_notice") for r in job["results"]):
                cols.append("处理提示")
                for row in job["results"]:
                    row["处理提示"] = row.get("_notice", "")
            if any(r.get("_error") for r in job["results"]):
                cols.append("失败原因")
                for row in job["results"]:
                    row["失败原因"] = row.get("_error", "")
            groups = defaultdict(list)
            for r in sorted(job["results"], key=lambda x: x.get("_row_order", 0)):
                groups[r.get("_sheet_name") or "结构化"].append(r)
            if len(groups) > 1:
                wb.remove(wb.active)
                used = set()
                for sheet_name, rows in groups.items():
                    ws = wb.create_sheet(_safe_sheet_title(sheet_name, used))
                    _write_structure_sheet(ws, rows, cols)
            else:
                ws = wb.active
                ws.title = _safe_sheet_title(next(iter(groups.keys()), "结构化"), set())
                _write_structure_sheet(ws, job["results"], cols)
            if hot:
                _write_hot_sentence_sheets(wb, hot, job["results"])
            wb.save(out); job["out_path"] = out
            log(f"✓ 已保存: {out}", "success")
        job["status"] = "partial" if stopped else "done"
        update_task(
            job_id,
            status=job["status"],
            out_path=job.get("out_path", ""),
            total=len(rows),
            done=len(job["results"]),
        )
        q.put({"type": "done", "status": job["status"]})
    except Exception as e:
        log(f"任务出错: {e}", "error"); job["status"] = "error"
        update_task(job_id, status="error", error=str(e), done=len(job.get("results", [])))
        q.put({"type": "done", "status": "error"})


def _safe_sheet_title(name, used):
    import re
    base = re.sub(r'[\[\]\:\*\?\/\\]', "_", str(name or "结构化")).strip() or "结构化"
    base = base[:31]
    title = base
    i = 2
    while title in used:
        suffix = f"_{i}"
        title = (base[:31 - len(suffix)] + suffix) if len(base) + len(suffix) > 31 else base + suffix
        i += 1
    used.add(title)
    return title


def _write_structure_sheet(ws, rows, cols):
    ws.append(cols)
    for r in sorted(rows, key=lambda x: x.get("_row_order", 0)):
        ws.append([r.get(c, "") for c in cols])
    beautify_worksheet(ws)
    ws.auto_filter.ref = ws.dimensions
    if "素材ID" in cols:
        media_col = openpyxl.utils.get_column_letter(cols.index("素材ID") + 1)
        ws.column_dimensions[media_col].hidden = True


def _write_hot_sentence_sheets(wb, hot_sentences, results):
    field_counts = {s: Counter() for s in hot_sentences}
    total_counts = Counter()
    examples = {}
    details = []

    for row in sorted(results, key=lambda x: x.get("_row_order", 0)):
        text = row.get("文案", "")
        link = row.get("抖音链接", "")
        for hit in row.get("_高频句命中明细", []) or []:
            sent = str(hit.get("句子", "") or "").strip()
            field = str(hit.get("所属字段", "") or "").strip()
            if not sent:
                continue
            if sent not in field_counts:
                field_counts[sent] = Counter()
            if field:
                field_counts[sent][field] += 1
            total_counts[sent] += 1
            examples.setdefault(sent, text)
            details.append([sent, field, link, text])

    ws = wb.create_sheet("高频句归类")
    cols = ["高频句", "主要归类", "命中次数"] + list(stru.FIELDS) + ["命中文案示例"]
    ws.append(cols)
    ordered = list(hot_sentences) + [s for s in total_counts if s not in set(hot_sentences)]
    for sent in ordered:
        counts = field_counts.get(sent, Counter())
        main = counts.most_common(1)[0][0] if counts else ""
        ws.append([sent, main, total_counts.get(sent, 0)] + [counts.get(f, 0) for f in stru.FIELDS] + [examples.get(sent, "")])
    beautify_worksheet(ws)
    ws.auto_filter.ref = ws.dimensions

    ws2 = wb.create_sheet("高频句命中明细")
    ws2.append(["高频句", "所属字段", "抖音链接", "文案"])
    for row in details:
        ws2.append(row)
    beautify_worksheet(ws2)
    ws2.auto_filter.ref = ws2.dimensions
