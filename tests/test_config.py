import unittest

from config import DEFAULT_SESSION_COOKIE_NAME, load_runtime_config, setting_bool


class RuntimeConfigTests(unittest.TestCase):
    def test_runtime_config_parses_and_clamps_environment(self):
        config = load_runtime_config(
            "owner/default",
            {
                "SECRET_KEY": "fixed-test-key",
                "UPLOAD_FOLDER": "private-data",
                "DB_FILENAME": "records.db",
                "MAX_UPLOAD_SIZE_MB": "2",
                "MAX_CONTENT_LENGTH": "10",
                "SESSION_COOKIE_SECURE": "yes",
                "APP_UPDATE_STALE_SECONDS": "5",
                "DESKTOP_GITHUB_REPOSITORY": " owner/custom ",
                "HSTS_MAX_AGE": "-1",
                "BACKUP_RETENTION_DAYS": "0",
                "MANTICORE_FALLBACK_SESSION_ID": " session ",
            },
        )

        self.assertEqual(config.secret_key, "fixed-test-key")
        self.assertEqual(config.upload_folder, "private-data")
        self.assertEqual(config.db_filename, "records.db")
        self.assertEqual(config.max_content_length, 1024)
        self.assertEqual(config.session_cookie_name, DEFAULT_SESSION_COOKIE_NAME)
        self.assertTrue(config.session_cookie_secure)
        self.assertFalse(config.oidc_enabled)
        self.assertEqual(config.auth_mode, "local")
        self.assertFalse(config.break_glass_enabled)
        self.assertEqual(config.app_update_stale_seconds, 60)
        self.assertEqual(config.desktop_github_repository, "owner/custom")
        self.assertEqual(config.hsts_max_age, 0)
        self.assertEqual(config.backup_retention_days, 1)
        self.assertEqual(config.fallback_session_id, "session")

    def test_oidc_config_derives_redirect_and_enforces_https(self):
        config = load_runtime_config(
            "owner/default",
            {
                "MANTICORE_AUTH_MODE": "oidc_required",
                "MANTICORE_PUBLIC_BASE_URL": "https://manticore.example.org/",
                "MANTICORE_TRUST_PROXY_COUNT": "1",
                "OIDC_ISSUER": "https://sso.example.org/realms/college/",
                "OIDC_CLIENT_ID": "manticore-server",
                "OIDC_CLIENT_SECRET": "test-secret-value",
                "OIDC_POST_LOGOUT_REDIRECT_URI": "https://manticore.example.org/login?logged_out=1",
                "OIDC_CLOCK_SKEW_SECONDS": "999",
                "OIDC_FLOW_TTL_SECONDS": "9999",
                "BREAK_GLASS_ALLOWED_USERS": " admin , backup-admin , admin ",
            },
        )
        self.assertTrue(config.oidc_enabled)
        self.assertTrue(config.session_cookie_secure)
        self.assertEqual(config.public_base_url, "https://manticore.example.org")
        self.assertEqual(config.trust_proxy_count, 1)
        self.assertEqual(config.oidc_issuer, "https://sso.example.org/realms/college")
        self.assertEqual(
            config.oidc_redirect_uri,
            "https://manticore.example.org/auth/oidc/callback",
        )
        self.assertEqual(
            config.oidc_post_logout_redirect_uri,
            "https://manticore.example.org/login?logged_out=1",
        )
        self.assertEqual(config.oidc_clock_skew_seconds, 60)
        self.assertEqual(config.oidc_flow_ttl_seconds, 600)
        self.assertEqual(config.break_glass_allowed_users, ("admin", "backup-admin"))

    def test_oidc_config_rejects_invalid_values(self):
        with self.assertRaises(ValueError):
            load_runtime_config("owner/default", {"MANTICORE_AUTH_MODE": "invalid"})
        with self.assertRaises(ValueError):
            load_runtime_config(
                "owner/default",
                {
                    "MANTICORE_AUTH_MODE": "hybrid",
                    "SESSION_COOKIE_SECURE": "false",
                    "OIDC_ISSUER": "https://sso.example.org",
                    "OIDC_CLIENT_ID": "c",
                    "OIDC_CLIENT_SECRET": "s",
                    "OIDC_REDIRECT_URI": "https://app.example.org/auth/oidc/callback",
                },
            )
        with self.assertRaises(ValueError):
            load_runtime_config(
                "owner/default",
                {
                    "MANTICORE_AUTH_MODE": "hybrid",
                    "OIDC_ISSUER": "http://sso.example.org",
                    "OIDC_CLIENT_ID": "c",
                    "OIDC_CLIENT_SECRET": "s",
                    "OIDC_REDIRECT_URI": "https://app.example.org/auth/oidc/callback",
                },
            )
        with self.assertRaises(ValueError):
            load_runtime_config(
                "owner/default",
                {
                    "MANTICORE_AUTH_MODE": "hybrid",
                    "OIDC_ISSUER": "https://sso.example.org",
                    "OIDC_CLIENT_ID": "c",
                    "OIDC_CLIENT_SECRET": "s",
                    "OIDC_REDIRECT_URI": "https://app.example.org/auth/oidc/callback?foo=1",
                },
            )

    def test_setting_bool_keeps_legacy_database_value_semantics(self):
        self.assertTrue(setting_bool("ON"))
        self.assertFalse(setting_bool("off", True))
        self.assertTrue(setting_bool(1))
        self.assertFalse(setting_bool("unknown"))


if __name__ == "__main__":
    unittest.main()
