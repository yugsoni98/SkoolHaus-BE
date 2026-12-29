"""HTTP helpers for sign-in: client type, cookies, and the Origin check on cookie calls."""

from typing import Literal

from fastapi import Request, Response

from app.core.config import get_settings
from app.core.http.errors import Forbidden
from app.modules.identity.schemas import OrgOptionOut, SignInOut
from app.modules.identity.sessions import ClientInfo, IssuedTokens
from app.modules.identity.signin import SignInResult

COOKIE = "sh_refresh"
# The app sends X-SkoolHaus-Client; X-ClassHive-Client is still read from older builds.
CLIENT_HEADERS = ("x-skoolhaus-client", "x-classhive-client")
COOKIE_PATH = "/api/v1/auth"
Client = Literal["web", "mobile"]


def client_header(request: Request) -> str | None:
    for name in CLIENT_HEADERS:
        value = request.headers.get(name)
        if value is not None:
            return value
    return None


def client_type(request: Request) -> Client:
    return "mobile" if client_header(request) == "mobile" else "web"


def client_info(request: Request) -> ClientInfo:
    ua = request.headers.get("user-agent", "")[:120] or None
    return ClientInfo(
        ip=request.client.host if request.client else None,
        device_label=ua,
        platform=client_type(request),
    )


def require_cookie_call_guard(request: Request) -> None:
    """Refresh and logout: the client header must be present; web calls need a known Origin."""
    header = client_header(request)
    if header not in ("web", "mobile"):
        raise Forbidden("Missing client header", code="auth.client_header_required")
    if header == "web":
        origin = request.headers.get("origin")
        if origin not in get_settings().cors_origins:
            raise Forbidden("Origin not allowed", code="auth.origin_not_allowed")


def set_refresh_cookie(response: Response, token: str, max_age_s: int) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=max_age_s,
        path=COOKIE_PATH,
        httponly=True,
        secure=get_settings().app_env not in ("local", "test"),
        samesite="strict",
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path=COOKIE_PATH)


def to_out(result: SignInResult, request: Request, response: Response) -> SignInOut:
    if result.mfa_ticket:
        return SignInOut(status="mfa_required", ticket=result.mfa_ticket)
    if result.selection_ticket:
        return SignInOut(
            status="choose_organisation",
            ticket=result.selection_ticket,
            options=[OrgOptionOut(**o.__dict__) for o in result.options],
        )
    assert result.tokens is not None
    return tokens_out(result.tokens, request, response)


def tokens_out(tokens: IssuedTokens, request: Request, response: Response) -> SignInOut:
    mobile = client_type(request) == "mobile"
    if tokens.refresh_token and not mobile:
        set_refresh_cookie(response, tokens.refresh_token, 90 * 86400)
    return SignInOut(
        status="signed_in",
        access_token=tokens.access_token,
        expires_in=tokens.expires_in,
        refresh_token=tokens.refresh_token if mobile else None,
    )
