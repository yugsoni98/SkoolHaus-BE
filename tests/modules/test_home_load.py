"""The same morning rush as loadtest/home.js, in process: 50 parents open home at the same
instant on one worker. One home costs about 15 ms, so on one worker the last of 50 waits
behind the others; production runs a worker per CPU.

Two checks, so a slow shared machine (GitHub's runners) doesn't fail it while a real
slowdown still does:
- one home on its own, measured on this machine, stays under 60 ms (four times the design
  figure), so the home itself getting slower is caught;
- 50 at once take no more than about 50 homes in a row on this machine, with room for
  scheduling, so homes that block each other (a lock, a shared connection, work done once
  per request that should be shared) are caught whatever the machine's speed."""

import asyncio
import uuid

from httpx import AsyncClient

from tests.attendance_helpers import att_school, last_weekday, mark
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def test_fifty_parents_at_once(client: AsyncClient) -> None:
    setup, owner, _, _, sec, kids, th = await att_school(client, pupils=25)
    await mark(client, th, sec, last_weekday(), {kids[0]["id"]: "A"})
    heads = []
    for k in kids:
        g = (
            await client.post(
                f"{P}/students/{k['id']}/guardians",
                headers=owner,
                json={
                    "relation": "mother",
                    "guardian": {"first_name": "M", "phones": [random_phone()]},
                },
            )
        ).json()["items"][0]
        inv = await client.post(f"{P}/guardians/{g['id']}/invite", headers=owner)
        heads.append(bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"]))))

    async def one(h: dict[str, str]) -> float:
        r = await client.get("/api/v1/me/home", headers=h)
        assert r.status_code == 200, r.text
        return float(r.headers["server-timing"].split("dur=")[1])

    import statistics
    import time

    for h in heads[:3]:  # warm caches and connections first
        await one(h)
    alone = statistics.median([await one(heads[i % len(heads)]) for i in range(10)])
    assert alone < 60, f"one home took {alone} ms on its own"

    start = time.perf_counter()
    times = sorted(await asyncio.gather(*[one(heads[i % len(heads)]) for i in range(50)]))
    wall = time.perf_counter() - start
    limit = max(1500.0, 50 * alone * 1.5 + 250)
    assert times[-1] < limit, (f"one alone {alone} ms, limit {limit} ms", times)
    assert wall < limit / 1000 * 2, (wall, limit)  # wall time includes the test client itself
