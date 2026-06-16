import math

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter


HEADER_FILL = PatternFill("solid", fgColor="E8EEF7")
HEADER_FONT = Font(bold=True, color="1F2E4D")
THIN = Side(border_style="thin", color="D6DBE3")
CELL_BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

WRAP_TOP = Alignment(wrap_text=True, vertical="top")
WRAP_CENTER = Alignment(wrap_text=True, vertical="center", horizontal="center")

DEFAULT_MIN_WIDTH = 8
DEFAULT_MAX_WIDTH = 60
LONG_TEXT_WIDTH = 50  # 文案这类长文本列固定宽度

# 这些列保持窄，不参与按内容撑宽
NARROW_OVERRIDES = {
    "封面": 12,
    "曝光": 12,
    "时间": 12,
    "时长": 10,
    "命中次数": 10,
}

LONG_TEXT_COLS = {"文案", "命中文案示例", "顺序拆解", "备注", "标题"}


def _text_visual_width(s):
    """中文字符按 2 算，其它按 1"""
    if s is None:
        return 0
    s = str(s)
    w = 0
    for ch in s:
        w += 2 if ord(ch) > 127 else 1
    return w


def _estimate_col_width(header, values):
    if header in NARROW_OVERRIDES:
        return NARROW_OVERRIDES[header]
    if header in LONG_TEXT_COLS:
        return LONG_TEXT_WIDTH
    max_w = _text_visual_width(header)
    for v in values:
        if v is None:
            continue
        s = str(v)
        # 多行取最长一行
        line_w = max((_text_visual_width(line) for line in s.splitlines()), default=0)
        if line_w > max_w:
            max_w = line_w
        if max_w >= DEFAULT_MAX_WIDTH:
            break
    return max(DEFAULT_MIN_WIDTH, min(DEFAULT_MAX_WIDTH, int(max_w * 1.15) + 2))


def _estimate_row_height(row_values, col_widths):
    """按各列内容估算需要的行数，行高 = max_lines * 15"""
    max_lines = 1
    for v, w in zip(row_values, col_widths):
        if v is None:
            continue
        s = str(v)
        if not s:
            continue
        # 文本可用宽度（去除一点边距），单位为可见字符数
        usable = max(1, w - 1)
        for raw_line in s.splitlines() or [s]:
            line_w = _text_visual_width(raw_line)
            lines = max(1, math.ceil(line_w / usable))
            if lines > max_lines:
                max_lines = lines
    return min(15 * max_lines + 4, 409)  # Excel 单行高度上限


def beautify_worksheet(ws, header_centered=False, freeze_first_col=False):
    """对已写入数据的 worksheet 进行美化：列宽自适应、自动换行、行高估算、表头样式、冻结首行"""
    if ws.max_row < 1:
        return
    headers = [c.value for c in ws[1]]
    n_cols = len(headers)

    # 收集每列数据
    cols_data = [[] for _ in range(n_cols)]
    for row in ws.iter_rows(min_row=2, values_only=True):
        for i in range(n_cols):
            if i < len(row):
                cols_data[i].append(row[i])

    # 计算列宽
    col_widths = []
    for i, h in enumerate(headers):
        w = _estimate_col_width(h, cols_data[i])
        col_widths.append(w)
        ws.column_dimensions[get_column_letter(i + 1)].width = w

    # 表头样式
    for cell in ws[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = WRAP_CENTER
        cell.border = CELL_BORDER

    # 数据单元格：自动换行 + 顶对齐 + 行高估算
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for cell in row:
            if cell.alignment is None or not cell.alignment.wrap_text:
                cell.alignment = WRAP_TOP
            cell.border = CELL_BORDER
        values = [c.value for c in row]
        ws.row_dimensions[row[0].row].height = _estimate_row_height(values, col_widths)

    # 表头行高固定 22
    ws.row_dimensions[1].height = 22

    # 冻结首行（+ 可选首列）
    if freeze_first_col:
        ws.freeze_panes = "B2"
    else:
        ws.freeze_panes = "A2"
