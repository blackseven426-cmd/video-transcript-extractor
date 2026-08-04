"""AI Workbench 到 AI HUB 的短时单点登录入口。"""
import base64
import hashlib
import hmac
import json
import re
import time

from flask import Blueprint, current_app, jsonify, redirect, request, session

from auth import client_identity
from config import AI_SUITE_SSO_SECRET, AI_WORKBENCH_URL
from db import add_security_event


sso_bp = Blueprint("sso_bp", __name__)
_SSO_SUB_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SSO_TOKEN_TTL_SECONDS = 60


def _decode_payload(token, secret, now=None):
    """校验 Workbench 签名令牌，返回载荷或抛出 ValueError。"""
    if not token or not secret:
        raise ValueError("missing token or secret")
    try:
        encoded, signature = token.rsplit(".", 1)
    except ValueError as exc:
        raise ValueError("invalid token format") from exc
    try:
        encoded_bytes = encoded.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("invalid token encoding") from exc
    expected = hmac.new(secret.encode("utf-8"), encoded_bytes, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("invalid token signature")
    try:
        padding = "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode((encoded + padding).encode("ascii")))
    except (UnicodeEncodeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid token payload") from exc
    if not isinstance(payload, dict) or payload.get("v") != 1 or payload.get("aud") != "ai-hub":
        raise ValueError("invalid token claims")
    current_time = int(time.time() if now is None else now)
    try:
        expires_at = int(payload.get("exp"))
        issued_at = int(payload.get("iat"))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid token expiry") from exc
    if expires_at <= current_time or expires_at - issued_at > _SSO_TOKEN_TTL_SECONDS:
        raise ValueError("expired token")
    subject = str(payload.get("sub") or "")
    username = str(payload.get("username") or "").strip()
    if not _SSO_SUB_RE.fullmatch(subject) or not username or len(username) > 128:
        raise ValueError("invalid token identity")
    payload["username"] = username
    return payload


@sso_bp.post("/sso/login")
def login():
    if not AI_SUITE_SSO_SECRET:
        current_app.logger.warning("AI Workbench SSO login rejected: shared secret is not configured")
        return jsonify({"error": "AI HUB 尚未配置 Workbench 单点登录"}), 503
    try:
        payload = _decode_payload(request.form.get("token", ""), AI_SUITE_SSO_SECRET)
    except ValueError:
        return jsonify({"error": "单点登录凭证无效或已过期，请返回工作台重试"}), 401

    user = str(payload["username"]).strip()
    session.clear()
    session["user"] = user
    session["display_name"] = str(payload.get("display_name") or user).strip() or user
    session["workbench_user_id"] = payload["sub"]
    session["role"] = "admin" if payload.get("role") in ("超管", "超级管理员") else "internal"
    session["sso_source"] = "ai_workbench"
    if AI_WORKBENCH_URL:
        session["workbench_url"] = AI_WORKBENCH_URL
    add_security_event("sso_login", user, client_identity(), "ai_workbench")
    return redirect("/")


@sso_bp.get("/workbench")
def back_to_workbench():
    """回到发起当前 SSO 会话的统一工作台；独立运行时留在 AI HUB。"""
    if session.get("sso_source") == "ai_workbench" and session.get("workbench_url"):
        return redirect(session["workbench_url"])
    return redirect("/")
