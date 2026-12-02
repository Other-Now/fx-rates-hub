"""How many *genuine* ECB fixes would the day-over-day plausibility rule reject?

    python bench/plausibility.py [fixtures/ecb-hist.xml] [since]

Runs the parser + the move check over the ECB history and lists every move above the thresholds,
so the thresholds in fxhub/validate.py are chosen from data, not guessed.
"""
import datetime as dt
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from fxhub import providers, validate  # noqa: E402

path = sys.argv[1] if len(sys.argv) > 1 else "fixtures/ecb-hist.xml"
since = dt.date.fromisoformat(sys.argv[2] if len(sys.argv) > 2 else "2010-01-01")
batch = providers.parse_ecb(Path(path).read_bytes())
by_date = defaultdict(dict)
for r in batch.rows:
    if r.rate_date >= since:
        by_date[r.rate_date][r.quote] = r.rate
moves = list(validate.log_moves(by_date))
n_days, n_pts = len(by_date), len(moves)

out = [f"# Plausibility thresholds vs genuine ECB history", "",
       f"ECB reference rates {min(by_date)} .. {max(by_date)}: {n_days} fixing days, {n_pts} day-over-day moves "
       f"(|ln(today/previous)|, previous = last fix within {validate.MAX_GAP_DAYS} days).", "",
       "| rule | genuine days rejected | moves rejected |", "|---|---|---|"]
for label, maj, oth in [("flat 5%", "0.05", "0.05"), ("flat 10%", "0.10", "0.10"), ("flat 20%", "0.20", "0.20"),
                        ("majors 10% / others 35% (used)", str(validate.MAX_MOVE_MAJOR), str(validate.MAX_MOVE_OTHER))]:
    maj, oth = Decimal(maj), Decimal(oth)
    hit = [(d, q, m) for d, q, m in moves if m > (maj if q in validate.MAJORS else oth)]
    out.append(f"| {label} | {len({d for d, _, _ in hit})} | {len(hit)} |")
out += ["", "Largest genuine moves (top 15):", "", "| date | currency | move (log %) | major? |", "|---|---|---|---|"]
for d, q, m in sorted(moves, key=lambda x: -x[2])[:15]:
    out.append(f"| {d} | {q} | {m * 100:.1f} | {'yes' if q in validate.MAJORS else ''} |")
import os
OUT = Path(os.environ.get("FXHUB_RESULTS_DIR", "results"))
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "plausibility.md").write_text("\n".join(out) + "\n", encoding="utf-8")
print("\n".join(out))
