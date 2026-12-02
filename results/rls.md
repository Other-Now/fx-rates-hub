# Row-level security cost

Listing query (1000 rows, random start date, as of now) on fxhub_lat, 195 measured reps per variant, interleaved; Postgres EXPLAIN ANALYZE execution time in ms (no network, no JVM).

| variant | p50 | p95 | p99 | plan nodes |
|---|---|---|---|---|
| owner (no RLS) | 1.31 | 2.40 | 3.11 | Limit > Result > Unique > Index Only Scan |
| fxhub_api, any(array(...)) policy (shipped) | 1.42 | 2.06 | 3.06 | Limit > Bitmap Heap Scan (InitPlan 1 (returns $0)) > Bitmap Index Scan > Result > Unique > Index Only Scan |
| fxhub_api, exists(...) policy | 1.68 | 2.30 | 2.72 | Limit > Result > Unique > Index Only Scan > Bitmap Heap Scan (SubPlan 2) > Bitmap Index Scan |
