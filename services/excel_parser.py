import re
import zipfile
from xml.etree import ElementTree as ET

NS = {
    "ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def _clean_path(p):
    return (p or "").strip().strip('"').strip("'").strip()


def _cell_value(c, shared):
    t = c.get("t", "")
    if t == "inlineStr":
        return "".join(x.text or "" for x in c.findall(".//ss:t", NS))
    v = c.find("ss:v", NS)
    if v is None or v.text is None:
        return ""
    return shared[int(v.text)] if t == "s" else v.text


def _rel_target_path(target):
    target = (target or "").lstrip("/")
    return target if target.startswith("xl/") else "xl/" + target


def _header_name(value):
    return re.sub(r"\s+", "", str(value or "")).strip()


def _header_column(headers, *names):
    wanted = {_header_name(name) for name in names}
    for col, header in headers.items():
        if _header_name(header) in wanted:
            return col
    return ""


def detect_excel_source_type(path):
    """按首行表头识别批量素材表；无法识别时保持旧版内网直链表。"""
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as f:
                for si in ET.parse(f).findall(".//ss:si", NS):
                    shared.append("".join(t.text or "" for t in si.findall(".//ss:t", NS)))
        for sheet_file in sorted(
            name for name in zf.namelist()
            if name.startswith("xl/worksheets/sheet") and "_rels" not in name
        ):
            with zf.open(sheet_file) as f:
                root = ET.parse(f).getroot()
            first_row = root.find(".//ss:sheetData/ss:row", NS)
            if first_row is None:
                continue
            headers = {
                _header_name(_cell_value(cell, shared))
                for cell in first_row.findall("ss:c", NS)
                if _cell_value(cell, shared)
            }
            if ({"素材标题", "链接"} <= headers
                    or {"投放平台", "推广品牌"} <= headers):
                return "feigua"
            if "抖音链接" in headers or ({"标题", "关键词"} <= headers):
                return "douyin"
    return "direct"


def parse_excel_fast(path, limit, date_from="", date_to=""):
    df = date_from or "0000-00-00"
    dt = date_to or "9999-99-99"
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as f:
                for si in ET.parse(f).findall(".//ss:si", NS):
                    shared.append("".join(t.text or "" for t in si.findall(".//ss:t", NS)))

        sheet_file = next(n for n in zf.namelist()
                          if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
        sheet_name = sheet_file.split("/")[-1]
        rel_path = f"xl/worksheets/_rels/{sheet_name}.rels"
        rid_to_url = {}
        if rel_path in zf.namelist():
            with zf.open(rel_path) as f:
                for rel in ET.parse(f).getroot():
                    rid_to_url[rel.get("Id")] = rel.get("Target", "")

        with zf.open(sheet_file) as f:
            root = ET.parse(f).getroot()

        hl_map = {}
        for hl in root.findall(".//ss:hyperlinks/ss:hyperlink", NS):
            rid = hl.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
            hl_map[hl.get("ref", "")] = rid_to_url.get(rid, "")

        rows_data = []
        for row_el in root.findall(".//ss:sheetData/ss:row", NS):
            r_idx = int(row_el.get("r", 0))
            if r_idx == 1:
                continue
            if len(rows_data) >= limit:
                break
            cells = {}
            for c in row_el.findall("ss:c", NS):
                coord = c.get("r", "")
                col = "".join(ch for ch in coord if ch.isalpha())
                cells[col] = _cell_value(c, shared)
            e = cells.get("E", "")
            if not (df <= e <= dt):
                continue
            rows_data.append((r_idx, cells))
    return rows_data, hl_map


def excel_summary(path, date_from="", date_to=""):
    df = date_from or "0000-00-00"
    dt = date_to or "9999-99-99"
    with zipfile.ZipFile(path) as zf:
        sheet_file = next(n for n in zf.namelist()
                          if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
        with zf.open(sheet_file) as f:
            root = ET.parse(f).getroot()
    count = 0
    dmin = dmax = None
    for row_el in root.findall(".//ss:sheetData/ss:row", NS):
        if row_el.get("r") == "1":
            continue
        for c in row_el.findall("ss:c", NS):
            if "".join(ch for ch in c.get("r", "") if ch.isalpha()) == "E":
                e = (c.findtext(".//ss:t", default="", namespaces=NS) or "").strip()
                if re.match(r"^\d{4}-\d{2}-\d{2}$", e):
                    if dmin is None or e < dmin:
                        dmin = e
                    if dmax is None or e > dmax:
                        dmax = e
                    if df <= e <= dt:
                        count += 1
                break
    return {"count": count, "date_min": dmin or "", "date_max": dmax or ""}


def parse_douyin_excel(path, limit, sheets_filter=None):
    with zipfile.ZipFile(path) as zf:
        rid_to_file = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            with zf.open("xl/_rels/workbook.xml.rels") as f:
                for r in ET.parse(f).getroot():
                    target = r.get("Target", "")
                    rid_to_file[r.get("Id", "")] = _rel_target_path(target)
        file_to_name = {}
        if "xl/workbook.xml" in zf.namelist():
            WB_NS = {"ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                     "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
            with zf.open("xl/workbook.xml") as f:
                for sh in ET.parse(f).findall(".//ss:sheet", WB_NS):
                    rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                    name = sh.get("name", "")
                    fp = rid_to_file.get(rid, "")
                    if fp:
                        file_to_name[fp] = name

        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as f:
                for si in ET.parse(f).findall(".//ss:si", NS):
                    shared.append("".join(t.text or "" for t in si.findall(".//ss:t", NS)))
        sheets = sorted(n for n in zf.namelist()
                        if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
        items = []
        sheets_set = set(sheets_filter) if sheets_filter else None
        for sf in sheets:
            product_name = file_to_name.get(sf, sf.split("/")[-1].replace(".xml", ""))
            if sheets_set and product_name not in sheets_set:
                continue
            sn = sf.split("/")[-1]
            rid2url = {}
            rel = f"xl/worksheets/_rels/{sn}.rels"
            if rel in zf.namelist():
                with zf.open(rel) as f:
                    for r in ET.parse(f).getroot():
                        rid2url[r.get("Id")] = r.get("Target", "")
            with zf.open(sf) as f:
                root = ET.parse(f).getroot()
            hl = {}
            for h in root.findall(".//ss:hyperlinks/ss:hyperlink", NS):
                rid = h.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                hl[h.get("ref", "")] = rid2url.get(rid, "")
            headers = {}
            for row_el in root.findall(".//ss:sheetData/ss:row", NS):
                r_idx = int(row_el.get("r", 0))
                cells = {}
                for c in row_el.findall("ss:c", NS):
                    col = "".join(ch for ch in c.get("r", "") if ch.isalpha())
                    cells[col] = _cell_value(c, shared)
                if r_idx == 1:
                    headers = {col: _header_name(value) for col, value in cells.items()}
                    continue
                if len(items) >= limit:
                    break
                url_col = _header_column(headers, "抖音链接", "链接", "视频链接", "素材链接") or "B"
                title_col = _header_column(headers, "标题", "素材标题") or "A"
                keyword_col = _header_column(headers, "关键词", "视频标签") or "C"
                brand_col = _header_column(headers, "推广品牌", "品牌")
                product_col = _header_column(headers, "推广商品", "产品")
                url = (hl.get(f"{url_col}{r_idx}", "") or cells.get(url_col, "")).strip()
                if not url or not re.search(r"https?://", url, re.I):
                    continue
                original = {
                    header: cells.get(col, "")
                    for col, header in headers.items()
                    if header
                }
                product = cells.get(product_col, "") if product_col else product_name
                brand = cells.get(brand_col, "") if brand_col else ""
                metadata_names = (
                    "排名", "发布时间", "时长", "跑量分", "预估曝光", "互动量",
                    "点赞", "评论", "分享", "收藏", "预估完播率", "预估5s完播率",
                    "互动率", "投放平台", "投放类型", "推广品类",
                )
                metadata = {name: original.get(name, "") for name in metadata_names}
                if brand:
                    metadata["品牌"] = brand
                items.append({
                    "url": url,
                    "title": cells.get(title_col, ""),
                    "keyword": cells.get(keyword_col, ""),
                    "product": product,
                    "brand": brand,
                    "metadata": metadata,
                })
    return items


def _workbook_sheet_files(zf):
    rid_to_file = {}
    if "xl/_rels/workbook.xml.rels" in zf.namelist():
        with zf.open("xl/_rels/workbook.xml.rels") as f:
            for r in ET.parse(f).getroot():
                target = r.get("Target", "")
                rid_to_file[r.get("Id", "")] = _rel_target_path(target)
    file_to_name = {}
    if "xl/workbook.xml" in zf.namelist():
        WB_NS = {"ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                 "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
        with zf.open("xl/workbook.xml") as f:
            for sh in ET.parse(f).findall(".//ss:sheet", WB_NS):
                rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                name = sh.get("name", "")
                fp = rid_to_file.get(rid, "")
                if fp:
                    file_to_name[fp] = name
    sheets = sorted(n for n in zf.namelist()
                    if n.startswith("xl/worksheets/sheet") and "_rels" not in n)
    return sheets, file_to_name


def parse_ygj_excel(path, limit):
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as f:
                for si in ET.parse(f).findall(".//ss:si", NS):
                    shared.append("".join(t.text or "" for t in si.findall(".//ss:t", NS)))

        items = []
        sheets, file_to_name = _workbook_sheet_files(zf)
        for sf in sheets:
            sheet_name = file_to_name.get(sf, sf.split("/")[-1].replace(".xml", ""))
            sn = sf.split("/")[-1]
            rid2url = {}
            rel = f"xl/worksheets/_rels/{sn}.rels"
            if rel in zf.namelist():
                with zf.open(rel) as f:
                    for r in ET.parse(f).getroot():
                        rid2url[r.get("Id")] = r.get("Target", "")
            with zf.open(sf) as f:
                root = ET.parse(f).getroot()
            hl = {}
            for h in root.findall(".//ss:hyperlinks/ss:hyperlink", NS):
                rid = h.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
                hl[h.get("ref", "")] = rid2url.get(rid, "")
            for row_el in root.findall(".//ss:sheetData/ss:row", NS):
                r_idx = int(row_el.get("r", 0))
                if r_idx == 1:
                    continue
                if len(items) >= limit:
                    break
                cells = {}
                row_links = []
                for c in row_el.findall("ss:c", NS):
                    coord = c.get("r", "")
                    col = "".join(ch for ch in coord if ch.isalpha())
                    value = _cell_value(c, shared)
                    cells[col] = value
                    if coord in hl:
                        row_links.append(hl[coord])
                candidates = row_links + list(cells.values())
                detail_url = next((str(x).strip() for x in candidates
                                   if "ygj.chicmax.net" in str(x) and "video-detail" in str(x)), "")
                if not detail_url:
                    detail_url = next((str(x).strip() for x in candidates
                                       if re.search(r"\b\d{6,}\b", str(x))), "")
                if detail_url:
                    items.append({
                        "detail_url": detail_url,
                        "title": cells.get("A", ""),
                        "sheet": sheet_name,
                        "r_idx": r_idx,
                    })
        return items


def count_ygj(path):
    return len(parse_ygj_excel(path, 1000000))


def count_douyin(path, sheets_filter=None):
    return len(parse_douyin_excel(path, 1000000, sheets_filter=sheets_filter))


def get_sheet_names(path):
    with zipfile.ZipFile(path) as zf:
        rid_to_file = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            with zf.open("xl/_rels/workbook.xml.rels") as f:
                for r in ET.parse(f).getroot():
                    target = r.get("Target", "")
                    rid_to_file[r.get("Id", "")] = _rel_target_path(target)
        sheets = []
        if "xl/workbook.xml" in zf.namelist():
            WB_NS = {"ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                     "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
            with zf.open("xl/workbook.xml") as f:
                for sh in ET.parse(f).findall(".//ss:sheet", WB_NS):
                    name = sh.get("name", "")
                    if name:
                        sheets.append(name)
    return sheets
