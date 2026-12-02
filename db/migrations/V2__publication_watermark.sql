-- Repeatable as-of reads.
--
-- recorded_at used to be the ingest transaction's now() (its *start*), but rows become visible only at
-- commit. A reader asking "as of now" while an ingest was in flight got an answer without it, and the same
-- as_of asked again after the commit got an answer with it: as-of reads were not repeatable.
--
-- Now every ingest (all providers) holds one advisory lock, stamps its rows with clock_timestamp() taken
-- after acquiring it, and advances this watermark in the same transaction. A committed watermark W means
-- every run stamped <= W is committed and any in-flight run will be stamped > W. Readers clamp as_of to W.
create table publication (
    id        int primary key check (id = 1),
    watermark timestamptz not null
);
insert into publication values (1, coalesce((select max(recorded_at) from fx_rate), '1970-01-01T00:00:00Z'));
grant select on publication to fxhub_api;
