# Tenant isolation

Six tenants with different provider entitlements (`{'t0': {'ecb'}, 't1': {'fawaz'}, 't2': {'erapi'}, 't3': {'fawaz', 'ecb'}, 't4': set(), 't5': {'ecb', 'erapi'}}`), 20000 random requests per run from 32 threads against one API process (Hikari pool 10): rate listings with and without a provider filter, pair rates, provider status, conversions (write) and conversion history (read). After the run, every conversion id is checked against the database's `tenant_id`.

| leak type | real API (SET LOCAL inside one transaction) | control: session-level SET, no transaction |
|---|---|---|
| conversion priced from a provider the tenant is not entitled to | 0 | 11 |
| conversions stored under another tenant than the caller | 0 | 19 |
| history rows belonging to another tenant | 0 | 318 |
| pair rate from a provider the tenant is not entitled to | 0 | 6 |
| provider status rows not entitled | 0 | 7 |
| rate rows from a provider the tenant is not entitled to | 0 | 4223 |
| **total** | **0** | **4584** |

| checked | real API (SET LOCAL inside one transaction) | control: session-level SET, no transaction |
|---|---|---|
| conversions | 3397 | 3397 |
| history reads | 3326 | 3326 |
| history rows | 373008 | 1099059 |
| pair reads | 3364 | 3364 |
| provider lists | 3325 | 3325 |
| rows | 829308 | 830064 |
| unexpected statuses / errors | {} | {'convert 404': 8} |
| wall time (s) | 73.6 | 73.3 |

## Adversarial requests (real API)

| request | expected | got |
|---|---|---|
| t0's cursor replayed by t3 (also entitled to ecb) | 400 | 400 |
| t0's cursor with a different filter | 400 | 400 |
| cursor with one character changed | 400 | 400 |
| no API key | 401 | 401 |
| unknown API key | 401 | 401 |
| read-only key POSTs a conversion | 403 | 403 |
| read-only key reads conversion history | 403 | 403 |
| tenant with no entitlements lists rates (200, empty) | 200 | 200 |
