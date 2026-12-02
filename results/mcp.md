# MCP tool check

A real MCP client (python `mcp` SDK, stdio) spawns `python -m fxhub.mcp_server`, which calls the API with a key entitled to ECB only.

| tool | arguments | result |
|---|---|---|
| list_tools | `{}` | `["convert", "get_rate", "provider_status"]` |
| convert | `{"amount": "1250.50", "from_currency": "GBP", "to_currency": "JPY", "date": "2026-11-27"}` | `{"id": 1, "provider": "ecb", "from": "GBP", "to": "JPY", "amount": "1250.50", "result": "261784", "rate_date": "2026-11-27", "rate": "209.343264993293734", "via": "EUR", "rounding": "HALF_UP", "as_of": "2026-12-02T08:04:00.864004Z", "created_at": "2026-12-02T08:04:51.949314Z"}` |
| get_rate | `{"from_currency": "usd", "to_currency": "chf", "date": "2026-11-27"}` | `{"provider": "ecb", "from": "USD", "to": "CHF", "requested_date": "2026-11-27", "rate_date": "2026-11-27", "rate": "0.835721456603084786", "via": "EUR", "legs": [{"currency": "USD", "rate": "1.0957", "recorded_at": "2026-12-02T08:04:00.864004Z"}, {"currency": "CHF", "rate": "0.9157", "recorded_at": ` |
| provider_status | `{}` | `{"id": "ecb", "base": "EUR", "last_success_at": "2026-12-02T08:04:00.859509Z", "consecutive_failures": 0, "stale": false}` |
| convert | `{"amount": "10", "from_currency": "GBP", "to_currency": "USD", "provider": "fawaz"}` | `{"error": "no fawaz rates within 7 days before 2026-12-02", "status": 404}` |
| convert | `{"amount": "10.555", "from_currency": "GBP", "to_currency": "USD"}` | `{"error": "GBP has 2 minor units; amount 10.555 has more decimals", "status": 400}` |
