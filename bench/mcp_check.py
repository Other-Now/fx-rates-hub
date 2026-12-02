"""End-to-end check of the MCP server: a real MCP client spawns `python -m fxhub.mcp_server` over stdio,
lists its tools and calls them against a running API, as a tenant entitled to ECB only.

    python bench/mcp_check.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from common import ROOT, Api, fresh_db, write
from fxhub import db, providers, store  # noqa: E402


async def session_calls(base: str, key: str) -> list[tuple[str, dict, object]]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable, args=["-m", "fxhub.mcp_server"],
                                   env={**os.environ, "FXHUB_API": base, "FXHUB_API_KEY": key,
                                        "PYTHONPATH": str(ROOT / "ingest")})
    out = []
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = await s.list_tools()
        out.append(("list_tools", {}, sorted(t.name for t in tools.tools)))
        for name, args in [("convert", {"amount": "1250.50", "from_currency": "GBP", "to_currency": "JPY", "date": "2026-11-27"}),
                           ("get_rate", {"from_currency": "usd", "to_currency": "chf", "date": "2026-11-27"}),
                           ("provider_status", {}),
                           ("convert", {"amount": "10", "from_currency": "GBP", "to_currency": "USD", "provider": "fawaz"}),
                           ("convert", {"amount": "10.555", "from_currency": "GBP", "to_currency": "USD"})]:
            res = await s.call_tool(name, args)
            text = res.content[0].text if res.content else ""
            try:
                val = json.loads(text)
            except ValueError:
                val = text
            out.append((name, args, val))
    return out


def main():
    import logging
    logging.disable(logging.CRITICAL)
    conn = fresh_db("fxhub_mcp")
    store.ingest(conn, providers.PROVIDERS["ecb"], (ROOT / "fixtures/ecb-hist.xml").read_bytes(), accept_moves=True)
    _, key = db.add_tenant(conn, "agent", ["ecb"], sorted(db.SCOPES))
    with Api("fxhub_mcp", 8209) as api:
        calls = asyncio.run(session_calls(api.base, key))
    lines = ["# MCP tool check", "",
             "A real MCP client (python `mcp` SDK, stdio) spawns `python -m fxhub.mcp_server`, which calls the API with a "
             "key entitled to ECB only.", "", "| tool | arguments | result |", "|---|---|---|"]
    for name, args, val in calls:
        lines.append(f"| {name} | `{json.dumps(args)}` | `{json.dumps(val)[:300]}` |")
    write("mcp.md", "\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
