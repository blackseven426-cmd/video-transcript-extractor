import os
import csv
import json
import hmac
from functools import wraps

import openpyxl
from flask import session, request, jsonify, redirect, url_for

from config import USERS_FILE


def _platform_users():
    raw = os.getenv("PLATFORM_USERS", "admin:admin123")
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


def check_password(username, password):
    expected = _platform_users().get(username)
    return bool(expected) and hmac.compare_digest(expected, password or "")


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
    return task and (task["user"] == session.get("user") or session.get("user") == "admin")
