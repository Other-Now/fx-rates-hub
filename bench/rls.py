"""What row-level security costs on the listing query, measured inside Postgres (EXPLAIN ANALYZE execution time).

    python bench/rls.py [reps]       (run after bench/latency.py; uses its database fxhub_lat)

Variants, interleaved round-robin so drift hits all equally:
  owner        table owner, RLS not applied (baseline)
  any(array)   fxhub_api with the shipped policy: provider = any(array(select ... entitlement ...))
  exists       fxhub_api with the textbook policy: exists (select 1 from entitlement where ... = fx_rate.provider)
The query is the API's page query (1000 rows from a random start date, as of now).
"""
from __future__ import annotations

import datetime as dt
import json
import random
import sys

import psycopg

from common import PG_HOST, PG_PORT, owner_dsn, pct, write

REPS = int(sys.argv[1]) if len(sys.argv) > 1 else 200
DB = "fxhub_lat"
Q = """explain (analyze, format json)
select distinct on (rate_date, provider, quote) rate_date, provider, base, quote, rate, recorded_at
from fx_rate where rate_date between %s and %s and recorded_at <= now()
order by rate_date, provider, quote, recorded_at desc limit 1001"""
ANY = """create policy entitled on fx_rate for select to fxhub_api
    using (provider = any (array(select e.provider from entitlement e where e.tenant_id = current_tenant())))"""
EXISTS = """create policy entitled on fx_rate for select to fxhub_api
    using (exists (select 1 from entitlement e where e.tenant_id = current_tenant() and e.provider = fx_rate.provider))"""


def plan_nodes(p, acc):
    acc.append(p["Node Type"] + (f" ({p['Subplan Name']})" if "Subplan Name" in p else ""))
    for c in p.get("Plans", []):
        plan_nodes(c, acc)
    return acc


def run(conn, start):
    j = conn.execute(Q, (start, dt.date(2026, 12, 31))).fetchone()[0]
    j = j[0] if isinstance(j, list) else json.loads(j)[0]
    return j["Execution Time"], plan_nodes(j["Plan"], [])


def main():
    owner = psycopg.connect(owner_dsn(DB), autocommit=True)
    tid = owner.execute("select id from tenant where name = 'lat'").fetchone()[0]
    api = psycopg.connect(f"postgresql://fxhub_api:fxhub_api@{PG_HOST}:{PG_PORT}/{DB}", autocommit=True)
    api.execute("select set_config('app.tenant_id', %s, false)", (str(tid),))
    api.execute("set jit = off")
    owner.execute("set jit = off")
    rnd = random.Random(3)
    days = (dt.date(2026, 12, 1) - dt.date(1999, 1, 4)).days
    starts = [dt.date(1999, 1, 4) + dt.timedelta(days=rnd.randrange(days)) for _ in range(REPS)]
    times = {"owner (no RLS)": [], "fxhub_api, any(array(...)) policy (shipped)": [], "fxhub_api, exists(...) policy": []}
    plans = {}
    try:
        for i, s in enumerate(starts):
            for label in times:
                if "exists" in label:
                    owner.execute("drop policy entitled on fx_rate")
                    owner.execute(EXISTS)
                conn = owner if label.startswith("owner") else api
                ms, nodes = run(conn, s)
                if i >= 5:                                   # first rounds = warm-up
                    times[label].append(ms)
                plans[label] = nodes
                if "exists" in label:
                    owner.execute("drop policy entitled on fx_rate")
                    owner.execute(ANY)
    finally:
        owner.execute("drop policy if exists entitled on fx_rate")
        owner.execute(ANY)
    out = ["# Row-level security cost", "",
           f"Listing query (1000 rows, random start date, as of now) on {DB}, {REPS - 5} measured reps per variant, "
           "interleaved; Postgres EXPLAIN ANALYZE execution time in ms (no network, no JVM).", "",
           "| variant | p50 | p95 | p99 | plan nodes |", "|---|---|---|---|---|"]
    for k, v in times.items():
        out.append(f"| {k} | {pct(v, 50):.2f} | {pct(v, 95):.2f} | {pct(v, 99):.2f} | {' > '.join(plans[k])} |")
    write("rls.md", "\n".join(out) + "\n")


if __name__ == "__main__":
    main()
