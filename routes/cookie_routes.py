import os
from flask import Blueprint, request, jsonify
from config import BASE_DIR

cookie_bp = Blueprint("cookie", __name__)
COOKIE_FILE = os.path.join(BASE_DIR, "data", "douyin_cookie.txt")


def _parse_netscape_txt(text):
    seen = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and "douyin" in parts[0] and parts[5]:
            seen[parts[5]] = parts[6]
    return "; ".join(f"{k}={v}" for k, v in seen.items())


@cookie_bp.route("/api/cookies/douyin", methods=["POST"])
def receive_douyin_cookie():
    data = request.get_json(silent=True) or {}
    cookie = (data.get("cookie") or "").strip()
    if not cookie:
        return jsonify(ok=False, msg="cookie 为空"), 400
    os.makedirs(os.path.dirname(COOKIE_FILE), exist_ok=True)
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(cookie)
    return jsonify(ok=True, msg=f"已保存（{cookie.count('=')} 项）")


@cookie_bp.route("/api/cookies/douyin_file", methods=["POST"])
def receive_douyin_cookie_file():
    f = request.files.get("file")
    if not f:
        return jsonify(ok=False, msg="未收到文件"), 400
    text = f.read().decode("utf-8", errors="ignore")
    if "\t" in text:
        cookie = _parse_netscape_txt(text)
    else:
        cookie = text.strip()
    if not cookie:
        return jsonify(ok=False, msg="未解析到有效 cookie"), 400
    os.makedirs(os.path.dirname(COOKIE_FILE), exist_ok=True)
    with open(COOKIE_FILE, "w", encoding="utf-8") as f2:
        f2.write(cookie)
    return jsonify(ok=True, msg=f"已导入（{cookie.count('=')} 项）")
