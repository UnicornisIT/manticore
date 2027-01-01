"""Comprehensive OIDC SSO, migration v6->v7, session revocation, and Break-Glass tests."""

from __future__ import annotations

import base64
import os
import re
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from authlib.jose import JsonWebKey, JsonWebToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from config import load_runtime_config
from db_safety import CURRENT_SCHEMA_VERSION, migrate_database, read_schema_version
from services.oidc import (
    OIDC_ONLY_PASSWORD_MARKER,
    OidcIdentityConflictError,
    bump_user_session_version,
    link_oidc_identity,
)
from services.oidc_client import (
    BACKCHANNEL_LOGOUT_EVENT,
    OidcClient,
    OidcConfigurationError,
    OidcTokenError,
)
from tests.app_fixture import manticore

TEST_ISSUER = "https://sso.example.test/realms/college"
TEST_CLIENT_ID = "manticore-server"
TEST_CLIENT_SECRET = "test-oidc-client-secret-value"
TEST_REDIRECT_URI = "https://manticore.example.test/auth/oidc/callback"
TEST_END_SESSION = "https://sso.example.test/realms/college/protocol/openid-connect/logout"


def _make_rsa_key(kid: str) -> tuple[object, dict[str, object]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    jwk_obj = JsonWebKey.import_key(private_key.public_key(), {"kty": "RSA", "kid": kid, "use": "sig"})
    public_jwk = dict(jwk_obj.as_dict())
    public_jwk["kid"] = kid
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    return pem, public_jwk


def _sign_jwt(pem: object, kid: str, claims: dict[str, object], alg: str = "RS256") -> str:
    jwt = JsonWebToken([alg])
    return jwt.encode({"alg": alg, "kid": kid}, claims, pem).decode("ascii")


class _FakeResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        return self._payload


class _FakeHttpSession:
    def __init__(self, jwks_keys: list[dict[str, object]], token_factory: object = None) -> None:
        self.jwks_keys = jwks_keys
        self.token_factory = token_factory
        self.calls: list[tuple[str, str, dict[str, object]]] = []

    def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append(("GET", url, dict(kwargs)))
        if url.endswith("/.well-known/openid-configuration"):
            return _FakeResponse(
                200,
                {
                    "issuer": TEST_ISSUER,
                    "authorization_endpoint": f"{TEST_ISSUER}/protocol/openid-connect/auth",
                    "token_endpoint": f"{TEST_ISSUER}/protocol/openid-connect/token",
                    "jwks_uri": f"{TEST_ISSUER}/protocol/openid-connect/certs",
                    "end_session_endpoint": TEST_END_SESSION,
                },
            )
        if url.endswith("/certs"):
            return _FakeResponse(200, {"keys": list(self.jwks_keys)})
        return _FakeResponse(404, {})

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append(("POST", url, dict(kwargs)))
        if self.token_factory is None:
            return _FakeResponse(500, {})
        return self.token_factory(url, kwargs)


def _oidc_config(auth_mode: str = "hybrid", **extra: str):
    env = {
        "MANTICORE_AUTH_MODE": auth_mode,
        "OIDC_ISSUER": TEST_ISSUER,
        "OIDC_CLIENT_ID": TEST_CLIENT_ID,
        "OIDC_CLIENT_SECRET": TEST_CLIENT_SECRET,
        "OIDC_REDIRECT_URI": TEST_REDIRECT_URI,
        "SESSION_COOKIE_SECURE": "true",
    }
    env.update(extra)
    return load_runtime_config("UnicornisIT/manticore", env)


class OidcMigrationAndClientTests(unittest.TestCase):
    def test_v6_to_v7_migration_preserves_all_business_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "v6.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE schema_metadata (id INTEGER PRIMARY KEY, version INTEGER, updated_at TEXT);
                INSERT INTO schema_metadata VALUES (1, 6, datetime('now', 'localtime'));
                PRAGMA user_version=6;
                CREATE TABLE schema_version (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL);
                INSERT INTO schema_version VALUES (6, 'create_schema_version_ledger', datetime('now', 'localtime'));
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE,
                    password TEXT,
                    fio TEXT,
                    position TEXT,
                    role TEXT,
                    approved INTEGER DEFAULT 0,
                    must_change_password INTEGER NOT NULL DEFAULT 0
                );
                INSERT INTO users (username, password, role, approved) VALUES ('legacy_admin', 'hash', 'admin', 1);
                CREATE TABLE abiturients (id INTEGER PRIMARY KEY AUTOINCREMENT, fio TEXT, login TEXT, campaign_year TEXT);
                INSERT INTO abiturients (fio, login, campaign_year) VALUES ('Иванов Иван', '26фм1', '2026');
                CREATE TABLE students (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, password TEXT, cohort1 TEXT);
                INSERT INTO students (username, password, cohort1) VALUES ('st1', 'cron', '26ФМ-9-1');
                CREATE TABLE groups (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, group_year TEXT);
                INSERT INTO groups (name, group_year) VALUES ('26ФМ-9-1', '2026');
                CREATE TABLE enrollment_orders (id INTEGER PRIMARY KEY AUTOINCREMENT, fio TEXT, order_number TEXT);
                INSERT INTO enrollment_orders (fio, order_number) VALUES ('Иванов Иван', '100-у');
                CREATE TABLE enrollment_candidates (id INTEGER PRIMARY KEY AUTOINCREMENT, fio TEXT, campaign_year TEXT);
                INSERT INTO enrollment_candidates (fio, campaign_year) VALUES ('Иванов Иван', '2026');
                CREATE TABLE student_group_transfers (id INTEGER PRIMARY KEY AUTOINCREMENT, student_username TEXT, to_group TEXT);
                INSERT INTO student_group_transfers (student_username, to_group) VALUES ('st1', '26ФМ-9-2');
                """
            )
            conn.commit()
            conn.close()

            backup = migrate_database(db_path, lambda c: None)
            self.assertTrue(backup.is_file())
            self.assertEqual(read_schema_version(db_path), CURRENT_SCHEMA_VERSION)
            self.assertEqual(CURRENT_SCHEMA_VERSION, 7)

            check = sqlite3.connect(db_path)
            try:
                user_cols = {row[1] for row in check.execute("PRAGMA table_info(users)")}
                self.assertIn("is_active", user_cols)
                self.assertIn("session_version", user_cols)
                self.assertEqual(
                    check.execute(
                        "SELECT username, role, approved, is_active, session_version FROM users"
                    ).fetchall(),
                    [("legacy_admin", "admin", 1, 1, 1)],
                )
                self.assertEqual(
                    check.execute("SELECT fio, login FROM abiturients").fetchall(),
                    [("Иванов Иван", "26фм1")],
                )
                self.assertEqual(
                    check.execute("SELECT username, cohort1 FROM students").fetchall(),
                    [("st1", "26ФМ-9-1")],
                )
                self.assertEqual(
                    check.execute("SELECT name FROM groups").fetchall(),
                    [("26ФМ-9-1",)],
                )
                self.assertEqual(
                    check.execute("SELECT order_number FROM enrollment_orders").fetchall(),
                    [("100-у",)],
                )
                self.assertEqual(
                    check.execute("SELECT fio FROM enrollment_candidates").fetchall(),
                    [("Иванов Иван",)],
                )
                self.assertEqual(
                    check.execute("SELECT to_group FROM student_group_transfers").fetchall(),
                    [("26ФМ-9-2",)],
                )
                self.assertIsNotNone(
                    check.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='oidc_identities'"
                    ).fetchone()
                )
            finally:
                check.close()

    def test_oidc_client_rejects_verify_false_and_validates_tokens(self):
        pem, jwk = _make_rsa_key("kid-1")
        http = _FakeHttpSession([jwk])
        with self.assertRaises(OidcConfigurationError):
            OidcClient(_oidc_config(), http_session=http, verify=False)

        now = time.time()
        client = OidcClient(_oidc_config(), http_session=http, wall_clock=lambda: now)
        valid_claims = {
            "iss": TEST_ISSUER,
            "sub": "sub-123",
            "aud": TEST_CLIENT_ID,
            "iat": int(now),
            "exp": int(now) + 300,
            "nonce": "nonce-ok",
            "preferred_username": "ivanov",
        }
        parsed = client.validate_id_token(
            _sign_jwt(pem, "kid-1", valid_claims),
            expected_nonce="nonce-ok",
        )
        self.assertEqual(parsed.subject, "sub-123")
        self.assertEqual(parsed.issuer, TEST_ISSUER)

        # Reject alg=none (constructed dynamically for unsigned JWT test)
        none_header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode("ascii")
        none_payload = base64.urlsafe_b64encode(b'{"sub":"x"}').rstrip(b"=").decode("ascii")
        none_token = f"{none_header}.{none_payload}."
        with self.assertRaises(OidcTokenError):
            client.validate_id_token(none_token, expected_nonce="nonce-ok")

        # Reject HS256
        hs_token = JsonWebToken(["HS256"]).encode(
            {"alg": "HS256"}, valid_claims, b"secret"
        ).decode("ascii")
        with self.assertRaises(OidcTokenError):
            client.validate_id_token(hs_token, expected_nonce="nonce-ok")

        # Reject wrong issuer, aud, nonce, expired
        for bad_update in (
            {"iss": "https://other.example.test"},
            {"aud": "other-client"},
            {"azp": "other-client"},
            {"nonce": "wrong-nonce"},
            {"exp": int(now) - 300},
            {"sub": ""},
        ):
            bad_claims = dict(valid_claims, **bad_update)
            with self.assertRaises(OidcTokenError):
                client.validate_id_token(
                    _sign_jwt(pem, "kid-1", bad_claims), expected_nonce="nonce-ok"
                )

        # Verify JWKS refresh on rotated kid
        pem2, jwk2 = _make_rsa_key("kid-2")
        http.jwks_keys = [jwk2]
        client._jwks_last_fetch_at = 0.0
        rotated = client.validate_id_token(
            _sign_jwt(pem2, "kid-2", valid_claims), expected_nonce="nonce-ok"
        )
        self.assertEqual(rotated.subject, "sub-123")

        # Verify logout URL uses default /login?logged_out=1
        logout_url = client.build_logout_url()
        self.assertIsNotNone(logout_url)
        assert logout_url is not None
        self.assertIn(TEST_END_SESSION, logout_url)
        self.assertIn("logged_out%3D1", logout_url)


class OidcFlaskIntegrationTests(unittest.TestCase):
    def setUp(self):
        manticore.app.config["TESTING"] = True
        manticore.save_login_generation_settings(
            manticore.get_default_login_generation_rules(),
            setup_completed=True,
            updated_by="oidc-test",
        )
        self.pem, self.jwk = _make_rsa_key("test-kid-1")
        with sqlite3.connect(manticore.DB_PATH) as conn:
            conn.execute("DELETE FROM oidc_identities")
            conn.execute("DELETE FROM users WHERE username LIKE 'oidc_test_%'")
            conn.execute("DELETE FROM login_attempts")
            conn.execute("DELETE FROM audit_logs WHERE action LIKE 'auth.%'")

    def tearDown(self):
        with sqlite3.connect(manticore.DB_PATH) as conn:
            conn.execute("DELETE FROM oidc_identities")
            conn.execute("DELETE FROM users WHERE username LIKE 'oidc_test_%'")
            conn.execute("DELETE FROM login_attempts")

    @staticmethod
    def _csrf(response):
        match = re.search(r'name="csrf_token" value="([^"]+)"', response.get_data(as_text=True))
        if not match:
            raise AssertionError("CSRF token not found")
        return match.group(1)

    def _create_user(self, username, role="operator", approved=1, is_active=1, password=None):
        stored = OIDC_ONLY_PASSWORD_MARKER if password is None else manticore.hash_user_password(password)
        with sqlite3.connect(manticore.DB_PATH) as conn:
            cur = conn.execute(
                """
                INSERT INTO users (username, password, role, approved, is_active, session_version)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (username, stored, role, approved, is_active),
            )
            return int(cur.lastrowid)

    def _make_fake_client(self, sub="sub-user-1", preferred_username="oidc_test_user"):
        now = time.time()

        def token_factory(url, kwargs):
            data = kwargs["data"]
            self.assertEqual(data["code"], "auth-code-123")
            claims = {
                "iss": TEST_ISSUER,
                "sub": sub,
                "aud": TEST_CLIENT_ID,
                "iat": int(now),
                "exp": int(now) + 300,
                "nonce": self._captured_nonce,
                "preferred_username": preferred_username,
            }
            return _FakeResponse(200, {"id_token": _sign_jwt(self.pem, "test-kid-1", claims)})

        http = _FakeHttpSession([self.jwk], token_factory=token_factory)
        return OidcClient(_oidc_config("oidc_required"), http_session=http, wall_clock=lambda: now)

    def test_cookie_name_and_logout_requires_post_with_csrf(self):
        self.assertEqual(manticore.app.config["SESSION_COOKIE_NAME"], "manticore_session")
        client = manticore.app.test_client()
        self.assertEqual(client.get("/logout").status_code, 405)

        with client.session_transaction() as sess:
            sess["user"] = "admin"
            sess["role"] = "admin"
            sess["csrf_token"] = "valid-csrf"
        # POST without CSRF must NOT clear session
        bad = client.post("/logout", data={})
        self.assertEqual(bad.status_code, 303)
        with client.session_transaction() as sess:
            self.assertEqual(sess.get("user"), "admin")
            rotated_csrf = sess.get("csrf_token")

        good = client.post("/logout", data={"csrf_token": rotated_csrf})
        self.assertEqual(good.status_code, 303)
        self.assertTrue(good.headers["Location"].endswith("/login"))
        with client.session_transaction() as sess:
            self.assertIsNone(sess.get("user"))

    def test_oidc_required_blocks_local_login_and_register(self):
        cfg = _oidc_config("oidc_required")
        fake_client = self._make_fake_client()
        with mock.patch.object(manticore, "RUNTIME_CONFIG", cfg), \
             mock.patch.object(manticore, "get_oidc_client", return_value=fake_client):
            client = manticore.app.test_client()
            meta = client.get("/auth/oidc/metadata")
            self.assertEqual(meta.status_code, 200)
            self.assertTrue(meta.get_json()["oidc_enabled"])
            self.assertEqual(meta.get_json()["idp_origin"], "https://sso.example.test")

            page = client.get("/login")
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn("/auth/oidc/login", html)
            self.assertNotIn('name="password"', html)

            self.assertEqual(
                client.post("/login", data={"username": "admin", "password": "x"}).status_code,
                403,
            )
            self.assertEqual(client.get("/register").status_code, 403)
            self.assertEqual(client.post("/register", data={}).status_code, 403)

    def test_oidc_pkce_login_strict_link_rp_logout_and_revocation(self):
        user_id = self._create_user("oidc_test_operator", role="operator", approved=1, is_active=1)
        # Unlinked subject with matching preferred_username must be rejected
        cfg = _oidc_config("oidc_required")
        fake_client = self._make_fake_client(
            sub="unlinked-sub", preferred_username="oidc_test_operator"
        )
        with mock.patch.object(manticore, "RUNTIME_CONFIG", cfg), \
             mock.patch.object(manticore, "get_oidc_client", return_value=fake_client):
            client = manticore.app.test_client()
            resp = client.get("/auth/oidc/login")
            self.assertEqual(resp.status_code, 302)
            self.assertIn("code_challenge_method=S256", resp.headers["Location"])
            with client.session_transaction() as sess:
                flow = sess["oidc_flow"]
                state = flow["state"]
                self._captured_nonce = flow["nonce"]

            cb = client.get(f"/auth/oidc/callback?code=auth-code-123&state={state}")
            self.assertEqual(cb.status_code, 303)
            with client.session_transaction() as sess:
                self.assertIsNone(sess.get("user"))
                self.assertIsNone(sess.get("oidc_flow"))

        # Explicitly bind subject and ensure conflict check (MIG-11)
        other_id = self._create_user("oidc_test_other", role="viewer", approved=1, is_active=1)
        with sqlite3.connect(manticore.DB_PATH) as conn:
            link_oidc_identity(
                conn,
                user_id=user_id,
                issuer=TEST_ISSUER,
                subject="bound-sub-1",
                preferred_username="oidc_test_operator",
                linked_by="admin",
            )
            with self.assertRaises(OidcIdentityConflictError):
                link_oidc_identity(
                    conn,
                    user_id=other_id,
                    issuer=TEST_ISSUER,
                    subject="bound-sub-1",
                    preferred_username=None,
                    linked_by="admin",
                )

        # Successful OIDC login keeps local role 'operator'
        fake_client = self._make_fake_client(
            sub="bound-sub-1", preferred_username="oidc_test_operator"
        )
        with mock.patch.object(manticore, "RUNTIME_CONFIG", cfg), \
             mock.patch.object(manticore, "get_oidc_client", return_value=fake_client):
            client = manticore.app.test_client()
            start = client.get("/auth/oidc/login")
            with client.session_transaction() as sess:
                state = sess["oidc_flow"]["state"]
                self._captured_nonce = sess["oidc_flow"]["nonce"]
            cb = client.get(f"/auth/oidc/callback?code=auth-code-123&state={state}")
            self.assertEqual(cb.status_code, 303)
            with client.session_transaction() as sess:
                self.assertEqual(sess["user"], "oidc_test_operator")
                self.assertEqual(sess["role"], "operator")
                self.assertEqual(sess["auth_method"], "oidc")
                csrf = sess.get("csrf_token")

            # Replaying the same callback state must fail (single-use)
            replay = client.get(f"/auth/oidc/callback?code=auth-code-123&state={state}")
            self.assertEqual(replay.status_code, 303)

            # Back-channel logout revokes active session immediately
            now = time.time()
            logout_token = _sign_jwt(
                self.pem,
                "test-kid-1",
                {
                    "iss": TEST_ISSUER,
                    "sub": "bound-sub-1",
                    "aud": TEST_CLIENT_ID,
                    "iat": int(now),
                    "events": {BACKCHANNEL_LOGOUT_EVENT: {}},
                },
            )
            bc = client.post("/auth/oidc/backchannel-logout", data={"logout_token": logout_token})
            self.assertEqual(bc.status_code, 200)
            # Subsequent protected request redirects to /login
            self.assertEqual(client.get("/abiturients").status_code, 302)

            # Fresh session + RP-Initiated Logout
            client.get("/auth/oidc/login")
            with client.session_transaction() as sess:
                state = sess["oidc_flow"]["state"]
                self._captured_nonce = sess["oidc_flow"]["nonce"]
            client.get(f"/auth/oidc/callback?code=auth-code-123&state={state}")
            home = client.get("/")
            csrf = self._csrf(home)
            out = client.post("/logout", data={"csrf_token": csrf})
            self.assertEqual(out.status_code, 302)
            self.assertTrue(out.headers["Location"].startswith(TEST_END_SESSION))

        # Audit hygiene: no secrets/codes/tokens persisted
        with sqlite3.connect(manticore.DB_PATH) as conn:
            dump = "\n".join(
                str(r[0] or "") for r in conn.execute("SELECT details FROM audit_logs").fetchall()
            )
        self.assertNotIn("auth-code-123", dump)
        self.assertNotIn(TEST_CLIENT_SECRET, dump)
        self.assertNotIn(logout_token, dump)

    def test_immediate_revocation_on_deactivate_and_session_bump(self):
        user_id = self._create_user("oidc_test_revoked", role="admin", approved=1, is_active=1)
        client = manticore.app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = "oidc_test_revoked"
            sess["role"] = "admin"
            sess["session_version"] = 1
        self.assertEqual(client.get("/management/administration").status_code, 200)

        with sqlite3.connect(manticore.DB_PATH) as conn:
            bump_user_session_version(conn, user_id)
        revoked = client.get("/management/administration")
        self.assertEqual(revoked.status_code, 302)
        self.assertEqual(revoked.headers["Location"], "/login")

        with sqlite3.connect(manticore.DB_PATH) as conn:
            conn.execute("UPDATE users SET is_active=0 WHERE id=?", (user_id,))
        with client.session_transaction() as sess:
            sess["user"] = "oidc_test_revoked"
            sess["role"] = "admin"
            sess["session_version"] = 2
        deactivated = client.get("/")
        self.assertEqual(deactivated.status_code, 302)
        self.assertEqual(deactivated.headers["Location"], "/login")

    def test_vaanedain_removed_and_break_glass_controls(self):
        self.assertFalse(hasattr(manticore, "vaanedain_required"))
        client = manticore.app.test_client()
        # Disabled by default -> 404
        self.assertEqual(client.get("/auth/emergency-login").status_code, 404)
        self.assertEqual(client.post("/auth/emergency-login", data={}).status_code, 404)

        strong_pw = "BreakGlass-Strong-Password-2027!"
        self._create_user(
            "oidc_test_bg_admin", role="admin", approved=1, is_active=1, password=strong_pw
        )
        cfg = _oidc_config(
            "oidc_required",
            BREAK_GLASS_ENABLED="true",
            BREAK_GLASS_ALLOWED_USERS="oidc_test_bg_admin",
        )
        with mock.patch.object(manticore, "RUNTIME_CONFIG", cfg):
            form_page = client.get("/auth/emergency-login")
            self.assertEqual(form_page.status_code, 200)
            csrf = self._csrf(form_page)

            bad = client.post(
                "/auth/emergency-login",
                data={"username": "oidc_test_bg_admin", "password": "short", "csrf_token": csrf},
            )
            self.assertEqual(bad.status_code, 403)

            ok = client.post(
                "/auth/emergency-login",
                data={"username": "oidc_test_bg_admin", "password": strong_pw, "csrf_token": csrf},
            )
            self.assertEqual(ok.status_code, 303)
            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn("Break-Glass", home.get_data(as_text=True))

        with sqlite3.connect(manticore.DB_PATH) as conn:
            events = [
                row[0]
                for row in conn.execute(
                    "SELECT action FROM audit_logs WHERE entity_id='oidc_test_bg_admin'"
                ).fetchall()
            ]
            details = "\n".join(
                str(row[0] or "")
                for row in conn.execute("SELECT details FROM audit_logs").fetchall()
            )
        self.assertIn("auth.break_glass_login", events)
        self.assertNotIn(strong_pw, details)

    def test_oidc_only_password_marker_never_authenticates_locally(self):
        self.assertFalse(manticore.verify_user_password(OIDC_ONLY_PASSWORD_MARKER, OIDC_ONLY_PASSWORD_MARKER))
        self.assertFalse(manticore.verify_user_password(OIDC_ONLY_PASSWORD_MARKER, "anything"))


if __name__ == "__main__":
    unittest.main()
