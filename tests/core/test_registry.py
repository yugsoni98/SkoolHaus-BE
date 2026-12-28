import httpx
import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.tenant import apply_tenant
from app.core.modules.catalogue import enabled_for_school, sync_catalogue
from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.core.modules.models import Module
from app.core.modules.registry import ModuleRegistry, RegistryError, discover, validate
from tests.factories import make_org, make_school


def mf(key: str, *deps: str, **kw: object) -> ModuleManifest:
    return ModuleManifest(
        key=key,
        name={"en": key},
        version="1.0.0",
        kind=kw.pop("kind", "core"),
        depends_on=deps,
        **kw,
    )  # type: ignore[arg-type]


def test_dependency_order() -> None:
    ordered = validate([mf("fees", "people"), mf("people", "core1"), mf("core1")])
    assert [m.key for m in ordered] == ["core1", "people", "fees"]


@pytest.mark.parametrize(
    ("manifests", "message"),
    [
        ([mf("fees", "people")], "missing module 'people'"),
        ([mf("aa", "bb"), mf("bb", "aa")], "dependency cycle"),
        ([mf("aa"), mf("aa")], "duplicate"),
        ([mf("Bad-Key")], "not valid"),
        ([mf("fees", permissions=(PermissionDef("people.x.read", "x"),))], "must start with"),
    ],
)
def test_bad_manifests_stop_startup(manifests: list[ModuleManifest], message: str) -> None:
    with pytest.raises(RegistryError, match=message):
        validate(manifests)


def test_settings_without_defaults_stop_startup() -> None:
    class NeedsValue(BaseModel):
        late_fee_paise: int

    with pytest.raises(RegistryError, match="default"):
        validate([mf("fees", settings_schema=NeedsValue)])


def test_builtin_discovery() -> None:
    keys = [m.key for m in discover(["system", "platform"])]
    assert keys == ["system", "platform"]


async def test_catalogue_endpoint(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/system/modules")
    assert r.status_code == 200
    assert {m["key"] for m in r.json()["items"]} >= {"system", "platform"}


async def test_sync_catalogue_upserts(db: AsyncSession, app: FastAPI) -> None:
    await sync_catalogue(db, app.state.registry)
    await sync_catalogue(db, app.state.registry)
    keys = set((await db.execute(select(Module.key))).scalars())
    assert {"system", "platform"} <= keys


async def test_switchable_module_hidden_until_enabled(db: AsyncSession) -> None:
    demo_router = APIRouter()

    @demo_router.get("/ping")
    async def ping() -> dict[str, str]:
        return {"pong": "yes"}

    import sys
    import types

    mod = types.ModuleType("tests._demo_router")
    mod.router = demo_router  # type: ignore[attr-defined]
    sys.modules["tests._demo_router"] = mod
    registry = ModuleRegistry(
        [
            *discover(["system", "platform"]),
            mf("demo", "platform", kind="switchable", router="tests._demo_router:router"),
        ]
    )
    org = await make_org(db)
    school = await make_school(db, org, "D1")
    await apply_tenant(db, org)
    await sync_catalogue(db, registry)
    assert [m["key"] for m in await enabled_for_school(db, registry, school)] == [
        "system",
        "platform",
    ]
    await db.execute(
        text(
            "INSERT INTO school_module (id, org_id, school_id, module_key, enabled) "
            "VALUES (gen_random_uuid(), :o, :s, 'demo', true)"
        ),
        {"o": org, "s": school},
    )
    assert "demo" in [m["key"] for m in await enabled_for_school(db, registry, school)]


async def test_guard_returns_not_enabled(client: httpx.AsyncClient) -> None:

    demo = FastAPI()
    from app.core.http.errors import install_error_handlers
    from app.core.modules.guard import require_module

    install_error_handlers(demo)
    router = APIRouter()

    @router.get("/ping")
    async def ping() -> dict[str, str]:
        return {"pong": "yes"}

    demo.include_router(router, prefix="/api/v1/demo", dependencies=[require_module("demo")])
    transport = httpx.ASGITransport(app=demo, raise_app_exceptions=False)
    from app.modules.access import actor  # noqa: F401  installs the tenant resolver
    from tests.access_helpers import make_member, make_org_setup
    from tests.identity_helpers import bearer, token_for

    setup = await make_org_setup()
    member = await make_member(setup, "school_admin")
    headers = bearer(await token_for(setup.org_id, member), setup.jaipur)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/demo/ping", headers=headers)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "module.not_enabled"
