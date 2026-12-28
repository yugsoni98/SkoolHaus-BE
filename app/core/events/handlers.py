"""@on("event.name") registers an async handler; each runs once per event."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

QUEUES = ("default", "messages", "documents", "finance")
Handler = Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class HandlerSpec:
    name: str  # "module.path:function", stable id used in processed_event
    event: str
    queue: str
    func: Handler


_handlers: dict[str, list[HandlerSpec]] = {}
_by_name: dict[str, HandlerSpec] = {}


def on(event: str, queue: str = "default") -> Callable[[Handler], Handler]:
    if queue not in QUEUES:
        raise ValueError(f"unknown queue {queue!r}")

    def register(func: Handler) -> Handler:
        spec = HandlerSpec(f"{func.__module__}:{func.__qualname__}", event, queue, func)
        if spec.name not in _by_name:
            _handlers.setdefault(event, []).append(spec)
            _by_name[spec.name] = spec
        return func

    return register


def handlers_for(event: str) -> list[HandlerSpec]:
    return list(_handlers.get(event, ()))


def handler_by_name(name: str) -> HandlerSpec:
    return _by_name[name]
