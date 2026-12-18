"""Demo traffic: the demo apps keep calling the gateway, so the charts have a shape.

Started by ``make demo`` as the ``demo-traffic`` service (compose profile
``demo``) after ``scripts/seed_demo.py`` created the apps. Every call is a real
call through ``/mcp`` with a real app key; some are refused on purpose. The
rate rises and falls over about ten minutes. Never part of a real installation.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import time
from pathlib import Path

from fastmcp import Client
from fastmcp.exceptions import ToolError

GATEWAY = os.environ.get("DEMO_GATEWAY", "http://gateway:8080/mcp")
KEYS = Path(os.environ.get("DEMO_KEYS", "/demo/demo-keys.json"))
CALLS = {
    "support-assistant": [
        ("tickets_search_tickets", {"text": "vpn"}),
        ("tickets_search_tickets", {"text": "printer"}),
        ("tickets_get_ticket", {"number": 1}),
        ("tickets_get_ticket", {"number": 2}),
        ("tickets_get_ticket", {"number": 3}),
        ("docs_get_page", {"name": "vpn"}),
        ("docs_search_docs", {"text": "laptop"}),
        ("tickets_delete_ticket", {"number": 2}),  # not allowed: refused
    ],
    "docs-bot": [
        ("docs_get_page", {"name": "printers"}),
        ("docs_get_page", {"name": "laptops"}),
        ("docs_search_docs", {"text": "floor"}),
        ("tickets_get_ticket", {"number": 1}),  # not allowed: refused
    ],
}


def calls_per_second(started: float) -> float:
    """Between about 0.3 and 2.3 calls a second, in a slow wave with some noise."""
    t = time.monotonic() - started
    wave = 1.3 + math.sin(t / 95) + 0.4 * math.sin(t / 23)
    return max(0.3, wave + random.uniform(-0.2, 0.2))


async def run_app(app: str, key: str, started: float, share: float) -> None:
    """One app's calls, reconnecting after any error (for example a gateway restart)."""
    while True:
        try:
            async with Client(GATEWAY, auth=key) as client:
                while True:
                    tool, args = random.choice(CALLS[app])
                    try:
                        await client.call_tool(tool, args)
                    except ToolError:
                        pass  # refused on purpose, or the server is down: both show in Activity
                    await asyncio.sleep(1 / (calls_per_second(started) * share))
        except Exception as error:
            print(f"{app}: {type(error).__name__}, reconnecting in 5 s", flush=True)
            await asyncio.sleep(5)


async def main() -> None:
    """Wait for the keys the seed script writes, then call forever."""
    while not await asyncio.to_thread(KEYS.exists):
        print(f"waiting for {KEYS} (run scripts/seed_demo.py)", flush=True)
        await asyncio.sleep(5)
    keys = json.loads(await asyncio.to_thread(KEYS.read_text))
    started = time.monotonic()
    shares = {"support-assistant": 0.7, "docs-bot": 0.3}
    apps = [a for a in shares if a in keys]
    print(f"calling as {', '.join(apps)}", flush=True)
    await asyncio.gather(*(run_app(a, keys[a], started, shares[a]) for a in apps))


if __name__ == "__main__":
    asyncio.run(main())
