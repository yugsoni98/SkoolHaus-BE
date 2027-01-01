"""Loads manifests, checks them, mounts routers and records the module catalogue."""

import importlib
import re
from collections.abc import Iterable
from importlib.metadata import entry_points
from typing import Any

from fastapi import APIRouter, FastAPI

from app.core.modules.manifest import ModuleManifest

_KEY = re.compile(r"^[a-z][a-z0-9_]{1,30}$")


class RegistryError(RuntimeError):
    """A manifest problem that must stop the app from starting."""


def _import(path: str) -> Any:
    module_path, _, attr = path.partition(":")
    module = importlib.import_module(module_path)
    return getattr(module, attr) if attr else module


def discover(enabled: Iterable[str]) -> list[ModuleManifest]:
    """Built-in modules named in ENABLED_MODULES, plus add-ons from the entry point."""
    found: list[ModuleManifest] = []
    for key in enabled:
        found.append(_import(f"app.modules.{key}.manifest:manifest"))
    for ep in entry_points(group="skoolhaus.modules"):
        found.append(ep.load())
    return found


def validate(manifests: list[ModuleManifest]) -> list[ModuleManifest]:
    """Check keys, dependencies, cycles, permission prefixes, settings defaults.

    Returns the manifests in dependency order.
    """
    by_key: dict[str, ModuleManifest] = {}
    for m in manifests:
        if not _KEY.match(m.key):
            raise RegistryError(f"module key {m.key!r} is not valid")
        if m.key in by_key:
            raise RegistryError(f"duplicate module key {m.key!r}")
        by_key[m.key] = m
    for m in manifests:
        for dep in m.depends_on:
            if dep not in by_key:
                raise RegistryError(f"module {m.key!r} depends on missing module {dep!r}")
        for p in m.permissions:
            if not p.code.startswith(f"{m.key}."):
                raise RegistryError(f"permission {p.code!r} must start with {m.key!r}.")
        if m.settings_schema is not None:
            try:
                m.settings_schema()
            except Exception as exc:
                raise RegistryError(
                    f"settings of {m.key!r} need a default for every field"
                ) from exc

    ordered: list[ModuleManifest] = []
    state: dict[str, str] = {}

    def visit(key: str, path: tuple[str, ...]) -> None:
        if state.get(key) == "done":
            return
        if state.get(key) == "visiting":
            raise RegistryError(f"dependency cycle: {' -> '.join((*path, key))}")
        state[key] = "visiting"
        for dep in by_key[key].depends_on:
            visit(dep, (*path, key))
        state[key] = "done"
        ordered.append(by_key[key])

    for m in manifests:
        visit(m.key, ())
    return ordered


class ModuleRegistry:
    def __init__(self, manifests: list[ModuleManifest]) -> None:
        self.manifests = validate(manifests)
        self.by_key = {m.key: m for m in self.manifests}

    def is_core(self, key: str) -> bool:
        return self.by_key[key].kind == "core"

    def load_handlers(self) -> None:
        for m in self.manifests:
            paths = (m.event_handlers,) if isinstance(m.event_handlers, str) else m.event_handlers
            for path in paths or ():
                importlib.import_module(path)

    def mount(self, app: FastAPI, prefix: str = "/api/v1") -> None:
        self.load_handlers()
        for m in self.manifests:
            dependencies = []
            if m.kind == "switchable":
                from app.core.modules.guard import require_module

                dependencies.append(require_module(m.key))
            mounts = [(m.router, f"/{m.key}")] if m.router else []
            mounts += list(m.extra_routers)
            for path, sub in mounts:
                router: APIRouter = _import(path)
                deps = [] if path in m.unswitched_routers else dependencies
                app.include_router(router, prefix=f"{prefix}{sub}", tags=[m.key], dependencies=deps)
