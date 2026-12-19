"""The ``mcpgw`` command.

Why this exists: everything an operator does outside the UI. ``serve`` runs a
role, ``admin-link`` is the way back in when nobody can log in, ``keygen``
creates an encryption key, and ``rotate-key`` re-encrypts every stored secret
with the first key during a key change (ADR section 9). ``apply``,
``propose`` and ``export`` run in a pipeline against control, with an admin
key (``mcpgw.cli_files``).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
from pathlib import Path

from mcpgw import __version__


def _settings():
    from mcpgw.settings import get_settings

    return get_settings()


def _draining_server(app, config):
    """A uvicorn server that reports "not ready" as soon as it is asked to stop.

    Why: uvicorn only stops taking connections on SIGTERM, and ``/readyz`` flipped
    only after that, so a load balancer kept sending calls to a closed port. ADR
    section 19: the copy reports not ready at once, keeps taking calls for
    ``MCPGW_DRAIN`` while traffic moves away (uvicorn's "lame duck" period, during
    which each connection closes after its next answer). When the drain ends it
    closes the streams that wait for list changes, which would otherwise hold the
    copy open, and gives running calls 35 s to finish. A second Ctrl+C stops at
    once.
    """
    import asyncio

    import uvicorn

    class DrainingServer(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            if not self.should_exit:
                app.state.begin_drain()
            super().handle_exit(sig, frame)

        async def shutdown(self, sockets=None) -> None:
            asyncio.get_running_loop().call_later(
                self.config.timeout_lame_duck, app.state.close_listen_streams
            )
            await super().shutdown(sockets)

    return DrainingServer(config)


def cmd_serve(args: argparse.Namespace) -> None:
    """Run the configured role with uvicorn."""
    import uvicorn
    from uvicorn.config import STARTUP_FAILURE

    from mcpgw.app import create_app

    if args.role:
        os.environ["MCPGW_ROLE"] = args.role
    settings = _settings()
    app = create_app(settings)
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        timeout_lame_duck=settings.drain.total_seconds(),
        timeout_graceful_shutdown=35,
        access_log=False,
        server_header=False,
    )
    server = _draining_server(app, config)
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(STARTUP_FAILURE)


def cmd_keygen(args: argparse.Namespace) -> None:
    """Print a new key, or write it to a file that doesn't exist yet.

    ``--token`` makes a random bearer token instead, for ``MCPGW_METRICS_TOKEN_FILE``.
    Its file can be read by others (mode 644): the local setup shares it with
    Prometheus, which runs as another user, through a volume only the two mount.
    """
    import secrets

    from mcpgw.crypto import Vault

    key = secrets.token_urlsafe(32) if args.token else Vault.new_key()
    what = "metrics token" if args.token else "encryption key"
    if args.output:
        path = Path(args.output)
        if path.exists() and path.read_text().strip():
            print(f"{path} already has a {what}; leaving it alone.")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key + "\n")
        path.chmod(0o644 if args.token else 0o600)
        print(f"Wrote a new {what} to {path}")
    else:
        print(key)


async def _with_db(work):
    from mcpgw.crypto import Vault
    from mcpgw.db.engine import Database

    settings = _settings()
    db = Database.connect(settings)
    try:
        return await work(settings, db, Vault.from_file(settings.encryption_keys_file))
    finally:
        await db.close()


def cmd_migrate(_: argparse.Namespace) -> None:
    """Bring the database schema up to date and check the encryption key."""
    from mcpgw.db.migrate import check_key, migrate

    async def work(settings, db, vault):
        await migrate(db)
        await check_key(db, vault)
        print("The database is up to date.")

    asyncio.run(_with_db(work))


def cmd_admin_link(_: argparse.Namespace) -> None:
    """Print a one-time link that sets the admin password (works for 15 minutes)."""
    from mcpgw.identity import new_admin_link

    async def work(settings, db, vault):
        async with db.session() as session, session.begin():
            print(await new_admin_link(session, settings.ui_url))

    asyncio.run(_with_db(work))


def cmd_rotate_key(_: argparse.Namespace) -> None:
    """Re-encrypt every secret and token with the first key in the key file."""
    from sqlalchemy import select

    from mcpgw.db.models import Installation, NotifyChannel, SignIn, SignInToken

    async def work(settings, db, vault):
        count = 0
        async with db.session() as session, session.begin():
            for model, column in (
                (SignIn, "secret"),
                (SignInToken, "token"),
                (Installation, "check_value"),
                (NotifyChannel, "url"),
                (NotifyChannel, "secret"),
            ):
                for row in (await session.scalars(select(model).with_for_update())).all():
                    value = getattr(row, column)
                    if value:
                        setattr(row, column, vault.rotate(value))
                        count += 1
        print(
            f"Re-encrypted {count} values with the first key. You can now remove the old "
            "key from the file and restart all copies."
        )

    asyncio.run(_with_db(work))


def cmd_check_config(_: argparse.Namespace) -> None:
    """Load and check the settings and the key file, without starting."""
    from mcpgw.crypto import Vault

    settings = _settings()
    Vault.from_file(settings.encryption_keys_file)
    print(f"Settings are fine. Role: {settings.role}. Public URL: {settings.public_url}")


def build_parser() -> argparse.ArgumentParser:
    """The whole ``mcpgw`` command line: every command and flag.

    Separate from ``main`` so the documentation's CLI reference is generated
    from this parser (``scripts/gen_docs_reference.py``) and can't drift.
    """
    parser = argparse.ArgumentParser(prog="mcpgw", description="MCP registry and gateway")
    parser.add_argument("--version", action="version", version=f"mcpgw {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the gateway, control, or both")
    serve.add_argument(
        "--role",
        choices=["gateway", "control", "all"],
        help="the role to run (default: MCPGW_ROLE)",
    )
    serve.set_defaults(func=cmd_serve)
    keygen = sub.add_parser("keygen", help="create an encryption key")
    keygen.add_argument("--output", metavar="FILE", help="write to this file if it has no key yet")
    keygen.add_argument("--token", action="store_true", help="a metrics token instead")
    keygen.set_defaults(func=cmd_keygen)
    sub.add_parser("migrate", help="update the database schema").set_defaults(func=cmd_migrate)
    sub.add_parser("admin-link", help="print a one-time admin link").set_defaults(
        func=cmd_admin_link
    )
    sub.add_parser("rotate-key", help="re-encrypt secrets with the first key").set_defaults(
        func=cmd_rotate_key
    )
    sub.add_parser("check-config", help="check the settings").set_defaults(func=cmd_check_config)
    from mcpgw import cli_files

    cli_files.add_commands(sub)
    return parser


def main(argv: list[str] | None = None) -> None:
    """Parse the command line and run a command."""
    from mcpgw import cli_files

    args = build_parser().parse_args(argv)
    if args.command in ("apply", "propose", "export"):
        cli_files.run(args.func, args)
    try:
        args.func(args)
    except SystemExit:
        raise
    except Exception as error:
        print(f"mcpgw {args.command}: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
