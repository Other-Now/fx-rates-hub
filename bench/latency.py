"""Latency of large paginated responses.

    python bench/latency.py [load_seconds]

Data: full ECB history 1999-2026 + 20 days fawaz + 1 day er-api (~199k rate rows). Client: Python httpx,
keep-alive, timing = request sent -> full body received (JSON parsing excluded).

1. Full walks of GET /v1/rates (all providers, all dates) with keyset cursors at limit 100 / 1000 / 5000,
   and the same walk with ?offset= (bench-only switch). The cost of row-level security is measured inside
   Postgres by bench/rls.py (an end-to-end comparison across two JVM runs was too noisy to mean anything).
2. Concurrent load: 8 client threads, random 1000-row pages (random start date), for `load_seconds`.
"""
from __future__ import annotations

import datetime as dt
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from common import ROOT, Api, fresh_db, pct, write
from fxhub import db, providers, store  # noqa: E402

LOAD_S = float(sys.argv[1]) if len(sys.argv) > 1 else 60
FIX = ROOT / "fixtures"


def walk(c: httpx.Client, limit: int, offset_mode: bool) -> tuple[list[float], int]:
    lat, rows, cursor, off = [], 0, None, 0
    while True:
        params = {"limit": limit}
        if offset_mode:
            params["offset"] = off
        elif cursor:
            params["cursor"] = cursor
        t0 = time.perf_counter()
        r = c.get("/v1/rates", params=params)
        body = r.content
        lat.append((time.perf_counter() - t0) * 1000)
        assert r.status_code == 200, body[:300]
        j = r.json()
        rows += len(j["data"])
        if offset_mode:
            if len(j["data"]) < limit:
                return lat, rows
            off += limit
        else:
            cursor = j.get("next_cursor")
            if not cursor:
                return lat, rows


def main():
    import logging
    logging.disable(logging.CRITICAL)
    conn = fresh_db("fxhub_lat")
    store.ingest(conn, providers.PROVIDERS["ecb"], (FIX / "ecb-hist.xml").read_bytes(), accept_moves=True)
    for f in sorted((FIX / "fawaz").glob("*.json"))[-20:]:
        store.ingest(conn, providers.PROVIDERS["fawaz"], f.read_bytes())
    store.ingest(conn, providers.PROVIDERS["erapi"], (FIX / "erapi-latest-usd.json").read_bytes())
    _, key = db.add_tenant(conn, "lat", ["ecb", "fawaz", "erapi"], sorted(db.SCOPES))
    total = conn.execute("select count(*) from fx_rate").fetchone()[0]
    conn.execute("vacuum analyze fx_rate")
    H = {"X-API-Key": key}

    rows_out = []
    with Api("fxhub_lat", 8207, extra={"fxhub.offset-pagination": "true"}) as api, \
            httpx.Client(base_url=api.base, timeout=120, headers=H) as c:
        walk(c, 1000, False)                                        # warm-up (JIT, pool, page cache)
        for limit in (100, 1000, 5000):
            lat, n = walk(c, limit, False)
            rows_out.append(("keyset cursor, RLS on", limit, len(lat), n, lat))
        for limit in (1000, 5000):
            lat, n = walk(c, limit, True)
            rows_out.append(("offset, RLS on (control)", limit, len(lat), n, lat))

        # concurrent load
        stop = time.time() + LOAD_S
        lat_load, lock = [], threading.Lock()
        days = (dt.date(2026, 12, 1) - dt.date(1999, 1, 4)).days

        def worker(seed):
            rnd = random.Random(seed)
            with httpx.Client(base_url=api.base, timeout=120, headers=H) as wc:
                while time.time() < stop:
                    start = dt.date(1999, 1, 4) + dt.timedelta(days=rnd.randrange(days))
                    t0 = time.perf_counter()
                    r = wc.get("/v1/rates", params={"limit": 1000, "from": str(start)})
                    _ = r.content
                    ms = (time.perf_counter() - t0) * 1000
                    assert r.status_code == 200
                    with lock:
                        lat_load.append(ms)

        t0 = time.perf_counter()
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(worker, range(8)))
        load_secs = time.perf_counter() - t0

    out = ["# Paginated response latency", "",
           f"{total} rate rows. Full walk of `GET /v1/rates` (no filters) page by page, one client, keep-alive. "
           "Latency = request sent -> full body received, client-side, in ms. Local Windows laptop "
           "(Postgres 16 + JVM + client on the same machine); compare rows, not absolute values.", "",
           "| pagination | page size | pages | rows | p50 | p95 | p99 | max | last page |", "|---|---|---|---|---|---|---|---|---|"]
    for label, limit, pages, n, lat in rows_out:
        out.append(f"| {label} | {limit} | {pages} | {n} | {pct(lat, 50):.1f} | {pct(lat, 95):.1f} | {pct(lat, 99):.1f} "
                   f"| {max(lat):.1f} | {lat[-1]:.1f} |")
    out += ["", f"Concurrent: 8 threads, random 1000-row pages for {LOAD_S:.0f} s: {len(lat_load)} requests "
            f"({len(lat_load) / load_secs:.0f} req/s, {len(lat_load) * 1000 / load_secs:,.0f} rows/s); "
            f"p50 {pct(lat_load, 50):.1f} ms, p95 {pct(lat_load, 95):.1f} ms, p99 **{pct(lat_load, 99):.1f} ms**, "
            f"max {max(lat_load):.1f} ms."]
    write("latency.md", "\n".join(out) + "\n")


if __name__ == "__main__":
    main()
