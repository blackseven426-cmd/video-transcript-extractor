import os
import time

from flask import Blueprint, request, session, redirect, url_for, jsonify, send_from_directory

from config import UPLOAD_DIR
from auth import check_password, _platform_users, _save_platform_users, _parse_user_table

auth_bp = Blueprint("auth_bp", __name__)


@auth_bp.before_app_request
def require_login_for_app():
    if request.endpoint in ("auth_bp.login", "auth_bp.serve_login"):
        return None
    # 静态文件不拦截
    if request.path.startswith("/web/"):
        return None
    if not session.get("user"):
        if request.path == "/":
            return redirect(url_for("auth_bp.serve_login"))
        return jsonify({"error": "请先登录"}), 401
    return None


@auth_bp.route("/login", methods=["GET"])
def serve_login():
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "login.html"
    )


@auth_bp.route("/login", methods=["POST"])
def login():
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    if check_password(username, password):
        session["user"] = username
        return redirect("/")
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "login.html"
    )


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth_bp.serve_login"))


@auth_bp.route("/users")
def users():
    if session.get("user") != "admin":
        return jsonify({"error": "仅管理员可用"}), 403
    return jsonify({"users": sorted(_platform_users().keys())})


@auth_bp.route("/upload_users", methods=["POST"])
def upload_users():
    if session.get("user") != "admin":
        return jsonify({"error": "仅管理员可用"}), 403
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".xlsx", ".xls", ".csv")):
        return jsonify({"error": "请上传 xlsx/xls/csv 用户表"}), 400
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = os.path.splitext(f.filename)[1].lower()
    save_path = os.path.join(UPLOAD_DIR, f"用户表_{time.strftime('%m%d_%H%M%S')}{ext}")
    f.save(save_path)
    try:
        new_users = _parse_user_table(save_path)
        if not new_users:
            return jsonify({"error": "未识别到账号和密码列，请使用表头：账号、密码"}), 400
        users = _platform_users()
        users.update(new_users)
        _save_platform_users(users)
        return jsonify({"ok": True, "count": len(new_users), "users": sorted(users.keys())})
    except Exception as e:
        return jsonify({"error": f"解析失败: {e}"}), 400
