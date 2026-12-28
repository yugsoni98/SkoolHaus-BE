from httpx import AsyncClient

from tests.academic_helpers import make_year, trust_with_boards
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, token_for

A = "/api/v1/academic"


async def _setup(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner = await trust_with_boards(client)
    year = await make_year(client, owner, setup.jaipur)
    r = await client.post(
        f"{A}/subjects/preset", headers=owner, json={"school_id": str(setup.jaipur)}
    )
    assert r.json()["created"] == 19
    subs = (
        await client.get(f"{A}/subjects", headers=owner, params={"school_id": str(setup.jaipur)})
    ).json()["items"]
    return setup, owner, year, {s["code"]: s for s in subs}


async def _class(
    client: AsyncClient, h: dict[str, str], year: dict[str, object], grade: str, board: str = ""
) -> dict[str, str]:
    r = await client.post(
        f"{A}/classes",
        headers=h,
        json={"year_id": year["id"], "grade_level": grade, "board": board},
    )
    assert r.status_code == 201, r.text
    data: dict[str, str] = r.json()
    return data


async def test_catalogue_flags_and_class_6_preset(client: AsyncClient) -> None:
    _, owner, year, subs = await _setup(client)
    assert subs["HIN"]["indian_language"] is True
    assert subs["ENG"]["indian_language"] is False
    assert subs["MATH"]["board_code"] is None  # not guessed
    six = await _class(client, owner, year, "6")
    r = await client.post(f"{A}/classes/{six['id']}/plan/preset", headers=owner)
    assert r.json()["problems"] == []
    plan = (await client.get(f"{A}/classes/{six['id']}/plan", headers=owner)).json()
    assert [g["key"] for g in plan["groups"]] == ["third-language"]
    assert {ln["language_slot"] for ln in plan["lines"]} == {"R1", "R2", "R3", None}
    check = (await client.get(f"{A}/classes/{six['id']}/plan/check", headers=owner)).json()
    assert check == {"ok": True, "problems": []}


async def test_three_language_rule_needs_two_indian_languages(client: AsyncClient) -> None:
    setup, owner, year, subs = await _setup(client)
    fre = (
        await client.post(
            f"{A}/subjects",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "code": "FRE",
                "name": {"en": "French"},
                "kind": "language",
                "language_code": "fr",
            },
        )
    ).json()
    seven = await _class(client, owner, year, "7")
    body = {
        "groups": [
            {
                "key": "third-language",
                "name": {"en": "Third language"},
                "min_choose": 1,
                "max_choose": 1,
            }
        ],
        "lines": [
            {"subject_id": subs["ENG"]["id"], "language_slot": "R1"},
            {"subject_id": subs["HIN"]["id"], "language_slot": "R2"},
            {"subject_id": subs["MATH"]["id"]},
            {
                "subject_id": fre["id"],
                "requirement": "elective",
                "group_key": "third-language",
                "language_slot": "R3",
            },
        ],
    }
    url = f"{A}/classes/{seven['id']}/plan"
    refused = await client.put(url, headers=owner, json=body)
    assert refused.json()["error"]["code"] == "academic.plan_rules"
    problems = refused.json()["error"]["details"]["problems"]
    assert [p["rule"] for p in problems] == ["cbse-two-indian-languages"]
    assert "offers only 1 Indian languages" in problems[0]["message"]
    draft = await client.put(url, headers=owner, json={**body, "allow_problems": True})
    assert draft.status_code == 200
    # Offering Sanskrit beside French fixes it only if the student must take an Indian one.
    body["lines"].append(
        {
            "subject_id": subs["SAN"]["id"],
            "requirement": "elective",
            "group_key": "third-language",
            "language_slot": "R3",
        }
    )
    again = await client.put(url, headers=owner, json=body)
    msg = again.json()["error"]["details"]["problems"][0]["message"]
    assert "students could take only 1 Indian languages" in msg
    body["lines"] = [ln for ln in body["lines"] if ln["subject_id"] != fre["id"]]
    assert (await client.put(url, headers=owner, json=body)).status_code == 200

    # A school can switch a rule off, which is recorded in the audit log.
    await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={
            "module": "academic",
            "key": "disabled_board_rules",
            "value": ["cbse-two-indian-languages"],
            "school_id": str(setup.jaipur),
        },
    )
    body["lines"].append(
        {
            "subject_id": fre["id"],
            "requirement": "elective",
            "group_key": "third-language",
            "language_slot": "R3",
        }
    )
    body["lines"] = [ln for ln in body["lines"] if ln["subject_id"] != subs["SAN"]["id"]]
    assert (await client.put(url, headers=owner, json=body)).status_code == 200


async def test_streams_in_class_11_need_five_subjects_each(client: AsyncClient) -> None:
    setup, owner, year, subs = await _setup(client)
    eleven = await _class(client, owner, year, "11")
    streams = {}
    for code, name in (("PCM", "Science with Mathematics"), ("COM", "Commerce")):
        st = (
            await client.post(
                f"{A}/streams",
                headers=owner,
                json={"school_id": str(setup.jaipur), "code": code, "name": {"en": name}},
            )
        ).json()
        await client.post(
            f"{A}/sections",
            headers=owner,
            json={"class_id": eleven["id"], "name": code, "stream_id": st["id"]},
        )
        streams[code] = st["id"]

    def line(code: str, *names: str) -> dict[str, object]:
        return {"subject_id": subs[code]["id"], "stream_ids": [streams[n] for n in names]}

    body = {
        "lines": [
            {"subject_id": subs["ENG"]["id"]},
            line("PHY", "PCM"),
            line("CHEM", "PCM"),
            line("MATH", "PCM", "COM"),
            line("ACC", "COM"),
            line("BST", "COM"),
            line("ECO", "COM"),
            {"subject_id": subs["PE"]["id"]},
        ]
    }
    url = f"{A}/classes/{eleven['id']}/plan"
    problems = (await client.put(url, headers=owner, json=body)).json()["error"]["details"][
        "problems"
    ]
    assert [p["stream_id"] for p in problems] == [streams["PCM"]]
    assert (
        "offers only 4 subjects in the Science with Mathematics stream" in problems[0]["message"]
    )  # physical education doesn't count as a subject here
    body["lines"].append(line("CS", "PCM"))
    assert (await client.put(url, headers=owner, json=body)).status_code == 200


async def test_plan_shape_icse_and_scope(client: AsyncClient) -> None:
    setup, owner, year, subs = await _setup(client)
    await client.post(
        f"{A}/subjects/preset",
        headers=owner,
        json={"school_id": str(setup.jaipur), "board": "cisce"},
    )
    subs = {
        s["code"]: s
        for s in (
            await client.get(
                f"{A}/subjects", headers=owner, params={"school_id": str(setup.jaipur)}
            )
        ).json()["items"]
    }
    nine = await _class(client, owner, year, "9", board="cisce")
    url = f"{A}/classes/{nine['id']}/plan"
    for bad in (
        {"lines": [{"subject_id": subs["MATH"]["id"], "requirement": "elective"}]},
        {"lines": [{"subject_id": subs["MATH"]["id"]}, {"subject_id": subs["MATH"]["id"]}]},
        {
            "groups": [{"key": "g", "name": {"en": "G"}, "min_choose": 2, "max_choose": 2}],
            "lines": [
                {"subject_id": subs["MATH"]["id"], "requirement": "elective", "group_key": "g"}
            ],
        },
        {"lines": [{"subject_id": subs["MATH"]["id"], "language_slot": "R1"}]},
    ):
        r = await client.put(url, headers=owner, json=bad)
        assert r.json()["error"]["code"] == "academic.plan_shape", bad
    r = await client.put(
        url,
        headers=owner,
        json={
            "lines": [
                {"subject_id": subs[c]["id"]} for c in ("HIN", "MATH", "HCV", "GEO", "SCI", "CA")
            ]
        },
    )
    rules = {p["rule"] for p in r.json()["error"]["details"]["problems"]}
    assert rules == {"icse-english"}

    jadmin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.jaipur])
        )
    )
    shared = await client.post(
        f"{A}/subjects",
        headers=jadmin,
        json={"code": "YOGA", "name": {"en": "Yoga"}, "kind": "co_scholastic"},
    )
    assert shared.status_code == 403
    teacher = bearer(await token_for(setup.org_id, await make_member(setup, "subject_teacher")))
    assert (await client.get(url, headers=teacher)).status_code == 200
    assert (await client.put(url, headers=teacher, json={"lines": []})).status_code == 403
