"""Who and where a request comes from, for the audit log. Set by the request middleware
and by the Actor dependency; empty for jobs and the CLI."""

import uuid
from contextvars import ContextVar, Token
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


@dataclass
class AuditMark:
    """Whether the current request has written an audit row. The audit safety net starts one
    per request; the audit writer ticks it. It is mutable on purpose, so a tick made inside
    the endpoint's own task is seen by the middleware that started it."""

    written: bool = False


_audit_mark: ContextVar[AuditMark | None] = ContextVar("audit_mark", default=None)


def start_audit_mark() -> tuple[AuditMark, Token[AuditMark | None]]:
    mark = AuditMark()
    return mark, _audit_mark.set(mark)


def end_audit_mark(token: Token[AuditMark | None]) -> None:
    _audit_mark.reset(token)


def mark_audited() -> None:
    mark = _audit_mark.get()
    if mark is not None:
        mark.written = True
