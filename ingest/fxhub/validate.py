"""Semantic checks run on a parsed Batch before anything touches the rates table.

All-or-nothing: one failed check rejects the whole payload, so a half-understood payload can
never land partially. The plausibility thresholds come from results/plausibility.md (ECB history).
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from .model import Batch

CORE = {"USD", "GBP", "JPY", "CHF"}           # every source must quote these every day
MAJORS = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "CZK", "PLN", "SGD", "HKD"}
MAX_MOVE_MAJOR = Decimal("0.10")              # |ln(today / previous)|, day over day
MAX_MOVE_OTHER = Decimal("0.35")
MAX_GAP_DAYS = 10                              # compare only against a value at most this old
MAX_RATE = Decimal("1e9")
FIRST_DATE = dt.date(1999, 1, 4)


def check(batch: Batch, previous: dict[str, tuple[dt.date, Decimal]], today: dt.date,
          accept_moves: bool = False) -> list[str]:
    """Return rejection reasons (empty = accept). `previous` = latest stored value per quote before the batch."""
    reasons: list[str] = []
    if not batch.rows:
        return ["no usable rates in payload"]

    by_date: dict[dt.date, dict[str, Decimal]] = defaultdict(dict)
    for r in batch.rows:
        if r.quote in by_date[r.rate_date]:
            reasons.append(f"{r.rate_date} {r.quote}: duplicate")
        by_date[r.rate_date][r.quote] = r.rate
        if r.rate <= 0:
            reasons.append(f"{r.rate_date} {r.quote}: rate {r.rate} is not positive")
        elif r.rate > MAX_RATE:
            reasons.append(f"{r.rate_date} {r.quote}: rate {r.rate} above {MAX_RATE}")

    for d, rates in by_date.items():
        if d < FIRST_DATE or d > today + dt.timedelta(days=1):
            reasons.append(f"{d}: date outside [{FIRST_DATE}, {today + dt.timedelta(days=1)}]")
        missing = (CORE - {batch.base}) - rates.keys()
        if missing:
            reasons.append(f"{d}: core currencies missing: {sorted(missing)}")
    if reasons or accept_moves:
        return reasons

    # Plausibility: day-over-day move against the previous known value (stored or earlier in the payload).
    series: dict[str, list[tuple[dt.date, Decimal]]] = defaultdict(list)
    for q, (d, v) in previous.items():
        series[q].append((d, v))
    for d in sorted(by_date):
        for q, v in by_date[d].items():
            series[q].append((d, v))
    for q, pts in series.items():
        limit = MAX_MOVE_MAJOR if q in MAJORS else MAX_MOVE_OTHER
        for (d0, a), (d1, b) in zip(pts, pts[1:]):
            if d1 == d0 or (d1 - d0).days > MAX_GAP_DAYS or a <= 0 or b <= 0:
                continue
            move = abs((b / a).ln())
            if move > limit:
                reasons.append(f"{d1} {q}: moved {move * 100:.1f}% (log) from {a} on {d0}; limit {limit * 100:.0f}%")
    return reasons


def log_moves(rows_by_date: dict[dt.date, dict[str, Decimal]]):
    """Yield (date, quote, |ln move|) for consecutive dates; used by bench/plausibility.py."""
    last: dict[str, tuple[dt.date, Decimal]] = {}
    for d in sorted(rows_by_date):
        for q, v in rows_by_date[d].items():
            if q in last and (d - last[q][0]).days <= MAX_GAP_DAYS:
                yield d, q, abs((v / last[q][1]).ln())
            last[q] = (d, v)
