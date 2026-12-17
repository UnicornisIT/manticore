from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask import Blueprint

from ._shared import RouteSpec, create_blueprint

ROUTES: tuple[RouteSpec, ...] = (
    RouteSpec("/enrollment_candidates/sync", "enrollment_candidates_sync", ("POST",)),
    RouteSpec("/abiturients_to_students", "abiturients_to_students", ("GET", "POST")),
    RouteSpec("/migration_wizard", "migration_wizard"),
)


def build(handlers: Mapping[str, Any]) -> Blueprint:
    return create_blueprint("migration", ROUTES, handlers)
