import base64
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import patch

from app import app
import routes.sso_routes as sso_routes


def issue_token(secret, payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


class WorkbenchSsoTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, SECRET_KEY="sso-test-secret")
        self.client = app.test_client()

    def test_valid_workbench_token_signs_in(self):
        secret = "shared-test-secret"
        now = int(time.time())
        token = issue_token(secret, {
            "v": 1, "aud": "ai-hub", "sub": "user-chunpu01", "username": "chunpu01",
            "display_name": "张浩",
            "role": "普通成员", "iat": now, "exp": now + 60,
        })
        with patch.object(sso_routes, "AI_SUITE_SSO_SECRET", secret), \
                patch.object(sso_routes, "AI_WORKBENCH_URL", "http://172.16.10.18:5696"), \
                patch.object(sso_routes, "add_security_event"):
            response = self.client.post("/sso/login", data={"token": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        with self.client.session_transaction() as session:
            self.assertEqual(session["user"], "chunpu01")
            self.assertEqual(session["display_name"], "张浩")
            self.assertEqual(session["workbench_user_id"], "user-chunpu01")
            self.assertEqual(session["role"], "internal")
            self.assertEqual(session["workbench_url"], "http://172.16.10.18:5696")

        with patch.dict(os.environ, {"REMIX_ONLY_USERS": "chunpu01"}, clear=False):
            self.assertEqual(self.client.get("/remix").status_code, 200)
            self.assertEqual(self.client.get("/app_config").status_code, 403)

        response = self.client.get("/workbench")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "http://172.16.10.18:5696")

        response = self.client.post("/logout")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "http://172.16.10.18:5696")

    def test_workbench_link_stays_in_hub_for_standalone_login(self):
        with self.client.session_transaction() as session:
            session["user"] = "standalone-remix-user"
            session["role"] = "remix_only"
        response = self.client.get("/workbench")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")

    def test_workbench_admin_keeps_admin_identity(self):
        secret = "shared-test-secret"
        now = int(time.time())
        token = issue_token(secret, {
            "v": 1, "aud": "ai-hub", "sub": "user-admin", "username": "admin",
            "display_name": "管理员", "role": "超管", "iat": now, "exp": now + 60,
        })
        with patch.object(sso_routes, "AI_SUITE_SSO_SECRET", secret), \
                patch.object(sso_routes, "add_security_event"):
            response = self.client.post("/sso/login", data={"token": token})
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session["user"], "admin")
            self.assertEqual(session["display_name"], "管理员")
            self.assertEqual(session["role"], "admin")

    def test_expired_or_tampered_token_is_rejected(self):
        secret = "shared-test-secret"
        now = int(time.time())
        token = issue_token(secret, {
            "v": 1, "aud": "ai-hub", "sub": "user-member", "username": "member",
            "role": "普通成员", "iat": now - 61, "exp": now - 1,
        })
        with patch.object(sso_routes, "AI_SUITE_SSO_SECRET", secret):
            response = self.client.post("/sso/login", data={"token": token + "x"})
        self.assertEqual(response.status_code, 401)
        with patch.object(sso_routes, "AI_SUITE_SSO_SECRET", secret):
            response = self.client.post("/sso/login", data={"token": "中文.invalid"})
        self.assertEqual(response.status_code, 401)
