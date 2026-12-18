"""Measure tool calls through one gateway copy: latency percentiles and calls per second.

Why this exists: before changing how the gateway connects to servers, we need
a number to beat. This starts the same pieces the tests use (a throwaway
Postgres container, the sample servers, one gateway copy), adds the tickets
sample, then sends ``--calls`` calls to ``tickets_get_ticket`` from
``--concurrency`` apps at once and prints p50, p95 and calls per second.

Run it with ``uv run python scripts/bench_calls.py``. To measure other code
for the gateway, put its ``src`` folder first: ``PYTHONPATH=/path/to/src``.

``--tls`` starts a second tickets sample behind HTTPS, with a certificate
authority made for the run, and measures that one instead: TLS is what a real
deployment pays on every new connection.

``--delay-ms`` puts a relay in front of the server that holds every packet
for that long in each direction, like a network between gateway and server.
On one computer the round trip is close to zero, which hides what a new
connection costs.

Keep in mind that the tickets sample asks the token service about the token on
every HTTP request it gets, so each request to it costs a second local HTTP
call that no gateway change can remove.
"""

from __future__ import annotations

import argparse
import asyncio
import ssl
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx2
from fastmcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.helpers import Postgres, Proc, Samples, Stack, free_port, tickets_body


def _relay(target_port: int, delay_s: float) -> int:
    """Start a TCP relay to ``target_port`` that delays each direction; return its port."""
    port = free_port()

    async def pump(reader, writer):
        try:
            while data := await reader.read(65536):
                await asyncio.sleep(delay_s)
                writer.write(data)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def handle(reader, writer):
        await asyncio.sleep(2 * delay_s)  # the TCP handshake's round trip
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", target_port)
        await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))

    async def serve():
        server = await asyncio.start_server(handle, "127.0.0.1", port)
        await server.serve_forever()

    threading.Thread(target=asyncio.run, args=(serve(),), daemon=True).start()
    time.sleep(0.2)
    return port


def _certificate(folder: Path) -> tuple[Path, Path, str]:
    """A self-signed certificate for 127.0.0.1 and localhost: (cert file, key file, PEM)."""
    import datetime as dt
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bench")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    cert_file, key_file = folder / "cert.pem", folder / "key.pem"
    cert_file.write_text(pem)
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file, pem


def _tls_tickets(samples: Samples, logs: Path) -> tuple[Proc, dict]:
    """Start a tickets sample behind HTTPS and return it with its POST /api/servers body."""
    cert_file, key_file, pem = _certificate(logs)
    port = free_port()
    proc = Proc(
        "tickets-tls",
        [sys.executable, "samples/tickets.py"],
        {
            "SAMPLE_CLIENT_ID": "support-platform",
            "SAMPLE_TOKENS_URL": samples.tokens,
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "SAMPLE_TLS_CERT": str(cert_file),
            "SAMPLE_TLS_KEY": str(key_file),
        },
        logs / "tickets-tls.log",
    ).start()
    trust = ssl.create_default_context(cafile=str(cert_file))
    deadline = time.monotonic() + 30
    while True:
        try:
            httpx2.get(f"https://127.0.0.1:{port}/mcp", verify=trust, timeout=1)
            break
        except httpx2.HTTPError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)
    body = tickets_body(samples)
    body["url"] = f"https://127.0.0.1:{port}/mcp"
    body["sign_in"]["settings"]["ca_pem"] = pem
    return proc, body


async def _app(url: str, key: str, calls: int, latencies: list[float]) -> None:
    """One app: a single MCP connection to the gateway, calls one after another."""
    async with Client(url, auth=key) as client:
        for i in range(calls):
            started = time.perf_counter()
            result = await client.call_tool("tickets_get_ticket", {"number": 1 + i % 3})
            latencies.append((time.perf_counter() - started) * 1000)
            assert not result.is_error, result


async def measure(url: str, key: str, calls: int, concurrency: int, warmup: int) -> dict:
    """Send the calls and return the numbers."""
    await _app(url, key, warmup, [])
    latencies: list[float] = []
    per_app = [calls // concurrency + (i < calls % concurrency) for i in range(concurrency)]
    started = time.perf_counter()
    await asyncio.gather(*(_app(url, key, n, latencies) for n in per_app))
    elapsed = time.perf_counter() - started
    cuts = statistics.quantiles(latencies, n=100)
    return {
        "calls": len(latencies),
        "concurrency": concurrency,
        "p50_ms": round(cuts[49], 1),
        "p95_ms": round(cuts[94], 1),
        "max_ms": round(max(latencies), 1),
        "calls_per_s": round(len(latencies) / elapsed, 1),
    }


def main() -> None:
    """Start everything, measure, print, clean up."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--calls", type=int, default=500)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=1, help="measure this many times")
    parser.add_argument("--tls", action="store_true", help="call a tickets sample over HTTPS")
    parser.add_argument("--delay-ms", type=float, default=0, help="one-way network delay")
    args = parser.parse_args()

    logs = Path(tempfile.mkdtemp(prefix="mcpgw-bench-"))
    pg = Postgres()
    samples = stack = tls = None
    try:
        samples = Samples(logs / "samples").start()
        stack = Stack(pg, logs / "gateway").start(copies=1)
        body = tickets_body(samples)
        if args.tls:
            tls, body = _tls_tickets(samples, logs)
        if args.delay_ms:
            target = int(body["url"].rsplit(":", 1)[1].split("/")[0])
            relay = _relay(target, args.delay_ms / 1000)
            body["url"] = body["url"].replace(f":{target}/", f":{relay}/")
        stack.add_server(body)
        key = stack.add_app(
            "bench",
            [{"server": "tickets", "tools": "all-approved"}],
            calls_per_minute=100_000,
        )
        for _ in range(args.rounds):
            numbers = asyncio.run(
                measure(stack.mcp(0), key, args.calls, args.concurrency, args.warmup)
            )
            print(numbers, flush=True)
    finally:
        if stack:
            stack.stop()
        if tls:
            tls.stop()
        if samples:
            samples.stop()
        pg.close()


if __name__ == "__main__":
    main()
