-- fx-rates-hub schema. Applied by `fxhub migrate` (Python) as the owner role.

create table provider (
    id          text primary key,
    base        text not null check (base ~ '^[A-Z]{3}$'),
    stale_after interval not null
);

insert into provider (id, base, stale_after) values
    ('ecb',   'EUR', interval '30 hours'),   -- one fix per TARGET business day, ~16:00 CET
    ('fawaz', 'EUR', interval '30 hours'),
    ('erapi', 'USD', interval '30 hours');

-- Last fetch outcome per provider. "Stale" = no *accepted* payload within provider.stale_after.
create table provider_status (
    provider             text primary key references provider,
    last_attempt_at      timestamptz,
    last_success_at      timestamptz,
    last_error_at        timestamptz,
    last_error           text,
    consecutive_failures int not null default 0
);
insert into provider_status (provider) select id from provider;

create table ingest_run (
    id             bigint generated always as identity primary key,
    provider       text not null references provider,
    started_at     timestamptz not null default clock_timestamp(),
    finished_at    timestamptz,
    status         text not null check (status in ('running', 'ok', 'rejected', 'failed')),
    rows_seen      int,
    rows_inserted  int,
    rows_restated  int,
    error          text
);

-- Payloads that failed validation, kept verbatim so they can be inspected and released by hand.
create table rejected_payload (
    id          bigint generated always as identity primary key,
    run_id      bigint not null references ingest_run,
    provider    text not null references provider,
    received_at timestamptz not null default clock_timestamp(),
    reasons     jsonb not null,
    payload     bytea not null,
    released_at timestamptz
);

-- Bitemporal and append-only:
--   rate_date    the business date the rate applies to (valid time)
--   recorded_at  when we learned it (transaction time) = now() of the ingest transaction,
--                so one payload becomes visible atomically.
-- A restatement is a new row with a later recorded_at; nothing is ever updated or deleted.
create table fx_rate (
    provider    text not null references provider,
    base        text not null check (base ~ '^[A-Z]{3}$'),
    quote       text not null check (quote ~ '^[A-Z]{3}$'),
    rate_date   date not null,
    recorded_at timestamptz not null,
    rate        numeric not null check (rate > 0),   -- unconstrained numeric: the source's digits, exactly
    run_id      bigint not null references ingest_run,
    primary key (provider, base, quote, rate_date, recorded_at)
);
-- Listing order of GET /v1/rates: (rate_date, provider, quote), newest version first.
create index fx_rate_list_idx on fx_rate (rate_date, provider, quote, recorded_at desc) include (base, rate);

create function fx_rate_append_only() returns trigger language plpgsql as $$
begin
    raise exception 'fx_rate is append-only: % is not allowed', tg_op;
end $$;
create trigger fx_rate_no_update before update or delete on fx_rate
    for each row execute function fx_rate_append_only();
create trigger fx_rate_no_truncate before truncate on fx_rate
    for each statement execute function fx_rate_append_only();

-- Cross-provider disagreements found after an ingest.
create table recon_alert (
    rate_date   date not null,
    quote       text not null check (quote ~ '^[A-Z]{3}$'),
    provider_a  text not null references provider,
    provider_b  text not null references provider,
    rate_a_eur  numeric not null,     -- both rates expressed as units of quote per 1 EUR
    rate_b_eur  numeric not null,
    diff_bps    numeric not null,
    detected_at timestamptz not null default clock_timestamp(),
    primary key (rate_date, quote, provider_a, provider_b)
);

-- ---------------------------------------------------------------- tenancy

create table tenant (
    id         bigint generated always as identity primary key,
    name       text not null unique,
    created_at timestamptz not null default now()
);

-- Which providers' data a tenant is licensed to read.
create table entitlement (
    tenant_id bigint not null references tenant,
    provider  text not null references provider,
    primary key (tenant_id, provider)
);

create table api_key (
    id         bigint generated always as identity primary key,
    tenant_id  bigint not null references tenant,
    prefix     text not null,                 -- first chars, for logs; never the key
    key_hash   bytea not null unique,         -- sha256(key)
    scopes     text[] not null,
    created_at timestamptz not null default now(),
    revoked_at timestamptz
);

-- The tenant of the current transaction, set by the API with set_config('app.tenant_id', id, true).
-- Unset -> NULL -> every policy below is false: fail closed.
create function current_tenant() returns bigint language sql stable as $$
    select nullif(current_setting('app.tenant_id', true), '')::bigint
$$;

-- Audit trail of conversions a tenant ran through the API.
create table conversion (
    id          bigint generated always as identity primary key,
    tenant_id   bigint not null default current_tenant() references tenant,
    created_at  timestamptz not null default clock_timestamp(),
    provider    text not null,
    from_ccy    text not null,
    to_ccy      text not null,
    amount      numeric not null,
    result      numeric not null,
    rate_date   date not null,
    as_of       timestamptz not null
);
create index conversion_tenant_idx on conversion (tenant_id, id desc);

-- ---------------------------------------------------------------- row-level security (API role only)

alter table fx_rate enable row level security;
alter table entitlement enable row level security;
alter table provider_status enable row level security;
alter table conversion enable row level security;
alter table tenant enable row level security;

-- `= any(array(...))` turns the entitlement lookup into an InitPlan, run once per query; the textbook
-- EXISTS form runs as a SubPlan. Measured cost on a 1000-row page: +0.1 ms vs +0.4 ms p50 (results/rls.md).
create policy entitled on fx_rate for select to fxhub_api
    using (provider = any (array(select e.provider from entitlement e where e.tenant_id = current_tenant())));
create policy entitled on provider_status for select to fxhub_api
    using (provider = any (array(select e.provider from entitlement e where e.tenant_id = current_tenant())));
create policy own on entitlement for select to fxhub_api using (tenant_id = current_tenant());
create policy own on tenant for select to fxhub_api using (id = current_tenant());
create policy own on conversion for all to fxhub_api
    using (tenant_id = current_tenant()) with check (tenant_id = current_tenant());

grant usage on schema public to fxhub_api;
grant select on fx_rate, provider, provider_status, entitlement, tenant to fxhub_api;
grant select, insert on conversion to fxhub_api;
-- Key lookup happens before the tenant is known, so api_key has no RLS; the API may read only these columns.
grant select (id, tenant_id, key_hash, scopes, revoked_at) on api_key to fxhub_api;
