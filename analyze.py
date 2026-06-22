"""
文案高频分析模块
- A 精确高频句：按句末标点切完整句，统计出现在多少条视频中
- B 高频短语：jieba 词级 n-gram，子串去重，找高频话术片段

可作为模块被网页调用：analyze_texts(texts) -> {"sentences": [...], "phrases": [...]}
也可命令行运行：python analyze.py 结果Excel路径
"""
import re
import sys
import os
import time

import jieba
import openpyxl
from openpyxl.styles import Alignment, Font
from collections import Counter, defaultdict


def _parse_exposure(v):
    """把 '14,813,064' 这类曝光值解析成整数"""
    if v is None:
        return 0
    s = re.sub(r"[^\d]", "", str(v))
    return int(s) if s else 0

# 轻量单字停用词（短语首尾若全是这些则丢弃）
_STOP = set("的了是我你他她它们这那有就都也要把被在和与跟啊呀吧呢吗嘛哦呵嗯个啦着过给对会能想说看")

jieba.setLogLevel(20)


def _split_full_sentences(text):
    """切成话术分句。口播文案句末标点(。！？)极少、整段全是逗号，
    所以连同逗号、顿号一起切，得到 10-20 字的自然话术单元才能统计高频。"""
    parts = re.split(r"[。！？!?；;，,、\n]+", text or "")
    return [p.strip(" .…~～-—") for p in parts if p.strip()]


def _norm(s):
    """归一化：去所有空白，用作精确句的统计 key"""
    return re.sub(r"\s+", "", s)


def _word_ngrams(words, nmin=2, nmax=6):
    """词级 n-gram，返回 {(短语, 词数)} 去重集合"""
    grams = set()
    L = len(words)
    for n in range(nmin, nmax + 1):
        for i in range(L - n + 1):
            seg = words[i:i + n]
            phrase = "".join(seg)
            if 4 <= len(phrase) <= 24:
                grams.add((phrase, n))
    return grams


def _is_junk_phrase(p):
    """短语首尾都是停用字、或几乎不含实词，视为垃圾片段"""
    if len(p) < 4:
        return True
    if p[0] in _STOP and p[-1] in _STOP:
        return True
    return False


def analyze_texts(items, top_sentences=150, top_phrases=250, min_videos=3):
    """
    items: [(文案, 曝光数), ...]（每条 = 一个视频）；也兼容纯文案字符串列表
    返回 {"total": N, "sentences": [...], "phrases": [...]}
    - 出现视频数：包含该句/短语的视频数（每视频算一次）
    - 曝光总和：这些视频的曝光之和
    - 曝光ARPU：曝光总和 / 出现视频数
    - 均按「曝光总和」降序排列
    sentences 元组：(句, 出现视频数, 曝光总和, 曝光ARPU, 占比%)
    phrases  元组：(片段, 字数, 出现视频数, 曝光总和, 曝光ARPU, 占比%)
    """
    # 兼容旧调用（纯字符串列表）
    norm_items = []
    for it in items:
        if isinstance(it, (list, tuple)):
            norm_items.append((it[0], it[1] if len(it) > 1 else 0))
        else:
            norm_items.append((it, 0))
    norm_items = [(t, e) for t, e in norm_items if t and t.strip()]
    total = len(norm_items)
    if total == 0:
        return {"total": 0, "sentences": [], "phrases": []}

    threshold = max(min_videos, int(total * 0.003))

    # ── A 精确高频句 ──
    sent_df = Counter()
    sent_exp = defaultdict(int)
    for text, exp in norm_items:
        seen = set()
        for s in _split_full_sentences(text):
            key = _norm(s)
            if 5 <= len(key) <= 40:
                seen.add(key)
        for key in seen:
            sent_df[key] += 1
            sent_exp[key] += exp

    sentences = [(s, c, sent_exp[s], round(sent_exp[s] / c), round(c / total * 100, 2))
                 for s, c in sent_df.items() if c >= threshold]
    sentences.sort(key=lambda x: (-x[1], -x[2]))  # 出现视频数降序（同次数再按曝光）
    sentences = sentences[:top_sentences]

    # ── B 高频短语 n-gram ──
    phrase_df = Counter()
    phrase_exp = defaultdict(int)
    for text, exp in norm_items:
        seen = set()
        for clause in re.split(r"[。！？!?；;，,、\n\s]+", text):
            clause = clause.strip()
            if len(clause) < 4:
                continue
            words = jieba.lcut(clause)
            for phrase, n in _word_ngrams(words):
                seen.add(phrase)
        for phrase in seen:
            phrase_df[phrase] += 1
            phrase_exp[phrase] += exp

    # 候选：达到阈值且非垃圾；按频次降序、同频次长短语优先（利于子串去重）
    cand = [(p, c) for p, c in phrase_df.items()
            if c >= threshold and not _is_junk_phrase(p)]
    cand.sort(key=lambda x: (-x[1], -len(x[0])))

    kept = []
    for p, c in cand:
        redundant = False
        for kp, kc in kept:
            if p != kp and p in kp and c <= kc / 0.9:
                redundant = True
                break
        if not redundant:
            kept.append((p, c))
        if len(kept) >= top_phrases * 2:  # 多留些候选，最后按曝光排序再截断
            break

    phrases = [(p, len(p), c, phrase_exp[p], round(phrase_exp[p] / c), round(c / total * 100, 2))
               for p, c in kept]
    phrases.sort(key=lambda x: (-x[2], -x[3]))  # 出现视频数降序（同次数再按曝光）
    phrases = phrases[:top_phrases]

    return {"total": total, "sentences": sentences, "phrases": phrases}


def read_texts_from_excel(path, text_col="文案", dedup_col=None, exp_col="曝光", product_filter=None):
    """
    从结果 Excel 读取 (文案, 曝光) 列表。
    dedup_col：若指定（如"抖音链接"），按该列去重，同一值只保留第一条。
    product_filter：若指定（如["蚕丝蛋白","软膜"]），只保留「产品」列在此列表内的行。
    返回 (items, dup_count)，items = [(文案, 曝光数int), ...]
    """
    wb = openpyxl.load_workbook(path, read_only=True)
    prod_set = set(product_filter) if product_filter else None
    items = []
    seen = set()
    dup = 0
    found_text_col = False
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            try:
                header = [c for c in next(rows)]
            except StopIteration:
                continue
            if text_col not in header:
                continue
            found_text_col = True
            ti = header.index(text_col)
            di = header.index(dedup_col) if (dedup_col and dedup_col in header) else None
            ei = header.index(exp_col) if (exp_col and exp_col in header) else None
            pi = header.index("产品") if "产品" in header else None
            for row in rows:
                if ti >= len(row) or not row[ti]:
                    continue
                pv = str(row[pi]) if (pi is not None and pi < len(row) and row[pi]) else ws.title
                if prod_set and pv not in prod_set:
                    continue
                if di is not None and di < len(row):
                    key = row[di]
                    if key:
                        if key in seen:
                            dup += 1
                            continue
                        seen.add(key)
                exp = _parse_exposure(row[ei]) if (ei is not None and ei < len(row)) else 0
                items.append((str(row[ti]), exp))
        if not found_text_col:
            headers = []
            if wb.worksheets:
                try:
                    headers = [c for c in next(wb.active.iter_rows(max_row=1, values_only=True))]
                except StopIteration:
                    headers = []
            raise ValueError(f"未找到列「{text_col}」，现有列：{headers}")
    finally:
        wb.close()
    return items, dup


def save_analysis_excel(result, out_path):
    """把分析结果写成 Excel（两个 sheet）"""
    wb = openpyxl.Workbook()
    bold = Font(bold=True)

    ws1 = wb.active
    ws1.title = "精确高频句"
    ws1.append(["高频句", "出现视频数", "曝光总和", "曝光ARPU", "占比%"])
    for c in ws1[1]:
        c.font = bold
    for s, cnt, exp, arpu, pct in result["sentences"]:
        ws1.append([s, cnt, exp, arpu, pct])
    ws1.column_dimensions["A"].width = 60
    for cell in ws1["A"][1:]:
        cell.alignment = Alignment(wrap_text=True)

    ws2 = wb.create_sheet("高频短语")
    ws2.append(["话术片段", "字数", "出现视频数", "曝光总和", "曝光ARPU", "占比%"])
    for c in ws2[1]:
        c.font = bold
    for p, ln, cnt, exp, arpu, pct in result["phrases"]:
        ws2.append([p, ln, cnt, exp, arpu, pct])
    ws2.column_dimensions["A"].width = 40

    wb.save(out_path)
    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        # 无参数时跑自测样本，验证算法逻辑
        sample = [
            ("家人们先别划走，今天这个面霜真的绝了，用完皮肤嫩得不行，三二一上链接", 1000000),
            ("姐妹们别划走，这个面霜我用了一个月，皮肤状态好到爆，赶紧三二一上链接", 500000),
            ("我跟你讲，这个价格全网最低，错过今天就没有了，先别划走", 3000000),
            ("我跟你讲，这个真的是闭眼入，用完皮肤嫩得不行，错过今天就没有了", 200000),
            ("家人们，今天给大家带来一个好东西，三二一上链接，手慢无", 800000),
        ]
        res = analyze_texts(sample, min_videos=2)
        print("样本数:", res["total"])
        print("\n=== 精确高频句（曝光降序）===")
        for s, c, exp, arpu, p in res["sentences"]:
            print(f"  出现{c} 曝光{exp:,} ARPU{arpu:,} {p}%  {s}")
        print("\n=== 高频短语（曝光降序）===")
        for ph, ln, c, exp, arpu, p in res["phrases"]:
            print(f"  出现{c} 曝光{exp:,} ARPU{arpu:,}  {ph}")
        sys.exit(0)

    excel_path = sys.argv[1]
    print(f"读取文案：{excel_path}")
    items, dup = read_texts_from_excel(excel_path, dedup_col="抖音链接")
    print(f"共 {len(items)} 条文案（按抖音链接去重，去掉 {dup} 条重复），分析中...")
    res = analyze_texts(items)
    out = os.path.join(os.path.dirname(excel_path),
                       f"文案分析_{time.strftime('%m%d_%H%M')}.xlsx")
    save_analysis_excel(res, out)
    print(f"✓ 已保存：{out}")
    print(f"  精确高频句 {len(res['sentences'])} 条，高频短语 {len(res['phrases'])} 条")
