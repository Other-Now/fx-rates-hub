import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from fxhub import iso4217, providers, validate
from fxhub.model import Batch, PayloadRejected, Row

FIX = Path(__file__).resolve().parents[2] / "fixtures"


def test_ecb_daily_parses_exact_decimals():
    b = providers.parse_ecb((FIX / "ecb-daily.xml").read_bytes())
    assert b.base == "EUR" and len(b.dates) == 1
    usd = next(r for r in b.rows if r.quote == "USD")
    assert isinstance(usd.rate, Decimal) and str(usd.rate) == "1.0907"


def test_fawaz_drops_non_iso_codes_and_keeps_decimal_digits():
    b = providers.parse_fawaz(next((FIX / "fawaz").glob("*.json")).read_bytes())
    codes = {r.quote for r in b.rows}
    assert "AAVE" in b.ignored_codes and "AAVE" not in codes
    assert "XAU" not in codes                    # metal: ISO code but no minor units
    assert all(iso4217.is_tradable(c) for c in codes)
    assert all(isinstance(r.rate, Decimal) for r in b.rows)


def test_erapi_date_from_unix_seconds():
    b = providers.parse_erapi((FIX / "erapi-latest-usd.json").read_bytes())
    assert b.base == "USD" and "USD" not in {r.quote for r in b.rows}


@pytest.mark.parametrize("body,needle", [
    (b'{"date":"2026-01-02","eur":{"usd":1.1,"usd":1.2}}', "appears twice"),
    (b'{"date":"2026-01-02","eur":{"usd":NaN}}', "non-standard constant"),
    (b'{"date":"2026-01-02","eur":{"usd":"1.1"}}', "expected a JSON number"),
    (b'{"date":"2026-01-02","eur":{"usd":true}}', "expected a JSON number"),
    (b'{"date":"2026-13-02","eur":{"usd":1.1}}', "not a calendar date"),
    (b'{"date":"2026-01-02","eur":{"eur":2,"usd":1.1}}', "base currency rate"),
])
def test_fawaz_rejections(body, needle):
    with pytest.raises(PayloadRejected) as e:
        providers.parse_fawaz(body)
    assert any(needle in r for r in e.value.reasons), e.value.reasons


def test_erapi_millisecond_timestamp_is_rejected_not_crash():
    body = b'{"result":"success","base_code":"USD","time_last_update_unix":1796169752000,"rates":{"EUR":0.9}}'
    with pytest.raises(PayloadRejected):
        providers.parse_erapi(body)


def _batch(day, **rates):
    return Batch("t", "EUR", [Row(day, q, Decimal(v)) for q, v in rates.items()])


CORE = dict(USD="1.1", GBP="0.86", JPY="170", CHF="0.94")


def test_core_currency_required():
    d = dt.date(2026, 1, 5)
    r = validate.check(_batch(d, USD="1.1", GBP="0.86", JPY="170"), {}, d)
    assert r and "CHF" in r[0]


def test_move_limits_major_vs_other():
    d0, d1 = dt.date(2026, 1, 5), dt.date(2026, 1, 6)
    prev = {"USD": (d0, Decimal("1.10")), "TRY": (d0, Decimal("40"))}
    ok = _batch(d1, **{**CORE, "USD": "1.15", "TRY": "52"})          # USD +4.4%, TRY +26%
    assert validate.check(ok, prev, d1) == []
    bad = _batch(d1, **{**CORE, "USD": "1.25"})                       # USD +12.8%
    assert any("USD: moved" in r for r in validate.check(bad, prev, d1))
    assert validate.check(bad, prev, d1, accept_moves=True) == []


def test_move_ignored_after_long_gap():
    prev = {"USD": (dt.date(2025, 1, 1), Decimal("1.0"))}
    d = dt.date(2026, 1, 5)
    assert validate.check(_batch(d, **{**CORE, "USD": "1.3"}), prev, d) == []


def test_future_date_rejected():
    d = dt.date(2026, 1, 5)
    assert validate.check(_batch(d + dt.timedelta(days=3), **CORE), {}, d)
