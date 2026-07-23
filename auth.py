import os
import csv
import json
import hmac
import time
from functools import wraps

import openpyxl
from flask import session, request, jsonify, redirect, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from config import LOGIN_LOCK_SECONDS, LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS, TRUST_PROXY_HEADERS, USERS_FILE
from db import add_security_event


REMIX_TASK_TYPES = frozenset({"remix_final", "split_prepare", "split_export"})
_login_failures = {}


def _platform_users():
    raw = os.getenv("PLATFORM_USERS", "")
    users = {}
    for item in raw.split(","):
        if ":" in item:
            name, pwd = item.split(":", 1)
            name = name.strip()
            if name:
                users[name] = pwd
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users.update(json.load(f))
        except Exception:
            pass
    return users


def _save_platform_users(users):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)


def _parse_user_table(path):
    ext = os.path.splitext(path)[1].lower()
    rows = []
    if ext == ".csv":
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    else:
        wb = openpyxl.load_workbook(path, read_only=True)
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if not raw_rows:
            return {}
        header = [str(v or "").strip() for v in raw_rows[0]]
        rows = [{header[i]: row[i] if i < len(row) else "" for i in range(len(header))} for row in raw_rows[1:]]
    name_keys = {"账号", "用户名", "用户", "username", "user", "name"}
    pwd_keys = {"密码", "password", "pwd"}
    users = {}
    for row in rows:
        norm = {str(k or "").strip().lower(): v for k, v in row.items()}
        username = ""
        password = ""
        for k, v in norm.items():
            if k in name_keys:
                username = str(v or "").strip()
            if k in pwd_keys:
                password = str(v or "").strip()
        if username and password:
            users[username] = password
    return users


def password_is_hashed(value):
    return str(value or "").startswith(("scrypt:", "pbkdf2:", "argon2:"))


def password_hash(password):
    return generate_password_hash(password)


def legacy_password_users():
    return [username for username, value in _platform_users().items() if not password_is_hashed(value)]


def _upgrade_saved_password(username, password):
    if not os.path.exists(USERS_FILE):
        return
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            users = json.load(f)
        if users.get(username) == password:
            users[username] = password_hash(password)
            _save_platform_users(users)
    except Exception:
        pass


def check_password(username, password):
    expected = _platform_users().get(username)
    if not expected:
        return False
    if password_is_hashed(expected):
        try:
            return check_password_hash(expected, password or "")
        except ValueError:
            return False
    matched = hmac.compare_digest(str(expected), password or "")
    if matched:
        _upgrade_saved_password(username, password or "")
    return matched


def client_identity():
    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.remote_addr or "unknown"


def login_is_locked(username):
    key = f"{client_identity()}:{username}"
    state = _login_failures.get(key)
    return bool(state and state.get("locked_until", 0) > time.time())


def register_login_failure(username):
    key, now = f"{client_identity()}:{username}", time.time()
    state = _login_failures.get(key, {"attempts": []})
    attempts = [item for item in state["attempts"] if now - item < LOGIN_WINDOW_SECONDS]
    attempts.append(now)
    locked_until = now + LOGIN_LOCK_SECONDS if len(attempts) >= LOGIN_MAX_FAILURES else 0
    _login_failures[key] = {"attempts": attempts, "locked_until": locked_until}
    return bool(locked_until)


def clear_login_failures(username):
    _login_failures.pop(f"{client_identity()}:{username}", None)


def _remix_only_users():
    return {
        username.strip()
        for username in os.getenv("REMIX_ONLY_USERS", "").split(",")
        if username.strip()
    }


def user_role(username):
    if username == "admin":
        return "admin"
    return "remix_only" if username in _remix_only_users() else "internal"


def is_remix_only():
    username = session.get("user", "")
    return bool(username) and (session.get("role") == "remix_only" or user_role(username) == "remix_only")


def task_is_remix_related(task):
    return bool(task) and task.get("type") in REMIX_TASK_TYPES


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            if request.path.startswith("/api/") or request.path not in ("/", "/login"):
                return jsonify({"error": "请先登录"}), 401
            return redirect(url_for("auth_bp.login"))
        return fn(*args, **kwargs)
    return wrapper


def user_can_access(job_id):
    from db import get_task
    task = get_task(job_id)
    if not task or (task["user"] != session.get("user") and session.get("user") != "admin"):
        return False
    return not is_remix_only() or task_is_remix_related(task)
