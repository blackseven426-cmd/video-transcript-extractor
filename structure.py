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

from config import DEEPSEEK_KEY, DEEPSEEK_MODEL, DEEPSEEK_PROXY, STRUCTURE_MODEL

PROXY = {"http": DEEPSEEK_PROXY, "https": DEEPSEEK_PROXY} if DEEPSEEK_PROXY else None

FIELDS = ["钩子", "痛点", "功效", "买点", "促单"]
_MAX_SOURCE_TEXT_CHARS = 12000
_MAX_USER_MESSAGE_CHARS = 18000
_MAX_CASE_TEXT_CHARS = 700
_MAX_CASE_OUTPUT_CHARS = 1200
_MAX_HOT_SENTENCES = 60
_STRUCTURE_MAX_TOKENS = 4096
_STRUCTURE_MAX_ATTEMPTS = 3
_STRUCTURE_REQUEST_TIMEOUT = (10, 35)
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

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


def _build_structure_request(text, hot_sentences=None, case_examples=None):
    """保留完整原文，超长时优先缩减参考案例和高频句。"""
    source = str(text or "").strip()
    if len(source) > _MAX_SOURCE_TEXT_CHARS:
        raise ValueError(
            f"文案过长（{len(source)} 字符，单条最多 {_MAX_SOURCE_TEXT_CHARS} 字符），请拆分后再结构化"
        )

    sys_prompt = _STRUCT_SYS
    user_msg = source
    notices = []
    remaining = _MAX_USER_MESSAGE_CHARS - len(user_msg)

    case_lines = []
    for index, example in enumerate(case_examples or [], 1):
        assistant = example.get("assistant") or {}
        block = (
            f"案例{index}原文：{str(example.get('text') or '')[:_MAX_CASE_TEXT_CHARS]}\n"
            f"案例{index}标准输出：{json.dumps(assistant, ensure_ascii=False)[:_MAX_CASE_OUTPUT_CHARS]}"
        )
        if len(block) + 2 > remaining:
            break
        case_lines.append(block)
        remaining -= len(block) + 2
    if case_lines:
        sys_prompt += _CASE_ADDENDUM
        user_msg += "\n\n【历史标准案例】\n" + "\n".join(case_lines)
    if case_examples and len(case_lines) < len(case_examples):
        notices.append(f"案例参考已从 {len(case_examples)} 条缩减为 {len(case_lines)} 条")

    hot_lines = []
    for sentence in (hot_sentences or [])[:_MAX_HOT_SENTENCES]:
        line = f"- {str(sentence).strip()}"
        if not line.strip() or len(line) + 1 > remaining:
            break
        hot_lines.append(line)
        remaining -= len(line) + 1
    if hot_lines:
        sys_prompt += _HOT_ADDENDUM
        user_msg += "\n\n【高频句参考清单】\n" + "\n".join(hot_lines)
    if hot_sentences and len(hot_lines) < len(hot_sentences):
        notices.append(f"高频句参考已从 {len(hot_sentences)} 条缩减为 {len(hot_lines)} 条")
    return sys_prompt, user_msg, "；".join(notices)


def _normalize_sequence(value):
    if isinstance(value, list):
        labels = [str(item).strip() for item in value]
    else:
        labels = re.split(r"(?:→|->|｜|\||,|，|、|\s)+", str(value or ""))
    return [label for label in labels if label in FIELDS]


def _parse_structure_content(content, text, hot_sentences=None):
    match = re.search(r"\{.*\}", str(content or ""), re.S)
    if not match:
        raise ValueError("DeepSeek 返回内容不是 JSON")
    data = json.loads(match.group())
    if not isinstance(data, dict):
        raise ValueError("DeepSeek JSON 不是对象")

    out = {}
    for field in FIELDS:
        value = data.get(field, []) if field in ("钩子", "功效") else data.get(field, "")
        if isinstance(value, list):
            out[field] = "｜".join(str(item).strip() for item in value if str(item).strip())
        else:
            out[field] = str(value or "").strip()
    sequence = _normalize_sequence(data.get("结构序列", ""))
    if not sequence:
        raise ValueError("DeepSeek 返回缺少有效的“结构序列”")
    if not any(out.values()) and not data.get("顺序拆解"):
        raise ValueError("DeepSeek 返回的结构内容为空")
    out["结构序列"] = "→".join(sequence)
    out["顺序拆解"] = _format_ordered_segments(text, data, out)
    out["备注"] = str(data.get("备注", "") or "").strip()
    if hot_sentences:
        hits = _normalize_hot_hits(text, data.get("高频句命中", []))
        out["_高频句命中明细"] = hits
        out["高频句命中"] = _format_hot_hits(hits)
    return out


def _is_cancelled(is_cancelled):
    return bool(is_cancelled and is_cancelled())


def _retry_delay_seconds(response, attempt):
    """优先遵循服务端的 Retry-After，再以指数退避错开同批请求。"""
    retry_after = ""
    try:
        retry_after = response.headers.get("Retry-After", "")
    except AttributeError:
        pass
    try:
        return max(0.0, min(float(retry_after), 60.0))
    except (TypeError, ValueError):
        return (2 ** (attempt + 1)) + random.uniform(0, 1)


def _wait_before_retry(response, attempt, is_cancelled, delay=None):
    deadline = time.monotonic() + (delay if delay is not None else _retry_delay_seconds(response, attempt))
    while True:
        if _is_cancelled(is_cancelled):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.25, remaining))


def _http_error_message(status_code):
    labels = {
        429: "请求过于频繁",
        500: "DeepSeek 服务异常",
        502: "DeepSeek 网关异常",
        503: "DeepSeek 服务繁忙",
        504: "DeepSeek 响应超时",
    }
    return f"HTTP {status_code}" + (f"（{labels[status_code]}）" if status_code in labels else "")


def structure_one(text, hot_sentences=None, case_examples=None, is_cancelled=None, on_retry=None):
    empty = {f: "" for f in FIELDS}
    empty["结构序列"] = ""
    empty["顺序拆解"] = ""
    empty["备注"] = ""
    if hot_sentences:
        empty["高频句命中"] = ""
    if not text or not text.strip():
        return empty
    if _is_cancelled(is_cancelled):
        empty["_error"] = "任务已停止"
        return empty
    if not DEEPSEEK_KEY:
        empty["_error"] = "服务器未配置 DEEPSEEK_API_KEY"
        return empty
    last_err = ""
    last_http_status = None
    try:
        sys_prompt, user_msg, prompt_notice = _build_structure_request(text, hot_sentences, case_examples)
    except ValueError as error:
        empty["_error"] = str(error)
        return empty
    for attempt in range(_STRUCTURE_MAX_ATTEMPTS):
        if _is_cancelled(is_cancelled):
            empty["_error"] = "任务已停止"
            return empty
        try:
            retry_hint = "" if not attempt else "\n\n【重试要求】必须输出完整 JSON，且“结构序列”必须为非空标签数组。"
            r = _req.post(
                "https://api.deepseek.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
                json={
                    "model": STRUCTURE_MODEL,
                    "max_tokens": _STRUCTURE_MAX_TOKENS,
                    "response_format": {"type": "json_object"},
                    "thinking": {"type": "disabled"},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_msg + retry_hint},
                    ],
                },
                proxies=PROXY,
                timeout=_STRUCTURE_REQUEST_TIMEOUT,
            )
            if r.status_code != 200:
                last_http_status = r.status_code
                last_err = _http_error_message(r.status_code)
                if r.status_code not in _RETRYABLE_STATUS_CODES:
                    break
                if attempt + 1 < _STRUCTURE_MAX_ATTEMPTS:
                    delay = _retry_delay_seconds(r, attempt)
                    if on_retry:
                        on_retry(
                            f"{last_err}，约 {max(1, int(delay + 0.999))} 秒后重试"
                            f"（{attempt + 1}/{_STRUCTURE_MAX_ATTEMPTS - 1}）"
                        )
                    if _wait_before_retry(r, attempt, is_cancelled, delay):
                        continue
                continue
            last_http_status = None
            j = r.json()
            choice = j["choices"][0]
            content = str(choice["message"].get("content") or "").strip()
            if not content:
                finish_reason = choice.get("finish_reason") or "unknown"
                raise ValueError(f"DeepSeek 返回空内容（finish_reason={finish_reason}）")
            out = _parse_structure_content(content, text, hot_sentences)
            if prompt_notice:
                out["_notice"] = prompt_notice
            return out
        except _req.Timeout:
            last_http_status = None
            last_err = "DeepSeek 请求超时"
            if attempt + 1 < _STRUCTURE_MAX_ATTEMPTS:
                delay = _retry_delay_seconds(None, attempt)
                if on_retry:
                    on_retry(
                        f"{last_err}，约 {max(1, int(delay + 0.999))} 秒后重试"
                        f"（{attempt + 1}/{_STRUCTURE_MAX_ATTEMPTS - 1}）"
                    )
                if _wait_before_retry(None, attempt, is_cancelled, delay):
                    continue
        except Exception as e:
            last_http_status = None
            last_err = str(e)
            if attempt + 1 < _STRUCTURE_MAX_ATTEMPTS:
                delay = _retry_delay_seconds(None, attempt)
                if on_retry:
                    on_retry(
                        f"结构化响应异常，约 {max(1, int(delay + 0.999))} 秒后重试"
                        f"（{attempt + 1}/{_STRUCTURE_MAX_ATTEMPTS - 1}）"
                    )
                if _wait_before_retry(None, attempt, is_cancelled, delay):
                    continue
    if _is_cancelled(is_cancelled):
        empty["_error"] = "任务已停止"
        return empty
    if last_http_status in _RETRYABLE_STATUS_CODES:
        last_err += f"，已重试 {_STRUCTURE_MAX_ATTEMPTS - 1} 次，请稍后重试"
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
