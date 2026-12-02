# Study notes

About a day for the code, half a day for the numbers and the hard questions.

| # | File | Be able to explain |
|---|---|---|
| 1 | `db/migrations/V1__init.sql` | bitemporal `fx_rate` (rate_date vs recorded_at), append-only trigger, the RLS policies, `current_tenant()` failing closed |
| 2 | `db/migrations/V2__publication_watermark.sql` | why as-of reads were not repeatable and how the watermark fixes it |
| 3 | `ingest/fxhub/providers.py` | strict parsing: Decimal never float, duplicate JSON keys, NaN, non-ISO codes dropped and counted |
| 4 | `ingest/fxhub/validate.py` | core-currency coverage, date bounds, the day-over-day move check and where its thresholds came from |
| 5 | `ingest/fxhub/store.py` | one transaction per payload, global advisory lock, insert-only-if-changed, quarantine on reject |
| 6 | `ingest/fxhub/recon.py` | normalising a USD-based source to EUR, alert vs reject |
| 7 | `api/.../tenancy/TenantDb.java` | SET LOCAL inside one transaction vs the pooled-connection leak |
| 8 | `api/.../rates/RateRepository.java` | DISTINCT ON + keyset, `legs()` and the 7-day lookback |
| 9 | `api/.../conversions/CurrencyMath.java` | exact multiply, one rounding at the target scale |
| 10 | `api/.../web/CursorCodec.java` | what the HMAC covers and why the cursor carries as_of |
| 11 | `deploy/prometheus/rules.yml` | the SLO, burn rates 14.4x / 6x, why two windows |

## The data model (say it without notes)

`fx_rate(provider, base, quote, rate_date, recorded_at, rate)`, primary key on all but `rate`.
- **rate_date** = the business day the rate is for (valid time). **recorded_at** = when we learned it (transaction time).
- A restatement is a *new row* with a later recorded_at. Nothing is updated or deleted; a trigger raises on
  UPDATE/DELETE/TRUNCATE, so even the owner role cannot overwrite history by accident.
- "What was the EUR/USD rate for 2026-11-27, as we knew it at 10:00 yesterday?" =
  newest row for that (provider, quote, rate_date) with recorded_at <= that instant (`DISTINCT ON ... ORDER BY recorded_at desc`).
- Re-ingesting the same payload adds nothing: a row is only inserted when the value differs from the current
  version (`is distinct from`; numeric equality, so `1.10` = `1.1`).
- `rate` is unconstrained `numeric`: the source's digits exactly. The API returns rates and amounts as strings,
  because a JSON number is a double in most clients.

## Ingest: rejecting loudly

Pipeline per payload: fetch -> parse (structure) -> validate (meaning) -> one transaction (lock, compare, insert,
advance watermark) -> reconcile.
- All-or-nothing: one bad cell rejects the whole payload. A half-understood payload can never land partially.
- Rejected payloads are stored verbatim (`rejected_payload`) with reasons, the provider is marked failing, a metric
  increments, an alert fires. `fxhub release <id>` re-ingests one after a human has looked (skips only the move check).
- Parser traps that were real: `json.loads` keeps the *last* duplicate key silently (now rejected); Python's JSON
  accepts `NaN` (now rejected); an er-api timestamp in milliseconds *crashed* `fromtimestamp()` instead of
  rejecting (found by the mutation harness; fixed with a range check first).
- The move check (|ln(today/yesterday)|, majors 10%, others 35%) was tuned on 16 years of ECB data: a flat 10%
  rule would reject 10 genuine fixing days, the chosen rule rejects one: CHF on 2015-01-15 (the SNB removed the
  EUR/CHF floor). Across the full 1999 history it also flags ISK 2008-11-06. Both are real; quarantine + release is
  the intended handling.
- Limit: the move check needs a previous value. The first-ever payload of a provider is only checked structurally
  (an inverted or x100 first payload would be caught by reconciliation, as an alert, not a rejection).

## As-of repeatability (the subtle one)

- First version: recorded_at = the ingest transaction's `now()`, which is the transaction *start*. Rows become
  visible at *commit*. A reader that asked "as of now" during an in-flight ingest got an answer without the new
  rows; asked again later *with the same as_of*, it got them, because their recorded_at is earlier than that as_of.
  Same question, two answers.
- Fix: all ingests take one advisory lock, stamp rows with `clock_timestamp()` taken *after* the lock, and advance
  `publication.watermark` in the same transaction. Readers clamp as_of to the committed watermark. Any in-flight
  ingest will be stamped later than the watermark, so an answer at as_of <= watermark can never change.
- Measured with a test hook that holds an ingest's commit open for 1 s: control (now()) gave a different second
  answer in 10/10 trials, the watermark version 0/10.
- The cost: ingests are serialized (fine: a few per hour) and a reader may see data a few ms "late".

## Tenancy

- Entitlement = which providers' data a tenant has licensed. Enforced by Postgres row-level security on
  `fx_rate`, `provider_status`, `conversion`, `entitlement`, `tenant`. The API connects as `fxhub_api`, which is not
  the owner, so policies apply. The policy reads `current_tenant()` = `current_setting('app.tenant_id', true)`; unset
  means NULL means no rows (fail closed).
- **The bug I built a control for:** set the tenant with a session-level `set_config(..., false)` and run the query
  as a separate statement without a transaction. With a connection pool, the second statement may get a different
  connection, one whose session setting belongs to whoever used it last. 20k concurrent requests: 4,584 leaked
  rows (6,884 in another run), including 19 conversions *written* under another tenant (the column default and the RLS WITH CHECK both read
  the wrong session value, so both agree). The real code: one transaction, `set_config(..., true)` (transaction-local),
  every query inside it. 0 leaks.
- Not-entitled looks exactly like not-found (404 / empty list), so the API does not leak which data exists.
- Cursors are HMAC'd with the tenant id and the query's filter hash: another tenant's cursor, an edited cursor,
  or a cursor reused with different filters is a 400.
- API keys: only sha256 stored; looked up per request with a 30 s cache (positive and negative), so revocation
  takes up to 30 s. Scopes: `rates:read`, `conversions:write`, `conversions:read`; a /v1 handler without a declared
  scope is denied (fail closed).

## Decimal arithmetic

- Every provider quotes "units of X per 1 unit of my base" (EUR for ECB/fawaz, USD for er-api). Any pair crosses
  through the base: `amount * q(to) / q(from)`.
- Multiply is exact in BigDecimal. `divide(divisor, scale, mode)` returns the quotient *correctly rounded* at the
  target scale, so there is exactly one rounding, at the end, to the target's ISO 4217 minor units (JPY 0, BHD 3).
  Default HALF_UP (EU 1103/97 style), HALF_EVEN on request.
- Measured: 0 of 20,000 differ from an exact rational reference. float64: 75 wrong, worst 95 minor units (large
  amounts exceed 2^53). Rounding the cross rate to 6 dp first: 10,562 wrong.
- The cross rate in responses is informational (18 significant digits) and never used for money.
- ISO table: one JSON generated from the SIX list, used by both languages. `java.util.Currency` in JDK 21.0.12 agrees
  on all but UYW (unknown to the JDK).

## Pagination

- Keyset on the index order `(rate_date, provider, quote)`: page N costs the same as page 1. Offset reads and throws
  away N*limit rows. Measured full walk of 191k rows: keyset p99 26 ms at 1000 rows; offset p99 266 ms and growing
  with depth.
- The cursor also pins the first page's as_of: a client paging while restatements land sees one consistent snapshot.
  Measured: 0 rows inconsistent with the snapshot across 20 walks during 510 restating ingests; the offset+now walk: 475.
- Each page is one REPEATABLE READ, read-only transaction (tenant set + watermark read + query see one snapshot).

## Observability

- Traces: Spring Boot Micrometer Tracing -> OpenTelemetry bridge -> OTLP to Jaeger; JDBC spans from
  datasource-micrometer. Ingester: OpenTelemetry SDK spans per run (fetch, parse, validate, store, reconcile).
- Logs: JSON on both sides (ECS in the API) with `traceId`/`spanId` and `tenant` from the MDC.
- Metrics: API `http_server_requests` histogram with SLO buckets (50/100/300 ms/1 s); ingester exports runs,
  rejections, last-success time, stale flag, reconciliation gaps.
- **The SLO:** 99.5% of /v1 requests over 30 days succeed (non-5xx) within 300 ms. Budget 0.5%. Page when the 1 h and
  5 m windows both burn > 14.4x (2% of the monthly budget in an hour); ticket at 6x over 6 h and 30 m. The long window
  proves it matters, the short one makes the alert clear quickly after recovery. promtool unit tests cover fast burn,
  slow burn, inside-SLO, non-/v1 traffic ignored, stale source, ingester down, rejected payload.
- Stale: "no payload *accepted* within provider.stale_after (30 h for daily sources)". A source that answers with
  garbage is as stale as one that is down.

## Numbers to know (local laptop unless marked CI)

- Mutations: 53/53 harmful rejected, 12/12 harmless accepted, 0 bad rows; naive loader 675 wrong values.
- Tenancy: 0 leaks over 20k requests / 829k rows; control 4,584-6,884 (varies run to run).
- As-of: 3,000 point queries + 500 conversions, 0 wrong; repeatability control 10/10 vs 0/10.
- Precision: 0 / 20,000; float64 75; 6-dp cross 10,562.
- Pagination (191k rows): keyset 1000-row p99 26 ms vs offset 266 ms; 8 threads p99 58 ms at 331 req/s.
- RLS cost inside Postgres: +0.06 ms p50 per 1000-row page (any(array)), +0.12 ms with the EXISTS form (earlier run: +0.1 / +0.4). Small either way.
- Reconciliation: ECB vs fawaz median 13.7 bps same-day; 18 breaches in 50 days, worst BRL 1,066 bps on a 10% day.

## Likely hard questions

- **"Why not just upsert the latest rate?"** Then a restatement destroys what you told a client yesterday; you cannot
  reproduce an invoice or audit a conversion. Append-only + as_of makes every past answer reproducible.
- **"Why reject the whole payload for one bad value?"** A structural change rarely hits one cell; partial loads are
  how bad data gets in quietly. Rejection is loud (metric, alert, quarantined payload) and stale-flagging tells
  clients the data is old rather than wrong.
- **"Why RLS instead of WHERE tenant_id = ? in the code?"** Defence in depth: one forgotten WHERE in one query is a
  leak; with RLS the database refuses. And entitlements are enforced for every query, including future ones.
  The cost is real but small here (measured) and the pooled-connection pitfall must be handled (measured).
- **"Is SET LOCAL enough with PgBouncer?"** In transaction pooling mode yes, because the setting dies with the
  transaction; session-level SET would be wrong there for the same reason as with Hikari.
- **"Why is the cross rate a string with 18 digits but not used?"** Because rounding a rate then multiplying is the
  6-dp control: 10,562 wrong results out of 20,000.
- **"What if the clock goes backwards?"** recorded_at could go below the watermark and the repeatability guarantee
  breaks; production would use `greatest(watermark + 1us, clock_timestamp())`. Not done.
- **"OAuth2?"** Not built: API keys with per-tenant scopes. The scope check is one interceptor; an OAuth2 resource
  server would map token scopes to the same Principal.
- **"How would you scale reads?"** Read replicas are fine for as_of <= replica's replayed watermark (the watermark
  makes that checkable); the hot query is one index range scan.
- **"What would you add next?"** Per-tenant rate limits, OAuth2 client credentials, partitioning fx_rate by year,
  Grafana dashboard, a second region.
