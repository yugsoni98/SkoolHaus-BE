import httpx
from fastapi import FastAPI
from sqlalchemy import text

from app.core.db.ids import uuid7
from app.core.db.tenant import current_tenant
from app.core.http.deps import TenantDB


async def test_tenant_header_required(app: FastAPI, client: httpx.AsyncClient) -> None:
    async def who(db: TenantDB) -> dict[str, str | None]:
        setting = (await db.execute(text("SELECT current_setting('app.org_id', true)"))).scalar()
        return {"db": setting, "ctx": str(current_tenant().org_id)}

    app.add_api_route("/_t/who", who)
    r = await client.get("/_t/who")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "auth.required"

    org = uuid7()
    r = await client.get("/_t/who", headers={"X-Dev-Org-Id": str(org)})
    assert r.status_code == 200, r.text
    assert r.json() == {"db": str(org), "ctx": str(org)}

    r = await client.get("/_t/who", headers={"X-Dev-Org-Id": "not-a-uuid"})
    assert r.status_code == 422
