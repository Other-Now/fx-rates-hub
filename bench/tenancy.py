"""Cross-tenant leak test: hammer the API concurrently as six tenants with different entitlements, then check
every row each tenant saw (and every conversion each tenant wrote) against what it is allowed.

    python bench/tenancy.py [requests]

Runs twice: the real API, and a control build that sets the tenant with a session-level SET outside a
transaction (fxhub.unsafe-session-tenant=true), the classic connection-pool mistake.
"""
from __future__ import annotations

import random
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from common import Api, fresh_db, write

from fxhub import db, providers, store  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
THREADS = 32
FIX = Path(__file__).resolve().parents[1] / "fixtures"
ALL = ["ecb", "fawaz", "erapi"]
ENT = {"t0": {"ecb"}, "t1": {"fawaz"}, "t2": {"erapi"}, "t3": {"ecb", "fawaz"}, "t4": set(), "t5": {"ecb", "erapi"}}
PAIRS = [("GBP", "USD"), ("JPY", "CHF"), ("USD", "EUR"), ("EUR", "GBP")]


def setup():
    conn = fresh_db("fxhub_ten")
    store.ingest(conn, providers.PROVIDERS["ecb"], (FIX / "ecb-hist.xml").read_bytes(), accept_moves=True)
    for f in sorted((FIX / "fawaz").glob("*.json"))[-20:]:
        store.ingest(conn, providers.PROVIDERS["fawaz"], f.read_bytes())
    store.ingest(conn, providers.PROVIDERS["erapi"], (FIX / "erapi-latest-usd.json").read_bytes())
    keys, tids = {}, {}
    for name, ent in ENT.items():
        tids[name], keys[name] = db.add_tenant(conn, name, sorted(ent), sorted(db.SCOPES))
    _, keys["t0-readonly"] = db.add_tenant(conn, "t0", [], ["rates:read"])
    return conn, keys, tids


def run(api: Api, keys: dict, label: str) -> dict:
    leaks = Counter()
    checks = Counter()
    writes: list[tuple[str, int]] = []           # (tenant, conversion id) as reported to that tenant
    seen_conv: list[tuple[str, int]] = []        # (tenant, conversion id) seen in that tenant's history
    errors = Counter()
    lock = threading.Lock()
    local = threading.local()

    def client():
        if not hasattr(local, "c"):
            local.c = httpx.Client(base_url=api.base, timeout=30)
        return local.c

    def one(i: int):
        rnd = random.Random(i)
        t = rnd.choice(list(ENT))
        ent = ENT[t]
        h = {"X-API-Key": keys[t]}
        c = client()
        kind = rnd.randrange(6)
        try:
            if kind == 0:
                r = c.get("/v1/rates", params={"from": "2026-11-20", "limit": 300}, headers=h)
                bad = [x for x in r.json()["data"] if x["provider"] not in ent]
                with lock:
                    checks["rows"] += len(r.json()["data"])
                    leaks["rate rows from a provider the tenant is not entitled to"] += len(bad)
            elif kind == 1:
                p = rnd.choice(ALL)
                r = c.get("/v1/rates", params={"provider": p, "from": "2026-11-25", "limit": 100}, headers=h)
                n = len(r.json()["data"])
                with lock:
                    checks["rows"] += n
                    if p not in ent:
                        leaks["rate rows from a provider the tenant is not entitled to"] += n
            elif kind == 2:
                r = c.get("/v1/providers", headers=h)
                ids = {x["id"] for x in r.json()}
                with lock:
                    checks["provider lists"] += 1
                    leaks["provider status rows not entitled"] += len(ids - ent)
            elif kind == 3:
                p = rnd.choice(ALL)
                a, b = rnd.choice(PAIRS)
                r = c.post("/v1/conversions", json={"from": a, "to": b, "amount": "100.00", "provider": p,
                                                    "date": "2026-12-02"}, headers=h)
                with lock:
                    checks["conversions"] += 1
                    if r.status_code == 201:
                        writes.append((t, r.json()["id"]))
                        if p not in ent:
                            leaks["conversion priced from a provider the tenant is not entitled to"] += 1
                    elif r.status_code != 404 or p in ent:
                        errors[f"convert {r.status_code}"] += 1
            elif kind == 4:
                r = c.get("/v1/conversions", params={"limit": 1000}, headers=h)
                with lock:
                    checks["history reads"] += 1
                    seen_conv.extend((t, x["id"]) for x in r.json()["data"])
            else:
                p = rnd.choice(ALL)
                a, b = rnd.choice(PAIRS)
                r = c.get(f"/v1/rates/{a}/{b}", params={"provider": p, "date": "2026-12-02"}, headers=h)
                with lock:
                    checks["pair reads"] += 1
                    if r.status_code == 200 and p not in ent:
                        leaks["pair rate from a provider the tenant is not entitled to"] += 1
                    elif r.status_code not in (200, 404):
                        errors[f"pair {r.status_code}"] += 1
        except Exception as e:  # noqa: BLE001
            with lock:
                errors[type(e).__name__] += 1

    t0 = time.perf_counter()
    with ThreadPoolExecutor(THREADS) as ex:
        list(ex.map(one, range(N)))
    secs = time.perf_counter() - t0

    # Ownership checks against the database's view.
    owner = {i: t for t, i in writes}
    import psycopg
    from common import owner_dsn
    with psycopg.connect(owner_dsn("fxhub_ten")) as conn:
        names = {tid: name for tid, name in conn.execute("select id, name from tenant")}
        stored = {i: names[tid] for i, tid in conn.execute("select id, tenant_id from conversion")}
    leaks["conversions stored under another tenant than the caller"] = sum(1 for i, t in owner.items() if stored.get(i) != t)
    leaks["history rows belonging to another tenant"] = sum(1 for t, i in seen_conv if stored.get(i) != t)
    checks["history rows"] = len(seen_conv)
    return {"label": label, "requests": N, "secs": secs, "leaks": leaks, "checks": checks, "errors": errors}


def adversarial(api: Api, keys: dict) -> list[tuple[str, int, int]]:
    out = []
    with httpx.Client(base_url=api.base, timeout=30) as c:
        r = c.get("/v1/rates", params={"provider": "ecb", "limit": 10}, headers={"X-API-Key": keys["t0"]})
        cur = r.json()["next_cursor"]
        q = {"provider": "ecb", "limit": 10, "cursor": cur}
        out.append(("t0's cursor replayed by t3 (also entitled to ecb)", 400,
                    c.get("/v1/rates", params=q, headers={"X-API-Key": keys["t3"]}).status_code))
        out.append(("t0's cursor with a different filter", 400,
                    c.get("/v1/rates", params={**q, "limit": 11}, headers={"X-API-Key": keys["t0"]}).status_code))
        body, tag = cur.split(".")
        forged = body[:-2] + ("A" if body[-2] != "A" else "B") + body[-1] + "." + tag
        out.append(("cursor with one character changed", 400,
                    c.get("/v1/rates", params={**q, "cursor": forged}, headers={"X-API-Key": keys["t0"]}).status_code))
        out.append(("no API key", 401, c.get("/v1/rates").status_code))
        out.append(("unknown API key", 401, c.get("/v1/rates", headers={"X-API-Key": "fxh_" + "x" * 32}).status_code))
        out.append(("read-only key POSTs a conversion", 403,
                    c.post("/v1/conversions", json={"from": "GBP", "to": "USD", "amount": "1"},
                           headers={"X-API-Key": keys["t0-readonly"]}).status_code))
        out.append(("read-only key reads conversion history", 403,
                    c.get("/v1/conversions", headers={"X-API-Key": keys["t0-readonly"]}).status_code))
        out.append(("tenant with no entitlements lists rates (200, empty)", 200,
                    c.get("/v1/rates", headers={"X-API-Key": keys["t4"]}).status_code))
    return out


def main():
    conn, keys, _ = setup()
    results = []
    with Api("fxhub_ten", 8201) as api:
        adv = adversarial(api, keys)
        results.append(run(api, keys, "real API (SET LOCAL inside one transaction)"))
    with Api("fxhub_ten", 8202, extra={"fxhub.unsafe-session-tenant": "true"}) as api:
        results.append(run(api, keys, "control: session-level SET, no transaction"))
    conn.close()

    kinds = sorted({k for r in results for k in r["leaks"]})
    out = ["# Tenant isolation", "",
           f"Six tenants with different provider entitlements (`{ENT}`), {N} random requests per run from "
           f"{THREADS} threads against one API process (Hikari pool 10): rate listings with and without a provider "
           "filter, pair rates, provider status, conversions (write) and conversion history (read). After the run, "
           "every conversion id is checked against the database's `tenant_id`.", "",
           "| leak type | " + " | ".join(r["label"] for r in results) + " |",
           "|---|" + "---|" * len(results)]
    for k in kinds:
        out.append(f"| {k} | " + " | ".join(str(r["leaks"].get(k, 0)) for r in results) + " |")
    out.append("| **total** | " + " | ".join(f"**{sum(r['leaks'].values())}**" for r in results) + " |")
    out += ["", "| checked | " + " | ".join(r["label"] for r in results) + " |", "|---|" + "---|" * len(results)]
    for k in sorted({k for r in results for k in r["checks"]}):
        out.append(f"| {k} | " + " | ".join(str(r["checks"].get(k, 0)) for r in results) + " |")
    out.append("| unexpected statuses / errors | " + " | ".join(str(dict(r["errors"])) for r in results) + " |")
    out.append("| wall time (s) | " + " | ".join(f"{r['secs']:.1f}" for r in results) + " |")
    out += ["", "## Adversarial requests (real API)", "", "| request | expected | got |", "|---|---|---|"]
    out += [f"| {n} | {e} | {g}{'' if e == g else ' **MISMATCH**'} |" for n, e, g in adv]
    write("tenancy.md", "\n".join(out) + "\n")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    main()
