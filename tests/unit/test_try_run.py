"""The pieces of running a tool from Try it that need no processes (ADR section 15)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastmcp.server.auth import AccessToken

from mcpgw.api.try_run import RunIn, run_tool
from mcpgw.gateway.caller import who
from mcpgw.gateway.calllog import CallLogWriter, CallRecord, observed
from mcpgw.sign_in.types import SERVICE_LEVEL, TYPES, acts_as_person


@pytest.mark.parametrize("kind", ["none", "fixed", "basic", "service_token", "token_file"])
def test_service_level_sign_ins_may_run_from_try_it(kind):
    assert not acts_as_person(kind)


@pytest.mark.parametrize("kind", ["user_account", "token_exchange", "passthrough", "new-type"])
def test_any_other_sign_in_counts_as_a_person_and_is_refused(kind):
    # Fails closed: a type nobody listed as service-level never runs from Try it.
    assert acts_as_person(kind)


def test_no_sign_in_is_not_a_person():
    assert not acts_as_person(None)


def test_every_type_the_gateway_knows_today_is_service_level():
    # A new type must be classified on purpose: add it to TYPES, and decide here.
    assert set(TYPES) == SERVICE_LEVEL


def _token(**claims) -> AccessToken:
    return AccessToken(token="t", client_id="app", scopes=[], claims=claims)


def test_a_try_it_token_names_the_app_the_admin_and_the_call():
    app_id, call_id = uuid.uuid4(), uuid.uuid4()
    caller = who(_token(app_id=str(app_id), person="admin", via="try_it", call_id=str(call_id)))
    assert (caller.app_id, caller.person, caller.via, caller.call_id) == (
        app_id,
        "admin",
        "try_it",
        call_id,
    )
    # The admin has no groups here, so a rule that names groups never matches.
    assert caller.groups == frozenset()


def test_an_apps_own_token_has_no_try_it_marks():
    caller = who(_token(app_id=str(uuid.uuid4())))
    assert caller.via is None and caller.call_id is None and caller.person is None


def _record(**kw) -> CallRecord:
    base = dict(
        ts=datetime.now(UTC),
        id=uuid.uuid4(),
        app="a",
        server="s",
        tool="t",
        result="ok",
        detail=None,
        duration_ms=1.0,
        gateway_copy="gw1",
        trace_id=None,
    )
    return CallRecord(**{**base, **kw})


async def test_observed_collects_records_written_by_tasks_started_inside():
    writer = CallLogWriter(db=None, people="id")  # type: ignore[arg-type]
    outside = _record()
    writer.write(outside)
    with observed() as seen:

        async def call() -> None:
            writer.write(_record(result="timeout", via="try_it"))

        await asyncio.create_task(call())
    writer.write(_record())  # after the block: not collected
    assert [(r.result, r.via) for r in seen] == [("timeout", "try_it")]


async def test_zero_runs_per_minute_switches_running_from_try_it_off():
    settings = SimpleNamespace(try_it_runs_per_minute=0)
    try_it = SimpleNamespace(state=SimpleNamespace(settings=settings))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(try_it=try_it)))
    body = RunIn(app="helper", tool="tickets_get_ticket", confirm="tickets_get_ticket")
    with pytest.raises(HTTPException) as refused:
        await run_tool(body, request, session=None, admin="admin")  # type: ignore[arg-type]
    assert refused.value.status_code == 403
    assert "switched off" in refused.value.detail
