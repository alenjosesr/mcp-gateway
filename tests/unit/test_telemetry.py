"""Metrics and traces (ADR section 16): only allowed fields leave, labels stay bounded.

Rule 7 of ADR section 22: logs, metrics and traces never contain an argument,
a result or a credential, and only the call log may name a person.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from opentelemetry import metrics
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, SpanKind, Status, StatusCode

from mcpgw import telemetry
from mcpgw.gateway.calllog import CallRecord
from mcpgw.telemetry import AllowlistExporter

EMAIL = "alice@example.com"
SECRET = "sk-live-4f9a1c"


def _exporter() -> tuple[TracerProvider, InMemorySpanExporter]:
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(AllowlistExporter(memory)))
    return provider, memory


def _everything(spans) -> str:
    return "\n".join(s.to_json() for s in spans)


def test_the_allowlist_drops_the_caller_error_texts_and_unknown_fields():
    provider, memory = _exporter()
    tracer = provider.get_tracer("fastmcp")
    with tracer.start_as_current_span("seam") as ambient:
        pass
    with tracer.start_as_current_span(
        f"tools/call {EMAIL}",
        kind=SpanKind.SERVER,
        links=[Link(ambient.get_span_context(), {"fastmcp.link.kind": "http", "x": EMAIL})],
        attributes={
            "mcp.method.name": "tools/call",
            "enduser.id": EMAIL,
            "enduser.scope": "admin",
            "mcp.session.id": "s-123",
            "jsonrpc.request.id": "7",
            "gen_ai.tool.name": EMAIL,
            "fastmcp.component.key": EMAIL,
            "some.future.field": SECRET,
            "error.type": "tool_error",
        },
    ) as span:
        span.set_attributes({"mcpgw.tool": "tickets_get_ticket", "mcpgw.result": "tool_error"})
        span.record_exception(RuntimeError(f"token {SECRET} was refused"))
        span.add_event("debug", {"note": SECRET})
        span.set_status(Status(StatusCode.ERROR, f"failed with {SECRET}"))

    exported = memory.get_finished_spans()
    call = exported[-1]
    assert call.name == "tools/call tickets_get_ticket"
    assert dict(call.attributes) == {
        "mcp.method.name": "tools/call",
        "error.type": "tool_error",
        "mcpgw.tool": "tickets_get_ticket",
        "mcpgw.result": "tool_error",
    }
    assert [(e.name, dict(e.attributes)) for e in call.events] == [
        ("exception", {"exception.type": "RuntimeError"})
    ]
    assert call.status.status_code == StatusCode.ERROR and not call.status.description
    assert dict(call.links[0].attributes) == {"fastmcp.link.kind": "http"}
    assert call.context.trace_id == span.get_span_context().trace_id  # still one trace
    text = _everything(exported)
    assert EMAIL not in text and SECRET not in text and "s-123" not in text


def test_a_span_without_an_mcp_method_is_named_after_its_library():
    provider, memory = _exporter()
    with provider.get_tracer("somelib").start_as_current_span(f"GET /users/{EMAIL}"):
        pass
    with provider.get_tracer("fastmcp").start_as_current_span(
        "x", attributes={"mcp.method.name": f"tools/call {EMAIL}"}
    ):
        pass
    http = {"http.request.method": "GET", "http.route": "/api/servers/{name}"}
    with provider.get_tracer("fastapi").start_as_current_span(
        f"GET /api/servers/{EMAIL}", attributes={**http, "url.path": f"/api/servers/{EMAIL}"}
    ):
        pass
    first, second, third = memory.get_finished_spans()
    assert first.name == "somelib"
    assert second.name == "fastmcp" and "mcp.method.name" not in second.attributes
    assert third.name == "GET /api/servers/{name}" and dict(third.attributes) == http


async def test_real_fastmcp_spans_lose_error_texts_and_made_up_names(monkeypatch):
    """FastMCP's own spans, from a real in-memory server, pass through the allowlist."""
    import fastmcp.telemetry

    provider, memory = _exporter()
    monkeypatch.setattr(
        fastmcp.telemetry, "otel_get_tracer", lambda name, version=None: provider.get_tracer(name)
    )
    server = FastMCP("probe")

    @server.tool
    def fails(text: str) -> str:
        raise ToolError(f"upstream said: password={SECRET}")

    async with Client(server) as client:
        with pytest.raises(ToolError):
            await client.call_tool("fails", {"text": "argument-value-91"})
        with pytest.raises(ToolError):
            await client.call_tool(EMAIL, {})

    exported = memory.get_finished_spans()
    assert any(s.attributes.get("mcp.method.name") == "tools/call" for s in exported)
    text = _everything(exported)
    for leak in (SECRET, EMAIL, "argument-value-91", "gen_ai.tool.name", "mcp.session.id"):
        assert leak not in text, leak


def _record(tool: str, result: str = "ok", **extra) -> CallRecord:
    return CallRecord(
        datetime.now(UTC),
        uuid.uuid4(),
        extra.get("app", "support-bot"),
        extra.get("server"),
        tool,
        result,
        f"detail with {SECRET}",
        12.5,
        "gw-1",
        "ab" * 16,
        person=EMAIL,
    )


def test_metric_labels_are_names_an_admin_created_never_what_a_caller_sent(monkeypatch):
    for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    telemetry.setup()
    telemetry.call_done(
        _record("get_ticket", server="tickets"), exposed="tickets_get_ticket", upstream_s=0.01
    )
    telemetry.call_done(_record(EMAIL, "unknown_tool"), exposed=None)
    telemetry.call_done(_record(f"made_up_{uuid.uuid4().hex}", "unknown_tool"), exposed=None)
    # A library's own metric: not on the list, so not exported (FastAPI has some).
    metrics.get_meter("somelib").create_counter("somelib.requests").add(1, {"who": EMAIL})
    text = telemetry.scrape().decode()

    calls = [line for line in text.splitlines() if line.startswith("mcpgw_calls_total{")]
    assert (
        'mcpgw_calls_total{app="support-bot",result="ok",server="tickets",tool="get_ticket"}'
        in text
    )
    assert 'mcpgw_calls_total{app="support-bot",result="unknown_tool",server="",tool=""}' in text
    assert all("made_up_" not in line for line in calls)
    for leak in (EMAIL, SECRET, "gw-1", "ab" * 16):
        assert leak not in text, leak
    assert "mcpgw_call_duration_seconds_bucket{" in text
    assert "mcpgw_gateway_overhead_seconds_count" in text
    assert "somelib" not in text


def test_server_status_is_one_word():
    def server(*statuses, problem=None):
        return SimpleNamespace(
            problem=problem, copies=[SimpleNamespace(status=s) for s in statuses]
        )

    assert telemetry.server_status(server("down", "up")) == "up"
    assert telemetry.server_status(server("down", "sign_in_failed")) == "sign_in_failed"
    assert telemetry.server_status(server("down")) == "down"
    assert telemetry.server_status(server("new")) == "new"
    assert telemetry.server_status(server("up", problem="address changed")) == "blocked"


_PROBE = """
import json, threading, time
from mcpgw import telemetry
telemetry.setup()
from opentelemetry import trace
from fastmcp.telemetry import get_tracer
started = time.perf_counter()
for _ in range(200):
    with get_tracer().start_as_current_span("tools/call x") as span:
        recording = span.is_recording()
print(json.dumps({
    "provider": type(trace.get_tracer_provider()).__name__,
    "recording": recording,
    "threads": sorted(t.name for t in threading.enumerate() if t is not threading.main_thread()),
    "ms": (time.perf_counter() - started) * 1000,
}))
"""


def _probe(**env: str) -> dict:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    out = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env={**clean, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_telemetry_is_fully_off_without_an_endpoint():
    off = _probe()
    assert off["provider"] == "ProxyTracerProvider"
    assert off["recording"] is False
    assert off["threads"] == []  # no exporter, no background sender


def test_a_dead_endpoint_turns_traces_on_without_slowing_spans_down():
    # Port 9 (discard) on this computer: nothing answers there.
    on = _probe(OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:9", OTEL_METRIC_EXPORT_INTERVAL="100")
    assert on["provider"] == "TracerProvider"
    assert on["recording"] is True
    assert on["threads"]  # the batch sender and the metric reader work in the background
    assert on["ms"] < 1000  # 200 spans; sending never happens on the caller's thread


def test_sdk_disabled_wins_over_an_endpoint():
    off = _probe(OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:9", OTEL_SDK_DISABLED="true")
    assert off["provider"] == "ProxyTracerProvider" and off["threads"] == []


async def test_metrics_accept_a_pod_address_as_host_but_never_a_strange_name():
    """Prometheus scrapes pods by IP; a DNS-rebinding page always sends its own name."""
    import httpx2
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from mcpgw.app import Entry

    async def ok(request):
        return PlainTextResponse("ok")

    app = Entry(Starlette(routes=[Route("/metrics", ok), Route("/api/x", ok)]), hosts=["gw"])
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://gw"
    ) as client:

        async def status(path: str, host: str) -> int:
            return (await client.get(path, headers={"Host": host})).status_code

        assert await status("/metrics", "10.1.2.3:8080") == 200
        assert await status("/metrics", "[fd00::5]:8080") == 200
        assert await status("/metrics", "gw") == 200
        assert await status("/metrics", "evil.example:8080") == 400
        assert await status("/metrics", "10.1.2.3.evil.example") == 400
        assert await status("/api/x", "10.1.2.3:8080") == 400  # only /metrics


def test_trace_link_must_name_the_trace_id():
    from pydantic import ValidationError

    from mcpgw.settings import Settings

    base = {"database_url": "postgresql://u:p@h/db", "encryption_keys_file": "/tmp/k"}
    s = Settings(**base, trace_link="https://grafana.example/explore?trace={trace_id}")
    assert s.trace_url("abc") == "https://grafana.example/explore?trace=abc"
    assert s.trace_url(None) is None
    assert Settings(**base, trace_link="").trace_url("abc") is None
    assert Settings(**base).trace_url("abc") is None
    for bad in ("https://grafana.example/explore", "javascript:alert({trace_id})"):
        with pytest.raises(ValidationError):
            Settings(**base, trace_link=bad)
    # The message never repeats the link: it may carry a password.
    for bad in ("https://u:pa/ss@grafana.example/x", "ftp://u:pa/ss@g.example/{trace_id}"):
        with pytest.raises(ValidationError) as caught:
            Settings(**base, trace_link=bad)
        assert all("pa/ss" not in e["msg"] for e in caught.value.errors())


def test_metrics_token_from_the_environment_or_a_file(tmp_path):
    from pydantic import ValidationError

    from mcpgw.settings import Settings

    base = {"database_url": "postgresql://u:p@h/db", "encryption_keys_file": "/tmp/k"}
    assert Settings(**base).metrics_token is None
    assert Settings(**base, metrics_token="").metrics_token is None
    token = "a-long-enough-token-123"
    assert Settings(**base, metrics_token=token).metrics_token.get_secret_value() == token
    file = tmp_path / "token"
    file.write_text(token + "\n")
    assert Settings(**base, metrics_token_file=file).metrics_token.get_secret_value() == token
    assert token not in repr(Settings(**base, metrics_token=token))
    file.write_text("")
    for bad in (
        {"metrics_token": "short"},
        {"metrics_token_file": file},
        {"metrics_token_file": tmp_path / "missing"},
        {"metrics_token": token, "metrics_token_file": tmp_path / "token"},
    ):
        with pytest.raises(ValidationError):
            Settings(**base, **bad)
