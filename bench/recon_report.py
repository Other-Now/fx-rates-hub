"""How far apart are the sources, and which date alignment is right? Computed from the recorded fixtures.

    python bench/recon_report.py

ECB vs fawaz on the ECB currencies, for fawaz date = ECB date + lag (lag -1..2). The lag with the smallest
typical difference is the alignment reconciliation should use; the distribution at that lag sets the alert
thresholds in fxhub/recon.py.
"""
import datetime as dt
import os
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingest"))
from fxhub import providers, recon, validate  # noqa: E402


def pct(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, int(len(s) * p / 100))]


ecb = {}
for r in providers.parse_ecb((ROOT / "fixtures/ecb-hist.xml").read_bytes()).rows:
    if r.rate_date >= dt.date(2026, 9, 1):
        ecb.setdefault(r.rate_date, {})[r.quote] = r.rate
fz = {}
for f in sorted((ROOT / "fixtures/fawaz").glob("*.json")):
    b = providers.parse_fawaz(f.read_bytes())
    fz[b.rows[0].rate_date] = {r.quote: r.rate for r in b.rows}

out = ["# Cross-provider reconciliation", "",
       f"ECB reference rates vs fawazahmed0/currency-api, {min(fz)} .. {max(fz)}, on the currencies both publish. "
       "Difference = |fawaz / ECB - 1| in basis points.", "",
       "| fawaz date = ECB date + | pairs | median bps | p95 bps | max bps |", "|---|---|---|---|---|"]
best = None
for lag in (-1, 0, 1, 2):
    diffs = []
    for d, er in ecb.items():
        f = fz.get(d + dt.timedelta(days=lag))
        if f:
            diffs += [abs(f[q] / v - 1) * 10000 for q, v in er.items() if q in f]
    med = pct(diffs, 50)
    best = (med, lag, diffs) if best is None or med < best[0] else best
    out.append(f"| {lag:+d} | {len(diffs)} | {med:.1f} | {pct(diffs, 95):.1f} | {max(diffs):.1f} |")

_, lag, _ = best
breach, worst = Counter(), []
for d, er in ecb.items():
    f = fz.get(d + dt.timedelta(days=lag))
    for q, v in (er.items() if f else []):
        if q in f:
            bps = abs(f[q] / v - 1) * 10000
            lim = recon.THRESHOLD_BPS_MAJOR if q in validate.MAJORS else recon.THRESHOLD_BPS_OTHER
            if bps > lim:
                breach[q] += 1
                worst.append((bps, d, q, v, f[q]))
out += ["", f"Best alignment: lag {lag:+d} (same calendar date), which is what reconciliation uses. "
        f"Thresholds: {recon.THRESHOLD_BPS_MAJOR} bps for majors, {recon.THRESHOLD_BPS_OTHER} bps for others. "
        f"Breaches at those thresholds: {sum(breach.values())} ({dict(breach.most_common())}).", "",
        "Largest disagreements:", "", "| bps | date | currency | ECB | fawaz |", "|---|---|---|---|---|"]
for bps, d, q, a, b in sorted(worst, reverse=True)[:8]:
    out.append(f"| {bps:.0f} | {d} | {q} | {a} | {b} |")
out += ["", "The biggest gaps fall on days a currency moved sharply (BRL on 2026-10-26: ECB +10% on the day): "
        "the two sources fix at different times of day, so on volatile days they disagree by hundreds of bps. "
        "That is why disagreements are alerts for a human, not rejections."]
res = Path(os.environ.get("FXHUB_RESULTS_DIR", ROOT / "results"))
res.mkdir(parents=True, exist_ok=True)
(res / "recon.md").write_text("\n".join(out) + "\n", encoding="utf-8")
print("\n".join(out))
