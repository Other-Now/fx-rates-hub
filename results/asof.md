# As-of correctness after restatements

20 dates x 5 currencies; 150 restating ingests (671 values restated, 771 stored versions before the pagination phase). Oracle built from the payloads the client sent, timestamped with each run's `recorded_at`.

| check | queries | wrong answers |
|---|---|---|
| point rate at as_of (half at run boundary t-1us / t / t+1us, half random; 335 expect 'not yet known') | 3000 | 0 |
| conversion at as_of (exact rational reference, HALF_UP) | 500 | 0 |

Pagination over all 100 cells (limit 7 -> 15 pages, 20 ms between pages) x 20 walks, while a writer landed 510 restating ingests:

| walk | rows read | rows not matching the first page's snapshot |
|---|---|---|
| cursor (pinned as_of) | 2000 | 0 |
| offset, as_of = now per page (control) | 2000 | 475 |

Repeatability with an ingest in flight: a restating ingest holds its transaction open for 1 s (test hook `FXHUB_TEST_COMMIT_DELAY_S`); 0.4 s in, read the date with no as_of; after the commit, read again with the as_of the first response reported.

| as_of source | trials | second read differs from first |
|---|---|---|
| watermark (real API) | 10 | 0 |
| now() (control) | 10 | 10 |
