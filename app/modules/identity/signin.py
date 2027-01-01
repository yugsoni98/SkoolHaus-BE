"""Sign-in flows. Every failure looks the same from outside, whatever went wrong."""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from app.core.db.tenant import apply_tenant
from app.core.events.outbox import emit
from app.core.http.errors import NotAuthenticated, ValidationFailed
from app.modules.identity.lookup import find_login
from app.modules.identity.mfa import use_recovery_code
from app.modules.identity.models import Credential, LoginIdentity, UserAccount
from app.modules.identity.normalise import normalise_identifier, normalise_phone
from app.modules.identity.otp import create_challenge, create_ticket, use_ticket, verify_challenge
from app.modules.identity.passwords import burn_time, hash_password, needs_rehash, verify_password
from app.modules.identity.sessions import ClientInfo, IssuedTokens, start_session
from app.modules.identity.totp import totp_credential, verify_totp
from app.modules.platform.models import Organisation

LOGIN_FAILED = "Phone, email or password is wrong"
WINDOW_15M = 15 * 60
# Per address in 15 minutes: wrong passwords, and every password sign-in.
IP_FAILURES_15M = 30
IP_ATTEMPTS_15M = 300


@dataclass(frozen=True)
class OrgOption:
    account_id: uuid.UUID
    org_id: uuid.UUID
    org_name: dict[str, str]
    kind: str


@dataclass
class SignInResult:
    tokens: IssuedTokens | None = None
    mfa_ticket: str | None = None
    selection_ticket: str | None = None
    options: list[OrgOption] = field(default_factory=list)


def _pack(pairs: list[tuple[uuid.UUID, uuid.UUID]]) -> str:
    return ",".join(f"{o}:{a}" for o, a in pairs)


def _unpack(packed: str) -> list[tuple[uuid.UUID, uuid.UUID]]:
    out = []
    for item in packed.split(","):
        o, a = item.split(":")
        out.append((uuid.UUID(o), uuid.UUID(a)))
    return out


async def _load_account(
    session: AsyncSession, org_id: uuid.UUID, account_id: uuid.UUID
) -> UserAccount | None:
    await apply_tenant(session, org_id)
    return await session.get(UserAccount, account_id)


async def _finish(
    session: AsyncSession, pairs: list[tuple[uuid.UUID, uuid.UUID]], client: ClientInfo
) -> SignInResult:
    if len(pairs) == 1:
        org_id, account_id = pairs[0]
        account = await _load_account(session, org_id, account_id)
        if account is None:
            raise NotAuthenticated(LOGIN_FAILED, code="auth.login_failed")
        return SignInResult(tokens=await start_session(session, account, client))
    options = []
    for org_id, account_id in pairs:
        account = await _load_account(session, org_id, account_id)
        org = await session.get(Organisation, org_id)
        if account and org:
            options.append(OrgOption(account.id, org_id, org.name, account.kind))
    await apply_tenant(session, None)
    ticket = await create_ticket(session, "select", {"pairs": _pack(pairs)})
    return SignInResult(selection_ticket=ticket, options=options)


async def _record_failure(
    identifier: str, tried: list[tuple[uuid.UUID, uuid.UUID]], failures: int
) -> None:
    """Failed sign-ins stay recorded although the request fails: in each organisation's
    audit log for accounts that exist, and in the security log otherwise."""
    from app.modules.audit.writer import audit_committed, security_event

    locked = failures >= 5
    if not tried:
        await security_event("sign_in_failed", identifier, {"locked": locked})
        return
    for org_id, account_id in tried:
        await audit_committed(
            "auth.sign_in_locked" if locked else "auth.sign_in_failed",
            org_id=org_id,
            target_type="account",
            target_id=account_id,
            actor_account_id=account_id,
            actor_kind="staff",
            changes={"failures": failures},
        )


async def password_sign_in(
    session: AsyncSession, raw_identifier: str, password: str, client: ClientInfo
) -> SignInResult:
    _, identifier = normalise_identifier(raw_identifier)
    fail_key = f"rl:pw_fail:{identifier}"
    await ratelimit.check(fail_key, 5, WINDOW_15M)
    ip_fail_key = f"rl:pw_ip:fail:{client.ip}" if client.ip else None
    if ip_fail_key is not None:
        # One address is often a whole school behind one router, so only wrong passwords
        # count towards the address's low limit: a staff room of 40 signing in at 8 am gets
        # in, while someone guessing passwords from one address is stopped after 30 misses.
        # Every attempt counts towards a much higher limit that keeps one address from
        # tying up the server with password checks.
        await ratelimit.check(ip_fail_key, IP_FAILURES_15M, WINDOW_15M)
        await ratelimit.hit(f"rl:pw_ip:{client.ip}", IP_ATTEMPTS_15M, WINDOW_15M)

    passed: list[UserAccount] = []
    tried: list[tuple[uuid.UUID, uuid.UUID]] = []
    checked = False
    for m in await find_login(session, identifier):
        account = await _load_account(session, m.org_id, m.account_id)
        if account is None or account.kind != "staff" or account.status != "active":
            continue
        cred = (
            await session.execute(
                select(Credential).where(
                    Credential.account_id == account.id, Credential.type == "password"
                )
            )
        ).scalar_one_or_none()
        if cred is None:
            continue
        checked = True
        tried.append((account.org_id, account.id))
        if verify_password(cred.secret, password):
            if needs_rehash(cred.secret):
                cred.secret = hash_password(password)
            passed.append(account)
    await apply_tenant(session, None)
    if not checked:
        burn_time()
    if not passed:
        await ratelimit.record(fail_key, WINDOW_15M)
        if ip_fail_key is not None:
            await ratelimit.record(ip_fail_key, WINDOW_15M)
        await _record_failure(identifier, tried, await ratelimit.count(fail_key, WINDOW_15M))
        raise NotAuthenticated(LOGIN_FAILED, code="auth.login_failed")
    await ratelimit.clear(fail_key)

    pairs = [(a.org_id, a.id) for a in passed]
    needs_mfa = False
    for a in passed:
        await apply_tenant(session, a.org_id)
        totp = await totp_credential(session, a.id)
        if totp is not None and totp.confirmed:
            needs_mfa = True  # required-but-not-set-up accounts get a setup-only session
    await apply_tenant(session, None)
    if needs_mfa:
        ticket = await create_ticket(session, "mfa", {"pairs": _pack(pairs)})
        return SignInResult(mfa_ticket=ticket)
    return await _finish(session, pairs, client)


async def mfa_sign_in(
    session: AsyncSession, ticket: str, code: str, client: ClientInfo
) -> SignInResult:
    payload = await use_ticket(session, ticket, "mfa")
    pairs = _unpack(payload["pairs"])
    ok: list[tuple[uuid.UUID, uuid.UUID]] = []
    failed: list[tuple[uuid.UUID, uuid.UUID]] = []
    for org_id, account_id in pairs:
        await ratelimit.check(f"rl:mfa_fail:{account_id}", 5, WINDOW_15M)
        await apply_tenant(session, org_id)
        cred = await totp_credential(session, account_id)
        if (
            cred is not None
            and cred.confirmed
            and (
                await verify_totp(session, cred, code)
                or await use_recovery_code(session, account_id, code)
            )
        ):
            ok.append((org_id, account_id))
        else:
            await ratelimit.record(f"rl:mfa_fail:{account_id}", WINDOW_15M)
            failed.append((org_id, account_id))
    await apply_tenant(session, None)
    if not ok:
        from app.modules.audit.writer import audit_committed

        for org_id, account_id in failed:
            await audit_committed(
                "auth.mfa_failed",
                org_id=org_id,
                target_type="account",
                target_id=account_id,
                actor_account_id=account_id,
                actor_kind="staff",
            )
        # Accounts that require MFA but have not set it up cannot finish signing in here.
        raise NotAuthenticated("The code is wrong", code="auth.mfa_failed")
    return await _finish(session, ok, client)


async def otp_request(session: AsyncSession, raw_phone: str, client: ClientInfo) -> uuid.UUID:
    phone = normalise_phone(raw_phone)
    await ratelimit.hit(f"rl:otp_phone10:{phone}", 3, 600)
    await ratelimit.hit(f"rl:otp_phone_day:{phone}", 10, 86400)
    if client.ip:
        await ratelimit.hit(f"rl:otp_ip:{client.ip}", 20, 600)
    eligible = False
    for m in await find_login(session, phone):
        account = await _load_account(session, m.org_id, m.account_id)
        if (
            account
            and account.kind in ("guardian", "student")
            and account.status in ("active", "invited")
        ):
            eligible = True
    await apply_tenant(session, None)
    return await create_challenge(session, "sign_in", phone, {"identifier": phone}, send=eligible)


async def otp_verify(
    session: AsyncSession, challenge_id: uuid.UUID, code: str, client: ClientInfo
) -> SignInResult:
    payload = await verify_challenge(session, challenge_id, code, "sign_in")
    phone = payload["identifier"]
    pairs = []
    for m in await find_login(session, phone):
        account = await _load_account(session, m.org_id, m.account_id)
        if (
            account is None
            or account.kind not in ("guardian", "student")
            or account.status not in ("active", "invited")
        ):
            continue
        if account.status == "invited":
            account.status = "active"  # the code proves they hold this phone
            await emit(
                session,
                "identity.account.activated",
                {"account_id": str(account.id)},
                org_id=account.org_id,
            )
        identity = (
            await session.execute(
                select(LoginIdentity).where(
                    LoginIdentity.account_id == account.id, LoginIdentity.identifier == phone
                )
            )
        ).scalar_one_or_none()
        if identity is not None:
            identity.verified = True
        pairs.append((account.org_id, account.id))
    await apply_tenant(session, None)
    if not pairs:
        raise NotAuthenticated("The code is wrong or has expired", code="auth.code_invalid")
    return await _finish(session, pairs, client)


async def select_org(
    session: AsyncSession, ticket: str, account_id: uuid.UUID, client: ClientInfo
) -> SignInResult:
    payload = await use_ticket(session, ticket, "select")
    pairs = [p for p in _unpack(payload["pairs"]) if p[1] == account_id]
    if not pairs:
        raise ValidationFailed("Choose one of the accounts offered", code="auth.choice_invalid")
    return await _finish(session, pairs, client)
