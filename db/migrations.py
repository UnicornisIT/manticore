"""Ordered SQLite migrations.

Schema versions 1-5 predate this registry and are still normalized by the
idempotent compatibility callback supplied by the application. Version 6
introduces the durable migration ledger; every later schema change must be an
explicit entry in ``MIGRATIONS``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

MigrationCallback = Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: MigrationCallback


def create_schema_version_ledger(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
        """
    )


def create_oidc_identities_and_user_session_controls(connection: sqlite3.Connection) -> None:
    """Add OIDC identity bindings and immediate session revocation columns."""
    users_table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if users_table is not None:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
        if "is_active" not in columns:
            connection.execute(
                "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"
            )
        if "session_version" not in columns:
            connection.execute(
                "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1"
            )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS oidc_identities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            issuer TEXT NOT NULL,
            subject TEXT NOT NULL,
            preferred_username TEXT,
            linked_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            linked_by TEXT,
            last_login_at TEXT,
            UNIQUE(issuer, subject),
            UNIQUE(user_id, issuer)
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_oidc_identities_user_id ON oidc_identities (user_id)"
    )


MIGRATIONS = (
    Migration(6, "create_schema_version_ledger", create_schema_version_ledger),
    Migration(
        7,
        "add_oidc_identities_and_user_session_controls",
        create_oidc_identities_and_user_session_controls,
    ),
)


def record_schema_version(
    connection: sqlite3.Connection,
    version: int,
    name: str,
) -> None:
    create_schema_version_ledger(connection)
    connection.execute(
        """
        INSERT OR IGNORE INTO schema_version (version, name)
        VALUES (?, ?)
        """,
        (int(version), str(name)),
    )


def apply_schema_migrations(
    connection: sqlite3.Connection,
    current_version: int,
    compatibility_migration: MigrationCallback,
) -> None:
    """Normalize legacy schema once, then apply newer migrations in order."""
    compatibility_migration(connection)
    for migration in MIGRATIONS:
        if migration.version <= int(current_version):
            continue
        migration.apply(connection)
        record_schema_version(connection, migration.version, migration.name)
