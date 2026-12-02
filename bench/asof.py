"""As-of correctness after restatements, against an independent in-memory oracle.

    python bench/asof.py [runs] [queries]

1. 20 business dates x 5 currencies are ingested, then `runs` more payloads re-send random dates with ~30% of
   values restated. The oracle records, per (date, currency), every value change with the run's recorded_at.
2. Random point queries hit GET /v1/rates with as_of at run boundaries (t - 1us, t, t + 1us) and at random
   instants; conversions with an as_of are checked the same way (exact rational reference).
3. Snapshot pagination: page through all 100 cells (limit 7) while restatements keep landing; the cursor pins
   the first page's as_of, so the union of pages must equal the oracle at that instant. Control: the same walk
   with ?offset= and no pinned as_of.
"""
from __future__ import annotations

import datetime as dt
import random
import sys
import threading
import time
from decimal import Decimal
from fractions import Fraction

import httpx

from common import Api, fresh_db, write
from fxhub import db, providers, store  # noqa: E402

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 150
QUERIES = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
CCY = ["USD", "GBP", "JPY", "CHF", "SEK"]
DATES = [dt.date(2026, 1, 5) + dt.timedelta(days=i) for i in range(28) if (dt.date(2026, 1, 5) + dt.timedelta(days=i)).weekday() < 5][:20]
START = {"USD": Decimal("1.1000"), "GBP": Decimal("0.86000"), "JPY": Decimal("170.00"), "CHF": Decimal("0.9400"), "SEK": Decimal("11.000")}
US = dt.timedelta(microseconds=1)
ECB = providers.PROVIDERS["ecb"]


def xml(days: dict) -> bytes:
    cubes = "".join(f"<Cube time='{d}'>" + "".join(f"<Cube currency='{q}' rate='{v}'/>" for q, v in r.items()) + "</Cube>"
                    for d, r in sorted(days.items(), reverse=True))
    return (f"<gesmes:Envelope xmlns:gesmes='http://www.gesmes.org/xml/2002-08-01' xmlns='{providers.ECB_NS}'>"
            f"<Cube>{cubes}</Cube></gesmes:Envelope>").encode()


class Oracle:
    def __init__(self):
        self.hist: dict[tuple, list[tuple[dt.datetime, Decimal]]] = {}
        self.times: list[dt.datetime] = []
        self.lock = threading.Lock()

    def current(self, cell):
        h = self.hist.get(cell)
        return h[-1][1] if h else None

    def record(self, conn, payload: dict, run_id: int):
        t = conn.execute("select max(recorded_at) from fx_rate where run_id = %s", (run_id,)).fetchone()[0]
        with self.lock:
            for d, rates in payload.items():
                for q, v in rates.items():
                    cur = self.current((d, q))
                    if cur is None or cur != v:
                        assert t is not None, "oracle saw a change but the run stored nothing"
                        self.hist.setdefault((d, q), []).append((t, v))
            if t is not None:
                self.times.append(t)

    def at(self, cell, as_of: dt.datetime):
        with self.lock:
            v = None
            for t, val in self.hist.get(cell, []):
                if t <= as_of:
                    v = val
            return v


def ingest(conn, oracle: Oracle, payload: dict):
    r = store.ingest(conn, ECB, xml(payload), today=dt.date(2026, 2, 1))
    assert r.status == "ok", r.reasons
    oracle.record(conn, payload, r.run_id)
    return r


def restatement_payload(rnd: random.Random, oracle: Oracle) -> dict:
    payload = {}
    for d in rnd.sample(DATES, rnd.randint(1, 5)):
        rates = {}
        for q in CCY:
            v = oracle.current((d, q))
            if rnd.random() < 0.3:
                v = (v * (1 + Decimal(rnd.uniform(-0.003, 0.003)))).quantize(Decimal("0.00001"))
            rates[q] = v
        payload[d] = rates
    return payload


def rounded(x: Fraction, scale: int) -> Decimal:
    """Exact half-up rounding of a rational to `scale` decimals."""
    q = x * 10 ** scale
    n = (q.numerator * 2 + q.denominator) // (2 * q.denominator)
    return Decimal(n).scaleb(-scale)


def main():
    import logging
    logging.disable(logging.CRITICAL)
    rnd = random.Random(7)
    conn = fresh_db("fxhub_asof")
    _, key = db.add_tenant(conn, "asof", ["ecb"], sorted(db.SCOPES))
    oracle = Oracle()
    first = {}
    for i, d in enumerate(DATES):
        first[d] = {q: (v * (1 + Decimal(i) / 1000)).quantize(Decimal("0.00001")) for q, v in START.items()}
    ingest(conn, oracle, first)
    restated = 0
    for _ in range(RUNS):
        restated += ingest(conn, oracle, restatement_payload(rnd, oracle)).restated
        time.sleep(0.002)
    versions = conn.execute("select count(*) from fx_rate").fetchone()[0]

    H = {"X-API-Key": key}
    mism, checked, nones = [], 0, 0
    with Api("fxhub_asof", 8203, extra={"fxhub.offset-pagination": "true"}) as api, \
            httpx.Client(base_url=api.base, timeout=30, headers=H) as c:
        # --- point queries
        t_lo, t_hi = oracle.times[0] - dt.timedelta(seconds=1), oracle.times[-1] + dt.timedelta(seconds=1)
        for i in range(QUERIES):
            d, q = rnd.choice(DATES), rnd.choice(CCY)
            if i % 2:
                t = rnd.choice(oracle.times) + rnd.choice([-US, dt.timedelta(0), US])
            else:
                t = t_lo + (t_hi - t_lo) * rnd.random()
                t = t.replace(microsecond=t.microsecond)
            exp = oracle.at((d, q), t)
            r = c.get("/v1/rates", params={"provider": "ecb", "quote": q, "from": str(d), "to": str(d), "as_of": t.isoformat()})
            data = r.json()["data"]
            got = Decimal(data[0]["rate"]) if data else None
            checked += 1
            nones += exp is None
            if got != exp:
                mism.append(("rate", str(d), q, t.isoformat(), str(exp), str(got)))
        # --- conversions as of
        conv_checked = 0
        for i in range(QUERIES // 6):
            d = rnd.choice(DATES)
            a, b = rnd.sample(CCY + ["EUR"], 2)
            t = rnd.choice(oracle.times) + rnd.choice([-US, dt.timedelta(0), US])
            amt = Decimal(rnd.randint(1, 10**9)).scaleb(-2) if a != "JPY" else Decimal(rnd.randint(1, 10**9))
            r = c.post("/v1/conversions", json={"from": a, "to": b, "amount": str(amt), "date": str(d), "as_of": t.isoformat()})
            qa = oracle.at((d, a), t) if a != "EUR" else Decimal(1)
            qb = oracle.at((d, b), t) if b != "EUR" else Decimal(1)
            conv_checked += 1
            if qa is None or qb is None:
                ok = r.status_code == 404
                exp, got = "404", str(r.status_code)
            else:
                exp = rounded(Fraction(amt) * Fraction(qb) / Fraction(qa), 0 if b == "JPY" else 2)
                got = r.json().get("result")
                ok = r.status_code == 201 and Decimal(got) == exp and r.json()["rate_date"] == str(d)
            if not ok:
                mism.append(("conversion", str(d), f"{a}->{b}", t.isoformat(), str(exp), str(got)))

        # --- snapshot pagination while restatements land
        stop = threading.Event()
        from common import owner_dsn
        wconn = db.connect(owner_dsn("fxhub_asof"))
        landed = [0]

        def writer():
            wr = random.Random(11)
            while not stop.is_set():
                ingest(wconn, oracle, restatement_payload(wr, oracle))
                landed[0] += 1
                time.sleep(0.01)

        th = threading.Thread(target=writer)
        th.start()
        walk = {"cursor (pinned as_of)": [0, 0], "offset, as_of = now per page (control)": [0, 0]}
        try:
            for _ in range(20):
                params = {"provider": "ecb", "from": str(DATES[0]), "to": str(DATES[-1]), "limit": 7}
                # cursor walk
                rows, r = [], c.get("/v1/rates", params=params).json()
                snap = dt.datetime.fromisoformat(r["as_of"])
                rows += r["data"]
                while r.get("next_cursor"):
                    time.sleep(0.02)
                    r = c.get("/v1/rates", params={**params, "cursor": r["next_cursor"]}).json()
                    rows += r["data"]
                bad = sum(1 for x in rows if Decimal(x["rate"]) != oracle.at((dt.date.fromisoformat(x["date"]), x["quote"]), snap))
                walk["cursor (pinned as_of)"][0] += len(rows)
                walk["cursor (pinned as_of)"][1] += bad + abs(len(rows) - len(DATES) * len(CCY))
                # offset walk, each page reads "now"
                rows, off = [], 0
                r = c.get("/v1/rates", params={**params, "offset": 0}).json()
                snap = dt.datetime.fromisoformat(r["as_of"])
                rows += r["data"]
                while len(r["data"]) == 7:
                    time.sleep(0.02)
                    off += 7
                    r = c.get("/v1/rates", params={**params, "offset": off}).json()
                    rows += r["data"]
                bad = sum(1 for x in rows if Decimal(x["rate"]) != oracle.at((dt.date.fromisoformat(x["date"]), x["quote"]), snap))
                walk["offset, as_of = now per page (control)"][0] += len(rows)
                walk["offset, as_of = now per page (control)"][1] += bad
        finally:
            stop.set()
            th.join()
            wconn.close()

    # --- repeatability while an ingest is in flight (commit held open for 1 s by the test hook)
    inflight = {}
    from common import owner_dsn
    for label, port, src in [("watermark (real API)", 8204, "watermark"), ("now() (control)", 8205, "now")]:
        changed = trials = 0
        with Api("fxhub_asof", port, extra={"fxhub.as-of-source": src}) as api,                 httpx.Client(base_url=api.base, timeout=30, headers=H) as c:
            wconn = db.connect(owner_dsn("fxhub_asof"))
            for k in range(10):
                d = DATES[k]
                payload = {d: {q: (oracle.current((d, q)) * Decimal("1.001")).quantize(Decimal("0.00001")) for q in CCY}}
                store.COMMIT_DELAY_S = 1.0
                th = threading.Thread(target=ingest, args=(wconn, oracle, payload))
                th.start()
                time.sleep(0.4)
                params = {"provider": "ecb", "from": str(d), "to": str(d)}
                first = c.get("/v1/rates", params=params).json()
                th.join()
                store.COMMIT_DELAY_S = 0
                again = c.get("/v1/rates", params={**params, "as_of": first["as_of"]}).json()
                trials += 1
                changed += first["data"] != again["data"]
            wconn.close()
        inflight[label] = (trials, changed)

    out = ["# As-of correctness after restatements", "",
           f"{len(DATES)} dates x {len(CCY)} currencies; {RUNS} restating ingests ({restated} values restated, "
           f"{versions} stored versions before the pagination phase). Oracle built from the payloads the client sent, "
           "timestamped with each run's `recorded_at`.", "",
           "| check | queries | wrong answers |", "|---|---|---|",
           f"| point rate at as_of (half at run boundary t-1us / t / t+1us, half random; {nones} expect 'not yet known') "
           f"| {checked} | {sum(1 for m in mism if m[0] == 'rate')} |",
           f"| conversion at as_of (exact rational reference, HALF_UP) | {conv_checked} | {sum(1 for m in mism if m[0] == 'conversion')} |",
           "", f"Pagination over all 100 cells (limit 7 -> 15 pages, 20 ms between pages) x 20 walks, while a writer "
           f"landed {landed[0]} restating ingests:", "",
           "| walk | rows read | rows not matching the first page's snapshot |", "|---|---|---|"]
    out += [f"| {k} | {v[0]} | {v[1]} |" for k, v in walk.items()]
    out += ["", "Repeatability with an ingest in flight: a restating ingest holds its transaction open for 1 s "
            "(test hook `FXHUB_TEST_COMMIT_DELAY_S`); 0.4 s in, read the date with no as_of; after the commit, read "
            "again with the as_of the first response reported.", "",
            "| as_of source | trials | second read differs from first |", "|---|---|---|"]
    out += [f"| {k} | {t} | {ch} |" for k, (t, ch) in inflight.items()]
    if mism:
        out += ["", "First mismatches:", ""] + [f"- {m}" for m in mism[:10]]
    write("asof.md", "\n".join(out) + "\n")


if __name__ == "__main__":
    main()
