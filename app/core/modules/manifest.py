"""What a module declares about itself. One manifest per module, in its manifest.py."""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel

ModuleKind = Literal["core", "switchable"]


@dataclass(frozen=True)
class PermissionDef:
    code: str  # "fees.invoice.create"
    description: str
    sensitive: bool = False


@dataclass(frozen=True)
class MenuItem:
    label: dict[str, str]
    route: str
    icon: str = ""
    permission: str | None = None
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class Schedule:
    name: str
    task: str
    seconds: float


@dataclass(frozen=True)
class ModuleManifest:
    key: str
    name: dict[str, str]
    version: str
    kind: ModuleKind
    depends_on: tuple[str, ...] = ()
    router: str | None = None  # "app.modules.fees.router:router", mounted at /api/v1/<key>
    extra_routers: tuple[tuple[str, str], ...] = ()  # (import path, prefix under /api/v1)
    # Extra routers that answer without a current school, so the switch check is theirs:
    # a guardian's own pages and a gateway's webhooks. Each route still checks the switch.
    unswitched_routers: tuple[str, ...] = ()
    permissions: tuple[PermissionDef, ...] = ()
    settings_schema: type[BaseModel] | None = None
    menu: tuple[MenuItem, ...] = ()
    # Module path(s) imported to register @on handlers and background job kinds.
    event_handlers: str | tuple[str, ...] | None = None
    schedules: tuple[Schedule, ...] = field(default=())
