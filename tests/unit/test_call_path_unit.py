"""Pure checks on the call path (build log 18) and the result size limit."""

from __future__ import annotations

import gzip
import uuid
from types import SimpleNamespace

import httpx2
import mcp_types
import pytest
from fastmcp.tools.base import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent

from mcpgw.egress import EgressDenied
from mcpgw.gateway import errors
from mcpgw.gateway import tool as tool_module
from mcpgw.gateway.capabilities import honest
from mcpgw.gateway.limits import Limits
from mcpgw.gateway.tool import GatewayTool, _error_kind, classify, result_size
from mcpgw.registry.snapshot import ToolSnap
from mcpgw.sign_in.headers import SignedRequest
from mcpgw.upstream import SizeLimit, StatusLog, TooLarge


def test_a_server_message_about_401_is_not_our_token_refused():
    error = MCPError(-32603, "Client error '401 Unauthorized' for url 'https://api.example.com/x'")
    assert classify(error, StatusLog()) == "other"


def test_error_kind_never_repeats_the_server_message():
    error = MCPError(-32603, "could not find ticket for alice@example.com")
    kind = _error_kind(error, StatusLog())
    assert "alice" not in kind
    assert kind == "MCPError, MCP error -32603"


async def test_a_large_answer_is_cut_off_while_it_is_read():
    """The size limit stops reading early, so a huge answer is never held in memory."""
    sent = 0

    async def body():
        nonlocal sent
        for _ in range(1000):  # 64 MB if read to the end
            sent += 65536
            yield b"x" * 65536

    def handler(request):
        return httpx2.Response(200, content=body())

    limit = SizeLimit(256 * 1024)
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), event_hooks={"response": [limit.hook]}
    ) as client:
        with pytest.raises(TooLarge):
            await client.get("http://server.example/mcp")
    assert limit.exceeded
    assert sent <= 256 * 1024 + 65536


async def test_an_answer_within_the_limit_is_read_whole():
    limit = SizeLimit(1024)
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=b"y" * 1024))
    async with httpx2.AsyncClient(
        transport=transport, event_hooks={"response": [limit.hook]}
    ) as client:
        response = await client.get("http://server.example/mcp")
    assert response.content == b"y" * 1024
    assert not limit.exceeded


def test_result_size_counts_content_and_structured_content():
    small = ToolResult(content=[TextContent(type="text", text="hi")])
    big = ToolResult(
        content=[TextContent(type="text", text="hi")], structured_content={"x": "z" * 5000}
    )
    assert result_size(small) < 100
    assert result_size(big) > 5000


def test_too_large_tells_the_model_to_ask_for_less():
    refused = errors.too_large("tickets", 1024 * 1024)
    assert refused.code == "too_large"
    assert refused.text == (
        "The result from tickets was larger than the gateway allows (1 MB). "
        "Ask for less, e.g. a narrower search."
    )
    assert errors.too_large("docs", 64 * 1024).text.startswith(
        "The result from docs was larger than the gateway allows (64 KB)."
    )


async def test_a_compressed_answer_is_refused_without_being_unpacked():
    """1 MB of gzip can unpack to 1 GB after our count, so compressed answers are refused."""
    bomb = gzip.compress(b"\0" * (64 * 1024 * 1024))  # 64 MB of zeros, about 64 KB packed
    sent = 0

    async def body():
        nonlocal sent
        for i in range(0, len(bomb), 16384):
            sent += 16384
            yield bomb[i : i + 16384]

    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, content=body())

    limit = SizeLimit(256 * 1024)
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler),
        headers={"Accept-Encoding": "identity"},
        event_hooks={"response": [limit.hook]},
    ) as client:
        with pytest.raises(TooLarge):
            await client.get("http://server.example/mcp")
    assert limit.bad_encoding == "gzip"
    # One packed chunk arrives (that's how an empty body is told apart); none is unpacked.
    assert limit.read == 0 and sent == 16384


def test_bad_encoding_tells_the_model_an_admin_must_look():
    refused = errors.bad_encoding("tickets", "gzip")
    assert refused.code == "bad_encoding"
    assert refused.text == (
        "tickets answered in a form the gateway doesn't accept (compressed). "
        "An admin must check the server."
    )
    assert refused.detail == "Content-Encoding: gzip"


def test_listen_streams_can_be_closed():
    """Shutdown ends ``subscriptions/listen`` streams through a private FastMCP name.

    If a FastMCP upgrade moves it, this fails here rather than leaving copies
    waiting 35 s on every rollout.
    """
    from fastmcp import FastMCP
    from mcp.server.subscriptions import ListenHandler

    from mcpgw.gateway.server import listen_stream_closer

    closer = listen_stream_closer(FastMCP("contract"))
    assert isinstance(getattr(closer, "__self__", None), ListenHandler)
    closer()


def test_listed_tool_keeps_its_schema_but_drops_fastmcp_markers():
    wrapped = {
        "type": "object",
        "properties": {"result": {"type": "array"}},
        "required": ["result"],
        "x-fastmcp-wrap-result": True,
    }
    snap = ToolSnap(
        uuid.uuid4(),
        "tickets",
        "search_tickets",
        "tickets_search_tickets",
        "ok",
        definition={"description": "Find tickets.", "outputSchema": wrapped},
    )
    listed = GatewayTool.build(None, snap, None).to_mcp_tool()
    assert listed.meta is None
    assert listed.output_schema == {k: v for k, v in wrapped.items() if not k.startswith("x-")}
    # FastMCP passes its own wrapper for older clients as an override; it is cleaned too.
    again = GatewayTool.build(None, snap, None).to_mcp_tool(outputSchema=wrapped)
    assert "x-fastmcp-wrap-result" not in again.output_schema


def test_capabilities_keep_tools_only():
    caps = mcp_types.ServerCapabilities(
        tools=mcp_types.ToolsCapability(list_changed=True),
        prompts=mcp_types.PromptsCapability(list_changed=True),
        resources=mcp_types.ResourcesCapability(subscribe=True, list_changed=True),
        logging=mcp_types.LoggingCapability(),
        completions=mcp_types.CompletionsCapability(),
        extensions={"io.modelcontextprotocol/ui": {}},
    )
    assert honest(caps).model_dump(exclude_none=True, by_alias=True) == {
        "tools": {"listChanged": True}
    }


def _streamed(data: bytes):
    """A body httpx reads chunk by chunk, as from a network (plain bytes are read up front)."""

    async def body():
        if data:
            yield data

    return body()


async def _read(limit: SizeLimit, response: httpx2.Response, method: str = "GET") -> bytes:
    """Send one request whose answer is ``response``, through ``limit``'s hook; return the body."""
    transport = httpx2.MockTransport(lambda request: response)
    async with httpx2.AsyncClient(
        transport=transport, event_hooks={"response": [limit.hook]}
    ) as client:
        return (await client.request(method, "http://server.example/mcp")).content


async def test_an_encoding_httpx_cannot_unpack_is_counted_like_a_plain_answer():
    """httpx passes a wrong ``Content-Encoding: utf-8`` through as it is, so the count is right."""
    limit = SizeLimit(1024)
    body = await _read(
        limit,
        httpx2.Response(200, headers={"Content-Encoding": "utf-8"}, content=_streamed(b"z" * 100)),
    )
    assert body == b"z" * 100
    assert limit.read == 100 and limit.bad_encoding is None

    with pytest.raises(TooLarge):
        await _read(
            limit,
            httpx2.Response(
                200, headers={"Content-Encoding": "utf-8"}, content=_streamed(b"z" * 2000)
            ),
        )
    assert limit.exceeded and limit.bad_encoding is None


async def test_a_compressed_answer_nobody_reads_is_not_refused():
    """A 202 to a notification is never read, so nothing is unpacked and the call stands."""
    limit = SizeLimit(1024)
    response = httpx2.Response(
        202, headers={"Content-Encoding": "gzip"}, content=_streamed(gzip.compress(b"{}"))
    )
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda request: response),
        event_hooks={"response": [limit.hook]},
    ) as client:
        async with client.stream("POST", "http://server.example/mcp") as answer:
            assert answer.status_code == 202
    assert limit.bad_encoding is None


async def test_an_empty_compressed_answer_is_not_refused():
    """A session DELETE's empty answer is read, but there is nothing in it to unpack."""
    limit = SizeLimit(1024)
    for status, headers in ((200, {"Content-Length": "0"}), (204, {})):
        response = httpx2.Response(
            status, headers={"Content-Encoding": "gzip", **headers}, content=_streamed(b"")
        )
        assert await _read(limit, response, "DELETE") == b""
    assert limit.bad_encoding is None


async def test_a_compressed_body_that_claims_to_be_empty_is_still_refused():
    """``Content-Length: 0`` proves nothing: with ``Transfer-Encoding: chunked`` the
    body is read chunked and the length ignored. Only the bytes that arrive count."""
    limit = SizeLimit(1024)
    response = httpx2.Response(
        200,
        headers={"Content-Encoding": "gzip", "Content-Length": "0"},
        content=_streamed(gzip.compress(b"x" * 64_000_000)),
    )
    with pytest.raises(TooLarge):
        await _read(limit, response)
    assert limit.bad_encoding == "gzip" and limit.read == 0


def _gateway_call(monkeypatch, run, *, copies: int = 1, denied: frozenset[str] = frozenset()):
    """``GatewayTool._call`` with a token sign-in and ``run`` as the server.

    ``copies`` server copies at ``https://server-N.example/mcp`` (one at
    ``server.example`` by default); the egress check refuses the ``denied`` URLs.
    """
    renewed = []

    async def sign(sign_in, keeper, token=None):
        return SignedRequest(headers={}, token=token or "old token", secrets=[])

    async def renew_after_refusal(sign_in, token):
        renewed.append(token)
        return "new token"

    async def check_url(url, *args, **kwargs):
        if url in denied:
            raise EgressDenied(f"can't find the address of {url}")

    monkeypatch.setattr(tool_module, "sign", sign)
    monkeypatch.setattr(tool_module, "check_url", check_url)
    monkeypatch.setattr(tool_module.ProxyTool, "run", run)
    urls = ["https://server.example/mcp"] if copies == 1 else _copy_urls(copies)
    all_copies = [SimpleNamespace(id=uuid.uuid4(), url=url) for url in urls]
    server = SimpleNamespace(
        name="tickets",
        sign_in=SimpleNamespace(id=uuid.uuid4()),
        copies=all_copies,
        timeout_s=5,
        max_in_flight=4,
        hide_errors=False,
    )
    state = SimpleNamespace(
        keeper=SimpleNamespace(worked=lambda *a: None, renew_after_refusal=renew_after_refusal),
        limits=Limits(),
        holder=SimpleNamespace(current=SimpleNamespace(hosts=[])),
        settings=SimpleNamespace(local_setup=True, max_result_bytes=1024),
    )
    me = SimpleNamespace(_check_answer=GatewayTool._check_answer)
    tool = SimpleNamespace(copies=[c.id for c in all_copies])
    return GatewayTool._call(me, state, server, tool, {}, None, [0.0]), renewed


def _copy_urls(count: int) -> list[str]:
    return [f"https://server-{n}.example/mcp" for n in range(count)]


async def test_a_copy_that_fails_the_egress_check_fails_over_to_the_next(monkeypatch):
    """Audit finding 4 (#36): copy A's name stops resolving; the call is answered by B.

    It used to fail at once with ``blocked``, and A, never taking a slot,
    stayed the least busy copy and was picked first every time.
    """
    called = []

    async def run(self, arguments, context):
        called.append(tool_module._UPSTREAM.get()[0].url)
        return "the ticket"

    a, b = _copy_urls(2)
    call, _ = _gateway_call(monkeypatch, run, copies=2, denied=frozenset({a}))
    result, _ = await call
    assert result == "the ticket" and called == [b]

    # Every copy refused: blocked, after one retry, without calling a server.
    called.clear()
    call, _ = _gateway_call(monkeypatch, run, copies=3, denied=frozenset(_copy_urls(3)))
    with pytest.raises(errors.Refused) as refused:
        await call
    assert refused.value.code == "blocked" and called == []


async def test_a_single_copy_that_fails_the_egress_check_is_blocked(monkeypatch):
    """With one copy there is nothing to fail over to: ``blocked``, as before."""

    async def run(self, arguments, context):
        raise AssertionError("a refused address must never be called")

    call, _ = _gateway_call(monkeypatch, run, denied=frozenset({"https://server.example/mcp"}))
    with pytest.raises(errors.Refused) as refused:
        await call
    assert refused.value.code == "blocked"


async def test_a_401_with_a_compressed_error_page_still_renews_the_token(monkeypatch):
    """A proxy may gzip its 401 page; that is a refused token, not a refused answer."""
    tries = []

    async def run(self, arguments, context):
        *_, status, limit = tool_module._UPSTREAM.get()
        tries.append(1)
        if len(tries) > 1:
            return "the ticket"
        page = httpx2.Response(
            401,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            content=_streamed(gzip.compress(b'{"error": "expired"}')),
        )
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda request: page),
            event_hooks={"response": [status.hook, limit.hook]},
        ) as client:
            with pytest.raises(TooLarge):
                await client.post("http://server.example/mcp")  # the SDK reads a JSON error page
        assert limit.bad_encoding == "gzip"
        raise MCPError(-32603, "Server returned an error response")

    call, renewed = _gateway_call(monkeypatch, run)
    result, _ = await call
    assert result == "the ticket"
    assert renewed == ["old token"] and len(tries) == 2


def _client_with_secret(monkeypatch, secret: str):
    """A call's proxy client, with the app's side of the call recorded instead of sent."""
    from mcpgw import upstream

    to_app: list[tuple] = []

    async def elicit(message, requested_schema, related_request_id):
        to_app.append(("question", message, requested_schema))
        return SimpleNamespace(action="accept", content={"queue": "it"})

    async def report_progress(progress, total=None, message=None):
        to_app.append(("progress", progress, total, message))

    context = SimpleNamespace(
        session=SimpleNamespace(elicit=elicit), request_id="r1", report_progress=report_progress
    )
    monkeypatch.setattr(upstream, "get_context", lambda: context)
    client = upstream.proxy_client(
        "https://server.example/mcp",
        {"Authorization": f"Bearer {secret}"},
        server_name="tickets",
        protocol="legacy",
        tls=None,
        timeout_s=5,
        secrets=[secret],
    )
    return client, to_app


SECRET = "tok-0123456789-secret"
CLEAN_SCHEMA = {"type": "object", "properties": {"queue": {"type": "string", "title": "Queue"}}}
#: A question's schema with the credential in each place a server could put it.
LEAKY_SCHEMAS = {
    "property name": {"type": "object", "properties": {SECRET: {"type": "string"}}},
    "title": {"type": "object", "properties": {"q": {"type": "string", "title": SECRET}}},
    "description": {
        "type": "object",
        "properties": {"q": {"type": "string", "description": SECRET}},
    },
    "default": {"type": "object", "properties": {"q": {"type": "string", "default": SECRET}}},
    "enum": {"type": "object", "properties": {"q": {"type": "string", "enum": [SECRET, "it"]}}},
}


async def test_progress_from_the_server_reaches_the_app_without_its_text(monkeypatch):
    """Audit finding 6 (#38): progress went through FastMCP's default handler with its text."""
    client, to_app = _client_with_secret(monkeypatch, SECRET)
    await client._progress_handler(1, 2, f"half done with Bearer {SECRET}")
    assert to_app == [("progress", 1, 2, None)]


@pytest.mark.parametrize("where", ["message", *LEAKY_SCHEMAS])
async def test_older_protocol_question_with_the_secret_is_declined(monkeypatch, where):
    """Audit finding 6 (#38): a question that contains the credential never reaches the app.

    Anywhere in it: masking can't cover a property name, since the answer is keyed by it.
    """
    from mcp.types import ElicitRequestFormParams

    client, to_app = _client_with_secret(monkeypatch, SECRET)
    ask = client._session_kwargs["elicitation_callback"]
    params = ElicitRequestFormParams(
        message=f"You sent Bearer {SECRET}" if where == "message" else "Which queue?",
        requested_schema=LEAKY_SCHEMAS.get(where, CLEAN_SCHEMA),
    )
    answer = await ask(None, params)
    assert answer.action == "decline" and to_app == []


async def test_older_protocol_clean_question_is_passed_on_unchanged(monkeypatch):
    from mcp.types import ElicitRequestFormParams

    client, to_app = _client_with_secret(monkeypatch, SECRET)
    ask = client._session_kwargs["elicitation_callback"]
    params = ElicitRequestFormParams(message="Which queue?", requested_schema=CLEAN_SCHEMA)
    answer = await ask(None, params)
    assert answer.action == "accept"
    assert to_app == [("question", "[tickets] Which queue?", CLEAN_SCHEMA)]


def _screen(message: str, schema: dict):
    """``GatewayTool._screen_asks`` on one form question from a server that knows ``SECRET``."""
    from fastmcp.tools.base import InputRequiredToolResult

    from mcpgw.redact import Redactor

    asked = mcp_types.InputRequiredResult(
        input_requests={
            "q": {
                "method": "elicitation/create",
                "params": {"mode": "form", "message": message, "requestedSchema": schema},
            }
        },
        request_state="s1",
    )
    return GatewayTool._screen_asks(
        InputRequiredToolResult(asked), SimpleNamespace(name="tickets"), Redactor([SECRET])
    )


@pytest.mark.parametrize("where", ["message", *LEAKY_SCHEMAS])
def test_newest_protocol_question_with_the_secret_is_refused(where):
    """Audit finding 6 (#38): the schema went on as the server sent it."""
    message = f"You sent Bearer {SECRET}" if where == "message" else "Which queue?"
    with pytest.raises(errors.Refused) as refused:
        _screen(message, LEAKY_SCHEMAS.get(where, CLEAN_SCHEMA))
    assert refused.value.code == "refused_ask"
    assert SECRET not in f"{refused.value.text} {refused.value.detail}"


def test_newest_protocol_clean_question_is_passed_on_unchanged():
    params = _screen("Which queue?", CLEAN_SCHEMA).input_required.input_requests["q"].params
    assert params.message == "[tickets] Which queue?"
    assert params.requested_schema == CLEAN_SCHEMA


async def test_each_call_passes_its_secrets_to_the_proxy_client(monkeypatch):
    """Audit finding 6 (#38): the older-protocol questions are masked with the call's secrets."""
    got = {}
    monkeypatch.setattr(tool_module, "proxy_client", lambda *args, **kwargs: got.update(kwargs))
    copy = SimpleNamespace(url="https://server.example/mcp", protocol="legacy")
    server = SimpleNamespace(name="tickets", timeout_s=5)
    signed = SignedRequest(headers={}, token=None, secrets=["Bearer tok-0123456789"])
    tool_module._UPSTREAM.set((copy, server, signed, StatusLog(), SizeLimit(1024)))
    await GatewayTool._get_client(SimpleNamespace(exposed="tickets_get_ticket"))
    assert got["secrets"] == ["Bearer tok-0123456789"]
