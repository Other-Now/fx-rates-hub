# Plausibility thresholds vs genuine ECB history

ECB reference rates 2010-01-04 .. 2026-12-01: 4332 fixing days, 126385 day-over-day moves (|ln(today/previous)|, previous = last fix within 10 days).

| rule | genuine days rejected | moves rejected |
|---|---|---|
| flat 5% | 43 | 47 |
| flat 10% | 10 | 10 |
| flat 20% | 3 | 3 |
| majors 10% / others 35% (used) | 1 | 1 |

Largest genuine moves (top 15):

| date | currency | move (log %) | major? |
|---|---|---|---|
| 2021-12-21 | TRY | 30.9 |  |
| 2022-02-28 | RUB | 22.1 |  |
| 2014-12-16 | RUB | 20.2 |  |
| 2015-01-15 | CHF | 15.6 | yes |
| 2018-08-13 | TRY | 12.6 |  |
| 2021-11-23 | TRY | 10.9 |  |
| 2014-12-17 | RUB | 10.8 |  |
| 2021-12-23 | TRY | 10.6 |  |
| 2026-10-26 | BRL | 10.2 |  |
| 2018-08-10 | TRY | 10.1 |  |
| 2020-03-09 | RUB | 9.4 |  |
| 2014-12-22 | RUB | 8.9 |  |
| 2015-09-25 | BRL | 8.7 |  |
| 2021-03-22 | TRY | 8.6 |  |
| 2014-12-18 | RUB | 8.5 |  |
