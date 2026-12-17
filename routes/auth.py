from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask import Blueprint

from ._shared import RouteSpec, create_blueprint

ROUTES: tuple[RouteSpec, ...] = (
    RouteSpec("/login", "login", ("GET", "POST")),
    RouteSpec("/change-password", "change_password", ("GET", "POST")),
    RouteSpec("/logout", "logout"),
    RouteSpec("/register", "register", ("GET", "POST")),
    RouteSpec("/setup", "login_generation_setup", ("GET", "POST")),
)


def build(handlers: Mapping[str, Any]) -> Blueprint:
    return create_blueprint("auth", ROUTES, handlers)
