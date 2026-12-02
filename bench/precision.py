"""Conversion precision: the API against an exact rational reference, plus two common shortcuts as controls.

    python bench/precision.py [n]

Random (provider, date, from, to, amount, rounding) over real ECB (1999-2026), fawaz and er-api rates.
Amounts are log-uniform from 0.01 to 1e12 at the source currency's minor units. The reference computes
amount * q(to) / q(from) as an exact Fraction and rounds it exactly (HALF_UP or HALF_EVEN) to the target's
ISO 4217 minor units. A "precision error" is any result that differs from the reference in the last digit.
"""
from __future__ import annotations

import json
import math
import random
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from pathlib import Path

import httpx

from common import ROOT, Api, fresh_db, write
from fxhub import db, providers, store  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
FIX = ROOT / "fixtures"
ISO = {c: v["minor"] for c, v in json.loads((ROOT / "ingest/fxhub/data/iso4217.json").read_text())["currencies"].items()
       if v["active"] and v["minor"] is not None}


def exact_round(x: Fraction, scale: int, mode: str) -> Decimal:
    q = x * 10 ** scale
    fl = q.numerator // q.denominator
    rem = q - fl
    if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and (mode == "HALF_UP" or fl % 2 == 1)):
        fl += 1
    return Decimal(fl).scaleb(-scale)


def main():
    import logging
    logging.disable(logging.CRITICAL)
    conn = fresh_db("fxhub_prec")
    store.ingest(conn, providers.PROVIDERS["ecb"], (FIX / "ecb-hist.xml").read_bytes(), accept_moves=True)
    for f in sorted((FIX / "fawaz").glob("*.json"))[-15:]:
        store.ingest(conn, providers.PROVIDERS["fawaz"], f.read_bytes())
    store.ingest(conn, providers.PROVIDERS["erapi"], (FIX / "erapi-latest-usd.json").read_bytes())
    _, key = db.add_tenant(conn, "prec", ["ecb", "fawaz", "erapi"], sorted(db.SCOPES))

    rates: dict = {}
    for p, base, q, d, r in conn.execute("select provider, base, quote, rate_date, rate from fx_rate"):
        rates.setdefault((p, d), {base: Decimal(1)})[q] = r
    keys = sorted(rates)
    rnd = random.Random(42)
    cases = []
    for i in range(N):
        p, d = rnd.choice(keys)
        ccy = [c for c in rates[(p, d)] if c in ISO]
        a, b = rnd.sample(ccy, 2)
        amt = Decimal(int(10 ** rnd.uniform(0, 14))).scaleb(-ISO[a]) if ISO[a] else Decimal(int(10 ** rnd.uniform(0, 12)))
        cases.append((p, d, a, b, amt, "HALF_UP" if i % 2 else "HALF_EVEN"))

    results: list = [None] * N
    local = threading.local()

    with Api("fxhub_prec", 8206) as api:
        def one(i):
            if not hasattr(local, "c"):
                local.c = httpx.Client(base_url=api.base, timeout=30, headers={"X-API-Key": key})
            p, d, a, b, amt, mode = cases[i]
            r = local.c.post("/v1/conversions", json={"from": a, "to": b, "amount": str(amt), "date": str(d),
                                                      "provider": p, "rounding": mode})
            results[i] = (r.status_code, r.json())
        with ThreadPoolExecutor(16) as ex:
            list(ex.map(one, range(N)))

    err = Counter()
    worst = Counter()
    examples = []
    ok_status = 0
    for (p, d, a, b, amt, mode), (st, body) in zip(cases, results):
        qa, qb = rates[(p, d)][a], rates[(p, d)][b]
        scale = ISO[b]
        ref = exact_round(Fraction(amt) * Fraction(qb) / Fraction(qa), scale, mode)
        unit = Decimal(1).scaleb(-scale)
        if st != 201:
            err["api: non-201"] += 1
            continue
        ok_status += 1
        got = Decimal(body["result"])
        if got != ref or body["rate_date"] != str(d):
            err["api"] += 1
            examples.append((p, str(d), a, b, str(amt), mode, str(ref), str(got)))
        # control 1: binary floating point, rounded with Python's round()
        f = round(float(amt) * float(qb) / float(qa), scale)
        fd = Decimal(repr(f)).quantize(unit, rounding=ROUND_HALF_EVEN) if math.isfinite(f) else None
        if fd != ref:
            err["float64"] += 1
            worst["float64"] = max(worst["float64"], abs((fd - ref) / unit) if fd is not None else 0)
        # control 2: cross rate rounded to 6 decimals first (what many rate APIs return), then multiplied
        cross = (Decimal(qb) / Decimal(qa)).quantize(Decimal("1e-6"), rounding=ROUND_HALF_EVEN)
        c2 = exact_round(Fraction(amt) * Fraction(cross), scale, mode)
        if c2 != ref:
            err["cross6"] += 1
            worst["cross6"] = max(worst["cross6"], abs((c2 - ref) / unit))

    out = ["# Conversion precision", "",
           f"{N} random conversions through `POST /v1/conversions` (16 threads) over real rates: ECB 1999-2026, "
           "fawaz (15 days), er-api (1 day). Amounts log-uniform 0.01..1e12 at the source currency's minor units; "
           "half the requests HALF_UP, half HALF_EVEN. Reference: exact rational arithmetic, rounded once to the "
           "target currency's ISO 4217 minor units.", "",
           "| method | results that differ from the reference | worst error (minor units) |", "|---|---|---|",
           f"| **API** (BigDecimal: exact multiply, one correctly rounded divide) | **{err['api']}** of {ok_status} | 0 |"
           if not err["api"] else f"| API | {err['api']} of {ok_status} | see examples |",
           f"| control: float64 multiply/divide, then round() | {err['float64']} | {worst['float64']:.0f} |",
           f"| control: cross rate rounded to 6 dp, then multiply | {err['cross6']} | {worst['cross6']:.4g} |",
           "", f"Non-201 responses: {err['api: non-201']}."]
    if examples:
        out += ["", "API mismatches (first 10):", ""] + [f"- {e}" for e in examples[:10]]
    write("precision.md", "\n".join(out) + "\n")


if __name__ == "__main__":
    main()
