"""Metrics and traces (ADR section 16), and the list of fields that may leave.

Why this exists: the gateway sees every tool call, so it is the best place to
answer "what are our AI apps doing?". It speaks OpenTelemetry, the common
standard, and leaves dashboards, alerts and storage to the company's tools.

* **Metrics** come from one code path: the OpenTelemetry SDK. Its Prometheus
  reader serves ``/metrics`` on every copy, always, and an OTLP reader sends the
  same numbers when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set. ``prometheus-client``
  alone would need a second path for OTLP; OTel alone gives both.
* **Traces** are made by FastMCP. We only install the SDK, and only when an
  OTLP address is set. Without one nothing is sent and no thread is started.
* **What must not leave** (ADR sections 16 and 22, rule 7): FastMCP puts the
  caller's identity (which can be an email address) and error texts (which can
  hold a secret) on its spans, and a later version may add more. So spans pass
  through ``AllowlistExporter``, which keeps a fixed list of fields and drops
  everything else, also fields we have never seen.
* **Monitoring never breaks a call.** Spans go out in the background with a
  fixed-size buffer (the SDK's ``BatchSpanProcessor``): if the collector is
  away, spans are dropped and calls go on. Metric labels are only names an
  admin created; anything a caller chose becomes an empty label.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opentelemetry import metrics, trace
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status
from prometheus_client import CollectorRegistry, generate_latest

if TYPE_CHECKING:
    from mcpgw.gateway.calllog import CallLogWriter, CallRecord
    from mcpgw.registry.holder import SnapshotHolder
    from mcpgw.registry.snapshot import ServerSnap
    from mcpgw.sign_in.renewal import TokenKeeper

log = logging.getLogger("mcpgw.telemetry")

#: Span fields that may leave. Not here, so dropped: ``enduser.*`` (the caller),
#: ``mcp.session.id`` and ``jsonrpc.request.id`` (IDs), ``gen_ai.tool.name`` and
#: ``fastmcp.component.key`` (the name the caller sent, which can be anything),
#: ``mcp.resource.uri``, and every field a later library version adds.
SPAN_ATTRIBUTES = frozenset(
    {
        "mcp.method.name",
        "mcp.protocol.version",
        "gen_ai.operation.name",
        "network.transport",
        "network.protocol.name",
        "network.protocol.version",
        "error.type",  # a JSON-RPC code, "tool_error" or an exception class name
        "rpc.response.status_code",
        # FastAPI's span for the HTTP request: the route is a pattern from our
        # code (``/api/servers/{name}``), never the path a caller sent.
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "url.scheme",
        "fastmcp.server.name",
        "fastmcp.component.type",
        "fastmcp.provider.type",
        "fastmcp.span.seam",
        # Ours, set from the snapshot: only names an admin created.
        "mcpgw.app",
        "mcpgw.server",
        "mcpgw.tool",
        "mcpgw.result",
        "mcpgw.upstream_ms",
    }
)
#: Events keep their name and these fields only; ``exception.message`` and
#: ``exception.stacktrace`` can quote an argument or a secret.
EVENT_ATTRIBUTES = frozenset({"exception.type"})
EVENT_NAMES = frozenset({"exception"})
LINK_ATTRIBUTES = frozenset({"fastmcp.link.kind"})
_METHOD = re.compile(r"[a-z]+(/[a-zA-Z]+){0,3}")
_TRACES_ON = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
_METRICS_ON = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")


def _keep(attributes: Any, allowed: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in (attributes or {}).items() if k in allowed}


def clean_span(span: ReadableSpan) -> ReadableSpan:
    """A copy of ``span`` with only allowed fields.

    The name is rebuilt too: FastMCP names a call span ``tools/call {name}``
    with the name the caller sent, which may be a made-up tool or any text.
    It becomes the method plus the snapshot's tool name, if there is one; an
    HTTP span becomes its method and route; anything else, the library's name.
    Status keeps its code and drops its description (an error text).
    """
    attributes = _keep(span.attributes, SPAN_ATTRIBUTES)
    method = attributes.get("mcp.method.name")
    if not isinstance(method, str) or not _METHOD.fullmatch(method):
        attributes.pop("mcp.method.name", None)
        method = None
    tool = attributes.get("mcpgw.tool")
    http = [attributes.get(k) for k in ("http.request.method", "http.route")]
    scope = span.instrumentation_scope.name if span.instrumentation_scope else "span"
    if method:
        name = f"{method} {tool}" if tool else method
    else:
        name = " ".join(http) if all(http) else scope
    return ReadableSpan(
        name=name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=[
            Event(e.name, _keep(e.attributes, EVENT_ATTRIBUTES), e.timestamp)
            for e in span.events
            if e.name in EVENT_NAMES
        ],
        links=[Link(link.context, _keep(link.attributes, LINK_ATTRIBUTES)) for link in span.links],
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class AllowlistExporter(SpanExporter):
    """Wraps the real exporter so that only allowed span fields leave."""

    def __init__(self, inner: SpanExporter):
        self.inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Clean, then hand on."""
        return self.inner.export([clean_span(s) for s in spans])

    def shutdown(self) -> None:
        """Shut the real exporter down."""
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the real exporter."""
        return self.inner.force_flush(timeout_millis)


# -- metrics ------------------------------------------------------------------------
# Instruments come from the API's global meter, which does nothing until
# ``setup`` installs the SDK. So the hooks below are safe to call at any time.
_meter = metrics.get_meter("mcpgw")
_SECONDS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60]
_calls = _meter.create_counter(
    "mcpgw.calls", unit="{call}", description="Tool calls by app, server, tool and result"
)
_duration = _meter.create_histogram(
    "mcpgw.call.duration",
    unit="s",
    description="How long tool calls took, from the app's request to the answer",
    explicit_bucket_boundaries_advisory=_SECONDS,
)
_overhead = _meter.create_histogram(
    "mcpgw.gateway.overhead",
    unit="s",
    description="Time spent in the gateway itself: the call's time minus the wait for the server",
    explicit_bucket_boundaries_advisory=[0.0005, 0.001, 0.0025, *_SECONDS[:8]],
)
_in_progress = _meter.create_up_down_counter(
    "mcpgw.calls.in_progress", unit="{call}", description="Tool calls running now"
)
_renewals = _meter.create_counter(
    "mcpgw.token.renewals", unit="{renewal}", description="Token fetches by sign-in and result"
)
_alerts = _meter.create_counter("mcpgw.alerts", unit="{alert}", description="Alerts by kind")


class _Sources:
    """What the observed numbers are read from; set once per process by ``watch``."""

    holder: SnapshotHolder | None = None
    keeper: TokenKeeper | None = None
    calllog: CallLogWriter | None = None


_sources = _Sources()


def watch(
    holder: SnapshotHolder, keeper: TokenKeeper, calllog: CallLogWriter | None = None
) -> None:
    """Read gauges (snapshot age, servers, tokens, reviews, dropped rows) from these."""
    _sources.holder, _sources.keeper, _sources.calllog = holder, keeper, calllog


def call_done(record: CallRecord, *, exposed: str | None, upstream_s: float = 0.0) -> None:
    """Count one call and label its span. Called by the call log for every call.

    ``exposed`` is the tool's name in the snapshot, or ``None`` when the caller
    asked for a tool the snapshot doesn't have. Only then is the tool a name an
    admin approved; otherwise the label stays empty, so a caller sending random
    names can't create new series (or put text of its choice into them).
    """
    labels = {
        "app": record.app or "",
        "server": record.server or "",
        "tool": (record.tool or "") if exposed else "",
        "result": record.result,
    }
    seconds = record.duration_ms / 1000
    _calls.add(1, labels)
    _duration.record(seconds, labels)
    _overhead.record(max(0.0, seconds - upstream_s))
    span = trace.get_current_span()  # FastMCP's span for this request, if tracing is on
    if span.is_recording():
        found = {
            "mcpgw.app": record.app,
            "mcpgw.server": record.server,
            "mcpgw.tool": exposed,  # as apps see it
            "mcpgw.result": record.result,
            "mcpgw.upstream_ms": round(upstream_s * 1000, 2) if upstream_s else None,
        }
        span.set_attributes({k: v for k, v in found.items() if v is not None})


def label_span(server: str, tool: str) -> None:
    """Put the snapshot's names on the current span (the gateway's request to a server)."""
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attributes({"mcpgw.server": server, "mcpgw.tool": tool})


def call_started() -> None:
    """One more call in progress."""
    _in_progress.add(1)


def call_ended() -> None:
    """One call fewer in progress."""
    _in_progress.add(-1)


def token_fetched(sign_in: str, ok: bool) -> None:
    """Count a token fetch by the sign-in's name (an admin's name, never a person)."""
    _renewals.add(1, {"sign_in": sign_in, "result": "ok" if ok else "failed"})


def alerted(kind: str) -> None:
    """Count an alert by its kind (a fixed word from our code)."""
    _alerts.add(1, {"kind": kind})


def server_status(server: ServerSnap) -> str:
    """One word per server: up, down, sign_in_failed, blocked or new."""
    statuses = {c.status for c in server.copies}
    if server.problem:
        return "blocked"
    for status in ("up", "sign_in_failed", "down"):
        if status in statuses:
            return status
    return "new"


def _snapshot_age(_: CallbackOptions) -> Iterable[Observation]:
    holder = _sources.holder
    if holder is not None and holder.current is not None:
        yield Observation(round(holder.age_s, 3))


def _servers(_: CallbackOptions) -> Iterable[Observation]:
    snapshot = _sources.holder.current if _sources.holder else None
    for server in snapshot.servers.values() if snapshot else ():
        yield Observation(1, {"server": server.name, "status": server_status(server)})


def _copies(_: CallbackOptions) -> Iterable[Observation]:
    snapshot = _sources.holder.current if _sources.holder else None
    for server in snapshot.servers.values() if snapshot else ():
        counts: dict[str, int] = {}
        for c in server.copies:
            counts[c.status] = counts.get(c.status, 0) + 1
        for status, n in counts.items():
            yield Observation(n, {"server": server.name, "status": status})


def _pending(_: CallbackOptions) -> Iterable[Observation]:
    snapshot = _sources.holder.current if _sources.holder else None
    for server, n in (snapshot.pending_review if snapshot else {}).items():
        yield Observation(n, {"server": server})


def _expires_in(_: CallbackOptions) -> Iterable[Observation]:
    snapshot = _sources.holder.current if _sources.holder else None
    keeper = _sources.keeper
    if snapshot is None or keeper is None:
        return
    now = datetime.now(UTC)
    seen = set()
    for server in snapshot.servers.values():
        sign_in = server.sign_in
        if sign_in is None or sign_in.id in seen:
            continue
        seen.add(sign_in.id)
        token = keeper.peek(sign_in.id)
        if token is not None and token.version == sign_in.version:
            left = (token.expires_at - now).total_seconds()
            yield Observation(round(max(0.0, left), 1), {"sign_in": sign_in.name})


def _dropped(_: CallbackOptions) -> Iterable[Observation]:
    if _sources.calllog is not None:
        yield Observation(_sources.calllog.dropped)


_meter.create_observable_gauge(
    "mcpgw.snapshot.age",
    [_snapshot_age],
    unit="s",
    description="Seconds since this copy last loaded its snapshot",
)
_meter.create_observable_gauge(
    "mcpgw.servers", [_servers], description="Each switched-on server, labelled by its status"
)
_meter.create_observable_gauge(
    "mcpgw.server.copies", [_copies], description="Server copies by server and status"
)
_meter.create_observable_gauge(
    "mcpgw.tools.pending_review",
    [_pending],
    description="Tool definitions waiting for an admin's review, by server",
)
_meter.create_observable_gauge(
    "mcpgw.token.expires_in",
    [_expires_in],
    unit="s",
    description="Seconds until this copy's token for each sign-in expires",
)
_meter.create_observable_counter(
    "mcpgw.call_log.dropped",
    [_dropped],
    unit="{row}",
    description="Call log rows dropped from the Activity page (standard output has them all)",
)


# -- setup --------------------------------------------------------------------------
REGISTRY = CollectorRegistry(auto_describe=True)
_providers: list[Any] = []
_setup_lock = threading.Lock()


def _set(names: Iterable[str]) -> bool:
    return any(os.environ.get(n, "").strip() for n in names)


def _resource():
    from opentelemetry.sdk.resources import SERVICE_NAME, Resource

    resource = Resource.create()
    if str(resource.attributes.get(SERVICE_NAME, "")).startswith("unknown_service"):
        resource = resource.merge(Resource({SERVICE_NAME: "mcp-gateway"}))
    return resource


def setup() -> None:
    """Install the OpenTelemetry SDK once per process.

    ``/metrics`` always works: it only reads numbers when asked. OTLP export of
    metrics and traces starts only when ``OTEL_EXPORTER_OTLP_ENDPOINT`` (or the
    signal's own variable) is set and ``OTEL_SDK_DISABLED`` isn't ``true``.
    Everything else follows OpenTelemetry's own variables: service name,
    sampler, headers, batch sizes. Exports use HTTP and protobuf (port 4318).
    """
    from opentelemetry.exporter.prometheus import PrometheusMetricReader
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.view import DropAggregation, View

    with _setup_lock:
        if _providers:
            return
        disabled = os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true"
        resource = _resource()
        readers: list[Any] = [
            PrometheusMetricReader(
                registry=REGISTRY, disable_target_info=True, scope_info_enabled=False
            )
        ]
        if _set(_METRICS_ON) and not disabled:
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

            readers.append(PeriodicExportingMetricReader(OTLPMetricExporter()))
        meter_provider = MeterProvider(
            metric_readers=readers,
            resource=resource,
            shutdown_on_exit=False,
            # The metrics allowlist: ours only. A library that starts recording
            # its own metrics (FastAPI does, per route) adds nothing.
            views=[
                View(instrument_name="*", aggregation=DropAggregation()),
                View(instrument_name="*", meter_name="mcpgw"),
            ],
        )
        metrics.set_meter_provider(meter_provider)
        _providers.append(meter_provider)
        _in_progress.add(0)  # shown as 0 from the start, not only after the first call
        if _set(_TRACES_ON) and not disabled:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            tracer_provider = TracerProvider(resource=resource, shutdown_on_exit=False)
            tracer_provider.add_span_processor(
                BatchSpanProcessor(AllowlistExporter(OTLPSpanExporter()))
            )
            trace.set_tracer_provider(tracer_provider)
            _providers.append(tracer_provider)
            log.info("Sending traces with OpenTelemetry")


def scrape() -> bytes:
    """The ``/metrics`` page in Prometheus' text format."""
    return generate_latest(REGISTRY)


def shutdown(timeout_s: float = 3.0) -> None:
    """Send what is waiting, for at most ``timeout_s``, so stopping never waits on a collector."""
    started = time.monotonic()
    for provider in _providers:
        worker = threading.Thread(target=provider.shutdown, daemon=True)
        worker.start()
        worker.join(max(0.0, timeout_s - (time.monotonic() - started)))


#: FastAPI's own OpenTelemetry settings. Its HTTP spans stay (they carry an
#: app's ``traceparent`` header into the trace) and pass the allowlist like
#: every span. Off: its logs (exception messages and stack traces), its
#: per-route metrics, its spans for each dependency, its own exporters (which
#: would bypass the allowlist), and spans for probes and scrapes.
FASTAPI: dict[str, Any] = {
    "auto_configure": False,
    "logs": False,
    "metrics": False,
    "operation_spans": False,
    "exclude": lambda scope: scope.get("path") in ("/healthz", "/readyz", "/metrics"),
}
