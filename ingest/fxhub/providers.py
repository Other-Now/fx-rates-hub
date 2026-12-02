"""The three sources: where to fetch, and how to turn the raw bytes into a Batch.

Parsing is strict about *structure* (anything unexpected rejects the whole payload) and lenient
only about one thing: currency codes that are not active ISO 4217 codes (crypto, metals, withdrawn
codes) are dropped and counted, because two of the three sources always send some.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Callable

import defusedxml.ElementTree as DET
import httpx

from . import iso4217
from .model import Batch, PayloadRejected, Row

ECB_NS = "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"
DECIMAL_LITERAL = re.compile(r"^[0-9]+(\.[0-9]+)?$")
MAX_BYTES = 20 * 1024 * 1024
TS_MIN, TS_MAX = 946684800, 4102444800        # 2000-01-01 .. 2100-01-01, seconds


class FetchError(Exception):
    pass


@dataclass(frozen=True)
class Provider:
    id: str
    base: str
    url: Callable[[str | None], str]          # tag (None = latest, "hist", "hist-90d", or an ISO date) -> URL
    parse: Callable[[bytes], Batch]
    has_history_by_date: bool


def _iso_date(s, reasons: list[str], where: str) -> dt.date | None:
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        reasons.append(f"{where}: date {s!r} is not YYYY-MM-DD")
        return None
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        reasons.append(f"{where}: date {s!r} is not a calendar date")
        return None


def _keep_code(code: str, batch: Batch) -> bool:
    if code == batch.base:
        return False
    if not iso4217.is_tradable(code):
        batch.ignored_codes.add(code)
        return False
    return True


# ------------------------------------------------------------------ ECB

def parse_ecb(body: bytes) -> Batch:
    reasons: list[str] = []
    try:
        root = DET.fromstring(body)
    except Exception as e:  # noqa: BLE001 - any parse failure is a rejection
        raise PayloadRejected([f"xml: not well-formed ({type(e).__name__})"])
    outer = root.find(f"{{{ECB_NS}}}Cube")
    if outer is None:
        raise PayloadRejected([f"xml: no <Cube> in namespace {ECB_NS}"])
    days = outer.findall(f"{{{ECB_NS}}}Cube")
    if not days:
        raise PayloadRejected(["xml: no day <Cube time=...> elements"])
    batch = Batch("ecb", "EUR", [])
    for day in days:
        d = _iso_date(day.get("time"), reasons, "Cube@time")
        if d is None:
            continue
        seen: set[str] = set()
        for c in day.findall(f"{{{ECB_NS}}}Cube"):
            code, rate = c.get("currency"), c.get("rate")
            if code is None or rate is None:
                reasons.append(f"{d}: <Cube> without currency/rate attributes {dict(c.attrib)}")
                continue
            if not re.fullmatch(r"[A-Z]{3}", code):
                reasons.append(f"{d}: currency {code!r} is not three upper-case letters")
                continue
            if code in seen:
                reasons.append(f"{d}: {code} appears twice")
                continue
            seen.add(code)
            if not DECIMAL_LITERAL.match(rate):
                reasons.append(f"{d} {code}: rate {rate!r} is not a plain decimal")
                continue
            if _keep_code(code, batch):
                batch.rows.append(Row(d, code, Decimal(rate)))
        if not seen:
            reasons.append(f"{d}: day has no rates")
    if reasons:
        raise PayloadRejected(reasons)
    return batch


# ------------------------------------------------------------------ JSON helpers

def _no_duplicate_keys(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            # json.loads would silently keep the last one
            raise PayloadRejected([f"json: key {k!r} appears twice in one object"])
        d[k] = v
    return d


def _reject_constant(name):
    raise PayloadRejected([f"json: non-standard constant {name}"])


def _load_json(body: bytes) -> object:
    try:
        # Never let a rate pass through a binary float.
        return json.loads(body, parse_float=Decimal, parse_int=Decimal,
                          parse_constant=_reject_constant, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, UnicodeDecodeError) as e:
        raise PayloadRejected([f"json: not valid JSON ({type(e).__name__})"])


def _rate_map(m, d: dt.date, batch: Batch, reasons: list[str], lower: bool) -> None:
    if not isinstance(m, dict) or not m:
        reasons.append("rates: expected a non-empty object")
        return
    for k, v in m.items():
        if not isinstance(k, str) or not re.fullmatch(r"[a-z]{3,}" if lower else r"[A-Z]{3}", k):
            # fawaz also lists crypto tickers of other lengths ("1inch", "shib"); skip those quietly
            if lower and isinstance(k, str) and re.fullmatch(r"[a-z0-9]+", k):
                batch.ignored_codes.add(k.upper())
                continue
            reasons.append(f"rates: key {k!r} is not a currency code in the expected case")
            continue
        code = k.upper()
        if isinstance(v, bool) or not isinstance(v, Decimal):
            reasons.append(f"rates.{k}: value {v!r} is {type(v).__name__}, expected a JSON number")
            continue
        if not v.is_finite():
            reasons.append(f"rates.{k}: not finite")
            continue
        if code == batch.base and v != 1:
            reasons.append(f"rates.{k}: base currency rate is {v}, expected 1")
            continue
        if _keep_code(code, batch):
            batch.rows.append(Row(d, code, v))


# ------------------------------------------------------------------ fawazahmed0/currency-api (EUR base)

def parse_fawaz(body: bytes) -> Batch:
    doc = _load_json(body)
    reasons: list[str] = []
    if not isinstance(doc, dict):
        raise PayloadRejected(["json: top level is not an object"])
    batch = Batch("fawaz", "EUR", [])
    d = _iso_date(doc.get("date"), reasons, "date")
    if "eur" not in doc:
        reasons.append(f"json: base key 'eur' missing (keys: {sorted(doc)[:6]})")
    elif d is not None:
        _rate_map(doc["eur"], d, batch, reasons, lower=True)
    if reasons:
        raise PayloadRejected(reasons)
    return batch


# ------------------------------------------------------------------ open.er-api.com (USD base)

def parse_erapi(body: bytes) -> Batch:
    doc = _load_json(body)
    reasons: list[str] = []
    if not isinstance(doc, dict):
        raise PayloadRejected(["json: top level is not an object"])
    if doc.get("result") != "success":
        reasons.append(f"result is {doc.get('result')!r}, expected 'success'")
    if doc.get("base_code") != "USD":
        reasons.append(f"base_code is {doc.get('base_code')!r}, expected 'USD'")
    ts = doc.get("time_last_update_unix")
    if not isinstance(ts, Decimal) or ts != ts.to_integral_value() or not (TS_MIN <= ts <= TS_MAX):
        # range check first: a millisecond timestamp would otherwise crash fromtimestamp()
        reasons.append(f"time_last_update_unix {ts!r} is not a Unix time in seconds between 2000 and 2100")
        d = None
    else:
        d = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).date()
    batch = Batch("erapi", "USD", [])
    if "rates" not in doc:
        reasons.append("json: 'rates' missing")
    elif d is not None and not reasons:
        _rate_map(doc["rates"], d, batch, reasons, lower=False)
    if reasons:
        raise PayloadRejected(reasons)
    return batch


# ------------------------------------------------------------------ registry

def _env(pid: str, default: str) -> str:
    return os.environ.get(f"FXHUB_URL_{pid.upper()}", default)


def _ecb_url(tag: str | None) -> str:
    base = _env("ecb", "https://www.ecb.europa.eu/stats/eurofxref")
    name = {None: "eurofxref-daily", "hist": "eurofxref-hist", "hist-90d": "eurofxref-hist-90d"}[tag]
    return f"{base}/{name}.xml"


def _fawaz_url(tag: str | None) -> str:
    base = _env("fawaz", "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api")
    return f"{base}@{tag or 'latest'}/v1/currencies/eur.min.json"


def _erapi_url(tag: str | None) -> str:
    if tag:
        raise ValueError("open.er-api.com free tier has no history")
    return _env("erapi", "https://open.er-api.com/v6/latest") + "/USD"


PROVIDERS: dict[str, Provider] = {
    "ecb": Provider("ecb", "EUR", _ecb_url, parse_ecb, has_history_by_date=False),
    "fawaz": Provider("fawaz", "EUR", _fawaz_url, parse_fawaz, has_history_by_date=True),
    "erapi": Provider("erapi", "USD", _erapi_url, parse_erapi, has_history_by_date=False),
}


def fetch(url: str, client: httpx.Client | None = None) -> bytes:
    own = client is None
    client = client or httpx.Client(timeout=20.0, follow_redirects=True,
                                    headers={"User-Agent": "fx-rates-hub/0.1"})
    try:
        last: Exception | None = None
        for _ in range(3):
            try:
                r = client.get(url)
                if r.status_code != 200:
                    raise FetchError(f"HTTP {r.status_code} from {url}")
                if len(r.content) > MAX_BYTES:
                    raise FetchError(f"{len(r.content)} bytes from {url}, limit {MAX_BYTES}")
                return r.content
            except (httpx.HTTPError, FetchError) as e:
                last = e
        raise FetchError(str(last)) from last
    finally:
        if own:
            client.close()
