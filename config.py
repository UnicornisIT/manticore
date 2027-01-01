"""Security-sensitive application constants shared by web and update entrypoints."""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MOODLE_PASSWORD_PLACEHOLDER = "cron"
TRUSTED_GITHUB_REPOSITORY = "UnicornisIT/manticore"
TRUSTED_RELEASE_API_URL = (
    f"https://api.github.com/repos/{TRUSTED_GITHUB_REPOSITORY}/releases/latest"
)
RELEASE_TAG_PATTERN = re.compile(r"v?\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?")
DEFAULT_BACKUP_RETENTION_DAYS = 30

VALID_AUTH_MODES = frozenset({"local", "hybrid", "oidc_required"})
DEFAULT_SESSION_COOKIE_NAME = "manticore_session"
DEFAULT_OIDC_SCOPES = "openid profile email"
OIDC_FLOW_TTL_MAX_SECONDS = 600
OIDC_CLOCK_SKEW_MAX_SECONDS = 60
BREAK_GLASS_MIN_PASSWORD_LENGTH = 16

TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
FALSY_SETTING_VALUES = frozenset({"0", "false", "no", "off"})


def env_bool(
    name: str,
    default: bool = False,
    environ: Mapping[str, str] | None = None,
) -> bool:
    source = os.environ if environ is None else environ
    value = source.get(name)
    if value is None:
        return default
    return value.strip().casefold() in TRUTHY_ENV_VALUES


def env_int(
    name: str,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    source = os.environ if environ is None else environ
    raw = source.get(name)
    try:
        value = default if raw is None else int(raw)
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def env_float(
    name: str,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> float:
    source = os.environ if environ is None else environ
    raw = source.get(name)
    try:
        value = default if raw is None else float(raw)
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def setting_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if value is None:
        return default
    normalized = str(value).strip().casefold()
    if normalized in TRUTHY_ENV_VALUES:
        return True
    if normalized in FALSY_SETTING_VALUES:
        return False
    return default


def validate_https_url(
    raw: str,
    *,
    name: str,
    allow_query: bool = False,
    strip_trailing_slash: bool = False,
) -> str:
    value = raw.strip()
    if (
        not value
        or any(ord(ch) < 32 or ch.isspace() for ch in value)
        or "\\" in value
        or "*" in value
    ):
        raise ValueError(f"{name} должен быть корректным HTTPS URL без пробелов и масок.")
    parts = urlsplit(value)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError(f"{name} должен использовать схему https:// и содержать имя хоста.")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{name} не должен содержать логин или пароль.")
    if parts.fragment:
        raise ValueError(f"{name} не должен содержать фрагмент (#...).")
    if not allow_query and parts.query:
        raise ValueError(f"{name} не должен содержать строку запроса (?...).")
    if strip_trailing_slash:
        value = value.rstrip("/")
    return value


def _parse_csv_tuple(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        item = part.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return tuple(result)


def _clean_optional_env(source: Mapping[str, str], name: str) -> str | None:
    raw = source.get(name)
    if raw is None:
        return None
    cleaned = raw.strip()
    return cleaned or None


@dataclass(frozen=True)
class RuntimeConfig:
    secret_key: str
    upload_folder: str
    db_filename: str
    max_content_length: int
    session_cookie_name: str
    session_cookie_samesite: str
    session_cookie_secure: bool
    app_update_enabled: bool
    app_update_stale_seconds: int
    desktop_github_repository: str
    enable_hsts: bool
    hsts_max_age: int
    hsts_include_subdomains: bool
    hsts_preload: bool
    backup_retention_days: int
    fallback_session_id: str
    fallback_primary_id: str
    auth_mode: str = "local"
    public_base_url: str | None = None
    trust_proxy_count: int = 0
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_redirect_uri: str | None = None
    oidc_post_logout_redirect_uri: str | None = None
    oidc_scopes: str = DEFAULT_OIDC_SCOPES
    oidc_ca_bundle: str | None = None
    oidc_http_timeout: float = 10.0
    oidc_clock_skew_seconds: int = 60
    oidc_flow_ttl_seconds: int = 300
    oidc_backchannel_logout_enabled: bool = True
    break_glass_enabled: bool = False
    break_glass_allowed_users: tuple[str, ...] = ()

    @property
    def oidc_enabled(self) -> bool:
        return self.auth_mode in {"hybrid", "oidc_required"}


def load_runtime_config(
    default_desktop_repository: str,
    environ: Mapping[str, str] | None = None,
) -> RuntimeConfig:
    source = os.environ if environ is None else environ
    max_upload_mb = env_int("MAX_UPLOAD_SIZE_MB", 16, minimum=1, environ=source)
    max_content_length = env_int(
        "MAX_CONTENT_LENGTH",
        max_upload_mb * 1024 * 1024,
        minimum=1024,
        environ=source,
    )

    auth_mode = (source.get("MANTICORE_AUTH_MODE") or "local").strip().lower()
    if auth_mode not in VALID_AUTH_MODES:
        allowed = ", ".join(sorted(VALID_AUTH_MODES))
        raise ValueError(
            f"Недопустимое значение MANTICORE_AUTH_MODE={auth_mode!r}. Допустимые: {allowed}."
        )
    oidc_enabled = auth_mode in {"hybrid", "oidc_required"}

    raw_cookie_secure = source.get("SESSION_COOKIE_SECURE")
    if raw_cookie_secure is None:
        session_cookie_secure = oidc_enabled
    else:
        session_cookie_secure = env_bool("SESSION_COOKIE_SECURE", False, source)
    if oidc_enabled and not session_cookie_secure:
        raise ValueError(
            "Для режимов MANTICORE_AUTH_MODE=hybrid и oidc_required требуется "
            "SESSION_COOKIE_SECURE=true."
        )

    session_cookie_name = (
        source.get("SESSION_COOKIE_NAME") or DEFAULT_SESSION_COOKIE_NAME
    ).strip() or DEFAULT_SESSION_COOKIE_NAME

    raw_public_base_url = _clean_optional_env(source, "MANTICORE_PUBLIC_BASE_URL")
    public_base_url = (
        validate_https_url(
            raw_public_base_url,
            name="MANTICORE_PUBLIC_BASE_URL",
            allow_query=False,
            strip_trailing_slash=True,
        )
        if raw_public_base_url is not None
        else None
    )
    trust_proxy_count = env_int("MANTICORE_TRUST_PROXY_COUNT", 0, minimum=0, environ=source)

    raw_issuer = _clean_optional_env(source, "OIDC_ISSUER")
    oidc_issuer = (
        validate_https_url(
            raw_issuer,
            name="OIDC_ISSUER",
            allow_query=False,
            strip_trailing_slash=True,
        )
        if raw_issuer is not None
        else None
    )
    oidc_client_id = _clean_optional_env(source, "OIDC_CLIENT_ID")
    oidc_client_secret = _clean_optional_env(source, "OIDC_CLIENT_SECRET")

    raw_redirect_uri = _clean_optional_env(source, "OIDC_REDIRECT_URI")
    if raw_redirect_uri is not None:
        oidc_redirect_uri = validate_https_url(
            raw_redirect_uri,
            name="OIDC_REDIRECT_URI",
            allow_query=False,
        )
    elif public_base_url is not None:
        oidc_redirect_uri = f"{public_base_url}/auth/oidc/callback"
    else:
        oidc_redirect_uri = None

    raw_post_logout = _clean_optional_env(source, "OIDC_POST_LOGOUT_REDIRECT_URI")
    oidc_post_logout_redirect_uri = (
        validate_https_url(
            raw_post_logout,
            name="OIDC_POST_LOGOUT_REDIRECT_URI",
            allow_query=True,
        )
        if raw_post_logout is not None
        else None
    )

    oidc_scopes = (source.get("OIDC_SCOPES") or DEFAULT_OIDC_SCOPES).strip() or DEFAULT_OIDC_SCOPES
    oidc_ca_bundle = _clean_optional_env(source, "OIDC_CA_BUNDLE")
    if oidc_ca_bundle is not None and not Path(oidc_ca_bundle).is_file():
        raise ValueError(f"Файл сертификатов OIDC_CA_BUNDLE не найден: {oidc_ca_bundle}")

    if oidc_enabled:
        missing = [
            name
            for name, val in (
                ("OIDC_ISSUER", oidc_issuer),
                ("OIDC_CLIENT_ID", oidc_client_id),
                ("OIDC_CLIENT_SECRET", oidc_client_secret),
                ("OIDC_REDIRECT_URI", oidc_redirect_uri),
            )
            if not val
        ]
        if missing:
            raise ValueError(
                f"Для режима MANTICORE_AUTH_MODE={auth_mode} отсутствуют обязательные "
                f"параметры: {', '.join(missing)}."
            )

    oidc_http_timeout = env_float(
        "OIDC_HTTP_TIMEOUT", 10.0, minimum=1.0, maximum=60.0, environ=source
    )
    oidc_clock_skew_seconds = env_int(
        "OIDC_CLOCK_SKEW_SECONDS",
        OIDC_CLOCK_SKEW_MAX_SECONDS,
        minimum=0,
        maximum=OIDC_CLOCK_SKEW_MAX_SECONDS,
        environ=source,
    )
    oidc_flow_ttl_seconds = env_int(
        "OIDC_FLOW_TTL_SECONDS",
        300,
        minimum=60,
        maximum=OIDC_FLOW_TTL_MAX_SECONDS,
        environ=source,
    )
    oidc_backchannel_logout_enabled = env_bool("OIDC_BACKCHANNEL_LOGOUT_ENABLED", True, source)

    break_glass_enabled = env_bool("BREAK_GLASS_ENABLED", False, source)
    break_glass_allowed_users = _parse_csv_tuple(source.get("BREAK_GLASS_ALLOWED_USERS"))

    return RuntimeConfig(
        secret_key=source.get("SECRET_KEY") or secrets.token_hex(32),
        upload_folder=source.get("UPLOAD_FOLDER", "uploads"),
        db_filename=source.get("DB_FILENAME", "baze.db"),
        max_content_length=max_content_length,
        session_cookie_name=session_cookie_name,
        session_cookie_samesite=source.get("SESSION_COOKIE_SAMESITE", "Lax"),
        session_cookie_secure=session_cookie_secure,
        app_update_enabled=env_bool("APP_UPDATE_ENABLED", os.name != "nt", source),
        app_update_stale_seconds=env_int(
            "APP_UPDATE_STALE_SECONDS", 3600, minimum=60, environ=source
        ),
        desktop_github_repository=source.get(
            "DESKTOP_GITHUB_REPOSITORY", default_desktop_repository
        ).strip(),
        enable_hsts=env_bool("ENABLE_HSTS", False, source),
        hsts_max_age=env_int("HSTS_MAX_AGE", 31536000, minimum=0, environ=source),
        hsts_include_subdomains=env_bool("HSTS_INCLUDE_SUBDOMAINS", False, source),
        hsts_preload=env_bool("HSTS_PRELOAD", False, source),
        backup_retention_days=env_int(
            "BACKUP_RETENTION_DAYS",
            DEFAULT_BACKUP_RETENTION_DAYS,
            minimum=1,
            environ=source,
        ),
        fallback_session_id=source.get("MANTICORE_FALLBACK_SESSION_ID", "").strip(),
        fallback_primary_id=source.get("MANTICORE_PRIMARY_SOURCE_ID", "").strip(),
        auth_mode=auth_mode,
        public_base_url=public_base_url,
        trust_proxy_count=trust_proxy_count,
        oidc_issuer=oidc_issuer,
        oidc_client_id=oidc_client_id,
        oidc_client_secret=oidc_client_secret,
        oidc_redirect_uri=oidc_redirect_uri,
        oidc_post_logout_redirect_uri=oidc_post_logout_redirect_uri,
        oidc_scopes=oidc_scopes,
        oidc_ca_bundle=oidc_ca_bundle,
        oidc_http_timeout=oidc_http_timeout,
        oidc_clock_skew_seconds=oidc_clock_skew_seconds,
        oidc_flow_ttl_seconds=oidc_flow_ttl_seconds,
        oidc_backchannel_logout_enabled=oidc_backchannel_logout_enabled,
        break_glass_enabled=break_glass_enabled,
        break_glass_allowed_users=break_glass_allowed_users,
    )
