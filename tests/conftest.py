"""Shared fixtures. Integration tests get a real Postgres and real sample servers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.helpers import Postgres, Samples, Stack

LOGS = Path(os.environ.get("MCPGW_TEST_LOGS", Path(__file__).parent.parent / "test-results"))


@pytest.fixture(scope="session")
def pg():
    """One Postgres server for the whole run; each stack gets its own database."""
    server = Postgres()
    yield server
    server.close()


@pytest.fixture(scope="session")
def samples():
    """The sample token service, ticket server and docs server."""
    s = Samples(LOGS / "samples").start()
    yield s
    s.stop()


@pytest.fixture(scope="module")
def stack(pg, samples, request):
    """Two gateway copies on a fresh database, with tickets and docs added and approved."""
    s = Stack(pg, LOGS / request.module.__name__.rsplit(".", 1)[-1]).start()
    s.add_server(_tickets(samples))
    s.add_server(_docs(samples))
    yield s
    s.stop()


def _tickets(samples):
    from tests.helpers import tickets_body

    return tickets_body(samples)


def _docs(samples):
    from tests.helpers import docs_body

    return docs_body(samples)
