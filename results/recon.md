# Cross-provider reconciliation

ECB reference rates vs fawazahmed0/currency-api, 2026-09-23 .. 2026-12-01, on the currencies both publish. Difference = |fawaz / ECB - 1| in basis points.

| fawaz date = ECB date + | pairs | median bps | p95 bps | max bps |
|---|---|---|---|---|
| -1 | 1421 | 22.7 | 96.1 | 1067.2 |
| +0 | 1450 | 13.7 | 51.0 | 1066.0 |
| +1 | 1450 | 14.0 | 67.0 | 379.3 |
| +2 | 1450 | 23.0 | 103.5 | 479.2 |

Best alignment: lag +0 (same calendar date), which is what reconciliation uses. Thresholds: 50 bps for majors, 150 bps for others. Breaches at those thresholds: 18 ({'NOK': 4, 'JPY': 4, 'BRL': 3, 'CHF': 3, 'USD': 1, 'HKD': 1, 'SEK': 1, 'PLN': 1}).

Largest disagreements:

| bps | date | currency | ECB | fawaz |
|---|---|---|---|---|
| 1066 | 2026-10-26 | BRL | 6.2523 | 5.58581161 |
| 455 | 2026-10-05 | BRL | 5.5849 | 5.83886526 |
| 293 | 2026-11-27 | BRL | 6.0246 | 6.20098218 |
| 78 | 2026-10-22 | JPY | 175.97 | 177.33447906 |
| 77 | 2026-11-02 | NOK | 10.3775 | 10.29796992 |
| 76 | 2026-11-06 | NOK | 10.526 | 10.44582341 |
| 73 | 2026-11-03 | NOK | 10.3185 | 10.39383198 |
| 64 | 2026-09-28 | JPY | 178.5 | 179.64721177 |

The biggest gaps fall on days a currency moved sharply (BRL on 2026-10-26: ECB +10% on the day): the two sources fix at different times of day, so on volatile days they disagree by hundreds of bps. That is why disagreements are alerts for a human, not rejections.
