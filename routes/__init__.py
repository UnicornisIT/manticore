"""Blueprint registration for the public Manticore route contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from flask import Blueprint, Flask

from . import abiturients, admin, auth, files, management, migration, students
from ._shared import RouteSpec, add_legacy_build_aliases


class RouteModule(Protocol):
    __name__: str

    @property
    def ROUTES(self) -> tuple[RouteSpec, ...]: ...

    def build(self, handlers: Mapping[str, Any]) -> Blueprint: ...


ROUTE_MODULES: tuple[RouteModule, ...] = (
    auth,
    abiturients,
    students,
    files,
    admin,
    migration,
    management,
)


def register_blueprints(app: Flask, handlers: Mapping[str, Any]) -> None:
    for module in ROUTE_MODULES:
        app.register_blueprint(module.build(handlers))
        add_legacy_build_aliases(app, module.ROUTES)
