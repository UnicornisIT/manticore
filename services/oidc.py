"""SQLite persistence helpers for explicit OIDC identity bindings."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

OIDC_ONLY_PASSWORD_MARKER = "!oidc-only"
MAX_SUBJECT_LENGTH = 255


class OidcIdentityConflictError(ValueError):
    """Raised when an explicit OIDC link violates uniqueness invariants."""


@dataclass(frozen=True, slots=True)
class OidcIdentityRecord:
    id: int
    user_id: int
    issuer: str
    subject: str
    preferred_username: str | None
    linked_at: str
    linked_by: str | None
    last_login_at: str | None


@dataclass(frozen=True, slots=True)
class OidcUserMatch:
    identity_id: int
    user_id: int
    username: str
    role: str
    approved: int
    is_active: int
    session_version: int


def _validate_subject(raw: str) -> str:
    subject = str(raw or "").strip()
    if (
        not subject
        or len(subject) > MAX_SUBJECT_LENGTH
        or any(ord(ch) < 32 for ch in subject)
    ):
        raise ValueError("Некорректный идентификатор OIDC subject (sub).")
    return subject


def _validate_issuer(raw: str) -> str:
    issuer = str(raw or "").strip().rstrip("/")
    if not issuer.startswith("https://"):
        raise ValueError("Идентификатор issuer должен начинаться с https://.")
    return issuer


def find_user_by_oidc_identity(
    conn: sqlite3.Connection,
    issuer: str,
    subject: str,
) -> OidcUserMatch | None:
    """Resolve a user strictly by (issuer, subject); never by username or email."""
    row = conn.execute(
        """
        SELECT i.id, u.id, u.username, u.role, u.approved, u.is_active, u.session_version
        FROM oidc_identities AS i
        JOIN users AS u ON u.id = i.user_id
        WHERE i.issuer = ? AND i.subject = ?
        """,
        (issuer, subject),
    ).fetchone()
    if row is None:
        return None
    return OidcUserMatch(
        identity_id=int(row[0]),
        user_id=int(row[1]),
        username=str(row[2]),
        role=str(row[3] or "viewer"),
        approved=int(row[4] or 0),
        is_active=int(row[5] if row[5] is not None else 1),
        session_version=int(row[6] if row[6] is not None else 1),
    )


def touch_oidc_identity_login(
    conn: sqlite3.Connection,
    identity_id: int,
    preferred_username: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE oidc_identities
        SET last_login_at = datetime('now', 'localtime'),
            preferred_username = COALESCE(?, preferred_username)
        WHERE id = ?
        """,
        (preferred_username, int(identity_id)),
    )


def list_user_oidc_identities(
    conn: sqlite3.Connection,
    user_id: int,
) -> list[OidcIdentityRecord]:
    rows = conn.execute(
        """
        SELECT id, user_id, issuer, subject, preferred_username,
               linked_at, linked_by, last_login_at
        FROM oidc_identities
        WHERE user_id = ?
        ORDER BY issuer, id
        """,
        (int(user_id),),
    ).fetchall()
    return [
        OidcIdentityRecord(
            id=int(row[0]),
            user_id=int(row[1]),
            issuer=str(row[2]),
            subject=str(row[3]),
            preferred_username=str(row[4]) if row[4] is not None else None,
            linked_at=str(row[5]),
            linked_by=str(row[6]) if row[6] is not None else None,
            last_login_at=str(row[7]) if row[7] is not None else None,
        )
        for row in rows
    ]


def list_oidc_binding_counts(conn: sqlite3.Connection) -> dict[int, int]:
    rows = conn.execute(
        "SELECT user_id, COUNT(*) FROM oidc_identities GROUP BY user_id"
    ).fetchall()
    return {int(row[0]): int(row[1]) for row in rows}


def link_oidc_identity(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    issuer: str,
    subject: str,
    preferred_username: str | None,
    linked_by: str | None,
) -> int:
    clean_issuer = _validate_issuer(issuer)
    clean_subject = _validate_subject(subject)
    clean_pref = (preferred_username or "").strip()[:150] or None

    existing_subject = conn.execute(
        "SELECT user_id FROM oidc_identities WHERE issuer = ? AND subject = ?",
        (clean_issuer, clean_subject),
    ).fetchone()
    if existing_subject is not None:
        if int(existing_subject[0]) == int(user_id):
            raise OidcIdentityConflictError(
                "Этот идентификатор SSO уже привязан к данному пользователю."
            )
        raise OidcIdentityConflictError(
            "Конфликт привязки: этот идентификатор SSO уже привязан к другому пользователю."
        )

    existing_user = conn.execute(
        "SELECT id FROM oidc_identities WHERE user_id = ? AND issuer = ?",
        (int(user_id), clean_issuer),
    ).fetchone()
    if existing_user is not None:
        raise OidcIdentityConflictError(
            "У пользователя уже есть привязка для указанного поставщика SSO."
        )

    cursor = conn.execute(
        """
        INSERT INTO oidc_identities
            (user_id, issuer, subject, preferred_username, linked_by)
        VALUES (?, ?, ?, ?, ?)
        """,
        (int(user_id), clean_issuer, clean_subject, clean_pref, linked_by),
    )
    return int(cursor.lastrowid or 0)


def unlink_oidc_identity(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    identity_id: int,
) -> OidcIdentityRecord | None:
    row = conn.execute(
        """
        SELECT id, user_id, issuer, subject, preferred_username,
               linked_at, linked_by, last_login_at
        FROM oidc_identities
        WHERE id = ? AND user_id = ?
        """,
        (int(identity_id), int(user_id)),
    ).fetchone()
    if row is None:
        return None
    record = OidcIdentityRecord(
        id=int(row[0]),
        user_id=int(row[1]),
        issuer=str(row[2]),
        subject=str(row[3]),
        preferred_username=str(row[4]) if row[4] is not None else None,
        linked_at=str(row[5]),
        linked_by=str(row[6]) if row[6] is not None else None,
        last_login_at=str(row[7]) if row[7] is not None else None,
    )
    conn.execute("DELETE FROM oidc_identities WHERE id = ?", (record.id,))
    bump_user_session_version(conn, int(user_id))
    return record


def bump_user_session_version(conn: sqlite3.Connection, user_id: int) -> int:
    conn.execute(
        "UPDATE users SET session_version = COALESCE(session_version, 1) + 1 WHERE id = ?",
        (int(user_id),),
    )
    row = conn.execute(
        "SELECT session_version FROM users WHERE id = ?",
        (int(user_id),),
    ).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 1


def bump_session_version_by_oidc_subject(
    conn: sqlite3.Connection,
    issuer: str,
    subject: str,
) -> int | None:
    row = conn.execute(
        """
        SELECT user_id FROM oidc_identities
        WHERE issuer = ? AND subject = ?
        """,
        (issuer, subject),
    ).fetchone()
    if row is None:
        return None
    user_id = int(row[0])
    bump_user_session_version(conn, user_id)
    return user_id
