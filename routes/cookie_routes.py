import os
from flask import Blueprint, request, jsonify
from config import BASE_DIR

cookie_bp = Blueprint("cookie", __name__)
COOKIE_FILE = os.path.join(BASE_DIR, "data", "douyin_cookie.txt")


@cookie_bp.route("/api/cookies/douyin", methods=["POST"])
def receive_douyin_cookie():
    data = request.get_json(silent=True) or {}
    cookie = (data.get("cookie") or "").strip()
    if not cookie:
        return jsonify(ok=False, msg="cookie 为空"), 400
    os.makedirs(os.path.dirname(COOKIE_FILE), exist_ok=True)
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(cookie)
    return jsonify(ok=True, msg=f"已保存（{cookie.count('=') } 项）")
