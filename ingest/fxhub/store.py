"""Everything that writes to Postgres during an ingest."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from dataclasses import dataclass
from decimal import Decimal

import psycopg

from . import obs, recon, validate
from .model import Batch, PayloadRejected
from .providers import FetchError, Provider

log = logging.getLogger("fxhub.store")
COMMIT_DELAY_S = float(os.environ.get("FXHUB_TEST_COMMIT_DELAY_S", "0"))


@dataclass
class Result:
    run_id: int
    status: str                 # ok | rejected | failed
    rows_seen: int = 0
    inserted: int = 0
    restated: int = 0
    reasons: list[str] | None = None
    rejected_id: int | None = None


def _start_run(conn: psycopg.Connection, provider: str) -> int:
    return conn.execute("insert into ingest_run (provider, status) values (%s, 'running') returning id",
                        (provider,)).fetchone()[0]


def _status(conn, provider: str, ok: bool, error: str | None = None) -> None:
    if ok:
        conn.execute("""update provider_status set last_attempt_at = now(), last_success_at = now(),
                        consecutive_failures = 0 where provider = %s""", (provider,))
    else:
        conn.execute("""update provider_status set last_attempt_at = now(), last_error_at = now(), last_error = %s,
                        consecutive_failures = consecutive_failures + 1 where provider = %s""", (error[:500], provider))
    row = conn.execute("select extract(epoch from last_success_at) from provider_status where provider = %s",
                       (provider,)).fetchone()
    if row and row[0] is not None:
        obs.LAST_SUCCESS.labels(provider).set(float(row[0]))


def previous_values(conn, provider: str, first: dt.date) -> dict[str, tuple[dt.date, Decimal]]:
    """Latest known value per quote strictly before `first`, at most MAX_GAP_DAYS earlier."""
    rows = conn.execute(
        """select distinct on (quote) quote, rate_date, rate from fx_rate
           where provider = %s and rate_date < %s and rate_date >= %s
           order by quote, rate_date desc, recorded_at desc""",
        (provider, first, first - dt.timedelta(days=validate.MAX_GAP_DAYS))).fetchall()
    return {q.strip(): (d, r) for q, d, r in rows}


def _insert(conn, batch: Batch, run_id: int, ts: dt.datetime) -> tuple[int, int]:
    """Append rows whose value differs from the current version. Returns (inserted, restated)."""
    conn.execute("create temp table stage (rate_date date, quote char(3), rate numeric) on commit drop")
    with conn.cursor().copy("copy stage (rate_date, quote, rate) from stdin") as cp:
        for r in batch.rows:
            cp.write_row((r.rate_date, r.quote, str(r.rate)))
    inserted, restated = conn.execute(
        """with cur as (
               select s.rate_date, s.quote, s.rate,
                      (select f.rate from fx_rate f
                        where f.provider = %(p)s and f.base = %(b)s and f.quote = s.quote and f.rate_date = s.rate_date
                        order by f.recorded_at desc limit 1) as cur_rate
               from stage s),
           ins as (
               insert into fx_rate (provider, base, quote, rate_date, recorded_at, rate, run_id)
               select %(p)s, %(b)s, quote, rate_date, %(ts)s, rate, %(run)s
               from cur where cur_rate is distinct from rate
               returning 1)
           select (select count(*) from ins),
                  count(*) filter (where cur_rate is not null and cur_rate <> rate)
           from cur""",
        {"p": batch.provider, "b": batch.base, "run": run_id, "ts": ts}).fetchone()
    return inserted, restated


def reject(conn, run_id: int, provider: str, reasons: list[str], body: bytes) -> int:
    with conn.transaction():
        rid = conn.execute(
            "insert into rejected_payload (run_id, provider, reasons, payload) values (%s, %s, %s, %s) returning id",
            (run_id, provider, json.dumps(reasons), body)).fetchone()[0]
        conn.execute("update ingest_run set status = 'rejected', finished_at = clock_timestamp(), error = %s where id = %s",
                     (reasons[0][:500], run_id))
        _status(conn, provider, False, "rejected: " + reasons[0])
    kind = reasons[0].split(":")[0].split(" ")[0] if reasons else "unknown"
    obs.RUNS.labels(provider, "rejected").inc()
    obs.REJECTED.labels(provider).inc()
    log.error("payload rejected", extra={"provider": provider, "run_id": run_id, "rejected_id": rid,
                                         "reasons": reasons[:20], "n_reasons": len(reasons), "first": kind})
    return rid


def ingest(conn: psycopg.Connection, prov: Provider, body: bytes, *, accept_moves: bool = False,
           today: dt.date | None = None) -> Result:
    """Parse, validate, store one payload. `conn` must be in autocommit mode."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    with obs.tracer.start_as_current_span("ingest", attributes={"fx.provider": prov.id, "fx.bytes": len(body)}) as span:
        run_id = _start_run(conn, prov.id)
        span.set_attribute("fx.run_id", run_id)
        t0 = time.perf_counter()
        try:
            with obs.tracer.start_as_current_span("parse"):
                batch = prov.parse(body)
            with conn.transaction():
                # One ingest at a time (all providers): plausibility needs a stable "previous", and the publication
                # watermark needs recorded_at order == commit order (V2__publication_watermark.sql).
                conn.execute("select pg_advisory_xact_lock(hashtext('fxhub-ingest'))")
                ts = conn.execute("select clock_timestamp()").fetchone()[0]
                with obs.tracer.start_as_current_span("validate"):
                    reasons = validate.check(batch, previous_values(conn, prov.id, batch.dates[0]) if batch.rows else {},
                                             today, accept_moves)
                if reasons:
                    raise PayloadRejected(reasons)
                with obs.tracer.start_as_current_span("store") as s:
                    inserted, restated = _insert(conn, batch, run_id, ts)
                    s.set_attribute("fx.inserted", inserted)
                conn.execute("update publication set watermark = %s where id = 1", (ts,))
                conn.execute("""update ingest_run set status = 'ok', finished_at = clock_timestamp(), rows_seen = %s,
                                rows_inserted = %s, rows_restated = %s where id = %s""",
                             (len(batch.rows), inserted, restated, run_id))
                _status(conn, prov.id, True)
                if COMMIT_DELAY_S:
                    time.sleep(COMMIT_DELAY_S)   # test hook: widen the in-flight window (bench/asof.py)
        except PayloadRejected as e:
            span.set_attribute("fx.status", "rejected")
            rid = reject(conn, run_id, prov.id, e.reasons, body)
            return Result(run_id, "rejected", reasons=e.reasons, rejected_id=rid)

        obs.RUNS.labels(prov.id, "ok").inc()
        obs.ROWS.labels(prov.id).inc(inserted)
        span.set_attribute("fx.status", "ok")
        log.info("ingested", extra={"provider": prov.id, "run_id": run_id, "rows": len(batch.rows),
                                    "inserted": inserted, "restated": restated, "dates": len(batch.dates),
                                    "ignored_codes": len(batch.ignored_codes),
                                    "ms": round((time.perf_counter() - t0) * 1000, 1)})
        if batch.rows:
            with obs.tracer.start_as_current_span("reconcile"):
                recon.reconcile(conn, batch.dates[-30:])
        return Result(run_id, "ok", len(batch.rows), inserted, restated)


def fetch_failed(conn, prov: Provider, err: FetchError) -> Result:
    run_id = _start_run(conn, prov.id)
    with conn.transaction():
        conn.execute("update ingest_run set status = 'failed', finished_at = clock_timestamp(), error = %s where id = %s",
                     (str(err)[:500], run_id))
        _status(conn, prov.id, False, str(err))
    obs.RUNS.labels(prov.id, "failed").inc()
    log.error("fetch failed", extra={"provider": prov.id, "run_id": run_id, "error": str(err)})
    return Result(run_id, "failed", reasons=[str(err)])


def refresh_gauges(conn) -> None:
    """Export last-success time and the stale flag from the database (on start-up and every loop).
    Same definition of stale as the API's /v1/providers."""
    for p, ts, stale in conn.execute(
            """select s.provider, extract(epoch from s.last_success_at),
                      coalesce(now() - s.last_success_at > p.stale_after, true)
               from provider_status s join provider p on p.id = s.provider"""):
        if ts is not None:
            obs.LAST_SUCCESS.labels(p).set(float(ts))
        obs.STALE.labels(p).set(1 if stale else 0)
