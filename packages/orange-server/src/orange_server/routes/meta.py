"""``GET /version``, ``POST /auth/session``, ``POST /auth/code``, ``DELETE /auth/session``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Request, Response
from orange_core import __version__ as core_version
from pydantic import BaseModel, Field

from orange_server import API_VERSION, MIN_CLIENT_VERSION, __version__
from orange_server.auth import COOKIE_NAME
from orange_server.errors import BearerRequired, InvalidCode
from orange_server.routes import StateDep

router = APIRouter(tags=["meta"])


class VersionInfo(BaseModel):
    name: str = "orange"
    version: str
    api_version: int
    min_client_version: str
    core_version: str


class SessionRequest(BaseModel):
    code: str = Field(min_length=1, max_length=256, description="One-time code printed by `orange web`")


class CodeResponse(BaseModel):
    code: str
    expires_in: int
    url: str
    """URL to open in the browser (``/?code=…``); the web UI exchanges the code and drops it."""


@router.get("/version", response_model=VersionInfo)
def version() -> VersionInfo:
    """Server and API version (no authentication)."""
    return VersionInfo(
        version=__version__,
        api_version=API_VERSION,
        min_client_version=MIN_CLIENT_VERSION,
        core_version=core_version,
    )


@router.post("/auth/session", status_code=204, response_class=Response)
def create_session(state: StateDep, body: Annotated[SessionRequest, Body()]) -> Response:
    """Exchange a one-time code for the HttpOnly ``orange_session`` cookie (SameSite=Strict)."""
    if not state.auth.consume_code(body.code):
        raise InvalidCode("the sign-in code is invalid, expired or already used; run `orange web` again")
    sid = state.auth.create_session()
    response = Response(status_code=204)
    response.set_cookie(
        COOKIE_NAME,
        sid,
        max_age=int(state.auth.session_ttl_s),
        httponly=True,
        samesite="strict",
        secure=False,  # plain http on 127.0.0.1; the cookie never leaves the machine
        path="/",
    )
    return response


@router.delete("/auth/session", status_code=204, response_class=Response)
def delete_session(request: Request, state: StateDep) -> Response:
    """Sign the browser out (revokes the session of the cookie, if any)."""
    state.auth.revoke_session(request.cookies.get(COOKIE_NAME))
    response = Response(status_code=204)
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="strict")
    return response


@router.post("/auth/code", response_model=CodeResponse)
def create_code(request: Request, state: StateDep) -> CodeResponse:
    """Mint a single-use sign-in code (120 s) for ``orange web``. Bearer token only."""
    principal = getattr(request.state, "orange_principal", None)
    if principal is None or principal.kind != "bearer":
        raise BearerRequired("sign-in codes can only be created with the CLI token")
    code = state.auth.mint_code()
    return CodeResponse(
        code=code, expires_in=int(state.auth.code_ttl_s), url=f"{state.base_url}/?code={code}"
    )
