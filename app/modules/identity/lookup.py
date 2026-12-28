"""Find the accounts a login identifier opens, across organisations, without listing anyone."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.models import LoginIdentity


@dataclass(frozen=True)
class LoginMatch:
    org_id: uuid.UUID
    account_id: uuid.UUID
    kind: str
    verified: bool


async def find_login(session: AsyncSession, identifier: str) -> list[LoginMatch]:
    await session.execute(
        text("SELECT set_config('app.login_identifier', :i, true)"), {"i": identifier}
    )
    try:
        rows = (
            await session.execute(
                select(
                    LoginIdentity.org_id,
                    LoginIdentity.account_id,
                    LoginIdentity.kind,
                    LoginIdentity.verified,
                ).where(LoginIdentity.identifier == identifier)
            )
        ).all()
    finally:
        await session.execute(text("SELECT set_config('app.login_identifier', '', true)"))
    return [LoginMatch(r[0], r[1], r[2], r[3]) for r in rows]
