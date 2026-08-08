import os
import re
import time

import openpyxl
from openpyxl.styles import Alignment
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import DOUYIN_COOKIE_PATH, YGJ_TOKEN
from db import update_task
from task_queue import _jobs
from services.excel_parser import _clean_path, parse_excel_fast, parse_douyin_excel, parse_ygj_excel
from services.video import make_f2_config
from services.ygj_video import extract_ygj_video_id, fetch_ygj_detail
from services.asr_proc import process_one
from services.visual_review import write_source_manifest


def _safe_sheet_title(name, used):
    base = re.sub(r'[\[\]\:\*\?\/\\]', "_", str(name or "文案")).strip() or "文案"
    base = base[:31]
    title = base
    i = 2
    while title in used:
        suffix = f"_{i}"
        title = (base[:31 - len(suffix)] + suffix) if len(base) + len(suffix) > 31 else base + suffix
        i += 1
    used.add(title)
    return title


def _write_extract_sheet(ws, rows, cols):
    from services.excel_format import beautify_worksheet
    ws.append(cols)
    for r in rows:
        ws.append(["" if c == "封面" else r.get(c, "") for c in cols])
    cover_col = openpyxl.utils.get_column_letter(cols.index("封面") + 1)
    for i, r in enumerate(rows, start=2):
        cp = r.get("封面")
        cell = ws[f"{cover_col}{i}"]
        if cp:
            cell.value = "查看封面"
            cell.hyperlink = "file:///" + cp.replace("\\", "/")
            cell.style = "Hyperlink"
    beautify_worksheet(ws)
    ws.auto_filter.ref = ws.dimensions
    if "素材ID" in cols:
        media_col = openpyxl.utils.get_column_letter(cols.index("素材ID") + 1)
        ws.column_dimensions[media_col].hidden = True


def run_extraction(job_id, config):
    job = _jobs[job_id]
    q   = job["queue"]

    def log(msg, level="info"):
        q.put({"type": "log", "level": level, "msg": msg})

    try:
        excel_path   = _clean_path(config.get("excel_path", ""))
        out_dir      = config["out_dir"]
        limit        = int(config["limit"])
        punct_mode   = config.get("punct_mode", "ai")
        concurrency  = int(config.get("concurrency", 3))
        date_from    = config.get("date_from", "").strip()
        date_to      = config.get("date_to", "").strip()

        os.makedirs(out_dir, exist_ok=True)
        os.makedirs(os.path.join(out_dir, "covers"), exist_ok=True)
        source_type = config.get("source_type", "direct")
        if source_type in {"douyin", "douyin_links", "feigua"}:
            from services.video import _read_browser_cookie
            cookie_path = (config.get("cookie_path", "") or DOUYIN_COOKIE_PATH).strip()
            has_browser_cookie = bool(_read_browser_cookie())
            if not has_browser_cookie and (not cookie_path or not os.path.exists(cookie_path)):
                log("抖音模式需要有效的 cookie（请安装浏览器插件或配置 cookie 文件）", "error")
                job["status"] = "error"; q.put({"type": "done"}); return
            f2cfg = make_f2_config(cookie_path or "", out_dir)
            items = []
            seen_urls = set()
            if source_type == "douyin_links":
                parsed_items = [
                    {"url": url, "title": "", "keyword": "", "product": "文案", "metadata": {}}
                    for url in (config.get("douyin_urls") or [])[:limit]
                ]
                log(f"读取直接粘贴的抖音链接，共 {len(parsed_items)} 条...")
            else:
                sheets_filter = config.get("sheets_filter") or None
                sf_desc = f"，sheet：{'/'.join(sheets_filter)}" if sheets_filter else ""
                label = "飞瓜易投表" if source_type == "feigua" else "抖音表"
                log(f"解析{label}，读取 {limit} 条{sf_desc}...")
                parsed_items = parse_douyin_excel(excel_path, limit, sheets_filter=sheets_filter)
            for it in parsed_items:
                if it["url"] in seen_urls:
                    continue
                seen_urls.add(it["url"])
                items.append({"source_type": "douyin", "url": it["url"],
                              "title": it["title"], "keyword": it["keyword"],
                              "product": it.get("product", ""), "brand": it.get("brand", ""),
                              "metadata": it.get("metadata", {}), "f2cfg": f2cfg})
        elif source_type == "local":
            items = [
                {
                    "source_type": "local",
                    "local_path": entry.get("path", ""),
                    "title": entry.get("name", "") or os.path.basename(entry.get("path", "")),
                }
                for entry in (config.get("local_files") or [])[:limit]
                if entry.get("path")
            ]
            log(f"读取本地视频，共 {len(items)} 条...")
        elif source_type == "ygj":
            token = (config.get("ygj_token") or YGJ_TOKEN).strip()
            if not token:
                log("云管家模式需要填写 token，或在服务器配置 YGJ_TOKEN", "error")
                job["status"] = "error"; q.put({"type": "done"}); return
            log(f"解析云管家详情页表，读取 {limit} 条...")
            items = []
            seen_ids = set()
            for it in parse_ygj_excel(excel_path, limit):
                vid = extract_ygj_video_id(it.get("detail_url"))
                if not vid or vid in seen_ids:
                    continue
                seen_ids.add(vid)
                try:
                    detail = fetch_ygj_detail(vid, token)
                except Exception as e:
                    log(f"云管家详情获取失败 id={vid}: {e}", "error")
                    continue
                items.append({
                    "source_type": "ygj",
                    "video_id": vid,
                    "detail_url": it.get("detail_url", ""),
                    "c_url": detail.get("videoUrl", ""),
                    "title": detail.get("title") or it.get("title", ""),
                    "category": detail.get("categoryName", ""),
                    "type_name": detail.get("typeName", ""),
                    "duration": detail.get("duration", ""),
                    "cover_remote": detail.get("coverUrl", ""),
                })
        else:
            rng = f"，时间 {date_from or '不限'} ~ {date_to or '不限'}" if (date_from or date_to) else ""
            log(f"解析 Excel，读取 {limit} 条{rng}...")
            rows_data, hl_map = parse_excel_fast(excel_path, limit, date_from, date_to)
            items = []
            seen_urls = set()
            for r_idx, cells in rows_data:
                c_url = hl_map.get(f"C{r_idx}", "")
                b_url = hl_map.get(f"B{r_idx}", "")
                if c_url and c_url not in seen_urls:
                    seen_urls.add(c_url)
                    items.append({"source_type": "direct", "r_idx": r_idx, "c_url": c_url, "b_url": b_url, "cells": cells})

        log(f"共 {len(items)} 条，并发数 {concurrency}，开始处理")
        q.put({"type": "total", "total": len(items)})
        update_task(job_id, total=len(items), done=0)

        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = {
                executor.submit(process_one, item, i, len(items), job, out_dir, punct_mode): item
                for i, item in enumerate(items, 1)
            }
            for future in as_completed(futures):
                if job.get("stop"):
                    executor.shutdown(wait=False, cancel_futures=True)
                    log("已停止", "warn")
                    break
                try:
                    future.result()
                except Exception as e:
                    log(f"任务异常: {e}", "error")

        if job.get("media_records"):
            manifest_path = write_source_manifest(out_dir, job["media_records"])
            log(f"✓ 已保存画面审核时间轴: {os.path.basename(manifest_path)}", "success")

        if job["results"]:
            saved_paths = []
            if source_type == "douyin":
                cols = ["封面", "产品", "标题", "抖音链接", "关键词", "文案", "素材ID"]
                groups = {}
                for r in job["results"]:
                    groups.setdefault(r.get("产品") or "文案", []).append(r)
                used_files = set()
                for product, rows in groups.items():
                    file_base = re.sub(r'[\\/:*?"<>|]', "_", str(product or "文案")).strip()[:80] or "文案"
                    fname = file_base + ".xlsx"
                    suffix = 2
                    while fname in used_files:
                        fname = f"{file_base}_{suffix}.xlsx"
                        suffix += 1
                    used_files.add(fname)
                    wb = openpyxl.Workbook()
                    ws = wb.active
                    ws.title = _safe_sheet_title(product, set())
                    _write_extract_sheet(ws, rows, cols)
                    out_path = os.path.join(out_dir, fname)
                    wb.save(out_path)
                    saved_paths.append(out_path)
                    log(f"✓ 已保存: {fname}（{len(rows)} 条）", "success")
            elif source_type in {"douyin_links", "feigua", "local"}:
                cols = ["封面", "品牌", "产品", "标题", "抖音链接", "关键词"]
                if source_type == "feigua":
                    cols += [
                        "排名", "发布时间", "时长", "跑量分", "预估曝光", "互动量",
                        "点赞", "评论", "分享", "收藏", "互动率", "投放平台",
                        "投放类型", "推广品类",
                    ]
                cols += ["文案", "素材ID"]
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "文案"
                _write_extract_sheet(ws, job["results"], cols)
                out_path = os.path.join(out_dir, f"文案提取结果_{time.strftime('%m%d_%H%M')}.xlsx")
                wb.save(out_path)
                saved_paths.append(out_path)
                log(f"✓ Excel 已保存: {out_path}", "success")
            elif source_type == "ygj":
                cols = ["封面", "标题", "抖音链接", "三级类目", "二级类目", "时长", "文案", "素材ID"]
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "文案"
                _write_extract_sheet(ws, job["results"], cols)
                out_path = os.path.join(out_dir, f"文案提取结果_{time.strftime('%m%d_%H%M')}.xlsx")
                wb.save(out_path)
                saved_paths.append(out_path)
                log(f"✓ Excel 已保存: {out_path}", "success")
            else:
                cols = ["封面", "曝光", "时间", "三级类目", "二级类目", "一级类目", "抖音链接", "文案", "素材ID"]
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "文案"
                _write_extract_sheet(ws, job["results"], cols)
                out_path = os.path.join(out_dir, f"文案提取结果_{time.strftime('%m%d_%H%M')}.xlsx")
                wb.save(out_path)
                saved_paths.append(out_path)
                log(f"✓ Excel 已保存: {out_path}", "success")
            primary = saved_paths[0] if saved_paths else ""
            job["out_path"] = primary
            job["out_paths"] = saved_paths
            update_task(job_id, out_path=primary)

        job["status"] = "done"
        update_task(job_id, status="done", done=len(job["results"]), out_path=job.get("out_path", ""))
        q.put({"type": "done"})

    except Exception as e:
        log(f"任务出错: {e}", "error")
        job["status"] = "error"
        update_task(job_id, status="error", error=str(e), done=len(job.get("results", [])))
        q.put({"type": "done"})
