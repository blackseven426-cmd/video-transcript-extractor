import os
import time

from flask import Blueprint, request, session, redirect, url_for, jsonify, send_from_directory

from config import MAX_UPLOAD_BYTES, UPLOAD_DIR
from auth import check_password, _platform_users, _save_platform_users, _parse_user_table, is_remix_only, user_can_access, user_role, client_identity, clear_login_failures, login_is_locked, password_hash, register_login_failure
from db import add_security_event

auth_bp = Blueprint("auth_bp", __name__)


@auth_bp.before_app_request
def require_login_for_app():
    if request.endpoint in ("auth_bp.login", "auth_bp.serve_login", "sso_bp.login"):
        return None
    # 静态文件不拦截
    if request.path.startswith("/web/"):
        return None
    if not session.get("user"):
        if request.path == "/":
            return redirect(url_for("auth_bp.serve_login"))
        return jsonify({"error": "请先登录"}), 401
    if not is_remix_only():
        return None

    path = request.path
    if path == "/":
        return redirect("/remix")
    if path in ("/logout", "/workbench"):
        return None
    if path == "/remix" or path.startswith("/remix/") or path.startswith("/api/remix/"):
        return None
    if path == "/tasks":
        return None
    if path.startswith(("/stream/", "/status/", "/stop/", "/pause/", "/resume/", "/download/")):
        task_id = path.rsplit("/", 1)[-1]
        if user_can_access(task_id):
            return None
    return jsonify({"error": "该账号仅可使用混剪工作台"}), 403
    return None


@auth_bp.before_app_request
def reject_cross_origin_mutations():
    # AI Workbench 通过签名且短时有效的表单令牌发起单点登录。
    # 其余跨站写请求仍保持拒绝。
    if request.path == "/sso/login":
        return None
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    origin = request.headers.get("Origin")
    if not origin:
        return None
    if origin.rstrip("/") != request.host_url.rstrip("/"):
        return jsonify({"error": "跨站请求已拒绝"}), 403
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
    if login_is_locked(username):
        add_security_event("login_locked", username, client_identity(), "too_many_failed_attempts")
        return "登录失败次数过多，请 15 分钟后再试", 429
    if check_password(username, password):
        session.clear()
        session["user"] = username
        session["role"] = user_role(username)
        clear_login_failures(username)
        add_security_event("login_success", username, client_identity(), session["role"])
        return redirect("/remix" if session["role"] == "remix_only" else "/")
    locked = register_login_failure(username)
    add_security_event("login_failure", username, client_identity(), "locked" if locked else "invalid_credentials")
    if locked:
        return "登录失败次数过多，请 15 分钟后再试", 429
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "web"),
        "login.html"
    )


@auth_bp.route("/logout", methods=["POST"])
def logout():
    add_security_event("logout", session.get("user", ""), client_identity())
    workbench_url = session.get("workbench_url") if session.get("sso_source") == "ai_workbench" else ""
    session.clear()
    return redirect(workbench_url or url_for("auth_bp.serve_login"))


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
    if f.content_length and f.content_length > MAX_UPLOAD_BYTES:
        return jsonify({"error": "用户表文件过大"}), 413
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = os.path.splitext(f.filename)[1].lower()
    save_path = os.path.join(UPLOAD_DIR, f"用户表_{time.strftime('%m%d_%H%M%S')}{ext}")
    f.save(save_path)
    try:
        new_users = _parse_user_table(save_path)
        if not new_users:
            return jsonify({"error": "未识别到账号和密码列，请使用表头：账号、密码"}), 400
        users = _platform_users()
        users.update({username: password_hash(password) for username, password in new_users.items()})
        _save_platform_users(users)
        add_security_event("users_imported", session.get("user", ""), client_identity(), f"count={len(new_users)}")
        return jsonify({"ok": True, "count": len(new_users), "users": sorted(users.keys())})
    except Exception as e:
        return jsonify({"error": f"解析失败: {e}"}), 400
