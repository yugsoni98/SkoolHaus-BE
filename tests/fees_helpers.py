from datetime import date, timedelta
from typing import Any

from httpx import AsyncClient

from app.core.clock import school_today
from tests.access_helpers import switch_on
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import add_student, school_year


async def staff(setup, template: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    from tests.access_helpers import make_member

    acct = await make_member(setup, template, "schools", [setup.jaipur])
    return bearer(await token_for(setup.org_id, acct), setup.jaipur)


F = "/api/v1/fees"


async def fee_school(client: AsyncClient, approve: bool = True, late: dict[str, Any] | None = None):  # type: ignore[no-untyped-def]
    """Jaipur with classes 1 and 2, three heads and an approved structure in four quarters,
    the first already due."""
    setup, owner, year, secs = await school_year(client, grades=("1", "2"))
    await switch_on(setup.org_id, setup.jaipur, "fees")
    owner = {**owner, "X-School-Id": str(setup.jaipur)}
    heads = {}
    for code, kind, one in (
        ("TUI", "tuition", False),
        ("ADM", "admission", True),
        ("TRN", "transport", False),
    ):
        r = await client.post(
            f"{F}/heads",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "code": code,
                "name": {"en": code},
                "kind": kind,
                "one_time": one,
            },
        )
        assert r.status_code == 201, r.text
        heads[code] = r.json()["id"]
    start = date.fromisoformat(year["start_date"])
    today = school_today()
    dues = [
        today - timedelta(days=20),
        today + timedelta(days=60),
        today + timedelta(days=150),
        today + timedelta(days=240),
    ]
    dues = [max(start, min(d, date.fromisoformat(year["end_date"]))) for d in dues]
    body: dict[str, Any] = {
        "year_id": year["id"],
        "name": "Primary 2026",
        "grade_levels": ["1", "2"],
        "lines": [
            {"head_id": heads["TUI"], "amount": 4_800_000},
            {"head_id": heads["ADM"], "amount": 500_000},
            {"head_id": heads["TRN"], "amount": 1_200_001},
        ],
        "instalments": [
            {"label": f"Quarter {n}", "due_on": str(d), "percent": 25}
            for n, d in enumerate(dues, start=1)
        ],
    }
    if late:
        body["late_fee"] = late
    st = await client.post(f"{F}/structures", headers=owner, json=body)
    assert st.status_code == 201, st.text
    if approve:
        r = await client.post(
            f"{F}/structures/{st.json()['id']}/approve",
            headers=owner,
            json={"approval_reference": "SLFC/2026/04"},
        )
        assert r.status_code == 200, r.text
    return setup, owner, year, secs, heads, st.json()


async def kid(
    client: AsyncClient,
    owner: dict[str, str],
    setup,
    section: str,  # type: ignore[no-untyped-def]
    name: str = "Asha",
    admitted: date | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """A pupil admitted before the year began (so every instalment is billed), unless
    `admitted` says otherwise."""
    on = admitted or school_today() - timedelta(days=100)
    return await add_student(
        client,
        owner,
        setup.jaipur,
        None,
        name,
        admission_date=str(on),
        enrolment={"section_id": section, **kw},
    )
