# Paginated response latency

191098 rate rows. Full walk of `GET /v1/rates` (no filters) page by page, one client, keep-alive. Latency = request sent -> full body received, client-side, in ms. Local Windows laptop (Postgres 16 + JVM + client on the same machine); compare rows, not absolute values.

| pagination | page size | pages | rows | p50 | p95 | p99 | max | last page |
|---|---|---|---|---|---|---|---|---|
| keyset cursor, RLS on | 100 | 1911 | 191098 | 7.9 | 25.5 | 42.6 | 135.3 | 4.2 |
| keyset cursor, RLS on | 1000 | 192 | 191098 | 12.3 | 20.7 | 25.6 | 89.5 | 6.1 |
| keyset cursor, RLS on | 5000 | 39 | 191098 | 35.0 | 58.1 | 59.1 | 59.6 | 13.8 |
| offset, RLS on (control) | 1000 | 192 | 191098 | 67.4 | 216.2 | 265.6 | 290.4 | 211.8 |
| offset, RLS on (control) | 5000 | 39 | 191098 | 110.3 | 176.9 | 250.0 | 254.4 | 106.2 |

Concurrent: 8 threads, random 1000-row pages for 60 s: 19881 requests (331 req/s, 331,290 rows/s); p50 21.5 ms, p95 37.8 ms, p99 **58.2 ms**, max 565.3 ms.
