"""
文案结构化模块（DeepSeek 逐条拆解）
- structure_one(text): 把一条口播文案拆成 钩子/痛点/卖点/背书/促单 + 结构序列
- summarize_templates(...): 基于一批结构化结果，提炼可复用脚本模板
"""
import re
import json
import time
import random
import requests as _req
import os

ENABLE_DEEPSEEK = os.getenv("ENABLE_DEEPSEEK", "1").strip().lower() in ("1", "true", "yes", "on")
DEEPSEEK_KEY = (os.getenv("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_KEY", "")) if ENABLE_DEEPSEEK else ""
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
DEEPSEEK_PROXY = os.getenv("DEEPSEEK_PROXY", "").strip()
PROXY = {"http": DEEPSEEK_PROXY, "https": DEEPSEEK_PROXY} if DEEPSEEK_PROXY else None

FIELDS = ["钩子", "痛点", "功效", "买点", "促单"]

_STRUCT_SYS = """你是带货短视频文案结构分析师。把用户给的口播文案按功能拆解，严格只输出 JSON，不要任何解释。

【字段定义与边界】
- 钩子：抓注意力的句子。常见形式：反常识断言、悬念提问、反问+反差、夸张反差。
  输出为 JSON 数组，按原文出现顺序排列，每个钩子单独一条，不要合并；无钩子填 []。
- 痛点：用户的困扰或失败经验，描述"问题/为什么传统方式不行/不解决会怎样"。包括衰老焦虑（"断崖式衰老""斑点显老"）、效果失败（"敷完打回原形"）、肤况问题（"皮肤黑黄""斑斑点点"）。
  注意："以前贵/以前心疼"不是痛点，归促单。
- 功效：产品核心差异化主张，由多个短小精悍的功效/卖点短语组成（"抑扬顿挫的功效组合"）。
  输出为 JSON 数组，每个短语独立一条。提取原则：只取让人记住的核心功效词组，不取解释性长句。
  例原文"它是淡斑焕亮白嫩，多效合一的作弊神器，专门针对经常熬夜皮肤黑黄等问题"
  → 输出 ["淡斑焕亮白嫩", "多效合一", "作弊神器", "专门针对熬夜皮肤黑黄"]
  无功效填 []。
- 买点：使用场景、适用人群、具体用法、用后效果（感官描述/效果展示）。回答"谁应该用 / 怎么用 / 用完什么感觉"。
  例："18岁一天一次，25岁每天两次，30岁每天三次""每天晚上2分钟""第二天脸蛋就像泡过温泉"
- 促单：价格优惠、赠品、限时、库存紧张、催买话术、福利清单。
  包括："以前贵现在便宜""库存有限""一定要用起来""姐妹们赶紧冲"等。

【裁缝视频识别】
千川常见"裁缝视频"：把多段短视频/直播切片拼接成一个。识别信号：
1. 文案中段出现新的反问/反常识/反差句
2. 中段突然切换话题或重新提问
3. 同样的卖点反复出现两次以上

如果识别到：
- "备注"字段填："裁缝视频：含 N 段拼接"
- 钩子数组按原文顺序包含每段的钩子
否则"备注"填空字符串。

【摘取规则】
- 所有字段必须从原文连续摘取，不要改写、不要概括（功效数组的每一项也必须是原文原话）。
- 非数组字段在文案里出现多段，用全角"｜"连接。
- 字段在文案里没有就填空字符串（数组字段填 []）。
- 必须先按原文从前到后切语义块，再判断每个语义块属于哪个字段；不要先按字段归类再重排。
- 同一字段出现多段时，字段内也必须按原文出现顺序排列。

【结构序列规则】
1. 结构序列必须严格对应原文语义块的先后顺序，从第一句一路排到最后一句。
2. 相邻相同标签合并（"买点→买点"→"买点"），钩子不合并。
3. 长度：单段视频 4~6 段；裁缝视频 6~10 段。超过则合并买点/痛点碎片，保留钩子段。
4. 软约束：尽量让非空字段在序列里出现一次，合并优先级高于覆盖。

【顺序拆解规则】
- 额外输出"顺序拆解"数组，数组里的每一项都是一个原文连续语义块，必须按原文出现顺序排列。
- 每项格式：{"所属字段":"钩子/痛点/功效/买点/促单","原文":"从原文连续摘取的一段话"}。
- "顺序拆解"是给人工复核看的，必须尽量覆盖主要文案路径，不要按字段分组。

【输出 JSON 结构】
{"钩子":["..."],"痛点":"...","功效":["..."],"买点":"...","促单":"...","结构序列":["钩子","痛点","功效","买点","促单"],"顺序拆解":[{"所属字段":"钩子","原文":"..."}],"备注":""}

【示例1：单段视频】
原文：姐妹们别再乱买面膜了，脸干起皮还卡粉的看过来，这款含玻尿酸和积雪草，多效合一，上脸冰冰凉凉，今天第二件半价，一定要冲。
输出：
{"钩子":["姐妹们别再乱买面膜了"],"痛点":"脸干起皮还卡粉","功效":["含玻尿酸和积雪草","多效合一"],"买点":"上脸冰冰凉凉","促单":"今天第二件半价｜一定要冲","结构序列":["钩子","痛点","功效","买点","促单"],"顺序拆解":[{"所属字段":"钩子","原文":"姐妹们别再乱买面膜了"},{"所属字段":"痛点","原文":"脸干起皮还卡粉"},{"所属字段":"功效","原文":"这款含玻尿酸和积雪草，多效合一"},{"所属字段":"买点","原文":"上脸冰冰凉凉"},{"所属字段":"促单","原文":"今天第二件半价，一定要冲"}],"备注":""}

【示例2：裁缝视频（真实案例）】
原文：千万不要挑战在开春连续用一个月的谷雨美白油霜，不然我怕闺蜜见面都不敢跟你合照，女人有斑点是很显老的，有斑点的姐妹你就用这个，18岁一天一次，25岁每天两次，30岁每天三次，皮肤特别黑特别黄还斑斑点点的一定要尽早用起来，因为它和普通护肤品可不一样，它是淡斑焕亮白嫩多效合一的作弊神器，专门针对经常熬夜皮肤黑黄等问题，特别是每天只睡五六个小时的姐妹，每天晚上2分钟就够了，第二天的脸蛋就像在法国温泉水里刚刚泡过澡一样，库存有限千万别错过。
输出：
{"钩子":["千万不要挑战在开春连续用一个月的谷雨美白油霜，不然我怕闺蜜见面都不敢跟你合照","女人有斑点是很显老的"],"痛点":"18岁一天一次，25岁每天两次，30岁每天三次，皮肤特别黑特别黄还斑斑点点的一定要尽早用起来","功效":["淡斑焕亮白嫩","多效合一","作弊神器","专门针对熬夜皮肤黑黄等问题"],"买点":"特别是每天只睡五六个小时的姐妹，每天晚上2分钟就够了，第二天的脸蛋就像在法国温泉水里刚刚泡过澡一样","促单":"库存有限千万别错过","结构序列":["钩子","钩子","痛点","功效","买点","促单"],"备注":"裁缝视频：含 2 段拼接"}
"""


_HOT_ADDENDUM = """

【高频句命中标注】
用户消息末尾附带了"高频句参考清单"，是从大量竞品视频统计出的高频话术。
逐条检查原文是否包含这些高频句（核心表述相同即算命中，允许小幅省略或语序微调）。
在输出 JSON 中增加字段：
"高频句命中": [{"句子":"命中的高频句原文","所属字段":"钩子/痛点/功效/买点/促单"}]
命中列表必须按高频句在原文中出现的先后顺序排列，不要按所属字段分组。
无命中填 []。"""


_CASE_ADDENDUM = """

【历史标准案例参考】
用户消息末尾附带了若干条历史标准案例。它们是人工修正或历史确认过的结构化结果。
请只学习这些案例的字段边界、拆解粒度、顺序拆解风格和 JSON 格式，不要复制案例里的具体产品词或句子。
当前文案仍然必须从当前原文连续摘取，不能使用案例中不存在于当前原文的内容。"""


def _find_pos(text, snippet):
    snippet = str(snippet or "").strip()
    if not snippet:
        return 10**9
    pos = text.find(snippet)
    if pos >= 0:
        return pos
    compact_text = re.sub(r"\s+", "", text)
    compact_snippet = re.sub(r"\s+", "", snippet)
    pos = compact_text.find(compact_snippet)
    return pos if pos >= 0 else 10**9


def _split_joined(v):
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").split("｜") if x.strip()]


def _format_ordered_segments(text, data, out):
    segs = []
    raw = data.get("顺序拆解", [])
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            label = str(item.get("所属字段", "") or "").strip()
            body = str(item.get("原文", "") or "").strip()
            if label in FIELDS and body:
                segs.append((_find_pos(text, body), label, body))
    if not segs:
        for label in FIELDS:
            for body in _split_joined(out.get(label, "")):
                segs.append((_find_pos(text, body), label, body))
    segs.sort(key=lambda x: x[0])
    return "｜".join(f"{label}：{body}" for _, label, body in segs)


def _normalize_hot_hits(text, hits):
    if not isinstance(hits, list):
        return []
    items = []
    for i, h in enumerate(hits):
        if not isinstance(h, dict) or not h.get("句子"):
            continue
        sent = str(h.get("句子", "") or "").strip()
        field = str(h.get("所属字段", "") or "").strip()
        items.append({
            "句子": sent,
            "所属字段": field if field in FIELDS else "",
            "_pos": _find_pos(text, sent),
            "_idx": i,
        })
    items.sort(key=lambda x: (x["_pos"], x["_idx"]))
    for item in items:
        item.pop("_pos", None)
        item.pop("_idx", None)
    return items


def _format_hot_hits(items):
    if isinstance(items, list):
        return "｜".join(
            f"{h.get('句子', '')}[{h.get('所属字段', '')}]"
            for h in items if isinstance(h, dict) and h.get("句子")
        )
    return ""


def structure_one(text, hot_sentences=None, case_examples=None):
    empty = {f: "" for f in FIELDS}
    empty["结构序列"] = ""
    empty["顺序拆解"] = ""
    empty["备注"] = ""
    if hot_sentences:
        empty["高频句命中"] = ""
    if not text or not text.strip():
        return empty
    if not DEEPSEEK_KEY:
        empty["_error"] = "服务器未配置 DEEPSEEK_API_KEY"
        return empty
    last_err = ""
    sys_prompt = _STRUCT_SYS
    user_msg = text
    if case_examples:
        sys_prompt += _CASE_ADDENDUM
        lines = ["\n\n【历史标准案例】"]
        for i, ex in enumerate(case_examples[:5], 1):
            assistant = ex.get("assistant") or {}
            lines.append(f"案例{i}原文：{str(ex.get('text') or '')[:900]}")
            lines.append("案例{i}标准输出：".format(i=i) + json.dumps(assistant, ensure_ascii=False)[:1800])
        user_msg += "\n".join(lines)
    if hot_sentences:
        sys_prompt += _HOT_ADDENDUM
        user_msg += "\n\n【高频句参考清单】\n" + "\n".join(f"- {s}" for s in hot_sentences[:100])
    for attempt in range(3):
        try:
            r = _req.post(
                "https://api.deepseek.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
                json={
                    "model": DEEPSEEK_MODEL,
                    "max_tokens": 32000,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_msg},
                    ],
                },
                proxies=PROXY,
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
            out = {}
            for f in FIELDS:
                val = data.get(f, []) if f in ("钩子", "功效") else data.get(f, "")
                if isinstance(val, list):
                    out[f] = "｜".join(str(x).strip() for x in val if x)
                else:
                    out[f] = str(val or "").strip()
            seq = data.get("结构序列", "")
            if isinstance(seq, list):
                seq = "→".join(str(x) for x in seq)
            out["结构序列"] = str(seq or "")
            out["顺序拆解"] = _format_ordered_segments(text, data, out)
            out["备注"] = str(data.get("备注", "") or "").strip()
            if hot_sentences:
                hits = _normalize_hot_hits(text, data.get("高频句命中", []))
                out["_高频句命中明细"] = hits
                out["高频句命中"] = _format_hot_hits(hits)
            return out
        except Exception as e:
            last_err = str(e)
            time.sleep(2 ** attempt + random.random())
    empty["_error"] = last_err
    return empty


_TEMPLATE_SYS = "你是带货短视频脚本专家，擅长从大量竞品文案里提炼可复用的脚本框架。"


def summarize_templates(seq_counter, samples):
    """
    if not DEEPSEEK_KEY:
        raise RuntimeError("服务器未配置 DEEPSEEK_API_KEY")
    seq_counter: [(结构序列字符串, 次数), ...]
    samples: 每种主流结构的一条代表文案 [(结构序列, 文案), ...]
    返回 AI 总结的 Markdown 文本
    """
    lines = ["【结构序列分布】（数字为条数）"]
    for seq, cnt in seq_counter[:20]:
        lines.append(f"{cnt}　{seq}")
    lines.append("\n【代表文案】")
    for seq, txt in samples[:8]:
        lines.append(f"[{seq}] {txt[:120]}")
    corpus = "\n".join(lines)
    task = (
        "\n\n基于以上竞品文案的结构分布和代表样本，提炼 2-4 套最常用、可直接套用的带货脚本模板。"
        "每套模板用 Markdown 给出：模板名称、适用场景、结构公式（如 钩子→痛点→卖点→促单）、"
        "每个环节的写法要点和一句示范话术。简洁可执行。"
    )
    r = _req.post(
        "https://api.deepseek.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
        json={
            "model": DEEPSEEK_MODEL,
            "max_tokens": 10000,
            "messages": [
                {"role": "system", "content": _TEMPLATE_SYS},
                {"role": "user", "content": corpus + task},
            ],
        },
        proxies=PROXY,
        timeout=120,
    )
    j = r.json()
    if "choices" not in j:
        raise RuntimeError(f"DeepSeek 返回异常：{str(j)[:200]}")
    return j["choices"][0]["message"]["content"].strip()
