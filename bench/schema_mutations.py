"""Inject schema / content changes into real payloads and check that no bad row reaches fx_rate.

    FXHUB_ADMIN_DB=postgresql://<superuser>@host/postgres python bench/schema_mutations.py

Creates a throwaway database, loads ~10 days of clean history per provider (day D-1 and earlier),
then feeds each mutated version of day D's real payload through the real ingest path.

Invariant checked at the end, over every version ever stored for day D:
    every stored value equals the value in the clean, unmutated payload  ->  "bad rows" must be 0.
A naive loader (float parsing, no checks, take whatever parses) is run over the same inputs as a control.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingest"))
from fxhub import db, providers, store  # noqa: E402
from fxhub.model import PayloadRejected  # noqa: E402

ADMIN = os.environ.get("FXHUB_ADMIN_DB", "postgresql://agentq:agentq@localhost:5433/postgres")
OWNER = os.environ.get("FXHUB_OWNER_DSN_TEMPLATE", "postgresql://fxhub:fxhub@localhost:5433/{db}")
DBNAME = "fxhub_mut"
FIX = ROOT / "fixtures"


# ------------------------------------------------------------------ JSON helpers (Decimal-preserving)

def jload(b: bytes):
    return json.loads(b, parse_float=Decimal, parse_int=Decimal)


def jdump(o) -> str:
    if isinstance(o, dict):
        return "{" + ",".join(json.dumps(k) + ":" + jdump(v) for k, v in o.items()) + "}"
    if isinstance(o, list):
        return "[" + ",".join(jdump(v) for v in o) + "]"
    if isinstance(o, Decimal):
        return str(o)
    return json.dumps(o)


def jmut(fn):
    def apply(b: bytes) -> bytes:
        d = jload(b)
        r = fn(d)
        # mutations either edit d in place or return a replacement object; pop() return values are ignored
        return jdump(r if isinstance(r, dict) else d).encode()
    return apply


def map_rates(doc, key, f, only=None):
    for k, v in list(doc[key].items()):
        if isinstance(v, Decimal) and (only is None or k.upper() in only):
            doc[key][k] = f(k, v)


# ------------------------------------------------------------------ mutation catalogue

def json_mutations(rkey: str, datef: str):
    """rkey = the rates object key ('eur' / 'rates'); datef = the date field."""
    U = (lambda s: s.lower()) if rkey == "eur" else (lambda s: s)
    m = {
        "rates object renamed": jmut(lambda d: {("EUR" if k == "eur" else "conversion_rates" if k == "rates" else k): v
                                                for k, v in d.items()}),
        "rates sent as strings": jmut(lambda d: map_rates(d, rkey, lambda k, v: str(v))),
        "decimal comma strings": jmut(lambda d: map_rates(d, rkey, lambda k, v: str(v).replace(".", ","))),
        "units x100 (per 100 units)": jmut(lambda d: map_rates(d, rkey, lambda k, v: v * 100 if k.upper() not in ("EUR", "USD") else v)),
        "rates inverted (base per quote)": jmut(lambda d: map_rates(d, rkey, lambda k, v: (1 / v) if v else v)),
        "one major fat-fingered (JPY x10)": jmut(lambda d: map_rates(d, rkey, lambda k, v: v * 10, only={"JPY"})),
        "null values": jmut(lambda d: map_rates(d, rkey, lambda k, v: None, only={"GBP", "CHF"})),
        "negative rate": jmut(lambda d: map_rates(d, rkey, lambda k, v: -v, only={"CHF"})),
        "NaN literal": lambda b: re.sub(rb'("%s":)[0-9.eE+-]+' % U("GBP").encode(), rb"\1NaN", b),
        "core currency dropped (USD/GBP)": jmut(lambda d: d[rkey].pop(U("USD") if U("USD") in d[rkey] and rkey == "eur" else U("GBP"))),
        "empty rates object": jmut(lambda d: d.__setitem__(rkey, {})),
        "duplicate key, different value": lambda b: re.sub(rb'("%s":)([0-9.]+)' % U("CHF").encode(),
                                                           rb'\1\2,"%s":9.99' % U("CHF").encode(), b, count=1),
        "truncated body": lambda b: b[: len(b) // 2],
        "HTML error page with 200": lambda b: b"<html><body><h1>Service Unavailable</h1></body></html>",
        "wrapped in array": lambda b: b"[" + b + b"]",
        "codes change case": jmut(lambda d: d.__setitem__(rkey, {(k.swapcase() if k.isalpha() else k): v
                                                                for k, v in d[rkey].items()})),
    }
    if datef == "date":
        m["date format dd/mm/yyyy"] = jmut(lambda d: d.__setitem__("date", dt.date.fromisoformat(d["date"]).strftime("%d/%m/%Y")))
        m["date missing"] = jmut(lambda d: d.pop("date"))
        m["date 30 days in future"] = jmut(lambda d: d.__setitem__("date", str(dt.date.fromisoformat(d["date"]) + dt.timedelta(days=30))))
    else:
        m["timestamp in milliseconds"] = jmut(lambda d: d.__setitem__(datef, d[datef] * 1000))
        m["timestamp missing"] = jmut(lambda d: d.pop(datef))
        m["base switched to EUR"] = jmut(lambda d: d.__setitem__("base_code", "EUR"))
        m["result=error"] = jmut(lambda d: d.__setitem__("result", "error"))
    benign = {
        "extra top-level field": jmut(lambda d: d.__setitem__("disclaimer", "new field")),
        "keys reordered": jmut(lambda d: dict(reversed(list(d.items())))),
        "extra non-ISO code": jmut(lambda d: d[rkey].__setitem__(U("XYZ") if rkey == "rates" else "newcoin", Decimal("42.5"))),
        "trailing zeros on every rate": jmut(lambda d: map_rates(d, rkey, lambda k, v: Decimal(str(v) + ("0" if "." in str(v) else ".0")))),
    }
    return m, benign


def xml_mutations():
    def sub(p, r, count=0):
        return lambda b: re.sub(p, r, b, count=count)

    def scale(f, only=None):
        def apply(b):
            def rep(mo):
                cur, rate = mo.group(1), Decimal(mo.group(2).decode())
                v = f(rate) if only is None or cur.decode() in only else rate
                return b"currency='" + cur + b"' rate='" + format(v.normalize(), "f").encode() + b"'"
            return re.sub(rb"currency='([A-Z]{3})' rate='([0-9.]+)'", rep, b)
        return apply

    m = {
        "namespace changed": sub(rb"eurofxref/2002-08-01|vocabulary/2002-08-01/eurofxref", b"vocabulary/2026-01-01/eurofxref"),
        "attribute renamed rate->value": sub(rb" rate='", b" value='"),
        "decimal comma": sub(rb"rate='([0-9]+)\.([0-9]+)'", rb"rate='\1,\2'"),
        "units x100 (per 100 units)": scale(lambda v: v * 100),
        "rates inverted (EUR per unit)": scale(lambda v: (1 / v).quantize(Decimal("1e-10"))),
        "one major fat-fingered (JPY x10)": scale(lambda v: v * 10, only={"JPY"}),
        "date format dd.mm.yyyy": lambda b: re.sub(rb"time='(\d{4})-(\d{2})-(\d{2})'", rb"time='\3.\2.\1'", b),
        "date 30 days in future": lambda b: re.sub(rb"time='([0-9-]+)'", lambda mo: b"time='" + str(
            dt.date.fromisoformat(mo.group(1).decode()) + dt.timedelta(days=30)).encode() + b"'", b),
        "core currency dropped (USD)": sub(rb"<Cube currency='USD' rate='[0-9.]+'/>", b""),
        "duplicate currency": sub(rb"(<Cube currency='CHF' rate='[0-9.]+'/>)", rb"\1<Cube currency='CHF' rate='0.5'/>"),
        "day with no rates": lambda b: re.sub(rb"(<Cube time='[0-9-]+'>).*?(</Cube>\s*</Cube>)", rb"\1\2", b, flags=re.S),
        "truncated body": lambda b: b[: len(b) // 2],
        "HTML error page with 200": lambda b: b"<html><body><h1>Service Unavailable</h1></body></html>",
        "rate with thousands separator": sub(rb"rate='([0-9]+)\.([0-9]+)'", rb"rate='1,\1.\2'", count=3),
    }
    benign = {
        "extra attribute": sub(rb"<Cube time=", b"<Cube publishedAt='16:00' time="),
        "comment + whitespace": sub(rb"<Cube>", b"<!-- note -->\n\t\t<Cube>"),
        "currencies reordered": lambda b: re.sub(rb"(<Cube currency='USD' rate='[0-9.]+'/>)(\s*)(<Cube currency='JPY' rate='[0-9.]+'/>)",
                                                 rb"\3\2\1", b),
        "trailing zeros on every rate": sub(rb"rate='([0-9.]+)'", rb"rate='\g<1>0'"),
    }
    return m, benign


# ------------------------------------------------------------------ naive control loader

def naive_parse(pid: str, body: bytes) -> dict[str, float]:
    """What a quick script would do: float() everything that looks like a rate; no checks."""
    out: dict[str, float] = {}
    try:
        if pid == "ecb":
            for c, r in re.findall(rb"currency='([A-Za-z]{3})' (?:rate|value)='([^']+)'", body):
                try:
                    out[c.decode().upper()] = float(r.decode().replace(",", "."))
                except ValueError:
                    pass
        else:
            d = json.loads(body)
            if isinstance(d, list):
                d = d[0]
            rates = d.get("eur") or d.get("EUR") or d.get("rates") or d.get("conversion_rates") or {}
            for k, v in rates.items():
                try:
                    out[k.upper()] = float(str(v).replace(",", "."))
                except (TypeError, ValueError):
                    pass
    except Exception:  # noqa: BLE001
        pass
    return out


# ------------------------------------------------------------------ setup

def ecb_xml(days: dict) -> bytes:
    cubes = "".join(f"<Cube time='{d}'>" + "".join(f"<Cube currency='{q}' rate='{r}'/>" for q, r in rates.items())
                    + "</Cube>" for d, rates in sorted(days.items(), reverse=True))
    return (f"<?xml version='1.0' encoding='UTF-8'?><gesmes:Envelope xmlns:gesmes='http://www.gesmes.org/xml/2002-08-01' "
            f"xmlns='{providers.ECB_NS}'><Cube>{cubes}</Cube></gesmes:Envelope>").encode()


def fresh_db() -> psycopg.Connection:
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f"drop database if exists {DBNAME} with (force)")
        a.execute(f"create database {DBNAME} owner fxhub")
    conn = db.connect(OWNER.format(db=DBNAME))
    db.migrate(conn)
    return conn


def main() -> None:
    import logging
    logging.disable(logging.CRITICAL)
    conn = fresh_db()
    ecb_daily = (FIX / "ecb-daily.xml").read_bytes()
    D = providers.parse_ecb(ecb_daily).rows[0].rate_date
    hist = providers.parse_ecb((FIX / "ecb-hist.xml").read_bytes())
    days: dict = {}
    for r in hist.rows:
        if D - dt.timedelta(days=14) <= r.rate_date < D:
            days.setdefault(r.rate_date, {})[r.quote] = r.rate
    assert store.ingest(conn, providers.PROVIDERS["ecb"], ecb_xml(days)).status == "ok"

    fz_clean = (FIX / "fawaz" / f"{D}.json").read_bytes()
    for i in range(10, 0, -1):
        f = FIX / "fawaz" / f"{D - dt.timedelta(days=i)}.json"
        assert store.ingest(conn, providers.PROVIDERS["fawaz"], f.read_bytes()).status == "ok"

    er_clean = (FIX / "erapi-latest-usd.json").read_bytes()
    er_prev = jload(er_clean)
    er_prev["time_last_update_unix"] -= 86400
    assert store.ingest(conn, providers.PROVIDERS["erapi"], jdump(er_prev).encode()).status == "ok"
    D_er = providers.parse_erapi(er_clean).rows[0].rate_date

    cases = []
    xm, xb = xml_mutations()
    cases += [("ecb", ecb_daily, n, f, False) for n, f in xm.items()] + [("ecb", ecb_daily, n, f, True) for n, f in xb.items()]
    fm, fb = json_mutations("eur", "date")
    cases += [("fawaz", fz_clean, n, f, False) for n, f in fm.items()] + [("fawaz", fz_clean, n, f, True) for n, f in fb.items()]
    em, eb = json_mutations("rates", "time_last_update_unix")
    cases += [("erapi", er_clean, n, f, False) for n, f in em.items()] + [("erapi", er_clean, n, f, True) for n, f in eb.items()]

    truth = {p: {r.quote: r.rate for r in providers.PROVIDERS[p].parse(b).rows}
             for p, b in [("ecb", ecb_daily), ("fawaz", fz_clean), ("erapi", er_clean)]}
    dates = {"ecb": D, "fawaz": D, "erapi": D_er}

    rows, naive_bad, naive_cases = [], 0, 0
    for pid, clean, name, fn, benign in cases:
        body = fn(clean)
        assert body != clean or name == "keys reordered", f"mutation {pid}/{name} did nothing"
        try:
            providers.PROVIDERS[pid].parse(body)
            layer = "semantic checks"
        except PayloadRejected:
            layer = "parser"
        r = store.ingest(conn, providers.PROVIDERS[pid], body, today=dt.date(2026, 12, 2))
        if r.status == "ok":
            layer = "-"
        ok = (r.status == "ok") == benign
        rows.append((pid, name, "accept" if benign else "reject", r.status, layer, ok,
                     (r.reasons or [""])[0][:90]))
        nv = naive_parse(pid, body)
        bad = sum(1 for q, v in nv.items() if q in truth[pid] and abs(v / float(truth[pid][q]) - 1) > 1e-9)
        naive_bad += bad
        naive_cases += bad > 0 or (not nv)
    # Invariant: every version ever stored for day D equals the clean value.
    bad_rows, stored = 0, 0
    for pid in truth:
        for q, rate in conn.execute("select quote, rate from fx_rate where provider = %s and rate_date = %s",
                                    (pid, dates[pid])):
            stored += 1
            if rate != truth[pid][q.strip()]:
                bad_rows += 1
    rejected_rows = conn.execute("select count(*) from fx_rate f join ingest_run r on r.id = f.run_id "
                                 "where r.status <> 'ok'").fetchone()[0]
    n_harm = sum(1 for c in cases if not c[4])
    caught = sum(1 for r in rows if r[2] == "reject" and r[3] == "rejected")
    n_ben = len(cases) - n_harm
    accepted = sum(1 for r in rows if r[2] == "accept" and r[3] == "ok")

    out = ["# Injected schema and content changes", "",
           f"Real payloads for {D} (ECB, fawaz) and {D_er} (er-api), each mutated and pushed through `store.ingest` "
           f"against a fresh database holding the previous days. Run `python bench/schema_mutations.py`.", "",
           f"- harmful mutations rejected: **{caught} / {n_harm}**",
           f"- harmless changes accepted: **{accepted} / {n_ben}**",
           f"- bad rows stored (any stored version for day D that differs from the clean payload): **{bad_rows}** "
           f"(of {stored} rows stored for day D)",
           f"- rows written by a run that was not `ok`: **{rejected_rows}**",
           f"- control, naive loader (float(), no checks) over the same inputs: **{naive_bad} wrong values** "
           f"in {naive_cases} of {len(cases)} payloads (wrong value or nothing parsed at all)", "",
           "| provider | mutation | expected | outcome | caught by | ok | first reason |", "|---|---|---|---|---|---|---|"]
    for pid, name, exp, st, layer, ok, why in rows:
        out.append(f"| {pid} | {name} | {exp} | {st} | {layer} | {'yes' if ok else '**NO**'} | {why.replace('|', '/')} |")
    OUT = Path(os.environ.get("FXHUB_RESULTS_DIR", ROOT / "results"))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "schema_mutations.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out[:10]))
    for r in rows:
        if not r[5]:
            print("FAILED:", r)
    conn.close()
    sys.exit(0 if caught == n_harm and accepted == n_ben and bad_rows == 0 and rejected_rows == 0 else 1)


if __name__ == "__main__":
    main()
