"""Verifying the bearer token. B1.7 builds the full Actor (permissions, scope) on top."""

from typing import Annotated

from fastapi import Depends, Request

from app.core.http.errors import Forbidden, NotAuthenticated
from app.modules.identity.sessions import is_revoked
from app.modules.identity.tokens import AccessClaims, decode_access_token

READ_METHODS = ("GET", "HEAD", "OPTIONS")


async def bearer_claims(request: Request) -> AccessClaims:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise NotAuthenticated()
    claims = decode_access_token(token)
    if await is_revoked(claims.session_id):
        raise NotAuthenticated("You have been signed out", code="auth.session_revoked")
    request.state.org_id = str(claims.org_id)
    if (
        claims.impersonated_by is not None
        and not claims.support_write
        and request.method not in READ_METHODS
    ):
        raise Forbidden(
            "This support session can only look, not change anything",
            code="auth.support_read_only",
        )
    return claims


Claims = Annotated[AccessClaims, Depends(bearer_claims)]
