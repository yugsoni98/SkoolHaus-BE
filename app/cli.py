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
    modules: tuple[str, ...] = (),
) -> uuid.UUID:
    await _sync()
    registry = _registry()
    async with unit_of_work() as s:
        org = await service.create_organisation(
            s, name, "trust" if len(schools) > 1 else "single_school"
        )
        for i, school in enumerate(schools, start=1):
            made = await service.create_school(s, org.id, school, code=f"S{i:02d}")
            for key in modules:
                await service.enable_module(s, registry, org.id, made.id, key)
        if owner_phone or owner_email:
            from app.modules.access.bootstrap import bootstrap_organisation
            from app.modules.identity.accounts import NewAccount

            await bootstrap_organisation(
                s, org.id, NewAccount(owner_name, "staff", phone=owner_phone, email=owner_email)
            )
        # The SkoolHaus team's directory, so the console lists it
        from app.core.db.tenant import apply_tenant
        from app.modules.platform_ops.models import PlatformTenant

        await apply_tenant(s, None)
        s.add(
            PlatformTenant(
                org_id=org.id,
                name=org.name,
                kind=org.kind,
                owner_contact=owner_email or owner_phone,
            )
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


def _switchable() -> tuple[str, ...]:
    return tuple(sorted(k for k, m in _registry().by_key.items() if m.kind == "switchable"))


async def seed() -> None:
    """Two sample organisations with every switchable module on, so each screen has data."""
    modules = _switchable()
    await create_org(
        "Saraswati Vidya Trust",
        ["Saraswati Vidya Mandir, Jaipur", "Saraswati Vidya Mandir, Ajmer"],
        owner_name="Trust Owner",
        owner_email="owner@saraswati.example",
        modules=modules,
    )
    await create_org(
        "Green Valley Public School",
        ["Green Valley Public School"],
        owner_name="School Owner",
        owner_email="owner@greenvalley.example",
        modules=modules,
    )


async def set_password(identifier: str, password: str) -> int:
    """Local testing only: give a staff account a password and make it active, so it can
    sign in without the invite code. Refused when APP_ENV is production."""
    from datetime import UTC, datetime

    from app.core.db.tenant import apply_tenant
    from app.modules.identity.invites import _identities
    from app.modules.identity.invites import set_password as store
    from app.modules.identity.lookup import find_login
    from app.modules.identity.models import UserAccount
    from app.modules.identity.normalise import normalise_identifier

    if get_settings().app_env == "production":
        raise SystemExit("set-password is for local testing; use the invite or reset on a server")
    _, ident = normalise_identifier(identifier)
    changed = 0
    async with unit_of_work() as s:
        for m in await find_login(s, ident):
            await apply_tenant(s, m.org_id)
            account = await s.get(UserAccount, m.account_id)
            if (
                account is None
                or account.kind != "staff"
                or account.status
                not in (
                    "invited",
                    "active",
                )
            ):
                continue
            await store(s, account, password)
            account.status = "active"
            # As if the invite was just accepted: the authenticator can be set up in the next
            # 30 minutes without a code to the phone (which the fake sender only prints).
            account.invite_accepted_at = datetime.now(UTC)
            for i in await _identities(s, account.id):
                i.verified = True
            changed += 1
    print(f"password set for {changed} account(s)")
    return 0 if changed else 1


async def create_operator(email: str, name: str, role: str = "support") -> None:
    import getpass

    from app.modules.identity.totp import provisioning_uri
    from app.modules.platform_ops.service import create_operator as make

    password = getpass.getpass("Password for the operator (not shown): ")
    if password != getpass.getpass("Type it again: "):
        raise SystemExit("The two passwords differ")
    async with unit_of_work() as s:
        op, secret = await make(s, email, name, password, role)
    print(f"{role} operator {op.id} created")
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
    o = sub.add_parser("create-operator", help="add a SkoolHaus support operator")
    o.add_argument("--email", required=True)
    o.add_argument("--name", required=True)
    o.add_argument(
        "--role",
        choices=("support", "admin"),
        default="support",
        help="support: read-only support sessions; admin: may also ask for write access",
    )
    pw = sub.add_parser(
        "set-password", help="local testing: set a staff account's password and activate it"
    )
    pw.add_argument("--login", required=True, help="the email or phone the account signs in with")
    pw.add_argument(
        "--password-stdin", action="store_true", help="read the password from standard input"
    )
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
        asyncio.run(create_operator(args.email, args.name, args.role))
    elif args.cmd == "set-password":
        import getpass
        import sys

        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass("New password (not shown): ")
            if password != getpass.getpass("Type it again: "):
                raise SystemExit("The two passwords differ")
        raise SystemExit(asyncio.run(set_password(args.login, password)))
    elif args.cmd == "audit-verify":
        raise SystemExit(asyncio.run(audit_verify(args.org)))
    else:
        asyncio.run(seed())


if __name__ == "__main__":
    main()
