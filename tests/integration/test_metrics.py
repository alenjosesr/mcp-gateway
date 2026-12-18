"""Metrics and traces from running copies (ADR section 16).

A small OTLP receiver stands in for the company's collector, so the test sees
exactly what leaves: spans and metrics, as the gateway sends them. A second
copy sends to an address where nothing answers, and its calls must not notice.
"""

from __future__ import annotations

import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from prometheus_client.parser import text_string_to_metric_families

from tests.conftest import LOGS
from tests.helpers import Stack, eventually, free_port, tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")
LIMIT = 64 * 1024
TOKEN = "test-metrics-token-6c1e0a77"
TRACE_LINK = "https://traces.example/trace/{trace_id}"


class Collector:
    """An OTLP/HTTP receiver that keeps every request body."""

    def __init__(self) -> None:
        self.bodies: dict[str, list[bytes]] = {"/v1/traces": [], "/v1/metrics": []}
        bodies = self.bodies

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                bodies.setdefault(self.path, []).append(body)
                reply = ExportTraceServiceResponse().SerializeToString()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", free_port()), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def spans(self) -> list:
        out = []
        for body in list(self.bodies["/v1/traces"]):
            request = ExportTraceServiceRequest.FromString(body)
            for resource in request.resource_spans:
                for scope in resource.scope_spans:
                    out.extend(scope.spans)
        return out

    def metric_names(self) -> set[str]:
        return {
            m.name
            for body in list(self.bodies["/v1/metrics"])
            for r in ExportMetricsServiceRequest.FromString(body).resource_metrics
            for s in r.scope_metrics
            for m in s.metrics
        }


def _attrs(span) -> dict:
    """A protobuf span's attributes as a plain dict."""
    return {a.key: getattr(a.value, a.value.WhichOneof("value")) for a in span.attributes}


@pytest.fixture(scope="module")
def collector():
    c = Collector()
    yield c
    c.server.shutdown()


@pytest.fixture(scope="module")
def stack(pg, samples, collector):
    """Two copies sending to the receiver, tickets on, and a server whose tools wait."""
    env = {
        "MCPGW_MAX_RESULT_BYTES": str(LIMIT),
        "MCPGW_TRACE_LINK": TRACE_LINK,
        "MCPGW_METRICS_TOKEN": TOKEN,
        "OTEL_EXPORTER_OTLP_ENDPOINT": collector.url,
        "OTEL_BSP_SCHEDULE_DELAY": "200",
        "OTEL_METRIC_EXPORT_INTERVAL": "1000",
    }
    s = Stack(pg, LOGS / "test_metrics", env).start()
    s.add_server(tickets_body(samples))
    s.add_server(tickets_body(samples, name="review"), approve=False, on=False)
    yield s
    s.stop()


def scrape(url: str, host: str | None = None) -> dict[tuple[str, tuple], float]:
    """``/metrics`` as {(sample name, sorted labels): value}."""
    headers = {"Authorization": f"Bearer {TOKEN}", **({"Host": host} if host else {})}
    r = httpx2.get(f"{url}/metrics", headers=headers)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/plain")
    return {
        (s.name, tuple(sorted(s.labels.items()))): s.value
        for family in text_string_to_metric_families(r.text)
        for s in family.samples
    }


def calls(metrics: dict, **labels) -> float:
    key = ("mcpgw_calls_total", tuple(sorted(labels.items())))
    return metrics.get(key, 0)


async def test_calls_are_counted_by_app_server_tool_and_result(stack):
    key = stack.add_app("metered", [{"server": "tickets", "tools": ["get_ticket", "big_result"]}])
    made_up = f"tickets_made_up_{uuid.uuid4().hex[:8]}"
    async with Client(stack.mcp(1), auth=key) as c:
        await c.call_tool("tickets_get_ticket", {"number": 1})
        await c.call_tool("tickets_get_ticket", {"number": 2})
        with pytest.raises(ToolError):
            await c.call_tool("tickets_search_tickets", {})  # exists, not allowed
        with pytest.raises(ToolError):
            await c.call_tool(made_up, {})
        with pytest.raises(ToolError):
            await c.call_tool("tickets_big_result", {"kilobytes": 256})

    metrics = scrape(stack.url(1))
    base = {"app": "metered", "server": "tickets"}
    assert calls(metrics, **base, tool="get_ticket", result="ok") == 2
    assert calls(metrics, **base, tool="search_tickets", result="not_allowed") == 1
    assert calls(metrics, **base, tool="big_result", result="too_large") == 1
    assert calls(metrics, app="metered", server="", tool="", result="unknown_tool") == 1
    assert not [k for k in metrics if any(made_up in v for _, v in k[1])]
    assert metrics[("mcpgw_gateway_overhead_seconds_count", ())] >= 5
    labels = (*sorted({**base, "tool": "get_ticket", "result": "ok"}.items()), ("le", "+Inf"))
    assert metrics[("mcpgw_call_duration_seconds_bucket", tuple(sorted(labels)))] == 2
    assert metrics[("mcpgw_calls_in_progress", ())] == 0
    assert metrics[("mcpgw_call_log_dropped_total", ())] == 0
    # The other copy served none of these.
    assert calls(scrape(stack.url(0)), **base, tool="get_ticket", result="ok") == 0


async def test_health_reviews_tokens_and_snapshot_age_are_shown(stack):
    async def ready():
        m = scrape(stack.url(0))
        return (
            m if ("mcpgw_token_expires_in_seconds", (("sign_in", "tickets-token"),)) in m else None
        )

    metrics = await eventually(ready)
    assert 0 <= metrics[("mcpgw_snapshot_age_seconds", ())] < 30
    pending = metrics[("mcpgw_tools_pending_review", (("server", "review"),))]
    assert pending >= 5  # every tool of the server nobody reviewed
    assert ("mcpgw_tools_pending_review", (("server", "tickets"),)) not in metrics
    assert metrics[("mcpgw_servers", (("server", "tickets"), ("status", "up")))] == 1
    assert metrics[("mcpgw_server_copies", (("server", "tickets"), ("status", "up")))] == 1
    renewed = ("mcpgw_token_renewals_total", (("result", "ok"), ("sign_in", "tickets-token")))
    assert metrics[renewed] >= 1
    assert 0 < metrics[("mcpgw_token_expires_in_seconds", (("sign_in", "tickets-token"),))] <= 120


@pytest.mark.parametrize("copy", [0, 1])
async def test_metrics_need_the_token(stack, copy):
    url = f"{stack.url(copy)}/metrics"
    assert httpx2.get(url).status_code == 401
    for wrong in (f"Bearer {TOKEN}x", f"Bearer {TOKEN[:-1]}", TOKEN, f"Basic {TOKEN}", "Bearer"):
        r = httpx2.get(url, headers={"Authorization": wrong})
        assert r.status_code == 401, wrong
        assert "mcpgw_" not in r.text
    assert r.headers["www-authenticate"] == "Bearer"
    right = httpx2.get(url, headers={"Authorization": f"bearer {TOKEN}"})
    assert right.status_code == 200 and "mcpgw_calls_in_progress" in right.text


async def test_metrics_accept_an_ip_address_as_host(stack):
    port, auth = stack.ports[1], {"Authorization": f"Bearer {TOKEN}"}
    by_pod_ip = httpx2.get(
        f"http://127.0.0.1:{port}/metrics", headers={**auth, "Host": f"10.0.0.7:{port}"}
    )
    assert by_pod_ip.status_code == 200 and "mcpgw_calls_in_progress" in by_pod_ip.text
    r = httpx2.get(f"http://127.0.0.1:{port}/metrics", headers={**auth, "Host": "rebind.example"})
    assert r.status_code == 400
    assert httpx2.get(f"{stack.url(0)}/mcp/metrics").status_code != 200  # not an MCP path


async def test_traces_leave_without_the_caller_error_texts_or_arguments(stack, collector):
    key = stack.add_app("traced", [{"server": "tickets", "tools": "all-approved"}])
    async with Client(stack.mcp(1), auth=key) as c:
        seen = (await c.call_tool("tickets_seen_meta", {})).data
        with pytest.raises(ToolError):
            await c.call_tool("tickets_fail_with_text", {})
        await c.call_tool("tickets_search_tickets", {"text": "argument-value-5521"})

    async def exported():
        spans = collector.spans()
        tools = {_attrs(s).get("mcpgw.tool") for s in spans}
        return spans if {"tickets_fail_with_text", "tickets_search_tickets"} <= tools else None

    spans = await eventually(exported, timeout=20)
    raw = b"".join(collector.bodies["/v1/traces"])
    for leak in (b"api.example.com", b"argument-value-5521", b"enduser", b"mgw_", b"Unauthorized"):
        assert leak not in raw, leak
    names = {s.name for s in spans}
    assert "tools/call tickets_fail_with_text" in names

    # The server got our trace context, and Activity links to the same trace.
    async def logged():
        rows = stack.api("GET", "/api/activity/calls", params={"app": "traced"}).json()["items"]
        return next((r for r in rows if r["tool"] == "seen_meta"), None)

    row = await eventually(logged)
    assert seen["traceparent"].split("-")[1] == row["trace_id"]
    assert row["trace_url"] == TRACE_LINK.replace("{trace_id}", row["trace_id"])
    assert row["trace_id"] in {s.trace_id.hex() for s in spans}
    server, client = (
        next(s for s in spans if _attrs(s).get("mcpgw.tool") == "tickets_seen_meta" and s.kind == k)
        for k in (Span.SPAN_KIND_SERVER, Span.SPAN_KIND_CLIENT)
    )
    assert _attrs(server)["mcpgw.app"] == "traced" and _attrs(server)["mcpgw.result"] == "ok"
    assert client.parent_span_id == server.span_id  # app → gateway → server, one trace
    assert _attrs(client)["mcpgw.server"] == "tickets"


async def test_metrics_leave_over_otlp_too(collector):
    async def sent():
        names = collector.metric_names()
        return names if "mcpgw.calls" in names else None

    names = await eventually(sent)
    assert {"mcpgw.calls", "mcpgw.call.duration", "mcpgw.snapshot.age"} <= names


async def test_a_collector_that_never_answers_never_breaks_a_call(pg, samples):
    """Rule: monitoring never breaks a call (ADR section 16)."""
    dead = Stack(
        pg,
        LOGS / "test_metrics_dead",
        {
            "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{free_port()}",
            "OTEL_BSP_SCHEDULE_DELAY": "100",
            "OTEL_METRIC_EXPORT_INTERVAL": "500",
        },
    ).start(copies=1)
    try:
        dead.add_server(tickets_body(samples))
        key = dead.add_app("calm", [{"server": "tickets", "tools": ["get_ticket"]}])
        took = []
        async with Client(dead.mcp(0), auth=key) as c:
            for i in range(30):
                started = time.perf_counter()
                result = await c.call_tool("tickets_get_ticket", {"number": 1 + i % 3})
                took.append(time.perf_counter() - started)
                assert not result.is_error
        assert max(took) < 2.0, took  # the OTLP exporter's own timeout is 10 s
        # No MCPGW_METRICS_TOKEN here: /metrics is off, whatever is sent.
        for headers in ({}, {"Authorization": f"Bearer {TOKEN}"}):
            assert httpx2.get(f"{dead.url(0)}/metrics", headers=headers).status_code == 404
    finally:
        dead.stop()
