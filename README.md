# fx-rates-hub

FX reference rates from three public sources, stored bitemporally, served by a multi-tenant API.

- **Python ingestion** of ECB (XML, EUR base), fawazahmed0/currency-api (JSON, EUR base) and open.er-api.com
  (JSON, USD base):
  - strict validation that rejects a whole payload loudly and quarantines it;
  - cross-provider reconciliation alerts;
  - a stale flag when a source stops delivering.
- **Postgres as-of storage**:
  - every rate has the date it applies to *and* the time it was recorded;
  - restatements append and never overwrite;
  - reads are repeatable for any `as_of`.
- **Java 21 / Spring Boot `/v1` API**:
  - an OpenAPI 3.1 spec, checked for drift in CI;
  - HMAC-signed keyset cursors;
  - API keys with per-tenant scopes;
  - provider entitlements enforced by **Postgres row-level security**;
  - currency conversion in exact decimal arithmetic, crossing through EUR or USD.
- **Observability**:
  - OpenTelemetry traces (API and ingester to Jaeger, with JDBC spans);
  - JSON logs carrying trace ids;
  - Prometheus metrics, one stated SLO with multi-window burn-rate alerts (unit-tested with promtool), staleness alerts.
- **Deployment to Kubernetes (kind) from CI**, verified in-cluster.
- **An MCP server** exposing `convert`, `get_rate` and `provider_status` to AI agents through the same API key.

```mermaid
flowchart LR
  ECB[ECB XML] --> I
  FZ[fawaz JSON] --> I
  ER[er-api JSON] --> I
  I[fxhub ingester<br/>parse, validate, quarantine,<br/>reconcile, stale] -->|owner role| PG[(Postgres 16<br/>fx_rate append-only<br/>RLS policies)]
  API[Spring Boot /v1<br/>API keys + scopes<br/>keyset cursors] -->|fxhub_api role<br/>SET LOCAL app.tenant_id| PG
  MCP[MCP server] -->|X-API-Key| API
  C[clients] -->|X-API-Key| API
  I -. OTLP .-> J[Jaeger]
  API -. OTLP .-> J
  P[Prometheus<br/>SLO + alerts] -. scrape .-> I
  P -. scrape .-> API
```

## Results

Measured locally on a Windows laptop: Postgres 16, the JVM and the clients all on one machine. CI repeats every
bench on Linux; see the latest run's summary and the `bench-results` / `kind-results` artifacts. Every row in the
tables below links to the file holding its full table.

| What | Result | Control (what the shortcut does) |
|---|---|---|
| [Injected schema/content changes](results/schema_mutations.md) (65 mutations of real payloads, 3 sources) | **53/53** harmful rejected, 12/12 harmless accepted, **0 bad rows** stored | a naive loader stores **675 wrong values** |
| [Tenant isolation](results/tenancy.md) (6 tenants, 20k concurrent requests, 829k rows checked) | **0 leaks** | session-level `SET` without a transaction: **4,584 leaks** (6,884 in an earlier run), incl. 19 conversions written under the wrong tenant |
| [As-of after restatements](results/asof.md) (150 restating ingests; 3,000 point + 500 conversion queries at random and boundary instants) | **0 wrong answers** | — |
| [As-of repeatability with an ingest in flight](results/asof.md) | same answer twice **10/10** | `now()`-stamped rows: answer changed **10/10** |
| [Snapshot pagination while restatements land](results/asof.md) | **0** rows off-snapshot | offset + `now` per page: 475 |
| [Conversion precision](results/precision.md) (20k random conversions, 1999–2026 rates, 0.01..1e12) | **0** differ from exact rational reference | float64: 75 wrong (up to 95 minor units); cross rate rounded to 6 dp: 10,562 |
| [Large paginated responses](results/latency.md) (191k rows, 1000-row pages) | keyset p99 **26 ms**; 8 threads: p99 **58 ms** at 331 req/s | `OFFSET`: p99 266 ms, growing with depth |
| [Row-level security cost](results/rls.md) (in-database, 1000-row page) | +0.06 ms p50 (0.64 → 0.70 ms) with the `any(array(...))` policy | textbook `EXISTS` policy: +0.12 ms; both small at this size |
| [Plausibility rule vs 16 years of ECB data](results/plausibility.md) | rejects 1 genuine day (CHF, 2015-01-15) | flat 10% rule: 10 days |
| [Reconciliation ECB vs fawaz](results/recon.md) (50 days) | median 13.7 bps; 18 alerts, worst BRL 1,066 bps on a 10% move | — |
| [MCP tools](results/mcp.md) | MCP client over stdio: convert / get_rate / provider_status; refused provider comes back as data | — |
| Tests | 18 Python (incl. Postgres), 14 Java (incl. embedded Postgres 16 with RLS), 7 promtool alert tests | — |

### CI (GitHub Actions, Linux) and Kubernetes (kind)

The same benches on the Ubuntu runner (smaller N), and the kind deployment checked from inside the cluster:

| What | Result |
|---|---|
| Tenant isolation, 10k requests | **0 leaks**; session-`SET` control: 137,215 (250 conversions stored under the wrong tenant) |
| As-of | 0 wrong of 2,000 point + 333 conversion queries; repeatability 0/10 changed vs 10/10 for the `now()` control; pagination off-snapshot 0 vs 611 |
| Precision, 10k conversions | 0 wrong; float64 39; 6-dp cross rate 5,300 |
| Pagination, 191k rows | keyset 1000-row p99 **9.4 ms** vs `OFFSET` 64.3 ms; 8 threads p99 43.6 ms at 370 req/s |
| RLS cost (in-database) | p50 0.54 → 0.59 ms (`any(array())`), 0.64 ms (`EXISTS`) |
| kind: deploy | Postgres, ingester (migrations as init container), 2 API replicas, Jaeger, Prometheus: all ready 27 s after apply; live ECB history (187,846 rows) + fawaz ingested in-cluster |
| kind: tenancy | 0 leaks over 3,000 requests across both replicas |
| kind: latency (in-cluster client → Service) | keyset walk p99 12.1 ms; 8 threads p99 **68 ms** at 348 req/s; SLO error ratio after load 0.08% |
| kind: observability | traces from `fxhub-api` and `fxhub-ingest` in Jaeger; JSON log lines carry `traceId` + `tenant`; 18 rules loaded, all scrape targets up |
| kind: staleness drill | fawaz pointed at a dead address → `FxSourceStale` **firing after 104 s**, `/v1/providers` stale=true |

## Run it locally

Prerequisites: Postgres 16 (superuser DSN in `FXHUB_ADMIN_DB`), Python 3.12, JDK 21, Maven.

```bash
psql -U postgres -f db/bootstrap.sql                 # roles fxhub (owner) and fxhub_api (RLS applies), database fxhub
python -m venv .venv && .venv/bin/pip install -e "ingest[dev,mcp]"
export FXHUB_DB=postgresql://fxhub:fxhub@localhost:5432/fxhub
fxhub migrate
fxhub ingest ecb --history hist                      # rejected: CHF 2015-01-15 moved 15.6% -> quarantined
fxhub release 1                                      # a human looked at it: release
fxhub backfill fawaz --days 30
fxhub ingest erapi
fxhub tenant acme --providers ecb,fawaz              # prints the API key once
fxhub run --interval 3600 --metrics-port 9100        # poll loop + /metrics

mvn -f api package
FXHUB_JDBC_URL='jdbc:postgresql://localhost:5432/fxhub?stringtype=unspecified' java -jar api/target/fxhub-api.jar

curl -H "X-API-Key: $KEY" 'localhost:8080/v1/rates?quote=USD,GBP&from=2026-11-01&limit=100'
curl -H "X-API-Key: $KEY" 'localhost:8080/v1/rates/GBP/JPY?date=2026-11-27&as_of=2026-11-28T00:00:00Z'
curl -H "X-API-Key: $KEY" -H 'content-type: application/json' \
     -d '{"from":"GBP","to":"JPY","amount":"1250.50"}' localhost:8080/v1/conversions
```

The OpenAPI document is at `/v3/api-docs` (Swagger UI at `/swagger-ui.html`), committed as [api/openapi.json](api/openapi.json).

Benches (each makes its own throwaway database): `python bench/<name>.py`. The names are
`schema_mutations`, `tenancy`, `asof`, `precision`, `latency`, `rls`, `plausibility`, `recon_report` and `mcp_check`.

On Kubernetes, `deploy/kind/e2e.sh` does the following against an existing kind cluster:
- builds both images and deploys Postgres, the ingester (with migrations as an init container), 2 API replicas, Jaeger and Prometheus;
- loads live data;
- runs in-cluster checks: tenancy, latency, traces, scrape targets and rules;
- runs a staleness drill: it breaks one source and times the alert.

## API

| | |
|---|---|
| `GET /v1/rates` | list rates as known at `as_of`; filters `provider`, `quote`, `from`, `to`; `limit` ≤ 5000; `cursor` |
| `GET /v1/rates/{from}/{to}` | one pair on a date (latest fix on or before it, ≤ 7 days back), crossed through the provider's base |
| `POST /v1/conversions` | `{from, to, amount, date?, as_of?, provider?, rounding?}` → exact result at the target's ISO 4217 minor units; recorded per tenant |
| `GET /v1/conversions` | this tenant's history, keyset-paginated |
| `GET /v1/providers` | entitled providers with `stale` flag |

Rates and amounts are decimal **strings**. Errors are RFC 9457 `application/problem+json`. A provider you are not
entitled to looks exactly like one with no data.

## Design notes

- **Bitemporal, append-only.** `fx_rate` has both `rate_date` (valid time) and `recorded_at` (transaction time).
  A trigger forbids UPDATE, DELETE and TRUNCATE. A payload only appends rows whose value differs from the current version.
- **Repeatable as-of.**
  - Rows become visible at commit, but a transaction's `now()` is its start. So `recorded_at = now()` let the same
    `as_of` return two different answers.
  - Now every ingest takes one advisory lock and stamps its rows with `clock_timestamp()` after acquiring it, then
    advances `publication.watermark` in the same transaction.
  - Readers clamp `as_of` to the watermark. ([V2 migration](db/migrations/V2__publication_watermark.sql), [measurement](results/asof.md).)
- **Validation is all-or-nothing.** Payloads go through a structural parse (Decimal only; duplicate keys, NaN and
  non-ISO codes handled), then semantic checks: core-currency coverage, date bounds, and a day-over-day move limit
  tuned on ECB history. Failures are quarantined and alerted.
- **Tenancy in the database.**
  - RLS policies key on `current_setting('app.tenant_id')`, set with `SET LOCAL` inside the one transaction each
    request runs in; when it is unset, no rows are visible.
  - The API's database role is not the table owner, so the policies apply to it.
  - Cursors are HMAC-bound to the tenant and the query.
- **Money math.** `amount × q(to) / q(from)` with an exact multiply and a single correctly-rounded divide at the
  target scale. The ISO 4217 table is generated from the SIX list and shared by both languages.

## Limits (not built, or not measured)

- **Auth:** API keys only, no OAuth2. No per-tenant rate limiting.
- **Deployment:** Kubernetes runs only in CI (kind). There is no Docker on the development machine, so every
  kind number comes from CI logs.
- **Local numbers:** they come from one Windows laptop. Compare the rows within a table rather than the absolute values.
- **First payload:** the move check needs a previous value, so a provider's first-ever payload is checked only
  structurally. Reconciliation would still flag it.
- **Sources:** er-api's free tier is latest-only (no history). fawaz's date semantics are inferred from the data
  (results/recon.md), not documented by the source.
- **Clock:** if the database clock steps backwards, the repeatability guarantee can break (see docs/NOTES.md).
- **Bench-only switches:** `fxhub.offset-pagination`, `fxhub.unsafe-session-tenant`, `fxhub.as-of-source=now` and
  `FXHUB_TEST_COMMIT_DELAY_S` exist only to run the controls above.
