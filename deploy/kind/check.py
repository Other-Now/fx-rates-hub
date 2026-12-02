"""In-cluster checks for the kind deployment. Runs as a pod (fxhub-ingest image) so latency is measured
service-to-service, not through kubectl port-forward. Prints a markdown report on stdout.

Env: API, PROM, JAEGER (service URLs), FXHUB_DB (owner DSN, to create tenants), SECONDS (load duration).
"""
from __future__ import annotations

import os
import random
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx

from fxhub import db

API = os.environ.get("API", "http://fxhub-api")
PROM = os.environ.get("PROM", "http://prometheus:9090")
JAEGER = os.environ.get("JAEGER", "http://jaeger:16686")
SECONDS = float(os.environ.get("SECONDS_LOAD", "30"))
ENT = {"acme": ["ecb"], "globex": ["ecb", "fawaz"], "initech": ["erapi"]}
ALL = ["ecb", "fawaz", "erapi"]


def pct(xs, p):
    s = sorted(xs)
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def main() -> int:
    out, failures = [], []
    conn = db.connect()
    keys = {n: db.add_tenant(conn, f"kind-{n}", p, sorted(db.SCOPES))[1] for n, p in ENT.items()}
    rows = conn.execute("select provider, count(*) from fx_rate group by 1 order by 1").fetchall()
    conn.close()
    out += ["## Data", "", "| provider | rows |", "|---|---|"] + [f"| {p} | {n} |" for p, n in rows]

    # ---- tenant isolation under concurrency (2 API replicas behind the Service)
    leaks, created, seen, lock = Counter(), {}, [], threading.Lock()

    def one(i):
        rnd = random.Random(i)
        t = rnd.choice(list(ENT))
        h = {"X-API-Key": keys[t]}
        with httpx.Client(base_url=API, timeout=30, headers=h) as c:
            k = rnd.randrange(4)
            if k == 0:
                d = c.get("/v1/rates", params={"limit": 500, "from": "2026-01-01"}).json()["data"]
                with lock:
                    leaks["rate rows outside entitlement"] += sum(x["provider"] not in ENT[t] for x in d)
            elif k == 1:
                p = rnd.choice(ALL)
                r = c.post("/v1/conversions", json={"from": "GBP", "to": "USD", "amount": "10.00", "provider": p})
                with lock:
                    if r.status_code == 201:
                        created[r.json()["id"]] = t
                        leaks["conversion from unentitled provider"] += p not in ENT[t]
            elif k == 2:
                ids = [x["id"] for x in c.get("/v1/conversions", params={"limit": 1000}).json()["data"]]
                with lock:
                    seen.extend((t, i) for i in ids)
            else:
                ids = {x["id"] for x in c.get("/v1/providers").json()}
                with lock:
                    leaks["provider status outside entitlement"] += len(ids - set(ENT[t]))

    with ThreadPoolExecutor(16) as ex:
        list(ex.map(one, range(3000)))
    leaks["history rows of another tenant"] = sum(1 for t, i in seen if i in created and created[i] != t)
    total = sum(leaks.values())
    out += ["", "## Tenant isolation (3000 requests, 16 threads, 2 API replicas)", "",
            f"Leaks: **{total}** ({dict(leaks)}); conversions created {len(created)}, history rows checked {len(seen)}."]
    if total:
        failures.append("tenant leak")

    # ---- latency of large pages
    h = {"X-API-Key": keys["globex"]}
    walk, cursor = [], None
    with httpx.Client(base_url=API, timeout=60, headers=h) as c:
        for _ in range(2):                        # first walk warms the JIT on both replicas
            walk, cursor = [], None
            while True:
                t0 = time.perf_counter()
                r = c.get("/v1/rates", params={"limit": 1000, **({"cursor": cursor} if cursor else {})})
                _ = r.content
                walk.append((time.perf_counter() - t0) * 1000)
                cursor = r.json().get("next_cursor")
                if not cursor:
                    break
    lat, stop = [], time.time() + SECONDS

    def load(seed):
        rnd = random.Random(seed)
        with httpx.Client(base_url=API, timeout=60, headers=h) as c:
            while time.time() < stop:
                y = rnd.randint(1999, 2026)
                t0 = time.perf_counter()
                r = c.get("/v1/rates", params={"limit": 1000, "from": f"{y}-0{rnd.randint(1, 9)}-01"})
                _ = r.content
                with lock:
                    lat.append((time.perf_counter() - t0) * 1000)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(load, range(8)))
    secs = time.perf_counter() - t0
    out += ["", "## Paginated response latency (in-cluster client -> Service -> 2 replicas)", "",
            f"- full keyset walk, 1000-row pages: {len(walk)} pages, p50 {pct(walk, 50):.1f} ms, "
            f"p99 {pct(walk, 99):.1f} ms, max {max(walk):.1f} ms",
            f"- 8 threads x {SECONDS:.0f} s, random 1000-row pages: {len(lat)} requests ({len(lat) / secs:.0f}/s), "
            f"p50 {pct(lat, 50):.1f} ms, p95 {pct(lat, 95):.1f} ms, **p99 {pct(lat, 99):.1f} ms**"]

    # ---- traces
    time.sleep(10)                               # let batch span processors flush
    services = httpx.get(f"{JAEGER}/api/services").json().get("data") or []
    out += ["", "## Traces (Jaeger)", "", f"Services reporting: {sorted(services)}"]
    for svc in ("fxhub-api", "fxhub-ingest"):
        if svc not in services:
            failures.append(f"no traces from {svc}")
    # Ask for the conversion operation directly: the load test's GETs crowd it out of "latest N traces".
    ops = httpx.get(f"{JAEGER}/api/services/fxhub-api/operations").json().get("data") or []
    op = next((o for o in ops if "conversions" in o and "post" in o.lower()), None)
    tr = httpx.get(f"{JAEGER}/api/traces", params={"service": "fxhub-api", "operation": op, "limit": 5,
                                                    "lookback": "1h"}).json().get("data") or [] if op else []
    if tr:
        names = Counter(s["operationName"] for s in tr[0]["spans"])
        out.append(f"One `{op}` trace: {len(tr[0]['spans'])} spans: {dict(names)}")
        if not any("query" in n or "connection" in n or "result-set" in n for n in names):
            failures.append("no JDBC spans in conversion trace")
    else:
        failures.append(f"no conversion trace (operations seen: {ops[:10]})")
    ti = httpx.get(f"{JAEGER}/api/traces", params={"service": "fxhub-ingest", "limit": 5, "lookback": "1h"}).json().get("data") or []
    if ti:
        out.append(f"One ingester trace: {sorted({s['operationName'] for s in ti[0]['spans']})}")

    # ---- Prometheus
    targets = httpx.get(f"{PROM}/api/v1/targets").json()["data"]["activeTargets"]
    up = Counter((t["labels"]["job"], t["health"]) for t in targets)
    rules = httpx.get(f"{PROM}/api/v1/rules").json()["data"]["groups"]
    n_rules = sum(len(g["rules"]) for g in rules)
    ratio = httpx.get(f"{PROM}/api/v1/query", params={"query": "fxhub:slo_error_ratio:rate5m"}).json()["data"]["result"]
    out += ["", "## Prometheus", "", f"Targets: {dict(up)}; rules loaded: {n_rules} in {len(rules)} groups; "
            f"SLO error ratio (5m) after the load: {ratio[0]['value'][1] if ratio else 'n/a'}"]
    if up.get(("fxhub-api", "up"), 0) < 2 or up.get(("fxhub-ingest", "up"), 0) < 1:
        failures.append("scrape targets down")
    print("\n".join(out))
    if failures:
        print("\nFAILED: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
