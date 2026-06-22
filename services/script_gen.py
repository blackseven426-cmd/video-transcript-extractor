"""
脚本生成模块（素材库排列组合 + DeepSeek 句式移植）
- parse_library(path): 解析结构化 Excel → 按字段分桶的素材库 + 结构序列分布
- register_library(path): 解析并缓存素材库，返回 lib_id
- run_script_gen(job_id, config): 采样组合 → DeepSeek 改写为本品脚本 → 输出 Excel
"""
import os
import re
import json
import time
import math
import uuid
import random
import threading

import requests as _req
import openpyxl
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import SCRIPT_GEN_KEY, SCRIPT_GEN_MODEL, DEEPSEEK_PROXIES
from db import update_task
from task_queue import _jobs
from services.excel_parser import _clean_path

FIELDS = ["钩子", "痛点", "功效", "买点", "促单"]
SKIP_SHEETS = {"高频句归类", "高频句命中明细"}
HOT_BOOST = 1.6
MAX_LIBS = 20

_libraries = {}
_lib_lock = threading.Lock()


# ── 素材库解析 ──

def _parse_exposure(v):
    s = str(v or "").replace(",", "").strip()
    m = re.search(r"\d+(?:\.\d+)?", s)
    if not m:
        return 0
    try:
        n = float(m.group())
    except ValueError:
        return 0
    if "万" in s:
        n *= 10000
    return int(n)


def _parse_hot_hits(cell):
    out = []
    for part in str(cell or "").split("｜"):
        s = re.sub(r"\[(?:钩子|痛点|功效|买点|促单)?\]$", "", part.strip()).strip()
        if s:
            out.append(s)
    return out


def parse_library(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    agg = {f: {} for f in FIELDS}
    seq_counter = Counter()
    rows_used = 0
    try:
        for ws in wb.worksheets:
            if ws.title in SKIP_SHEETS:
                continue
            it = ws.iter_rows(values_only=True)
            try:
                header = [str(c or "").strip() for c in next(it)]
            except StopIteration:
                continue
            if "文案" not in header or not any(f in header for f in FIELDS):
                continue
            idx = {h: i for i, h in enumerate(header)}
            for row in it:
                def cell(name):
                    i = idx.get(name)
                    return row[i] if i is not None and i < len(row) else ""
                if not str(cell("文案") or "").strip():
                    continue
                rows_used += 1
                exposure = _parse_exposure(cell("曝光"))
                link = str(cell("抖音链接") or "").strip()
                hot_hits = _parse_hot_hits(cell("高频句命中")) if "高频句命中" in idx else []
                seq = str(cell("结构序列") or "").strip()
                if seq:
                    seq_counter[seq] += 1
                for f in FIELDS:
                    for seg in str(cell(f) or "").split("｜"):
                        seg = seg.strip()
                        if len(seg) < 3:
                            continue
                        rec = agg[f].get(seg)
                        if rec is None:
                            rec = agg[f][seg] = {"text": seg, "count": 0, "exposure": 0, "hot": False, "link": link}
                        rec["count"] += 1
                        rec["exposure"] += exposure
                        if not rec["hot"] and any(h in seg or seg in h for h in hot_hits):
                            rec["hot"] = True
    finally:
        wb.close()
    fields = {}
    sid = 0
    for f in FIELDS:
        items = []
        for rec in agg[f].values():
            sid += 1
            rec["id"] = f"s{sid}"
            rec["weight"] = (1 + math.log10(1 + rec["exposure"])) * rec["count"] * (HOT_BOOST if rec["hot"] else 1.0)
            items.append(rec)
        items.sort(key=lambda x: -x["weight"])
        fields[f] = items
    return {"fields": fields, "sequences": seq_counter.most_common(), "rows": rows_used}


def register_library(path):
    lib = parse_library(path)
    lib_id = uuid.uuid4().hex[:12]
    with _lib_lock:
        if len(_libraries) >= MAX_LIBS:
            for k, _ in sorted(_libraries.items(), key=lambda kv: kv[1].get("_ts", 0))[:len(_libraries) - MAX_LIBS + 1]:
                _libraries.pop(k, None)
        lib["_ts"] = time.time()
        lib["_path"] = path
        _libraries[lib_id] = lib
    return lib_id, lib


def get_library(lib_id):
    return _libraries.get(lib_id)


# ── 组合采样 ──

def _weighted_pick(pool, exclude_ids):
    cands = [s for s in pool if s["id"] not in exclude_ids] or pool
    if not cands:
        return None
    total = sum(s["weight"] for s in cands)
    r = random.uniform(0, total)
    acc = 0.0
    for s in cands:
        acc += s["weight"]
        if acc >= r:
            return s
    return cands[-1]


def _plan_sequences(seq_list, n):
    """seq_list: [(序列字符串, 出现次数)]，按出现次数比例分配 n 条脚本，每种序列至少 1 条"""
    if not seq_list:
        return []
    total = sum(c for _, c in seq_list) or len(seq_list)
    plan = []
    for seq, cnt in seq_list:
        plan += [seq] * max(1, round(n * cnt / total))
    random.shuffle(plan)
    if len(plan) < n:
        plan += [seq_list[0][0]] * (n - len(plan))
    return plan[:n]


def _build_combos(plan, pools):
    combos = []
    used_hooks = set()
    for i, seq in enumerate(plan, 1):
        labels = [s for s in seq.split("→") if s in FIELDS and pools.get(s)]
        if not labels:
            continue
        combo = []
        used_in_script = set()
        for label in labels:
            exclude = used_in_script | (used_hooks if label == "钩子" else set())
            seg = _weighted_pick(pools[label], exclude)
            if seg is None:
                continue
            used_in_script.add(seg["id"])
            if label == "钩子":
                used_hooks.add(seg["id"])
            combo.append((label, seg))
        if combo:
            combos.append((i, combo))
    return combos


# ── DeepSeek 生成 ──

_GEN_SYS = """你是带货短视频口播脚本专家。用户会提供：①我们产品的信息卡；②目标结构序列；③每个环节对应的竞品高转化素材句。
任务：参考素材句的句式、节奏和情绪写法，为我们的产品写一条完整口播脚本。严格只输出 JSON，不要任何解释。

【铁律】
1. 素材句来自其他产品的爆款视频，句式骨架已被市场验证：尽量保留每句的句式结构、语气词、节奏和反差感，只把其中的产品名、品类、成分、功效等产品相关内容替换成我们产品的。
2. 产品事实（名称/品类/成分/功效/人群/用法/价格）只能来自产品信息卡，禁止编造；素材句里属于竞品的功效、成分、价格一律不得保留。
3. 信息卡"可用功效"之外的功效承诺一个都不能写；"禁用词"里的词绝对不能出现。
4. 按目标结构序列组织全文，环节之间衔接自然，口语化、适合真人口播，避免书面语。
5. 全文 {wmin}~{wmax} 字。

【输出 JSON 格式】
{{"脚本":"完整连贯的口播文案","分段":[{{"环节":"钩子","内容":"..."}}],"字数":123}}
"分段"按结构序列逐环节给出，所有分段拼接起来应等于完整脚本。"""

_PRODUCT_FIELDS = [
    ("name", "产品名称"), ("category", "品类"), ("ingredients", "核心成分"),
    ("benefits", "可用功效（只能用这些）"), ("audience", "适用人群"),
    ("usage", "使用方法/场景"), ("offer", "价格机制/优惠"),
    ("selling_points", "其他卖点"), ("banned", "禁用词"),
]


def _product_card_text(p):
    lines = ["【产品信息卡】"]
    for key, label in _PRODUCT_FIELDS:
        v = str(p.get(key) or "").strip()
        if v:
            lines.append(f"{label}：{v}")
    return "\n".join(lines)


def _gen_one_script(product, combo, wmin, wmax):
    labels = [l for l, _ in combo]
    lines = [_product_card_text(product), "", "【目标结构】" + "→".join(labels), "", "【素材句】"]
    for label, seg in combo:
        lines.append(f"[{label}] {seg['text']}")
    user_msg = "\n".join(lines)
    last_err = ""
    for attempt in range(3):
        try:
            r = _req.post(
                "https://api.deepseek.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {SCRIPT_GEN_KEY}", "Content-Type": "application/json"},
                json={
                    "model": SCRIPT_GEN_MODEL,
                    "max_tokens": 16000,
                    "messages": [
                        {"role": "system", "content": _GEN_SYS.format(wmin=wmin, wmax=wmax)},
                        {"role": "user", "content": user_msg},
                    ],
                },
                proxies=DEEPSEEK_PROXIES,
                timeout=180,
            )
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                time.sleep(2 ** attempt + random.random())
                continue
            j = r.json()
            content = j["choices"][0]["message"]["content"]
            m = re.search(r"\{.*\}", content, re.S)
            data = json.loads(m.group()) if m else {}
            script = str(data.get("脚本") or "").strip()
            if not script:
                last_err = "模型未返回脚本内容"
                continue
            segs = data.get("分段") or []
            seg_text = "｜".join(
                f"{s.get('环节', '')}：{s.get('内容', '')}"
                for s in segs if isinstance(s, dict) and s.get("内容")
            )
            return {"脚本": script, "分段": seg_text, "字数": len(re.sub(r"[\s，。！？、：；…—~～,.!?;:“”‘’-]", "", script))}
        except Exception as e:
            last_err = str(e)
            time.sleep(2 ** attempt + random.random())
    return {"_error": last_err}


# ── 任务入口 ──

def run_script_gen(job_id, config):
    job = _jobs[job_id]
    q = job["queue"]

    def log(m, l="info"):
        q.put({"type": "log", "level": l, "msg": m})

    def fail(msg):
        log(msg, "error")
        job["status"] = "error"
        update_task(job_id, status="error", error=msg)
        q.put({"type": "done"})

    try:
        if not SCRIPT_GEN_KEY:
            fail("服务器未配置脚本生成 API Key（SCRIPT_GEN_API_KEY 或 DEEPSEEK_API_KEY）"); return
        lib = get_library(config.get("lib_id") or "")
        if not lib:
            path = _clean_path(config.get("excel_path", ""))
            if not path or not os.path.exists(path):
                fail("素材库已失效，请重新点「解析素材库」"); return
            _, lib = register_library(path)

        selected = config.get("selected") or {}
        pools = {}
        for f in FIELDS:
            items = lib["fields"].get(f, [])
            ids = selected.get(f)
            if ids is not None:
                idset = set(ids)
                items = [s for s in items if s["id"] in idset]
            pools[f] = items
        if not pools.get("钩子"):
            fail("钩子素材为空，至少要勾选 1 条钩子"); return

        product = config.get("product") or {}
        if not str(product.get("name") or "").strip():
            fail("产品信息卡缺少产品名称"); return

        seq_count_map = dict(lib["sequences"])
        seqs_cfg = [s.strip() for s in (config.get("sequences") or []) if s.strip()]
        if seqs_cfg:
            seq_list = [(s, seq_count_map.get(s, 1)) for s in seqs_cfg]
        else:
            seq_list = lib["sequences"][:5] or [("钩子→痛点→功效→买点→促单", 1)]

        n = max(1, min(int(config.get("count") or 10), 100))
        wmin = int(config.get("word_min") or 150)
        wmax = int(config.get("word_max") or 280)
        conc = max(1, min(int(config.get("concurrency") or 5), 20))

        combos = _build_combos(_plan_sequences(seq_list, n), pools)
        total = len(combos)
        if not total:
            fail("没有可用的素材组合，请检查素材勾选和结构序列"); return

        log("素材池：" + "，".join(f"{f} {len(pools[f])} 条" for f in FIELDS))
        log(f"共生成 {total} 条脚本，模型 {SCRIPT_GEN_MODEL}，并发 {conc}，目标 {wmin}~{wmax} 字")
        q.put({"type": "total", "total": total})

        def work(item):
            i, combo = item
            while job.get("paused") and not job.get("stop"):
                time.sleep(0.5)
            if job.get("stop"):
                return
            res = _gen_one_script(product, combo, wmin, wmax)
            row = {
                "序号": i,
                "结构序列": "→".join(l for l, _ in combo),
                "脚本": res.get("脚本", ""),
                "分段": res.get("分段", ""),
                "字数": res.get("字数", ""),
                "素材组合": "｜".join(f"{l}：{seg['text']}" for l, seg in combo),
                "_combo": combo,
                "_error": res.get("_error", ""),
            }
            with job["lock"]:
                job["results"].append(row)
                done = len(job["results"])
            if row["_error"]:
                log(f"[{done}/{total}] 第 {i} 条生成失败：{row['_error']}", "error")
            else:
                log(f"[{done}/{total}] {row['结构序列']}（{row['字数']} 字）")
            q.put({"type": "result", "row": {k: v for k, v in row.items() if not k.startswith("_")}, "current": done})

        with ThreadPoolExecutor(max_workers=conc) as ex:
            futs = [ex.submit(work, it) for it in combos]
            for f in as_completed(futs):
                if job.get("stop"):
                    ex.shutdown(wait=False, cancel_futures=True); log("已停止", "warn"); break
                try:
                    f.result()
                except Exception as e:
                    log(f"异常: {e}", "error")

        rows = sorted(job["results"], key=lambda r: r["序号"])
        if any(r.get("脚本") for r in rows):
            base_dir = os.path.dirname(lib.get("_path") or "") or os.getcwd()
            out = os.path.join(base_dir, f"脚本生成_{time.strftime('%m%d_%H%M')}.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "生成脚本"
            cols = ["序号", "结构序列", "脚本", "字数", "分段", "素材组合"]
            ws.append(cols)
            for r in rows:
                ws.append([r.get(c, "") for c in cols])
            ws.column_dimensions["C"].width = 70
            ws.column_dimensions["E"].width = 50
            ws.column_dimensions["F"].width = 50
            ws2 = wb.create_sheet("素材引用")
            ws2.append(["脚本序号", "环节", "素材原句", "出现次数", "曝光总和", "高频句", "来源链接"])
            for r in rows:
                for label, seg in r.get("_combo", []):
                    ws2.append([r["序号"], label, seg["text"], seg["count"], seg["exposure"], "是" if seg["hot"] else "", seg["link"]])
            ws2.column_dimensions["C"].width = 50
            ws2.auto_filter.ref = ws2.dimensions
            wb.save(out)
            job["out_path"] = out
            update_task(job_id, status="done", out_path=out, total=total, done=len(rows))
            log(f"✓ 已保存: {out}", "success")
        else:
            update_task(job_id, status="error", error="全部生成失败")
        job["status"] = "done"
        q.put({"type": "done"})
    except Exception as e:
        fail(f"任务出错: {e}")
