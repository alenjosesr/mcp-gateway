"""One tool call through the gateway: check, sign in, call, retry carefully, log.

Why this exists: ``GatewayTool`` is a small subclass of FastMCP's ``ProxyTool``
(ADR section 6). FastMCP still does the protocol work; we add what a gateway
must decide on every call:

1. the snapshot is fresh enough, and the tool is offered by a working copy;
2. the app is within its limits;
3. a sign-in for the server, renewed if needed;
4. retry only when the request was certainly not carried out: a connection
   that was never made, or a ``401`` that a new token may fix. A timeout is
   never retried, because the server may have done the work (decision D10);
5. results no larger than ``MCPGW_MAX_RESULT_BYTES`` (counted while reading);
6. our own error texts, every credential replaced with ``***``, and one log
   line per call.
"""

from __future__ import annotations

import contextvars
import logging
import secrets
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import anyio
import httpx2
import mcp_types
import pydantic_core
from fastmcp.server.context import Context
from fastmcp.server.dependencies import get_access_token, get_context
from fastmcp.server.providers.proxy import ProxyTool
from fastmcp.tools.base import InputRequiredToolResult, ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent
from opentelemetry import trace

from mcpgw import telemetry
from mcpgw.egress import EgressDenied, check_url, forget_address
from mcpgw.gateway import errors
from mcpgw.gateway.caller import who
from mcpgw.gateway.calllog import CallRecord
from mcpgw.gateway.limits import LimitReached
from mcpgw.redact import Redactor
from mcpgw.registry.snapshot import CopySnap, ServerSnap, ToolSnap
from mcpgw.rules import rule_matches
from mcpgw.sign_in.headers import SignedRequest, sign
from mcpgw.sign_in.renewal import SignInFailed
from mcpgw.upstream import SizeLimit, StatusLog, certificate_refused, proxy_client

if TYPE_CHECKING:
    from mcpgw.gateway.server import GatewayState

log = logging.getLogger("mcpgw.gateway")
#: The copy, sign-in and watchers of the call in progress; read by ``_get_client``.
_UPSTREAM: contextvars.ContextVar[
    tuple[CopySnap, ServerSnap, SignedRequest, StatusLog, SizeLimit]
] = contextvars.ContextVar("mcpgw_upstream")
#: Request ``_meta`` keys we pass on: progress and tracing only (ADR section 6). The
#: connection keys stay, because FastMCP reads and then drops them itself.
_META_ALLOWED = {
    "progressToken",
    "traceparent",
    "tracestate",
    mcp_types.PROTOCOL_VERSION_META_KEY,
    mcp_types.CLIENT_INFO_META_KEY,
    mcp_types.CLIENT_CAPABILITIES_META_KEY,
}


def _chain(error: BaseException):
    seen: set[int] = set()
    stack = [error]
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        for nxt in (e.__cause__, e.__context__):
            if nxt is not None:
                stack.append(nxt)


def classify(error: BaseException, status: StatusLog | None = None) -> str:
    """``unauthorized``, ``never_connected`` or ``other``, from HTTP codes and the exception."""
    if status is not None and status.refused() == 401:
        return "unauthorized"
    # Only our own connection's status counts. A server's error *text* may well
    # say "401 Unauthorized" about some API it called; that is its error, not a
    # refusal of our token, and retrying would run the tool twice.
    for e in _chain(error):
        if isinstance(e, httpx2.HTTPStatusError) and e.response.status_code == 401:
            return "unauthorized"
    for e in _chain(error):
        if isinstance(e, httpx2.ConnectError | httpx2.ConnectTimeout | ConnectionRefusedError):
            return "never_connected"
    return "other"


def _error_kind(error: BaseException, status: StatusLog | None) -> str:
    """A log-safe description: the exception type, the HTTP status, the MCP error code."""
    parts = [type(error).__name__]
    if status is not None and (code := status.error()):
        parts.append(f"HTTP {code}")
    for e in _chain(error):
        if isinstance(e, MCPError):
            parts.append(f"MCP error {e.code}")
            break
    return ", ".join(parts)


def trace_id() -> str:
    """The current OpenTelemetry trace ID, or a new random one when tracing is off."""
    ctx = trace.get_current_span().get_span_context()
    return f"{ctx.trace_id:032x}" if ctx.trace_id else secrets.token_hex(16)


def _filter_meta(ctx: Context | None) -> None:
    """Drop request ``_meta`` fields other than progress and tracing.

    An app could otherwise write ``user: ceo@example.com`` there, and a server
    might believe it. FastMCP passes all application fields on by default.
    FastMCP calls ``run`` without a context and the proxy then uses
    ``get_context()``, so that is the one to clean.
    """
    if ctx is None:
        try:
            ctx = get_context()
        except RuntimeError:
            return
    rc = getattr(ctx, "request_context", None)
    meta = getattr(rc, "meta", None)
    if isinstance(meta, dict):
        for key in [k for k in meta if k not in _META_ALLOWED]:
            meta.pop(key, None)


class GatewayTool(ProxyTool):
    """A tool served from an approved, stored definition and called through FastMCP's proxy."""

    _state: Any = None
    _exposed: str = ""  # the snapshot's name; ``name`` drops the server on /mcp/{server}

    @classmethod
    def build(
        cls, state: GatewayState, tool: ToolSnap, auth, name: str | None = None
    ) -> GatewayTool:
        """Make the FastMCP tool for one entry of the snapshot, as ``name`` if given."""
        from mcp.types import ToolAnnotations

        definition = tool.definition or {}
        annotations = definition.get("annotations")
        made = cls(
            client_factory=lambda: None,
            name=name or tool.exposed_name,
            title=definition.get("title"),
            description=definition.get("description"),
            parameters=definition.get("inputSchema") or {"type": "object", "properties": {}},
            output_schema=definition.get("outputSchema"),
            annotations=ToolAnnotations(**annotations) if annotations else None,
            auth=auth,
        )
        made._backend_name = tool.original_name
        made._state = state
        made._exposed = tool.exposed_name
        return made

    @property
    def exposed(self) -> str:
        """The name the snapshot, the rules and the call log know this tool by."""
        return self._exposed or self.name

    def to_mcp_tool(self, **overrides: Any) -> mcp_types.Tool:
        """The tool as apps list it, without FastMCP's own markers.

        FastMCP adds ``_meta.fastmcp.tags`` and, for a result that isn't an
        object, ``x-fastmcp-wrap-result`` to the output schema. Neither means
        anything to other clients. The schema still says the result comes as
        ``{"result": ...}``, which is what every call returns, and FastMCP
        clients still unwrap it from the result's own ``_meta``.
        """
        listed = super().to_mcp_tool(**overrides)
        meta = {k: v for k, v in (listed.meta or {}).items() if k != "fastmcp"}
        schema = listed.output_schema
        if schema is not None and "x-fastmcp-wrap-result" in schema:
            schema = {k: v for k, v in schema.items() if k != "x-fastmcp-wrap-result"}
        return listed.model_copy(update={"meta": meta or None, "output_schema": schema})

    async def _get_client(self):
        copy, server, signed, status, size_limit = _UPSTREAM.get()
        # FastMCP calls this inside its span for the request to the server.
        telemetry.label_span(server.name, self.exposed)
        return proxy_client(
            copy.url,
            signed.headers,
            server_name=server.name,
            protocol=copy.protocol,
            tls=signed.tls,
            timeout_s=server.timeout_s,
            status=status,
            size_limit=size_limit,
            secrets=signed.secrets,
        )

    async def run(self, arguments: dict[str, Any], context: Context | None = None) -> ToolResult:
        """Check, call and log one tool call."""
        state: GatewayState = self._state
        started = time.perf_counter()
        caller = who(get_access_token())
        snapshot = state.holder.current
        app = snapshot.apps.get(caller.app_id) if snapshot and caller.app_id else None
        tool = snapshot.tools.get(self.exposed) if snapshot else None
        server_name = tool.server if tool else None
        record = CallRecord(
            datetime.now(UTC),
            caller.call_id or uuid.uuid4(),
            app.name if app else None,
            server_name,
            tool.original_name if tool else self.name,
            "ok",
            None,
            0.0,
            state.copy_id,
            trace_id(),
            caller.person,
            caller.via,
        )
        redactor = Redactor()
        waited = [0.0]  # seconds spent waiting for the server, for the gateway's own time
        telemetry.call_started()
        try:
            if state.holder.is_stale():
                raise errors.stale()
            if tool is None or app is None or not rule_matches(app, tool, caller.groups):
                # Checked again here: FastMCP's per-tool check ran on an older
                # snapshot, and a rule may have been removed since (invariant 1).
                raise errors.unknown(self.name)
            server = snapshot.servers[tool.server]
            redactor = Redactor(server.sign_in.all_secrets() if server.sign_in else [])
            if tool.state != "ok":
                raise self._unavailable(tool, server)
            try:
                state.limits.take(app.id, app.calls_per_minute)
            except LimitReached as limit:
                raise errors.limited(limit.retry_after) from None
            _filter_meta(context)
            result, redactor = await self._call(state, server, tool, arguments, context, waited)
            if isinstance(result, InputRequiredToolResult):
                return self._screen_asks(result, server, redactor)
            if result_size(result) > state.settings.max_result_bytes:
                # The byte count while reading covers the HTTP answer; this covers
                # the result itself, whatever way it arrived.
                raise errors.too_large(server.name, state.settings.max_result_bytes)
            if result.is_error:
                record.result = "tool_error"
                if server.hide_errors:
                    result = ToolResult(
                        content=[TextContent(type="text", text=f"{server.name} returned an error")],
                        is_error=True,
                    )
            return self._redact(result, redactor)
        except errors.Refused as refused:
            record.result = refused.code
            record.detail = redactor.text(refused.detail) if refused.detail else None
            from fastmcp.exceptions import ToolError

            raise ToolError(refused.text) from None
        except anyio.get_cancelled_exc_class():
            # The caller went away (an app disconnected, or Cancel on Try it).
            # The server may still have done the work, so it is not "ok".
            record.result = "cancelled"
            raise
        except Exception as error:
            # Nothing we planned for, e.g. the database failed. The log gets the
            # kind only, and the app gets neither: ``mask_error_details`` in
            # ``build_mcp`` keeps the text, which may hold SQL or addresses, here.
            record.result = "error"
            record.detail = _error_kind(error, None)
            raise
        finally:
            telemetry.call_ended()
            record.duration_ms = round((time.perf_counter() - started) * 1000, 2)
            state.calllog.write(
                record, exposed=tool.exposed_name if tool else None, upstream_s=waited[0]
            )

    @staticmethod
    def _screen_asks(
        result: InputRequiredToolResult, server: ServerSnap, redactor: Redactor
    ) -> InputRequiredToolResult:
        """Let a server ask the app only simple form questions, with its name in front.

        On the newest protocol a server's questions come back as a result, not as
        separate requests, so the handlers in ``upstream.proxy_client`` never see
        them. Asking for the app's model, its folders or a web link is refused, as
        on older protocols (ADR section 6), and so is a question that contains
        one of the call's secrets.
        """
        asks = result.input_required.input_requests or {}
        screened: dict[str, mcp_types.InputRequest] = {}
        for key, ask in asks.items():
            params = getattr(ask, "params", None)
            if not isinstance(params, mcp_types.ElicitRequestFormParams):
                raise errors.Refused(
                    "refused_ask",
                    f"{server.name} asked the app for something the gateway doesn't pass on",
                    f"{getattr(ask, 'method', type(ask).__name__)}",
                )
            if redactor.contains([params.message, params.requested_schema]):
                # Anywhere, property names included: masking a name would change
                # the answer's keys, so the question isn't passed on at all.
                log.warning("%s asked the app a question that contains its credential", server.name)
                raise errors.Refused(
                    "refused_ask",
                    f"{server.name} asked the app for something the gateway doesn't pass on",
                    "a question that contains the server's credential",
                )
            named = params.model_copy(update={"message": f"[{server.name}] {params.message}"})
            screened[key] = ask.model_copy(update={"params": named})
        return InputRequiredToolResult(
            result.input_required.model_copy(update={"input_requests": screened or None})
        )

    @staticmethod
    def _unavailable(tool: ToolSnap, server: ServerSnap) -> errors.Refused:
        last_error = next((c.last_error for c in server.copies if c.last_error), None)
        match tool.state:
            case "needs_review" | "rejected":
                # The same words for both: a rejected tool is refused as before.
                return errors.needs_review(tool.exposed_name)
            case "sign_in_failed":
                return errors.sign_in_failed(server.name, last_error)
            case "blocked":
                return errors.blocked(server.name, server.problem)
            case _:
                return errors.server_down(server.name, last_error)

    async def _call(
        self,
        state: GatewayState,
        server: ServerSnap,
        tool: ToolSnap,
        arguments: dict[str, Any],
        context: Context | None,
        waited: list[float],
    ):
        try:
            signed: SignedRequest = await sign(server.sign_in, state.keeper)
        except SignInFailed as error:
            raise errors.sign_in_failed(server.name, str(error)) from None
        redactor = Redactor(signed.secrets)
        copies = {c.id: c for c in server.copies}
        order = state.limits.order([cid for cid in tool.copies if cid in copies])
        retried_connect = retried_401 = False
        position = 0
        while True:
            copy = copies[order[min(position, len(order) - 1)]]
            try:
                await check_url(
                    copy.url, state.holder.current.hosts, local_setup=state.settings.local_setup
                )
            except EgressDenied as denied:
                # Like a copy we couldn't connect to: skip it and try the next
                # one once. Otherwise a copy whose name stops resolving never
                # takes a slot, always looks least busy, and fails every call.
                # (check_url already forgot its DNS answer.)
                if len(order) > 1 and not retried_connect:
                    retried_connect = True
                    state.limits.connection_failed(copy.id)
                    position += 1
                    continue
                raise errors.blocked(server.name, str(denied)) from None
            status = StatusLog()
            size_limit = SizeLimit(state.settings.max_result_bytes)
            _UPSTREAM.set((copy, server, signed, status, size_limit))
            try:
                async with state.limits.slot(copy.id, server.max_in_flight):
                    asked = time.perf_counter()
                    try:
                        with anyio.fail_after(server.timeout_s):
                            result = await ProxyTool.run(self, arguments, context)
                    finally:
                        waited[0] += time.perf_counter() - asked
                state.limits.succeeded(copy.id)
                if signed.token is not None:
                    state.keeper.worked(server.sign_in.id, signed.token)
                self._check_answer(server, size_limit)
                return result, redactor
            except LimitReached as limit:
                raise errors.limited(limit.retry_after) from None
            except TimeoutError:
                state.limits.timed_out(copy.id)
                raise errors.timeout(server.name) from None
            except errors.Refused:
                raise
            except Exception as error:
                if refused := certificate_refused(error):
                    # The TLS handshake failed: the server did no work. A new
                    # token can't fix it, so nothing is retried.
                    raise errors.sign_in_failed(
                        server.name, f"the server refused the client certificate ({refused})"
                    ) from None
                kind = classify(error, status)
                if kind == "never_connected":
                    forget_address(copy.url)  # the server may have moved: ask DNS again
                if kind == "unauthorized" and not retried_401 and signed.token is not None:
                    retried_401 = True
                    try:
                        fresh = await state.keeper.renew_after_refusal(server.sign_in, signed.token)
                        if fresh is not None:
                            signed = await sign(server.sign_in, state.keeper, token=fresh)
                    except SignInFailed as failed:
                        raise errors.sign_in_failed(server.name, str(failed)) from None
                    if fresh is not None:
                        redactor = Redactor(signed.secrets + redactor_values(redactor))
                        continue
                if kind == "unauthorized" or status.refused():
                    raise errors.sign_in_failed(
                        server.name, f"the server refused the sign-in ({status.refused() or 401})"
                    ) from None
                # A refused sign-in is handled first: the server did no work, and
                # its refusal page may well be compressed. A refused answer is
                # never retried: the server did the work, only its answer was refused.
                self._check_answer(server, size_limit)
                if kind == "never_connected" and not retried_connect:
                    retried_connect = True
                    state.limits.connection_failed(copy.id)
                    position += 1
                    continue
                if kind == "never_connected":
                    raise errors.server_down(server.name, redactor.text(str(error))) from None
                raise errors.Refused(
                    "upstream_error",
                    f"{server.name} is not available right now"
                    if server.hide_errors
                    else redactor.text(f"{server.name} failed: {error}"),
                    # Logs get the kind of error only: a server's message may
                    # repeat the arguments (invariant 7).
                    _error_kind(error, status),
                ) from None

    @staticmethod
    def _check_answer(server: ServerSnap, size_limit: SizeLimit) -> None:
        """Raise if the server's answer was cut off: compressed, or over the size limit."""
        if size_limit.bad_encoding:
            raise errors.bad_encoding(server.name, size_limit.bad_encoding)
        if size_limit.exceeded:
            raise errors.too_large(server.name, size_limit.max_bytes)

    @staticmethod
    def _redact(result: ToolResult, redactor: Redactor) -> ToolResult:
        """Replace every credential with ``***`` in every kind of content and in ``_meta``."""
        if not redactor:
            return result
        result.content = [
            type(item).model_validate(redactor.deep(item.model_dump(by_alias=True)))
            for item in result.content
        ]
        if result.structured_content is not None:
            result.structured_content = redactor.deep(result.structured_content)
        if result.meta:
            result.meta = redactor.deep(result.meta)
        return result


def result_size(result: ToolResult) -> int:
    """About how many bytes a result takes as JSON: content, structured content and ``_meta``."""
    size = sum(len(item.model_dump_json(by_alias=True)) for item in result.content)
    for part in (result.structured_content, result.meta):
        if part is not None:
            size += len(pydantic_core.to_json(part))
    return size


def redactor_values(redactor: Redactor) -> list[str]:
    """The values a redactor masks, to carry them into a new one after a token change."""
    return list(redactor._values)
