# Conversion precision

20000 random conversions through `POST /v1/conversions` (16 threads) over real rates: ECB 1999-2026, fawaz (15 days), er-api (1 day). Amounts log-uniform 0.01..1e12 at the source currency's minor units; half the requests HALF_UP, half HALF_EVEN. Reference: exact rational arithmetic, rounded once to the target currency's ISO 4217 minor units.

| method | results that differ from the reference | worst error (minor units) |
|---|---|---|
| **API** (BigDecimal: exact multiply, one correctly rounded divide) | **0** of 20000 | 0 |
| control: float64 multiply/divide, then round() | 75 | 95 |
| control: cross rate rounded to 6 dp, then multiply | 10562 | 4.800e+7 |

Non-201 responses: 0.
