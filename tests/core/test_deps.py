import httpx
from fastapi import FastAPI
from sqlalchemy import text

from app.core.db.ids import uuid7
from app.core.db.tenant import current_tenant
from app.core.http.deps import TenantDB
from tests.identity_helpers import bearer, make_staff, token_for


async def test_tenant_comes_only_from_a_verified_token(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    async def who(db: TenantDB) -> dict[str, str | None]:
        setting = (await db.execute(text("SELECT current_setting('app.org_id', true)"))).scalar()
        return {"db": setting, "ctx": str(current_tenant().org_id)}

    app.add_api_route("/_t/who", who)
    r = await client.get("/_t/who")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "auth.required"

    # The old dev header is ignored everywhere now.
    r = await client.get("/_t/who", headers={"X-Dev-Org-Id": str(uuid7())})
    assert r.status_code == 401

    made = await make_staff()
    token = await token_for(made.org_id, made.account_id)
    r = await client.get("/_t/who", headers=bearer(token))
    assert r.status_code == 200, r.text
    assert r.json() == {"db": str(made.org_id), "ctx": str(made.org_id)}

    r = await client.get("/_t/who", headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401
