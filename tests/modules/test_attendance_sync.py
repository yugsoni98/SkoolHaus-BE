from httpx import AsyncClient

from tests.attendance_helpers import T, att_school, last_weekday, mark


async def test_offline_marking_round_trip(client: AsyncClient) -> None:
    _setup, owner, _, secs, sec, kids, th = await att_school(client, pupils=3)
    first = (await client.get(f"{T}/sync", headers=th)).json()
    assert [s["section_id"] for s in first["sections"]] == [sec]
    assert len(first["sections"][0]["students"]) == 3
    assert first["registers"] == []
    today, yesterday = last_weekday(), last_weekday(back=1)
    # The teacher marks two days on the phone while offline; meanwhile the office saves
    # one of the same registers.
    await mark(client, owner, sec, yesterday, {kids[2]["id"]: "H"})
    r = await client.post(
        f"{T}/sync",
        headers=th,
        json={
            "sheets": [
                {
                    "client_id": "a",
                    "section_id": sec,
                    "date": str(today),
                    "version": 0,
                    "marks": [{"student_id": kids[0]["id"], "mark": "A"}],
                },
                {
                    "client_id": "b",
                    "section_id": sec,
                    "date": str(yesterday),
                    "version": 0,
                    "marks": [{"student_id": kids[1]["id"], "mark": "A"}],
                },
                {
                    "client_id": "c",
                    "section_id": secs["Class 7 A"]["id"],
                    "date": str(today),
                    "version": 0,
                    "marks": [],
                },
            ]
        },
    )
    assert r.status_code == 200, r.text
    res = {x["client_id"]: x for x in r.json()["results"]}
    assert res["a"] == {"client_id": "a", "status": "saved", "version": 1}
    assert res["b"]["status"] == "conflict"
    latest = {s["student_id"]: s["mark"] for s in res["b"]["latest"]["students"]}
    assert latest[kids[2]["id"]] == "H"
    assert res["c"] == {"client_id": "c", "status": "error", "code": "record.not_found"}
    later = (await client.get(f"{T}/sync", headers=th, params={"since": first["cursor"]})).json()
    assert sorted(x["date"] for x in later["registers"]) == sorted([str(today), str(yesterday)])
    again = (await client.get(f"{T}/sync", headers=th, params={"since": later["cursor"]})).json()
    assert again["registers"] == []
