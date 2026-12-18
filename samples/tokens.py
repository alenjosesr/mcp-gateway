"""A fake in-house token service, for the local setup and the tests.

It behaves like the service-access-token services many companies run: the
client ID and secret go in custom headers (``X-Client-Id``, ``X-Client-Secret``)
and the token comes back as ``serviceAccessToken``. Tokens live 120 seconds by
default, so renewal happens while you watch.

Test hooks (only for this sample): ``GET /stats`` counts fetches, and, with
``SAMPLE_TEST_HOOKS=1``, ``POST /control`` can make the service fail, change
token lifetime, or revoke every token issued so far. ``/control`` takes only
JSON, so a web page in the browser can't send it a form.
"""

from __future__ import annotations

import os
import secrets
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

CLIENT_ID = os.environ["SAMPLE_CLIENT_ID"]  # required: no default credentials
CLIENT_SECRET = os.environ["SAMPLE_CLIENT_SECRET"]
HOOKS = os.environ.get("SAMPLE_TEST_HOOKS") == "1"
STATE = {
    "lifetime": int(os.environ.get("SAMPLE_TOKEN_LIFETIME", "120")),
    "fail": False,
    "fetches": 0,
}
TOKENS: dict[str, float] = {}


async def token(request: Request) -> JSONResponse:
    """Issue a token for the right client ID and secret."""
    if STATE["fail"]:
        return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)
    if request.headers.get("x-client-id") != CLIENT_ID or not secrets.compare_digest(
        request.headers.get("x-client-secret", ""), CLIENT_SECRET
    ):
        return JSONResponse(
            {"error": "invalid_client", "message": "unknown client"}, status_code=401
        )
    STATE["fetches"] += 1
    value = "sat_" + secrets.token_urlsafe(24)
    TOKENS[value] = time.time() + STATE["lifetime"]
    return JSONResponse(
        {"serviceAccessToken": value, "expires_in": STATE["lifetime"], "token_type": "Bearer"}
    )


async def introspect(request: Request) -> JSONResponse:
    """Tell a resource server whether a token is valid (RFC 7662 style)."""
    form = await request.form()
    expires = TOKENS.get(str(form.get("token", "")))
    return JSONResponse({"active": bool(expires and expires > time.time())})


async def stats(_: Request) -> JSONResponse:
    """How many tokens were issued. Test hook."""
    return JSONResponse({"fetches": STATE["fetches"], "live": len(TOKENS)})


async def control(request: Request) -> JSONResponse:
    """Change behaviour for tests: {"fail": bool, "lifetime": s, "revoke_all": bool}."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return JSONResponse({"error": "send JSON"}, status_code=415)
    body = await request.json()
    if "fail" in body:
        STATE["fail"] = bool(body["fail"])
    if "lifetime" in body:
        STATE["lifetime"] = int(body["lifetime"])
    if body.get("revoke_all"):
        TOKENS.clear()
    if body.get("reset_stats"):
        STATE["fetches"] = 0
    return JSONResponse(STATE)


routes = [
    Route("/oauth/token", token, methods=["POST"]),
    Route("/introspect", introspect, methods=["POST"]),
    Route("/stats", stats),
]
if HOOKS:
    routes.append(Route("/control", control, methods=["POST"]))
app = Starlette(routes=routes)

if __name__ == "__main__":
    uvicorn.run(
        app,
        # Inside a container: listen on every interface.
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104
        port=int(os.environ.get("PORT", "9000")),
        log_level="warning",
    )
