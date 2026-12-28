"""Who and where a request comes from, for the audit log. Set by the request middleware
and by the Actor dependency; empty for jobs and the CLI."""

import uuid
from contextvars import ContextVar
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class RequestMeta:
    ip: str | None = None
    user_agent: str | None = None
    request_id: str | None = None
    account_id: uuid.UUID | None = None
    actor_kind: str | None = None
    impersonated_by: uuid.UUID | None = None


_meta: ContextVar[RequestMeta | None] = ContextVar("request_meta", default=None)


def request_meta() -> RequestMeta:
    return _meta.get() or RequestMeta()


def set_request_meta(meta: RequestMeta) -> None:
    _meta.set(meta)


def set_request_actor(account_id: uuid.UUID, kind: str, impersonated_by: uuid.UUID | None) -> None:
    _meta.set(
        replace(
            request_meta(), account_id=account_id, actor_kind=kind, impersonated_by=impersonated_by
        )
    )
