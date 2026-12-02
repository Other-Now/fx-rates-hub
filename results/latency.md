# Paginated response latency

191098 rate rows. Full walk of `GET /v1/rates` (no filters) page by page, one client, keep-alive. Latency = request sent -> full body received, client-side, in ms. Local Windows laptop (Postgres 16 + JVM + client on the same machine); compare rows, not absolute values.

| pagination | page size | pages | rows | p50 | p95 | p99 | max | last page |
|---|---|---|---|---|---|---|---|---|
| keyset cursor, RLS on | 100 | 1911 | 191098 | 5.5 | 9.5 | 14.4 | 34.2 | 4.9 |
| keyset cursor, RLS on | 1000 | 192 | 191098 | 9.3 | 17.1 | 24.0 | 35.2 | 3.1 |
| keyset cursor, RLS on | 5000 | 39 | 191098 | 31.8 | 42.0 | 44.1 | 45.4 | 10.2 |
| offset, RLS on (control) | 1000 | 192 | 191098 | 48.2 | 105.9 | 133.6 | 144.0 | 79.8 |
| offset, RLS on (control) | 5000 | 39 | 191098 | 73.2 | 107.9 | 145.1 | 158.3 | 96.5 |
| keyset cursor, RLS bypassed (owner role) | 1000 | 192 | 191098 | 18.0 | 27.0 | 36.2 | 40.1 | 10.8 |
| keyset cursor, RLS bypassed (owner role) | 5000 | 39 | 191098 | 46.5 | 67.9 | 79.1 | 82.1 | 19.1 |

Concurrent: 8 threads, random 1000-row pages for 60 s: 15068 requests (251 req/s, 251,042 rows/s); p50 28.0 ms, p95 55.6 ms, p99 **85.0 ms**, max 325.4 ms.
