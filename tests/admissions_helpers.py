from typing import Any

from httpx import AsyncClient

from tests.identity_helpers import random_phone
from tests.people_helpers import school_year

AD = "/api/v1/admissions"


async def open_cycle(
    client: AsyncClient,
    grades: tuple[str, str] = ("1", "2"),
    seats: list[dict[str, Any]] | None = None,
):  # type: ignore[no-untyped-def]
    setup, owner, year, secs = await school_year(client, grades=grades)
    cycle = (
        await client.post(
            f"{AD}/cycles",
            headers=owner,
            json={
                "year_id": year["id"],
                "name": "Admissions 2026",
                "opens_on": year["start_date"],
                "closes_on": year["end_date"],
            },
        )
    ).json()
    await client.patch(f"{AD}/cycles/{cycle['id']}", headers=owner, json={"status": "open"})
    if seats is not None:
        r = await client.put(
            f"{AD}/cycles/{cycle['id']}/seats", headers=owner, json={"seats": seats}
        )
        assert r.status_code == 200, r.text
    return setup, owner, year, secs, cycle


async def apply(
    client: AsyncClient,
    h: dict[str, str],
    cycle_id: str,
    grade: str = "1",
    pool: str = "general",
    birth: str = "2019-01-15",
    first: str = "Anya",
    **kw: Any,
) -> dict[str, Any]:
    r = await client.post(
        f"{AD}/applications",
        headers=h,
        json={
            "cycle_id": cycle_id,
            "grade_level": grade,
            "pool": pool,
            "child": {
                "first_name": first,
                "last_name": "Gupta",
                "birth_date": birth,
                "gender": "female",
            },
            "guardians": [{"relation": "mother", "first_name": "Ritu", "phone": random_phone()}],
            **kw,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()
