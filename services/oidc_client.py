"""OpenID Connect client (Authorization Code + PKCE S256) for Manticore."""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

import requests
from authlib.jose import JoseError, JsonWebKey, JsonWebToken, KeySet
from authlib.oauth2.rfc7636 import create_s256_code_challenge

from config import RuntimeConfig

ALLOWED_ID_TOKEN_ALGS: tuple[str, ...] = ("RS256", "ES256", "PS256")
BACKCHANNEL_LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
DISCOVERY_TTL_SECONDS = 300.0
JWKS_TTL_SECONDS = 300.0
JWKS_REFRESH_COOLDOWN_SECONDS = 30.0
MAX_SUBJECT_LENGTH = 255
MAX_CLOCK_SKEW_SECONDS = 60


class OidcError(RuntimeError):
    """Base error for OIDC identity provider interactions."""


class OidcConfigurationError(OidcError):
    """Invalid or insecure OIDC client configuration."""


class OidcUnavailableError(OidcError):
    """Temporary IdP unavailability (network, timeout, TLS, 5xx)."""


class OidcTokenError(OidcError):
    """Invalid response or JWT signature/claims from the IdP."""


@dataclass(frozen=True, slots=True)
class OidcDiscovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None = None


@dataclass(frozen=True, slots=True)
class OidcAuthRequest:
    authorization_url: str
    state: str
    nonce: str
    code_verifier: str
    created_at: float


@dataclass(frozen=True, slots=True)
class OidcClaims:
    issuer: str
    subject: str
    preferred_username: str | None = None
    email: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class OidcLogoutClaims:
    issuer: str
    subject: str
    sid: str | None = None
    jti: str | None = None


def _require_https_endpoint(raw: Any, *, name: str) -> str:
    if not isinstance(raw, str):
        raise OidcTokenError(f"В метаданных IdP отсутствует адрес {name}.")
    value = raw.strip()
    if (
        not value
        or any(ord(ch) < 32 or ch.isspace() for ch in value)
        or "\\" in value
        or "*" in value
    ):
        raise OidcTokenError(f"Некорректный адрес {name} в метаданных IdP.")
    parts = urlsplit(value)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise OidcTokenError(f"Адрес {name} в метаданных IdP должен использовать HTTPS.")
    if parts.username is not None or parts.password is not None:
        raise OidcTokenError(f"Адрес {name} не должен содержать учётных данных.")
    return value


def _b64url_decode_json(segment: str) -> dict[str, Any]:
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise OidcTokenError("Не удалось разобрать заголовок JWT.") from None
    if not isinstance(data, dict):
        raise OidcTokenError("Заголовок JWT имеет неверный формат.")
    return data


def _extract_numeric_claim(
    claims: dict[str, Any], name: str, *, required: bool
) -> float | None:
    if name not in claims or claims[name] is None:
        if required:
            raise OidcTokenError(f"В токене отсутствует обязательное поле {name}.")
        return None
    value = claims[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OidcTokenError(f"Поле {name} в токене имеет неверный тип.")
    return float(value)


def _require_numeric_claim(claims: dict[str, Any], name: str) -> float:
    value = _extract_numeric_claim(claims, name, required=True)
    if value is None:
        raise OidcTokenError(f"В токене отсутствует обязательное поле {name}.")
    return value


def _validate_subject(raw: Any) -> str:
    if not isinstance(raw, str):
        raise OidcTokenError("В токене отсутствует идентификатор пользователя (sub).")
    subject = raw.strip()
    if (
        not subject
        or subject != raw
        or len(subject) > MAX_SUBJECT_LENGTH
        or any(ord(ch) < 32 for ch in subject)
    ):
        raise OidcTokenError("Идентификатор пользователя (sub) некорректен.")
    return subject


def _optional_claim(claims: dict[str, Any], name: str, *, max_length: int) -> str | None:
    raw = claims.get(name)
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    return cleaned[:max_length]


def _default_post_logout_uri(redirect_uri: str) -> str:
    parts = urlsplit(redirect_uri)
    return f"https://{parts.netloc}/login?logged_out=1"


def idp_origin_from_issuer(issuer: str | None) -> str | None:
    if not issuer:
        return None
    parts = urlsplit(issuer)
    if parts.scheme.lower() != "https" or not parts.hostname:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname.lower()
    netloc = host if port in (None, 443) else f"{host}:{port}"
    return f"https://{netloc}"


class OidcClient:
    """Thread-safe OIDC Discovery + PKCE S256 + JWKS client."""

    def __init__(
        self,
        config: RuntimeConfig,
        *,
        http_session: Any | None = None,
        verify: bool | str | None = None,
        wall_clock: Callable[[], float] = time.time,
        mono_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if verify is False:
            raise OidcConfigurationError(
                "Отключение проверки TLS-сертификата для OIDC запрещено."
            )
        if not config.oidc_enabled:
            raise OidcConfigurationError(
                "OIDC-аутентификация не включена в настройках сервера."
            )
        if (
            not config.oidc_issuer
            or not config.oidc_client_id
            or not config.oidc_client_secret
            or not config.oidc_redirect_uri
        ):
            raise OidcConfigurationError("Неполная конфигурация OIDC-клиента.")

        if verify is None:
            resolved_verify: bool | str = (
                str(config.oidc_ca_bundle) if config.oidc_ca_bundle is not None else True
            )
        else:
            resolved_verify = verify

        self._issuer = config.oidc_issuer
        self._client_id = config.oidc_client_id
        self._client_secret = config.oidc_client_secret
        self._redirect_uri = config.oidc_redirect_uri
        self._post_logout_uri = (
            config.oidc_post_logout_redirect_uri
            or _default_post_logout_uri(config.oidc_redirect_uri)
        )
        self._scopes = config.oidc_scopes
        self._timeout = config.oidc_http_timeout
        self._clock_skew = min(max(0, config.oidc_clock_skew_seconds), MAX_CLOCK_SKEW_SECONDS)
        self._verify: bool | str = resolved_verify
        self._http = http_session if http_session is not None else requests.Session()
        self._wall_clock = wall_clock
        self._mono_clock = mono_clock
        self._jwt: Any = JsonWebToken(list(ALLOWED_ID_TOKEN_ALGS))

        self._lock = threading.Lock()
        self._discovery: OidcDiscovery | None = None
        self._discovery_expires_at = 0.0
        self._jwks: KeySet | None = None
        self._jwks_kids: set[str] = set()
        self._jwks_expires_at = 0.0
        self._jwks_last_fetch_at = 0.0

    @property
    def issuer(self) -> str:
        return self._issuer

    @property
    def client_id(self) -> str:
        return self._client_id

    @property
    def verify_tls(self) -> bool | str:
        return self._verify

    def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = self._http.get(
                url,
                timeout=self._timeout,
                verify=self._verify,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise OidcUnavailableError("Служба единого входа временно недоступна.") from None
        if response.status_code != 200:
            raise OidcUnavailableError("Служба единого входа вернула неожиданный ответ.")
        try:
            data = response.json()
        except ValueError:
            raise OidcTokenError("Ответ службы единого входа имеет неверный формат.") from None
        if not isinstance(data, dict):
            raise OidcTokenError("Ответ службы единого входа имеет неверный формат.")
        return data

    def get_discovery(self, *, force_refresh: bool = False) -> OidcDiscovery:
        now = self._mono_clock()
        with self._lock:
            if (
                not force_refresh
                and self._discovery is not None
                and now < self._discovery_expires_at
            ):
                return self._discovery

        discovery_url = f"{self._issuer}/.well-known/openid-configuration"
        payload = self._get_json(discovery_url)
        doc_issuer = payload.get("issuer")
        if doc_issuer != self._issuer:
            raise OidcTokenError(
                "Идентификатор issuer в метаданных IdP не совпадает с настройкой."
            )
        auth_endpoint = _require_https_endpoint(
            payload.get("authorization_endpoint"), name="authorization_endpoint"
        )
        token_endpoint = _require_https_endpoint(
            payload.get("token_endpoint"), name="token_endpoint"
        )
        jwks_uri = _require_https_endpoint(payload.get("jwks_uri"), name="jwks_uri")
        raw_end_session = payload.get("end_session_endpoint")
        end_session_endpoint = (
            _require_https_endpoint(raw_end_session, name="end_session_endpoint")
            if raw_end_session
            else None
        )
        discovery = OidcDiscovery(
            issuer=self._issuer,
            authorization_endpoint=auth_endpoint,
            token_endpoint=token_endpoint,
            jwks_uri=jwks_uri,
            end_session_endpoint=end_session_endpoint,
        )
        with self._lock:
            self._discovery = discovery
            self._discovery_expires_at = self._mono_clock() + DISCOVERY_TTL_SECONDS
        return discovery

    def _get_jwks(self, *, required_kid: str | None = None) -> KeySet:
        now = self._mono_clock()
        with self._lock:
            cached = self._jwks
            fresh = cached is not None and now < self._jwks_expires_at
            has_kid = required_kid is None or required_kid in self._jwks_kids
            can_refresh = (
                self._jwks_last_fetch_at == 0.0
                or (now - self._jwks_last_fetch_at) >= JWKS_REFRESH_COOLDOWN_SECONDS
            )
            if cached is not None and fresh and has_kid:
                return cached
            if cached is not None and not has_kid and not can_refresh:
                return cached

        discovery = self.get_discovery()
        payload = self._get_json(discovery.jwks_uri)
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            raise OidcTokenError("Набор ключей JWKS пуст или некорректен.")
        try:
            key_set = cast(KeySet, JsonWebKey.import_key_set(payload))
        except (JoseError, ValueError, TypeError):
            raise OidcTokenError("Не удалось загрузить ключи подписи JWKS.") from None

        kids = {
            str(item["kid"])
            for item in raw_keys
            if isinstance(item, dict) and isinstance(item.get("kid"), str)
        }
        with self._lock:
            self._jwks = key_set
            self._jwks_kids = kids
            self._jwks_last_fetch_at = self._mono_clock()
            self._jwks_expires_at = self._jwks_last_fetch_at + JWKS_TTL_SECONDS
        return key_set

    def create_authorization_request(self) -> OidcAuthRequest:
        discovery = self.get_discovery()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = create_s256_code_challenge(code_verifier)
        params = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "scope": self._scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        sep = "&" if "?" in discovery.authorization_endpoint else "?"
        auth_url = f"{discovery.authorization_endpoint}{sep}{urlencode(params)}"
        return OidcAuthRequest(
            authorization_url=auth_url,
            state=state,
            nonce=nonce,
            code_verifier=code_verifier,
            created_at=self._wall_clock(),
        )

    def _decode_and_verify_jwt(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str):
            raise OidcTokenError("Токен имеет неверный тип.")
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise OidcTokenError("Токен JWT имеет неверную структуру.")
        header = _b64url_decode_json(parts[0])
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in ALLOWED_ID_TOKEN_ALGS:
            raise OidcTokenError("Недопустимый алгоритм подписи токена.")
        kid = header.get("kid") if isinstance(header.get("kid"), str) else None
        key_set = self._get_jwks(required_kid=kid)
        try:
            claims = self._jwt.decode(token, key_set)
        except (JoseError, ValueError, TypeError):
            raise OidcTokenError("Не удалось проверить подпись токена.") from None
        return dict(claims)

    def _validate_audience(self, claims: dict[str, Any]) -> None:
        raw_aud = claims.get("aud")
        if isinstance(raw_aud, str):
            aud_list = [raw_aud]
        elif isinstance(raw_aud, list) and all(isinstance(item, str) for item in raw_aud):
            aud_list = raw_aud
        else:
            raise OidcTokenError("В токене отсутствует или некорректно поле aud.")
        if self._client_id not in aud_list:
            raise OidcTokenError("Токен предназначен другому приложению (aud).")
        azp = claims.get("azp")
        if len(aud_list) > 1 and azp != self._client_id:
            raise OidcTokenError("Поле azp не соответствует текущему клиенту.")
        if azp is not None and azp != self._client_id:
            raise OidcTokenError("Поле azp не соответствует текущему клиенту.")

    def validate_id_token(self, id_token: str, *, expected_nonce: str) -> OidcClaims:
        if not expected_nonce:
            raise OidcTokenError("Отсутствует одноразовый nonce сессии.")
        claims = self._decode_and_verify_jwt(id_token)
        if claims.get("iss") != self._issuer:
            raise OidcTokenError("Идентификатор issuer токена не совпадает с настройкой.")
        self._validate_audience(claims)

        now = self._wall_clock()
        exp = _require_numeric_claim(claims, "exp")
        iat = _require_numeric_claim(claims, "iat")
        nbf = _extract_numeric_claim(claims, "nbf", required=False)
        if now > exp + self._clock_skew:
            raise OidcTokenError("Срок действия токена истёк.")
        if iat > now + self._clock_skew:
            raise OidcTokenError("Время выпуска токена находится в будущем.")
        if nbf is not None and now + self._clock_skew < nbf:
            raise OidcTokenError("Срок действия токена ещё не наступил.")

        nonce = claims.get("nonce")
        if not isinstance(nonce, str) or not hmac.compare_digest(nonce, expected_nonce):
            raise OidcTokenError("Несовпадение одноразового nonce токена.")

        subject = _validate_subject(claims.get("sub"))
        return OidcClaims(
            issuer=self._issuer,
            subject=subject,
            preferred_username=_optional_claim(claims, "preferred_username", max_length=150),
            email=_optional_claim(claims, "email", max_length=320),
            name=_optional_claim(claims, "name", max_length=300),
        )

    def exchange_code_and_validate(
        self,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str,
    ) -> OidcClaims:
        if not code or not code_verifier:
            raise OidcTokenError("Отсутствует код авторизации или PKCE-подтверждение.")
        discovery = self.get_discovery()
        try:
            response = self._http.post(
                discovery.token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self._redirect_uri,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "code_verifier": code_verifier,
                },
                timeout=self._timeout,
                verify=self._verify,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise OidcUnavailableError("Служба единого входа временно недоступна.") from None
        if response.status_code >= 500:
            raise OidcUnavailableError("Служба единого входа временно недоступна.")
        if response.status_code != 200:
            raise OidcTokenError("Не удалось обменять код авторизации на токен.")
        try:
            payload = response.json()
        except ValueError:
            raise OidcTokenError("Ответ службы единого входа имеет неверный формат.") from None
        if not isinstance(payload, dict):
            raise OidcTokenError("Ответ службы единого входа имеет неверный формат.")
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcTokenError("В ответе службы единого входа отсутствует id_token.")
        return self.validate_id_token(id_token, expected_nonce=expected_nonce)

    def validate_logout_token(self, logout_token: str) -> OidcLogoutClaims:
        claims = self._decode_and_verify_jwt(logout_token)
        if claims.get("iss") != self._issuer:
            raise OidcTokenError("Идентификатор issuer в logout_token не совпадает.")
        self._validate_audience(claims)
        if "nonce" in claims:
            raise OidcTokenError("В logout_token не должно быть поля nonce.")
        events = claims.get("events")
        if not isinstance(events, dict) or not isinstance(
            events.get(BACKCHANNEL_LOGOUT_EVENT), dict
        ):
            raise OidcTokenError("В logout_token отсутствует событие backchannel-logout.")
        now = self._wall_clock()
        iat = _require_numeric_claim(claims, "iat")
        exp = _extract_numeric_claim(claims, "exp", required=False)
        if iat > now + self._clock_skew:
            raise OidcTokenError("Время выпуска logout_token находится в будущем.")
        if exp is not None and now > exp + self._clock_skew:
            raise OidcTokenError("Срок действия logout_token истёк.")
        subject = _validate_subject(claims.get("sub"))
        sid = _optional_claim(claims, "sid", max_length=255)
        jti = _optional_claim(claims, "jti", max_length=255)
        return OidcLogoutClaims(issuer=self._issuer, subject=subject, sid=sid, jti=jti)

    def build_logout_url(self) -> str | None:
        try:
            discovery = self.get_discovery()
        except OidcError:
            return None
        if not discovery.end_session_endpoint:
            return None
        params = urlencode(
            {
                "client_id": self._client_id,
                "post_logout_redirect_uri": self._post_logout_uri,
            }
        )
        sep = "&" if "?" in discovery.end_session_endpoint else "?"
        return f"{discovery.end_session_endpoint}{sep}{params}"
