"""Owner-only command line for B0: create organisations and schools, switch modules, seed.

Run with the app role's DATABASE_URL; row-level security still applies.
"""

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


async def create_org(name: str, schools: list[str]) -> uuid.UUID:
    async with unit_of_work() as s:
        org = await service.create_organisation(
            s, name, "trust" if len(schools) > 1 else "single_school"
        )
        for i, school in enumerate(schools, start=1):
            await service.create_school(s, org.id, school, code=f"S{i:02d}")
    print(f"organisation {org.id} created with {len(schools)} school(s)")
    return org.id


async def enable(org_id: uuid.UUID, school_id: uuid.UUID, module: str) -> None:
    async with unit_of_work() as s:
        await sync_catalogue(s, _registry())
        await service.enable_module(s, _registry(), org_id, school_id, module)
    print(f"module {module} enabled for school {school_id}")


async def seed() -> None:
    async with unit_of_work() as s:
        await sync_catalogue(s, _registry())
    await create_org(
        "Saraswati Vidya Trust", ["Saraswati Vidya Mandir, Jaipur", "Saraswati Vidya Mandir, Ajmer"]
    )
    await create_org("Green Valley Public School", ["Green Valley Public School"])


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-org")
    c.add_argument("--name", required=True)
    c.add_argument("--school", action="append", default=[])
    e = sub.add_parser("enable-module")
    e.add_argument("--org", type=uuid.UUID, required=True)
    e.add_argument("--school", type=uuid.UUID, required=True)
    e.add_argument("--module", required=True)
    sub.add_parser("seed")
    args = parser.parse_args()
    if args.cmd == "create-org":
        asyncio.run(create_org(args.name, args.school or [args.name]))
    elif args.cmd == "enable-module":
        asyncio.run(enable(args.org, args.school, args.module))
    else:
        asyncio.run(seed())


if __name__ == "__main__":
    main()
