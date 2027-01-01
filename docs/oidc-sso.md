# Единый вход (OIDC SSO) в серверной Manticore

Manticore поддерживает стандартизованную аутентификацию OpenID Connect (Authorization Code + PKCE S256) для серверного развёртывания. Используются только стандартные механизмы OIDC Discovery, JWKS, RP-Initiated Logout и (опционально) Back-Channel Logout.

## Режимы аутентификации (`MANTICORE_AUTH_MODE`)

| Режим | Поведение |
| --- | --- |
| `local` (по умолчанию) | Только локальные учётные записи SQLite. Подходит для локального запуска, разработки и Windows Desktop в локальном режиме. |
| `hybrid` | Доступны одновременно кнопка SSO и локальная форма входа. Используется на этапе миграции и первичной привязки пользователей. |
| `oidc_required` | Вход только через единый вход (SSO). Прямой `POST /login` и маршруты `/register` возвращают `403`. |

## Основные переменные окружения

- `SESSION_COOKIE_NAME` — имя cookie сессии (по умолчанию `manticore_session`, чтобы не конфликтовать с соседними сервисами на одном домене).
- `SESSION_COOKIE_SECURE` — обязателен `true` для режимов `hybrid` и `oidc_required` (при попытке запустить с `false` сервер завершает старт с ошибкой).
- `MANTICORE_PUBLIC_BASE_URL` — канонический HTTPS-адрес панели (используется для вычисления `OIDC_REDIRECT_URI`, если последний не задан явно).
- `MANTICORE_TRUST_PROXY_COUNT` — число доверенных reverse proxy для `ProxyFix` (по умолчанию `0`).
- `OIDC_ISSUER` — HTTPS URL поставщика идентификации без завершающего `/`.
- `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` — параметры конфиденциального клиента.
- `OIDC_REDIRECT_URI` — точный HTTPS callback URL (`/auth/oidc/callback`, без query и масок).
- `OIDC_POST_LOGOUT_REDIRECT_URI` — адрес возврата после RP-Initiated Logout (по умолчанию `<scheme>://<host>/login?logged_out=1`).
- `OIDC_CA_BUNDLE` — опциональный путь к доверенному файлу корневых сертификатов (отключение проверки TLS запрещено).
- `OIDC_HTTP_TIMEOUT`, `OIDC_CLOCK_SKEW_SECONDS` (≤ 60), `OIDC_FLOW_TTL_SECONDS` (60–600).
- `OIDC_BACKCHANNEL_LOGOUT_ENABLED` — включает `POST /auth/oidc/backchannel-logout` (по умолчанию `true`).

## Миграция SQLite `v6 -> v7`

Миграция `7` (`add_oidc_identities_and_user_session_controls`) выполняется автоматически с предварительной резервной копией через `db_safety.migrate_database`:

- добавляет таблицу `oidc_identities` (`user_id`, `issuer`, `subject`, `preferred_username`, `linked_at`, `linked_by`, `last_login_at`, ограничения `UNIQUE(issuer, subject)` и `UNIQUE(user_id, issuer)`);
- добавляет в `users` колонки `is_active INTEGER NOT NULL DEFAULT 1` и `session_version INTEGER NOT NULL DEFAULT 1`.

Бизнес-таблицы (`abiturients`, `students`, `groups`, `enrollment_orders`, `enrollment_candidates`, `student_group_transfers`) миграцией **не затрагиваются**.

## Привязка учётных записей и роли

- Поиск пользователя при входе выполняется **строго** по паре `(issuer, sub)`. Автоматическая привязка по `username` или `email` отключена.
- Управление привязками, статусом `is_active` и принудительным завершением сессий находится в карточке пользователя (`/edit_user/<id>`).
- При создании OIDC-only пользователя пароль можно оставить пустым — в базе сохраняется невалидный маркер `!oidc-only`, исключающий локальный вход по паролю.
- Локальные роли Manticore (`admin`, `manager`, `operator`, `assistant`, `viewer`) остаются полностью независимыми от ролей других приложений.

## Проверка безопасности токенов и сессий

- Принимаются только подписи `RS256`, `ES256`, `PS256` (алгоритмы `none` и `HS*` отклоняются).
- Проверяются `iss`, `aud`, `azp`, `exp`, `iat`, `nbf` (±60 с), одноразовый `nonce` и `state`.
- На **каждый** HTTP-запрос декораторы `login_required`, `admin_required` и `role_required` перепроверяют в SQLite `approved=1`, `is_active=1` и совпадение `session_version`.
- Выход выполняется только через `POST /logout` с CSRF-токеном; при активной OIDC-сессии выполняется RP-Initiated Logout.
- В `audit_logs` записываются события `auth.oidc_login_success`, `auth.oidc_login_failed`, `auth.oidc_unlinked_subject`, `auth.oidc_login_denied`, `auth.oidc_identity_linked`, `auth.oidc_identity_unlinked`, `auth.oidc_backchannel_logout`, `auth.user_sessions_revoked`, `auth.logout`, `auth.break_glass_login` без токенов, кодов, секретов и паролей.

## Аварийный режим (Break-Glass)

По умолчанию `BREAK_GLASS_ENABLED=false` и маршрут `/auth/emergency-login` возвращает `404`. Для временного восстановления доступа при недоступности IdP:

1. Задайте `BREAK_GLASS_ENABLED=true` и `BREAK_GLASS_ALLOWED_USERS=<логин_админа>`.
2. Пароль аварийного администратора должен быть не короче 16 символов; действует защита от перебора.
3. Во время активной аварийной сессии в интерфейсе отображается предупреждающий баннер.
4. После восстановления IdP немедленно верните `BREAK_GLASS_ENABLED=false` и перезапустите службу.

## Manticore Desktop (локальный и fallback-режим)

Локальный режим (`mode="local"`) и автономный резервный режим (`fallback`) приложения Manticore Desktop используют локальные учётные записи SQLite и **не являются** общим единым входом (SSO). Для работы с общим SSO используйте серверное веб-приложение Manticore по HTTPS.

## План отката

- Быстрый откат без изменения БД: выставить `MANTICORE_AUTH_MODE=local` (и при необходимости `SESSION_COOKIE_SECURE=false` для loopback-стенда) и перезапустить службу.
- Полный откат схемы: остановить службу и восстановить резервную копию SQLite `*.backup-before-migration-*.db`, созданную перед миграцией `v6 -> v7`, с помощью прежней версии приложения.
