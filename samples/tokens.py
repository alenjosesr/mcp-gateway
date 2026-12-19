"""A fake in-house token service, for the local setup and the tests.

It behaves like the service-access-token services many companies run: the
client ID and secret go in custom headers (``X-Client-Id``, ``X-Client-Secret``)
and the token comes back as ``serviceAccessToken``. Tokens live 120 seconds by
default, so renewal happens while you watch.

Test hooks (only for this sample): ``GET /stats`` counts fetches, and, with
``SAMPLE_TEST_HOOKS=1``, ``POST /control`` can make the service fail, change
token lifetime, or revoke every token issued so far. ``/control`` takes only
JSON, so a web page in the browser can't send it a form.

``POST /control`` with ``jwt_client: {client_id, public_key}`` also registers
a client that signs in with ``private_key_jwt`` (RFC 7523): a standard OAuth
form with a ``client_assertion``, checked against that public key. Tests
generate the key pair, so no key is ever kept in the repository.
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
JWT_CLIENTS: dict[str, str] = {}  # client_id -> public key PEM (test hook)
SEEN_JTI: set[str] = set()
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
TOKEN_URL = os.environ.get("SAMPLE_TOKENS_URL", "http://tokens:9000") + "/oauth/token"


def _issue() -> str:
    STATE["fetches"] += 1
    value = "sat_" + secrets.token_urlsafe(24)
    TOKENS[value] = time.time() + STATE["lifetime"]
    return value


def _assertion_problem(form) -> str | None:
    """Why a ``private_key_jwt`` request is refused, or ``None`` (RFC 7523 section 3)."""
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from joserfc import jwt
    from joserfc.errors import JoseError
    from joserfc.jwk import ECKey, RSAKey

    client_id = str(form.get("client_id", ""))
    if form.get("client_assertion_type") != ASSERTION_TYPE or client_id not in JWT_CLIENTS:
        return "unknown client"
    pem = JWT_CLIENTS[client_id]
    public = load_pem_public_key(pem.encode())
    kind = ECKey if isinstance(public, EllipticCurvePublicKey) else RSAKey
    assertion = str(form.get("client_assertion", ""))
    try:
        token = jwt.decode(assertion, kind.import_key(pem), algorithms=["RS256", "ES256"])
    except (JoseError, ValueError):
        return "bad signature"
    claims, now = token.claims, time.time()
    if claims.get("iss") != client_id or claims.get("sub") != client_id:
        return "iss and sub must be the client ID"
    if claims.get("aud") != TOKEN_URL:
        return "aud must be this token URL"
    if not isinstance(claims.get("exp"), int) or not now < claims["exp"] <= now + 300:
        return "expired, or valid for too long"
    if not claims.get("jti") or claims["jti"] in SEEN_JTI:
        return "jti missing or used before"
    SEEN_JTI.add(claims["jti"])
    return None


async def token(request: Request) -> JSONResponse:
    """Issue a token for the right client ID and secret, or a valid signed assertion."""
    if STATE["fail"]:
        return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)
    if "x-client-id" not in request.headers and JWT_CLIENTS:
        problem = _assertion_problem(await request.form())
        if problem:
            return JSONResponse(
                {"error": "invalid_client", "error_description": problem}, status_code=401
            )
        value = _issue()
        return JSONResponse(
            {"access_token": value, "expires_in": STATE["lifetime"], "token_type": "Bearer"}
        )
    if request.headers.get("x-client-id") != CLIENT_ID or not secrets.compare_digest(
        request.headers.get("x-client-secret", ""), CLIENT_SECRET
    ):
        return JSONResponse(
            {"error": "invalid_client", "message": "unknown client"}, status_code=401
        )
    value = _issue()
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
    if client := body.get("jwt_client"):
        JWT_CLIENTS[str(client["client_id"])] = str(client["public_key"])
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
