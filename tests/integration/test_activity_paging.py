"""The call list comes a page at a time, by cursor (keyset on time, then ID).

The rows are written straight into ``call_log`` with known times and IDs, so
the order is exact: several share one instant, to prove the ID breaks ties.
This module's stack makes no calls of its own, so these rows are all there is.
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime, timedelta

import pytest

pytestmark = pytest.mark.asyncio(loop_scope="session")

# Inside today's partition whatever the time of day (control creates today's and the next week's).
NOON = "date_trunc('day', now()) + interval '12 hours'"


def _insert(stack, rows: list[tuple[int, uuid.UUID, str, str, str]]) -> None:
    """Write calls: (seconds after noon, id, app, tool, result). This test's own constants."""
    db = stack.db_url.rsplit("/", 1)[-1]
    values = ", ".join(
        f"({NOON} + interval '{s} seconds', '{i}', '{app}', 'tickets', '{tool}', '{result}', 1)"
        for s, i, app, tool, result in rows
    )
    stack.pg.sql(
        "INSERT INTO call_log (ts, id, app, server, tool, result, duration_ms) "  # noqa: S608
        f"VALUES {values}",
        db=db,
    )


def _page(stack, **params) -> dict:
    r = stack.api("GET", "/api/activity/calls", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _walk(stack, cursor: str | None = None, **params) -> list[dict]:
    """Every page in turn from ``cursor`` (or the newest), until ``next`` is null."""
    seen: list[dict] = []
    for _ in range(100):
        page = _page(stack, **params, **({"cursor": cursor} if cursor else {}))
        assert len(page["items"]) <= params.get("limit", 50)
        seen += page["items"]
        cursor = page["next"]
        if cursor is None:
            return seen
        assert page["items"], "a page with a next cursor must have rows"
    raise AssertionError("paging never ended")


@pytest.fixture(scope="module")
def calls(stack):
    """23 calls of app-a and 7 of app-b; four groups of calls share one instant."""
    rows = []
    for n in range(30):
        app = "app-b" if n % 4 == 3 else "app-a"
        tool = "delete_ticket" if n % 5 == 0 else "get_ticket"
        result = "not_allowed" if tool == "delete_ticket" else "ok"
        rows.append((n // 3, uuid.uuid4(), app, tool, result))  # three per second
    _insert(stack, rows)
    # Newest first: time, then ID, both descending.
    return sorted(rows, key=lambda r: (r[0], r[1]), reverse=True)


def _ids(items: list[dict]) -> list[str]:
    return [r["id"] for r in items]


async def test_pages_cover_every_call_once_in_a_stable_order(stack, calls):
    expected = [str(r[1]) for r in calls]
    for limit in (1, 4, 7, 29, 30, 200):
        got = _ids(_walk(stack, limit=limit))
        assert got == expected, f"limit {limit}: duplicates, gaps or a changed order"


async def test_limit_is_honoured_and_the_last_page_has_no_next(stack, calls):
    first = _page(stack, limit=10)
    assert len(first["items"]) == 10 and first["next"]
    exact = _page(stack, limit=30)
    assert len(exact["items"]) == 30 and exact["next"] is None
    assert len(_page(stack)["items"]) == 30  # under the default of 50
    assert stack.api("GET", "/api/activity/calls", params={"limit": 201}).status_code == 422
    assert stack.api("GET", "/api/activity/calls", params={"limit": 0}).status_code == 422


async def test_filters_combine_with_the_cursor(stack, calls):
    for params, keep in (
        ({"app": "app-b"}, lambda r: r[2] == "app-b"),
        ({"result": "not_allowed"}, lambda r: r[4] == "not_allowed"),
        (
            {"tool": "get_ticket", "app": "app-a"},
            lambda r: r[3:5] == ("get_ticket", "ok") and r[2] == "app-a",
        ),
    ):
        expected = [str(r[1]) for r in calls if keep(r)]
        assert _ids(_walk(stack, limit=2, **params)) == expected, params
    one = str(calls[11][1])
    page = _page(stack, call=one, limit=1)
    assert _ids(page["items"]) == [one] and page["next"] is None
    # A cursor past that call leaves nothing of it.
    after = _page(stack, limit=12)["next"]
    assert _page(stack, call=one, cursor=after)["items"] == []


async def test_new_calls_dont_shift_later_pages(stack, calls):
    """Runs after the others in this module: it adds calls."""
    first = _page(stack, app="app-a", limit=5)
    # Calls arrive after page one, newer than all of it, and in the same instant as its top row.
    _insert(
        stack,
        [(60, uuid.uuid4(), "app-a", "get_ticket", "ok"), (9, uuid.uuid4(), "app-a", "x", "ok")],
    )
    rest = _walk(stack, app="app-a", limit=5, cursor=first["next"])
    older = [str(r[1]) for r in calls if r[2] == "app-a"]
    assert _ids(first["items"]) + _ids(rest) == older


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


@pytest.mark.parametrize(
    "cursor",
    [
        "nonsense!",
        "%%%",
        _b64("not a cursor"),
        _b64("2026-12-18T10:00:00+00:00|not-a-uuid"),
        # A time without a zone can't be compared with the log's times.
        _b64(f"2026-12-18T10:00:00|{uuid.UUID(int=1)}"),
    ],
)
async def test_a_bad_cursor_is_a_clear_400(stack, cursor):
    r = stack.api("GET", "/api/activity/calls", params={"cursor": cursor})
    assert r.status_code == 400, r.text
    assert "cursor" in r.json()["detail"]


def _insert_at(stack, ts_sql: str) -> str:
    """One call at a time given in SQL; returns its ID."""
    call = str(uuid.uuid4())
    stack.pg.sql(
        "INSERT INTO call_log (ts, id, app, server, tool, result, duration_ms) "  # noqa: S608
        f"VALUES ({ts_sql}, '{call}', 'app-c', 'tickets', 'get_ticket', 'ok', 1)",
        db=stack.db_url.rsplit("/", 1)[-1],
    )
    return call


async def test_one_call_by_time_and_id_is_a_primary_key_lookup(stack):
    """Try it's link carries the call's time, so the lookup is (ts, id), not a scan (#50)."""
    call = _insert_at(stack, "now() - interval '3 days'")
    old = _page(stack, call=call)["items"]
    assert old == []  # a link with only the ID looks at the last 24 hours
    ts = stack.pg.sql(
        "SELECT to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') "  # noqa: S608
        f"FROM call_log WHERE id = '{call}'",
        db=stack.db_url.rsplit("/", 1)[-1],
    ).strip()
    assert _ids(_page(stack, call=call, ts=ts)["items"]) == [call]
    wrong = (datetime.fromisoformat(ts) + timedelta(microseconds=1)).isoformat()
    assert _page(stack, call=call, ts=wrong)["items"] == []  # the time is part of the match


async def test_a_link_with_only_the_id_finds_a_recent_call(stack):
    call = _insert_at(stack, "now() - interval '1 minute'")
    assert _ids(_page(stack, call=call)["items"]) == [call]
