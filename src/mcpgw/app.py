"""The ASGI application: one image, two roles (ADR decision D4).

Why this exists: ``gateway`` serves ``/mcp`` to apps, ``control`` serves the UI,
the admin API and the health checks, and ``all`` runs both in one process for a
laptop. This file starts the parts each role needs, in the right order, and
adds the endpoints that platforms probe:

* ``/healthz`` (alive) never depends on Postgres, so a database outage doesn't
  restart every copy;
* ``/readyz`` (ready) is false until the first snapshot loaded, and from the
  moment a stop is asked for (SIGTERM), so traffic moves away before calls are
  cut off. ``mcpgw serve`` keeps taking calls for ``MCPGW_DRAIN`` after that
  (see ``cli._draining_server``). A snapshot that is
  too old (Postgres away for longer than ``MCPGW_MAX_STALE``) keeps the copy
  ready: apps must get the gateway's clear "not available" message, not a
  platform error because the load balancer removed every copy (ADR section 20).
  The body says ``stale``, and the snapshot holder raises an alert.

* ``/metrics`` (Prometheus, ADR section 16), on both roles, is off unless
  ``MCPGW_METRICS_TOKEN`` is set, and then answers only that bearer token. It
  holds no secret or person, but it does name apps, servers and tools and shows
  traffic, and on a gateway copy it is reachable wherever ``/mcp`` is.
"""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import logging
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST

from mcpgw import __version__, egress, secret_files, telemetry
from mcpgw.api import (
    activity,
    admin_keys,
    approvals,
    apps,
    auth,
    gitops,
    notifications,
    servers,
    sign_ins,
    system,
    try_run,
)
from mcpgw.api.deps import ControlState
from mcpgw.console_login import console_login_from_settings
from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.migrate import check_key, migrate
from mcpgw.gateway.address import SCOPE_KEY, server_in_path
from mcpgw.gateway.calllog import CallLogWriter
from mcpgw.gateway.limits import Limits
from mcpgw.gateway.server import (
    GatewayState,
    build_mcp,
    listen_stream_closer,
    snapshot_listener,
)
from mcpgw.health import HealthChecker
from mcpgw.identity import admin, new_admin_link
from mcpgw.logs import setup_logging
from mcpgw.maintenance import Housekeeper, ensure_partitions
from mcpgw.notify.delivery import Notifier
from mcpgw.oidc import verifier_from_settings
from mcpgw.registry.holder import SnapshotHolder
from mcpgw.registry.secret_refs import SecretRefresher
from mcpgw.settings import Settings
from mcpgw.sign_in.renewal import TokenKeeper

log = logging.getLogger("mcpgw")
UI_DIR = Path(__file__).parent / "ui_dist"
#: The admin API takes small JSON. The largest real body is a sign-in with a
#: company certificate bundle, a few hundred KB at most.
MAX_API_BODY = 1024 * 1024
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


async def _print_first_link(db: Database, settings: Settings) -> None:
    """On a new installation, print the one-time link that sets the admin password."""
    async with db.session() as session, session.begin():
        row = await admin(session)
        if row.password_hash is None:
            link = await new_admin_link(session, settings.ui_url)
            # Trade-off: the person starting the gateway must see this link (ADR
            # section 5, `make up`, the tests), and standard output is where they
            # look. It also reaches whatever collects the logs, so anyone who can
            # read them in the next 15 minutes could set the password first. It
            # is printed once, inside the message only, never as a separate
            # field that log tools index and keep. `mcpgw admin-link` makes a new
            # one, which cancels this one.
            log.warning(
                "Open this link to set the admin password (works once, for 15 minutes): %s",
                link,
            )


def _mount_ui(app: FastAPI, ui_dir: Path) -> None:
    """Serve the built React app; unknown paths return index.html for client-side routes."""
    if not (ui_dir / "index.html").exists():

        @app.get("/", include_in_schema=False)
        async def no_ui() -> PlainTextResponse:
            return PlainTextResponse("The UI is not built. Run `make ui`, or use the image.")

        return
    app.mount("/assets", StaticFiles(directory=ui_dir / "assets"), name="assets")

    # The files are known at start, so a request can only ever pick one of them.
    files = {f.relative_to(ui_dir).as_posix(): f for f in ui_dir.rglob("*") if f.is_file()}

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path in ("api", "mcp") or path.startswith(("api/", "mcp/")):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if path in files:
            return FileResponse(files[path])
        return FileResponse(files["index.html"], headers={"Cache-Control": "no-cache"})


def readiness(started: bool, holder: SnapshotHolder) -> tuple[bool, dict]:
    """Whether this copy should get traffic, and the body of ``/readyz``.

    A stale snapshot doesn't make a copy unready: the copy still answers every
    call, with a clear refusal (see the module docstring).
    """
    ok = started and holder.current is not None
    return ok, {
        "ready": ok,
        "stale": holder.current is not None and holder.is_stale(),
        "snapshot_age_s": round(holder.age_s, 1),
    }


async def _read_body(receive, limit: int) -> bytes | None:
    """The whole request body, or ``None`` if it is larger than ``limit`` bytes."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return bytes(body)
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body"):
            return bytes(body)


def _is_address(host: str) -> bool:
    """Whether a ``Host`` header is an IP address (with or without a port), not a name."""
    if host.startswith("["):
        name = host[1:].split("]", 1)[0]
    else:
        name = host.split(":", 1)[0] if host.count(":") == 1 else host
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class Entry:
    """Outermost ASGI layer: checks the ``Host`` header and maps ``/mcp`` to the MCP app.

    ``/mcp/{server}`` goes to the same MCP app with the server's name in the
    scope, so the app sees only that server's tools (gateway/address.py).

    A strict ``Host`` check stops DNS-rebinding pages from reaching a gateway on
    a laptop (ADR section 21). Platform probes (``/healthz``, ``/readyz``) arrive
    with a pod IP as host, so they are exempt. Prometheus scrapes ``/metrics``
    by pod IP too, so there an IP address is also accepted: a rebinding page
    always sends its own host *name*, never an address. Bodies sent to ``/api`` are
    limited to ``MAX_API_BODY``; Starlette has no such limit of its own, and
    FastMCP limits ``/mcp`` itself.
    """

    def __init__(self, app, hosts: list[str]):
        self.app = app
        self.hosts = {h.lower() for h in hosts}

    async def __call__(self, scope, receive, send):
        """Refuse unknown hosts, then pass the request on."""
        if scope["type"] == "http":
            path = scope["path"]
            if path not in ("/healthz", "/readyz"):
                host = dict(scope["headers"]).get(b"host", b"").decode("latin-1").lower()
                if host not in self.hosts and not (path == "/metrics" and _is_address(host)):
                    response = PlainTextResponse("Unknown Host header", status_code=400)
                    await response(scope, receive, send)
                    return
            if path == "/mcp":
                scope = {**scope, "path": "/mcp/", "raw_path": b"/mcp/"}
            elif server := server_in_path(path):
                # One server's address: the same MCP app, narrowed (gateway/address.py).
                scope = {**scope, "path": "/mcp/", "raw_path": b"/mcp/", SCOPE_KEY: server}
            if path.startswith("/api/"):
                receive = await self._limited(scope, receive, send)
                if receive is None:
                    return
        await self.app(scope, receive, send)

    @staticmethod
    async def _limited(scope, receive, send):
        """Read the body up front (it is small), or answer 413 and return ``None``."""
        body = await _read_body(receive, MAX_API_BODY)
        if body is None:
            response = JSONResponse(
                {"detail": f"The request is larger than {MAX_API_BODY // 1024} KB."},
                status_code=413,
            )
            await response(scope, receive, send)
            return None
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return replay


def create_app(settings: Settings) -> FastAPI:
    """Build the application for the configured role."""
    setup_logging()
    telemetry.setup()
    # Process-wide, like the environment they come from (ADR section 18).
    egress.use_proxy(settings.proxy)
    secret_files.use_folder(settings.secrets_dir)
    vault = Vault.from_file(settings.encryption_keys_file)
    db = Database.connect(settings)
    copy_id = settings.copy_id or socket.gethostname()
    holder = SnapshotHolder(settings, db, vault)
    keeper = TokenKeeper(
        db,
        vault,
        resource=settings.audience,
        local_setup=settings.local_setup,
        notify_repeat=settings.notify_repeat,
    )
    ready = {"ok": False, "stopping": False}

    # The call path: served on /mcp by gateway copies. A control copy builds it
    # too, without serving it, so Try it runs tools through the very same code
    # (api/try_run.py); with role ``all`` both share it, limits included.
    calllog = CallLogWriter(
        db, people=settings.log_people, people_key=vault.derive("log-people")[0]
    )
    gateway_state = GatewayState(
        settings,
        holder,
        keeper,
        Limits(),
        calllog,
        copy_id,
        verifier_from_settings(settings) if settings.runs_gateway else None,
    )
    mcp, provider = build_mcp(gateway_state)
    holder.on_change(snapshot_listener(gateway_state, mcp, provider))
    mcp_app = None
    close_listen_streams = lambda: None  # noqa: E731
    if settings.runs_gateway:
        close_listen_streams = listen_stream_closer(mcp)
        mcp_app = mcp.http_app(
            path="/",
            stateless_http=True,
            allowed_hosts=settings.host_names(),
            max_request_body_size=4 * 1024 * 1024,
        )
    checker = HealthChecker(settings, db, vault, keeper)
    telemetry.watch(holder, keeper, calllog)
    # Only control sends notifications: gateway copies never wait for a webhook.
    notifier = Notifier(settings, db, vault)
    refresher = SecretRefresher(db, vault, settings.secret_refresh.total_seconds())
    housekeeper = Housekeeper(
        db,
        copy_id,
        settings.role,
        holder,
        control=settings.runs_control,
        log_days=settings.log_days,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await migrate(db)
        await check_key(db, vault)
        if settings.runs_control:
            try:
                await ensure_partitions(db)
            except Exception as error:  # housekeeping tries again every hour
                log.warning("Can't create the call-log partitions at start: %s", error)
            await _print_first_link(db, settings)
        async with contextlib.AsyncExitStack() as stack:
            if mcp_app is not None:
                await stack.enter_async_context(mcp_app.lifespan(mcp_app))
            await holder.start()
            calllog.start()
            if settings.runs_control:
                checker.start()
                notifier.start()
                refresher.start()
            housekeeper.start()
            ready["ok"] = not ready["stopping"]
            log.info(
                "Started", extra={"role": settings.role, "version": __version__, "copy": copy_id}
            )
            try:
                yield
            finally:
                ready["ok"] = False
                log.info("Shutting down: not ready, finishing calls")
                await housekeeper.stop()
                await checker.stop()
                await notifier.stop()
                await refresher.stop()
                await holder.stop()
                await calllog.stop()
                telemetry.shutdown()
        await db.close()

    # The API description is for building the UI (`npm run gen:api`), so it is
    # served only on a laptop. The project is open source, so it holds nothing
    # secret, but a production gateway has no reason to describe itself to
    # strangers. FastAPI's /docs page loads its script from a CDN, which our
    # CSP blocks, so it stays off.
    local = settings.local_setup or urlsplit(settings.public_url).hostname in (
        "localhost",
        "127.0.0.1",
        "::1",
    )
    app = FastAPI(
        title="MCP gateway",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.runs_control and local else None,
        telemetry=telemetry.FASTAPI,
    )
    app.state.host_names = settings.host_names()

    def begin_drain() -> None:
        """Report not ready from now on; the server keeps taking calls for a while.

        Called from a signal handler, so it only sets flags.
        """
        ready["stopping"] = True
        ready["ok"] = False

    app.state.begin_drain = begin_drain
    app.state.close_listen_streams = close_listen_streams
    app.add_middleware(Entry, hosts=settings.host_names())

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        return {"ok": True}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        ok, body = readiness(ready["ok"], holder)
        return JSONResponse(body, status_code=200 if ok else 503)

    metrics_token = (
        settings.metrics_token.get_secret_value().encode() if settings.metrics_token else None
    )

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics(request: Request) -> Response:
        if metrics_token is None:
            return PlainTextResponse("Not found", status_code=404)  # off unless a token is set
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.encode(), metrics_token):
            return PlainTextResponse(
                "The metrics token is missing or wrong",
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return Response(telemetry.scrape(), media_type=CONTENT_TYPE_LATEST)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith("/mcp"):
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Content-Security-Policy", CSP)
        return response

    if mcp_app is not None:
        app.mount("/mcp", mcp_app)
    if settings.runs_control:
        app.state.control = ControlState(
            settings,
            db,
            vault,
            keeper,
            holder,
            checker,
            console=console_login_from_settings(settings, vault),
        )
        app.state.try_it = try_run.TryIt(gateway_state, mcp)
        for module in (
            auth,
            servers,
            sign_ins,
            approvals,
            apps,
            activity,
            system,
            notifications,
            admin_keys,
            gitops,
            try_run,
        ):
            app.include_router(module.router)
        app.include_router(apps.unknown_router)
        _mount_ui(app, settings.ui_dir or UI_DIR)
    return app


def app_from_env() -> FastAPI:
    """Entry point for ``uvicorn --factory mcpgw.app:app_from_env``.

    Plain uvicorn doesn't drain on SIGTERM; ``mcpgw serve`` does.
    """
    from mcpgw.settings import get_settings

    return create_app(get_settings())
