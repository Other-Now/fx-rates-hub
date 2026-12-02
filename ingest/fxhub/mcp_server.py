"""MCP server exposing the FX API as tools for an AI agent (stdio transport).

    FXHUB_API=http://localhost:8080 FXHUB_API_KEY=fxh_... python -m fxhub.mcp_server

It is a thin client of the public /v1 API with the caller's API key, so the agent gets exactly that
tenant's entitlements and scopes; no database access, no second authorization path.
"""
from __future__ import annotations

import os

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fx-rates-hub")


def _client() -> httpx.Client:
    return httpx.Client(base_url=os.environ.get("FXHUB_API", "http://localhost:8080"), timeout=30,
                        headers={"X-API-Key": os.environ["FXHUB_API_KEY"]})


def _call(method: str, path: str, **kw) -> dict:
    with _client() as c:
        r = c.request(method, path, **kw)
    body = r.json()
    if r.status_code >= 400:
        # Problem details come back as data the model can read, not as a crash.
        return {"error": body.get("detail", r.text), "status": r.status_code}
    return body


@mcp.tool()
def convert(amount: str, from_currency: str, to_currency: str, date: str | None = None,
            provider: str = "ecb", as_of: str | None = None) -> dict:
    """Convert an amount between two ISO 4217 currencies using official reference rates.

    amount: decimal string, e.g. "1250.50" (at most the source currency's minor units).
    date: business date YYYY-MM-DD (default today); the latest fix on or before it is used.
    provider: "ecb" (European Central Bank), "fawaz" or "erapi", if the API key is entitled to it.
    as_of: ISO timestamp to answer as the data was known then (for audits / restatements).
    Returns the exact result rounded to the target currency's minor units, the rate date and cross rate.
    """
    body = {"from": from_currency.upper(), "to": to_currency.upper(), "amount": amount, "provider": provider}
    if date:
        body["date"] = date
    if as_of:
        body["as_of"] = as_of
    return _call("POST", "/v1/conversions", json=body)


@mcp.tool()
def get_rate(from_currency: str, to_currency: str, date: str | None = None, provider: str = "ecb",
             as_of: str | None = None) -> dict:
    """Exchange rate for one currency pair on a date (crossing through the provider's base currency).
    The rate is informational (18 significant digits); use `convert` for money amounts."""
    params = {"provider": provider}
    if date:
        params["date"] = date
    if as_of:
        params["as_of"] = as_of
    return _call("GET", f"/v1/rates/{from_currency.upper()}/{to_currency.upper()}", params=params)


@mcp.tool()
def provider_status() -> list | dict:
    """Which rate providers this key may use, when each last delivered data, and whether it is stale."""
    return _call("GET", "/v1/providers")


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
