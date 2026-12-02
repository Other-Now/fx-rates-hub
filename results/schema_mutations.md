# Injected schema and content changes

Real payloads for 2026-12-01 (ECB, fawaz) and 2026-12-02 (er-api), each mutated and pushed through `store.ingest` against a fresh database holding the previous days. Run `python bench/schema_mutations.py`.

- harmful mutations rejected: **53 / 53**
- harmless changes accepted: **12 / 12**
- bad rows stored (any stored version for day D that differs from the clean payload): **0** (of 336 rows stored for day D)
- rows written by a run that was not `ok`: **0**
- control, naive loader (float(), no checks) over the same inputs: **675 wrong values** in 22 of 65 payloads (wrong value or nothing parsed at all)

| provider | mutation | expected | outcome | caught by | ok | first reason |
|---|---|---|---|---|---|---|
| ecb | namespace changed | reject | rejected | parser | yes | xml: no <Cube> in namespace http://www.ecb.int/vocabulary/2002-08-01/eurofxref |
| ecb | attribute renamed rate->value | reject | rejected | parser | yes | 2026-12-01: <Cube> without currency/rate attributes {'currency': 'USD', 'value': '1.0907'} |
| ecb | decimal comma | reject | rejected | parser | yes | 2026-12-01 USD: rate '1,0907' is not a plain decimal |
| ecb | units x100 (per 100 units) | reject | rejected | semantic checks | yes | 2026-12-01 AUD: moved 460.1% (log) from 1.6479 on 2026-11-30; limit 10% |
| ecb | rates inverted (EUR per unit) | reject | rejected | semantic checks | yes | 2026-12-01 AUD: moved 99.4% (log) from 1.6479 on 2026-11-30; limit 10% |
| ecb | one major fat-fingered (JPY x10) | reject | rejected | semantic checks | yes | 2026-12-01 JPY: moved 230.5% (log) from 173.91 on 2026-11-30; limit 10% |
| ecb | date format dd.mm.yyyy | reject | rejected | parser | yes | Cube@time: date '01.12.2026' is not YYYY-MM-DD |
| ecb | date 30 days in future | reject | rejected | semantic checks | yes | 2026-12-31: date outside [1999-01-04, 2026-12-03] |
| ecb | core currency dropped (USD) | reject | rejected | semantic checks | yes | 2026-12-01: core currencies missing: ['USD'] |
| ecb | duplicate currency | reject | rejected | parser | yes | 2026-12-01: CHF appears twice |
| ecb | day with no rates | reject | rejected | parser | yes | 2026-12-01: day has no rates |
| ecb | truncated body | reject | rejected | parser | yes | xml: not well-formed (ParseError) |
| ecb | HTML error page with 200 | reject | rejected | parser | yes | xml: no <Cube> in namespace http://www.ecb.int/vocabulary/2002-08-01/eurofxref |
| ecb | rate with thousands separator | reject | rejected | parser | yes | 2026-12-01 USD: rate '1,1.0907' is not a plain decimal |
| ecb | extra attribute | accept | ok | - | yes |  |
| ecb | comment + whitespace | accept | ok | - | yes |  |
| ecb | currencies reordered | accept | ok | - | yes |  |
| ecb | trailing zeros on every rate | accept | ok | - | yes |  |
| fawaz | rates object renamed | reject | rejected | parser | yes | json: base key 'eur' missing (keys: ['EUR', 'date']) |
| fawaz | rates sent as strings | reject | rejected | parser | yes | rates.aave: value '0.01122025' is str, expected a JSON number |
| fawaz | decimal comma strings | reject | rejected | parser | yes | rates.aave: value '0,01122025' is str, expected a JSON number |
| fawaz | units x100 (per 100 units) | reject | rejected | semantic checks | yes | 2026-12-01 AED: moved 460.0% (log) from 4.0090506 on 2026-11-30; limit 35% |
| fawaz | rates inverted (base per quote) | reject | rejected | semantic checks | yes | 2026-12-01 AED: moved 277.2% (log) from 4.0090506 on 2026-11-30; limit 35% |
| fawaz | one major fat-fingered (JPY x10) | reject | rejected | semantic checks | yes | 2026-12-01 JPY: moved 230.0% (log) from 174.30392329 on 2026-11-30; limit 10% |
| fawaz | null values | reject | rejected | parser | yes | rates.chf: value None is NoneType, expected a JSON number |
| fawaz | negative rate | reject | rejected | semantic checks | yes | 2026-12-01 CHF: rate -0.92071395 is not positive |
| fawaz | NaN literal | reject | rejected | parser | yes | json: non-standard constant NaN |
| fawaz | core currency dropped (USD/GBP) | reject | rejected | semantic checks | yes | 2026-12-01: core currencies missing: ['USD'] |
| fawaz | empty rates object | reject | rejected | parser | yes | rates: expected a non-empty object |
| fawaz | duplicate key, different value | reject | rejected | parser | yes | json: key 'chf' appears twice in one object |
| fawaz | truncated body | reject | rejected | parser | yes | json: not valid JSON (JSONDecodeError) |
| fawaz | HTML error page with 200 | reject | rejected | parser | yes | json: not valid JSON (JSONDecodeError) |
| fawaz | wrapped in array | reject | rejected | parser | yes | json: top level is not an object |
| fawaz | codes change case | reject | rejected | parser | yes | rates: key 'AAVE' is not a currency code in the expected case |
| fawaz | date format dd/mm/yyyy | reject | rejected | parser | yes | date: date '01/12/2026' is not YYYY-MM-DD |
| fawaz | date missing | reject | rejected | parser | yes | date: date None is not YYYY-MM-DD |
| fawaz | date 30 days in future | reject | rejected | semantic checks | yes | 2026-12-31: date outside [1999-01-04, 2026-12-03] |
| fawaz | extra top-level field | accept | ok | - | yes |  |
| fawaz | keys reordered | accept | ok | - | yes |  |
| fawaz | extra non-ISO code | accept | ok | - | yes |  |
| fawaz | trailing zeros on every rate | accept | ok | - | yes |  |
| erapi | rates object renamed | reject | rejected | parser | yes | json: 'rates' missing |
| erapi | rates sent as strings | reject | rejected | parser | yes | rates.USD: value '1' is str, expected a JSON number |
| erapi | decimal comma strings | reject | rejected | parser | yes | rates.USD: value '1' is str, expected a JSON number |
| erapi | units x100 (per 100 units) | reject | rejected | semantic checks | yes | 2026-12-02 AED: moved 460.5% (log) from 3.6725 on 2026-12-01; limit 35% |
| erapi | rates inverted (base per quote) | reject | rejected | semantic checks | yes | 2026-12-02 AED: moved 260.2% (log) from 3.6725 on 2026-12-01; limit 35% |
| erapi | one major fat-fingered (JPY x10) | reject | rejected | semantic checks | yes | 2026-12-02 JPY: moved 230.3% (log) from 160.36042 on 2026-12-01; limit 10% |
| erapi | null values | reject | rejected | parser | yes | rates.CHF: value None is NoneType, expected a JSON number |
| erapi | negative rate | reject | rejected | semantic checks | yes | 2026-12-02 CHF: rate -0.845483 is not positive |
| erapi | NaN literal | reject | rejected | parser | yes | json: non-standard constant NaN |
| erapi | core currency dropped (USD/GBP) | reject | rejected | semantic checks | yes | 2026-12-02: core currencies missing: ['GBP'] |
| erapi | empty rates object | reject | rejected | parser | yes | rates: expected a non-empty object |
| erapi | duplicate key, different value | reject | rejected | parser | yes | json: key 'CHF' appears twice in one object |
| erapi | truncated body | reject | rejected | parser | yes | json: not valid JSON (JSONDecodeError) |
| erapi | HTML error page with 200 | reject | rejected | parser | yes | json: not valid JSON (JSONDecodeError) |
| erapi | wrapped in array | reject | rejected | parser | yes | json: top level is not an object |
| erapi | codes change case | reject | rejected | parser | yes | rates: key 'usd' is not a currency code in the expected case |
| erapi | timestamp in milliseconds | reject | rejected | parser | yes | time_last_update_unix Decimal('1796169752000') is not a Unix time in seconds between 2000  |
| erapi | timestamp missing | reject | rejected | parser | yes | time_last_update_unix None is not a Unix time in seconds between 2000 and 2100 |
| erapi | base switched to EUR | reject | rejected | parser | yes | base_code is 'EUR', expected 'USD' |
| erapi | result=error | reject | rejected | parser | yes | result is 'error', expected 'success' |
| erapi | extra top-level field | accept | ok | - | yes |  |
| erapi | keys reordered | accept | ok | - | yes |  |
| erapi | extra non-ISO code | accept | ok | - | yes |  |
| erapi | trailing zeros on every rate | accept | ok | - | yes |  |
