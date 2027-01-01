"""A school behind one router: many staff sign in from one address (QA suite LOAD-SGN-01).

Only wrong passwords count towards the address's low limit; every attempt counts towards a
higher one."""

from httpx import AsyncClient

from app.core.redis import get_redis
from app.modules.identity import signin
from tests.identity_helpers import PASSWORD, make_staff

LOGIN = "/api/v1/auth/login/password"
MOBILE = {"X-SkoolHaus-Client": "mobile"}


async def _clear_address_limits() -> None:
    r = get_redis()
    keys = [k async for k in r.scan_iter("rl:pw_ip:*")]
    if keys:
        await r.delete(*keys)


async def test_a_staff_room_of_forty_all_get_in(client: AsyncClient) -> None:
    await _clear_address_limits()
    first = await make_staff()
    staff = [first] + [await make_staff(first.org_id) for _ in range(39)]
    for s in staff:
        r = await client.post(
            LOGIN, json={"identifier": s.phone, "password": PASSWORD}, headers=MOBILE
        )
        assert r.status_code == 200, (s.phone, r.text)
    await _clear_address_limits()


async def test_thirty_wrong_passwords_from_one_address_stop_it(client: AsyncClient) -> None:
    await _clear_address_limits()
    victims = [await make_staff() for _ in range(signin.IP_FAILURES_15M // 4 + 1)]
    misses = 0
    while misses < signin.IP_FAILURES_15M:
        for v in victims:  # four per person, under each person's own limit of five
            if misses == signin.IP_FAILURES_15M:
                break
            r = await client.post(LOGIN, json={"identifier": v.phone, "password": "wrong-pass-123"})
            assert r.status_code == 401, r.text
            misses += 1
    someone = await make_staff()
    r = await client.post(LOGIN, json={"identifier": someone.phone, "password": PASSWORD})
    assert r.status_code == 429, r.text
    assert r.json()["error"]["code"] == "request.rate_limited"
    await _clear_address_limits()
