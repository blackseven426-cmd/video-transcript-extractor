import os
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from config import APP_SECRET, APP_SECRET_CONFIGURED, MAX_UPLOAD_BYTES, PUBLIC_TRIAL_MODE, SESSION_COOKIE_SECURE, TRUST_PROXY_HEADERS
from db import init_db
from task_queue import start_task_worker_once
from routes import register_routes

app = Flask(__name__)
app.secret_key = APP_SECRET
app.config.update(
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    SESSION_COOKIE_NAME="aihub_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=SESSION_COOKIE_SECURE,
)
if TRUST_PROXY_HEADERS:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.errorhandler(413)
def upload_too_large(_error):
    return {"error": f"上传内容超过限制（最大 {MAX_UPLOAD_BYTES // 1024 // 1024} MB）"}, 413

register_routes(app)

if __name__ == "__main__":
    if PUBLIC_TRIAL_MODE and not APP_SECRET_CONFIGURED:
        raise RuntimeError("PUBLIC_TRIAL_MODE=1 时必须在 .env 设置 APP_SECRET")
    if PUBLIC_TRIAL_MODE and not SESSION_COOKIE_SECURE:
        raise RuntimeError("PUBLIC_TRIAL_MODE=1 时必须设置 SESSION_COOKIE_SECURE=1")
    if PUBLIC_TRIAL_MODE:
        from auth import legacy_password_users
        legacy_users = legacy_password_users()
        if legacy_users:
            raise RuntimeError("PUBLIC_TRIAL_MODE=1 时 PLATFORM_USERS 必须使用密码哈希：" + ", ".join(legacy_users))
    init_db()
    start_task_worker_once()
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "5678"))
    print(f"启动服务: http://{host}:{port}")
    app.run(debug=False, host=host, port=port, threaded=True)
