"""Cross-provider reconciliation: after each ingest, compare providers on the same rate_date.

Every provider's rates are put on one footing first: units of quote per 1 EUR. A USD-based provider's
q_usd(X) becomes q_usd(X) / q_usd(EUR). Disagreements above the threshold are written to recon_alert and
exported as a metric. They are alerts, not rejections: sources fix at different times of day
(ECB at 14:15 CET, the others at their own snapshot), so some spread is normal. results/recon.md has the
measured distribution behind the thresholds.
"""
from __future__ import annotations

import datetime as dt
import itertools
import logging
from collections import defaultdict
from decimal import Decimal

from . import obs, validate

log = logging.getLogger("fxhub.recon")

THRESHOLD_BPS_MAJOR = Decimal(50)
THRESHOLD_BPS_OTHER = Decimal(150)


def eur_normalised(conn, dates: list[dt.date]) -> dict[str, dict[dt.date, dict[str, Decimal]]]:
    """provider -> date -> quote -> units of quote per 1 EUR (current version of each rate)."""
    raw: dict[str, dict[dt.date, dict[str, Decimal]]] = defaultdict(lambda: defaultdict(dict))
    bases: dict[str, str] = {}
    for p, base, q, d, r in conn.execute(
            """select distinct on (provider, quote, rate_date) provider, base, quote, rate_date, rate
               from fx_rate where rate_date = any(%s)
               order by provider, quote, rate_date, recorded_at desc""", (dates,)):
        raw[p][d][q.strip()] = r
        bases[p] = base.strip()
    out: dict[str, dict[dt.date, dict[str, Decimal]]] = defaultdict(dict)
    for p, by_date in raw.items():
        base = bases[p]
        for d, rates in by_date.items():
            if base == "EUR":
                out[p][d] = dict(rates)
            elif "EUR" in rates:
                eur = rates["EUR"]                       # units of EUR per 1 base
                norm = {q: v / eur for q, v in rates.items() if q != "EUR"}
                norm[base] = 1 / eur
                out[p][d] = norm
    return out


def reconcile(conn, dates: list[dt.date]) -> int:
    data = eur_normalised(conn, dates)
    breaches = 0
    worst: dict[str, Decimal] = {}
    with conn.transaction():
        for a, b in itertools.combinations(sorted(data), 2):
            for d in set(data[a]) & set(data[b]):
                ra, rb = data[a][d], data[b][d]
                for q in ra.keys() & rb.keys():
                    diff = abs(ra[q] / rb[q] - 1) * 10000
                    worst[q] = max(worst.get(q, Decimal(0)), diff)
                    limit = THRESHOLD_BPS_MAJOR if q in validate.MAJORS else THRESHOLD_BPS_OTHER
                    if diff > limit:
                        breaches += 1
                        conn.execute(
                            """insert into recon_alert (rate_date, quote, provider_a, provider_b, rate_a_eur, rate_b_eur, diff_bps)
                               values (%s, %s, %s, %s, %s, %s, %s)
                               on conflict (rate_date, quote, provider_a, provider_b) do update
                               set rate_a_eur = excluded.rate_a_eur, rate_b_eur = excluded.rate_b_eur,
                                   diff_bps = excluded.diff_bps, detected_at = clock_timestamp()""",
                            (d, q, a, b, ra[q], rb[q], round(diff, 2)))
    for q, v in worst.items():
        obs.RECON_DIFF.labels(q).set(float(v))
    if breaches:
        obs.RECON_BREACHES.inc(breaches)
        log.warning("reconciliation breaches", extra={"breaches": breaches, "dates": len(dates)})
    return breaches
