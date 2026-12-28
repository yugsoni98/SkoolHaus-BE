"""Owner-only command line: create organisations, schools and their first owner; switch
modules; seed sample data. Runs as the app role, so row-level security still applies."""

import argparse
import asyncio
import uuid

from app.core.config import get_settings
from app.core.db.session import unit_of_work
from app.core.modules.catalogue import sync_catalogue
from app.core.modules.registry import ModuleRegistry, discover
from app.modules.platform import service


def _registry() -> ModuleRegistry:
    return ModuleRegistry(discover(get_settings().enabled_modules))


async def _sync() -> None:
    registry = _registry()
    async with unit_of_work() as s:
        await sync_catalogue(s, registry)
        if "access" in registry.by_key:
            from app.modules.access.service import sync_permissions

            await sync_permissions(s, registry)


async def create_org(
    name: str,
    schools: list[str],
    owner_name: str = "Owner",
    owner_phone: str | None = None,
    owner_email: str | None = None,
) -> uuid.UUID:
    await _sync()
    async with unit_of_work() as s:
        org = await service.create_organisation(
            s, name, "trust" if len(schools) > 1 else "single_school"
        )
        for i, school in enumerate(schools, start=1):
            await service.create_school(s, org.id, school, code=f"S{i:02d}")
        if owner_phone or owner_email:
            from app.modules.access.bootstrap import bootstrap_organisation
            from app.modules.identity.accounts import NewAccount

            await bootstrap_organisation(
                s, org.id, NewAccount(owner_name, "staff", phone=owner_phone, email=owner_email)
            )
    print(f"organisation {org.id} created with {len(schools)} school(s)")
    if owner_phone or owner_email:
        print("owner invited; the invite code went through the configured OTP sender")
    return org.id


async def enable(org_id: uuid.UUID, school_id: uuid.UUID, module: str) -> None:
    await _sync()
    async with unit_of_work() as s:
        await service.enable_module(s, _registry(), org_id, school_id, module)
    print(f"module {module} enabled for school {school_id}")


async def seed() -> None:
    await create_org(
        "Saraswati Vidya Trust",
        ["Saraswati Vidya Mandir, Jaipur", "Saraswati Vidya Mandir, Ajmer"],
        owner_name="Trust Owner",
        owner_email="owner@saraswati.example",
    )
    await create_org(
        "Green Valley Public School",
        ["Green Valley Public School"],
        owner_name="School Owner",
        owner_email="owner@greenvalley.example",
    )


async def create_operator(email: str, name: str) -> None:
    import getpass

    from app.modules.identity.totp import provisioning_uri
    from app.modules.platform_ops.service import create_operator as make

    password = getpass.getpass("Password for the operator (not shown): ")
    if password != getpass.getpass("Type it again: "):
        raise SystemExit("The two passwords differ")
    async with unit_of_work() as s:
        op, secret = await make(s, email, name, password)
    print(f"operator {op.id} created")
    print("Add this to the operator's authenticator app now; it is not shown again:")
    print(provisioning_uri(secret, op.email))


async def audit_verify(org: uuid.UUID | None) -> int:
    from app.modules.audit.verify import verify_all, verify_org

    if org is not None:
        async with unit_of_work() as s:
            reports = [await verify_org(s, org)]
    else:
        reports = await verify_all()
    for r in reports:
        state = "ok" if r.ok else f"BROKEN at row {r.broken_at_seq}: {r.reason}"
        print(f"{r.org_id}  {r.rows} rows  {state}")
    return 0 if all(r.ok for r in reports) else 1


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-org")
    c.add_argument("--name", required=True)
    c.add_argument("--school", action="append", default=[])
    c.add_argument("--owner-name", default="Owner")
    c.add_argument("--owner-phone")
    c.add_argument("--owner-email")
    e = sub.add_parser("enable-module")
    e.add_argument("--org", type=uuid.UUID, required=True)
    e.add_argument("--school", type=uuid.UUID, required=True)
    e.add_argument("--module", required=True)
    sub.add_parser("seed")
    o = sub.add_parser("create-operator", help="add a ClassHive support operator")
    o.add_argument("--email", required=True)
    o.add_argument("--name", required=True)
    v = sub.add_parser("audit-verify")
    v.add_argument("--org", type=uuid.UUID)
    args = parser.parse_args()
    if args.cmd == "create-org":
        asyncio.run(
            create_org(
                args.name,
                args.school or [args.name],
                args.owner_name,
                args.owner_phone,
                args.owner_email,
            )
        )
    elif args.cmd == "enable-module":
        asyncio.run(enable(args.org, args.school, args.module))
    elif args.cmd == "create-operator":
        asyncio.run(create_operator(args.email, args.name))
    elif args.cmd == "audit-verify":
        raise SystemExit(asyncio.run(audit_verify(args.org)))
    else:
        asyncio.run(seed())


if __name__ == "__main__":
    main()
