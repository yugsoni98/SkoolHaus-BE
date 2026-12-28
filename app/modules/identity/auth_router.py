"""/api/v1/auth: sign-in, refresh, logout, invites and password resets."""

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.http.errors import NotAuthenticated
from app.modules.identity import invites, signin
from app.modules.identity.deps import Claims
from app.modules.identity.http import (
    COOKIE,
    clear_refresh_cookie,
    client_info,
    require_cookie_call_guard,
    to_out,
    tokens_out,
)
from app.modules.identity.keys import jwks
from app.modules.identity.models import AuthSession
from app.modules.identity.schemas import (
    ChallengeOut,
    InviteAcceptIn,
    MfaLoginIn,
    OkOut,
    OtpRequestIn,
    OtpVerifyIn,
    PasswordLoginIn,
    RefreshIn,
    ResetConfirmIn,
    ResetRequestIn,
    SelectOrgIn,
    SignInOut,
)
from app.modules.identity.sessions import revoke_all_for_account, revoke_session, rotate
from app.modules.identity.tokens import hash_refresh_token, org_from_refresh_token

router = APIRouter()


def _self() -> Any:
    from app.modules.access.actor import self_only

    return self_only()


CODE_SENT = "If this number is registered, a code is on its way."


@router.post("/login/password", response_model=SignInOut)
async def login_password(body: PasswordLoginIn, request: Request, response: Response) -> SignInOut:
    async with unit_of_work() as db:
        result = await signin.password_sign_in(
            db, body.identifier, body.password, client_info(request)
        )
    return to_out(result, request, response)


@router.post("/login/mfa", response_model=SignInOut)
async def login_mfa(body: MfaLoginIn, request: Request, response: Response) -> SignInOut:
    async with unit_of_work() as db:
        result = await signin.mfa_sign_in(db, body.ticket, body.code, client_info(request))
    return to_out(result, request, response)


@router.post("/otp/request", response_model=ChallengeOut)
async def otp_request(body: OtpRequestIn, request: Request) -> ChallengeOut:
    async with unit_of_work() as db:
        cid = await signin.otp_request(db, body.phone, client_info(request))
    return ChallengeOut(challenge_id=cid, message=CODE_SENT)


@router.post("/otp/verify", response_model=SignInOut)
async def otp_verify(body: OtpVerifyIn, request: Request, response: Response) -> SignInOut:
    async with unit_of_work() as db:
        result = await signin.otp_verify(db, body.challenge_id, body.code, client_info(request))
    return to_out(result, request, response)


@router.post("/select-org", response_model=SignInOut)
async def select_org(body: SelectOrgIn, request: Request, response: Response) -> SignInOut:
    async with unit_of_work() as db:
        result = await signin.select_org(db, body.ticket, body.account_id, client_info(request))
    return to_out(result, request, response)


@router.post("/invite/accept", response_model=OkOut)
async def invite_accept(body: InviteAcceptIn) -> OkOut:
    async with unit_of_work() as db:
        await invites.accept_invite(db, body.challenge_id, body.code, body.password)
    return OkOut()


@router.post("/password/reset/request", response_model=ChallengeOut)
async def reset_request(body: ResetRequestIn, request: Request) -> ChallengeOut:
    from app.core import ratelimit

    if request.client:
        await ratelimit.hit(f"rl:reset_ip:{request.client.host}", 20, 600)
    async with unit_of_work() as db:
        cid = await invites.request_reset(db, body.identifier)
    return ChallengeOut(challenge_id=cid, message="If this is registered, a code is on its way.")


@router.post("/password/reset/confirm", response_model=OkOut)
async def reset_confirm(body: ResetConfirmIn) -> OkOut:
    async with unit_of_work() as db:
        await invites.confirm_reset(db, body.challenge_id, body.code, body.new_password)
    return OkOut()


def _refresh_token_from(request: Request, body: RefreshIn | None) -> str:
    token = request.cookies.get(COOKIE) or (body.refresh_token if body else None)
    if not token:
        raise NotAuthenticated("Sign in again", code="auth.refresh_invalid")
    return token


@router.post(
    "/refresh", response_model=SignInOut, dependencies=[Depends(require_cookie_call_guard)]
)
async def refresh(request: Request, response: Response, body: RefreshIn | None = None) -> SignInOut:
    from app.core import ratelimit

    token = _refresh_token_from(request, body)
    await ratelimit.hit(f"rl:refresh:{hash_refresh_token(token)[:24]}", 30, 60)
    async with unit_of_work() as db:
        tokens = await rotate(db, token, client_info(request))
    return tokens_out(tokens, request, response)


@router.post("/logout", response_model=OkOut, dependencies=[Depends(require_cookie_call_guard)])
async def logout(request: Request, response: Response, body: RefreshIn | None = None) -> OkOut:
    clear_refresh_cookie(response)
    try:
        token = _refresh_token_from(request, body)
    except NotAuthenticated:
        return OkOut()
    async with unit_of_work() as db:
        await apply_tenant(db, org_from_refresh_token(token))
        sid = (
            await db.execute(
                select(AuthSession.id).where(AuthSession.refresh_hash == hash_refresh_token(token))
            )
        ).scalar_one_or_none()
        if sid is not None:
            await revoke_session(db, sid, "logout")
    return OkOut()


@router.post("/logout-all", response_model=OkOut, dependencies=[_self()])
async def logout_all(claims: Claims, response: Response) -> OkOut:
    clear_refresh_cookie(response)
    async with unit_of_work() as db:
        await apply_tenant(db, claims.org_id)
        await revoke_all_for_account(db, claims.account_id, "logout_all")
    return OkOut()


@router.get("/.well-known/jwks.json")
async def jwks_document() -> dict[str, list[dict[str, str]]]:
    return jwks()
