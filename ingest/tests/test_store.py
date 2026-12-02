"""Database tests. Need FXHUB_ADMIN_DB (a superuser DSN); each test module gets a fresh database."""
import datetime as dt
import os
import uuid

import psycopg
import pytest

from fxhub import db, providers, store

ADMIN = os.environ.get("FXHUB_ADMIN_DB")
pytestmark = pytest.mark.skipif(not ADMIN, reason="FXHUB_ADMIN_DB not set")


@pytest.fixture(scope="module")
def conn():
    name = "fxhub_t_" + uuid.uuid4().hex[:8]
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f"create database {name} owner fxhub")
    host = psycopg.conninfo.conninfo_to_dict(ADMIN)
    dsn = psycopg.conninfo.make_conninfo(host=host.get("host", "localhost"), port=host.get("port", 5432),
                                         user="fxhub", password="fxhub", dbname=name)
    c = db.connect(dsn)
    db.migrate(c)
    yield c
    c.close()
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f"drop database {name} with (force)")


def xml(day, **rates):
    cubes = "".join(f"<Cube currency='{q}' rate='{r}'/>" for q, r in rates.items())
    return (f"<gesmes:Envelope xmlns:gesmes='http://www.gesmes.org/xml/2002-08-01' xmlns='{providers.ECB_NS}'>"
            f"<Cube><Cube time='{day}'>{cubes}</Cube></Cube></gesmes:Envelope>").encode()


BASE = dict(USD="1.1000", GBP="0.8600", JPY="170.00", CHF="0.9400")
ECB = providers.PROVIDERS["ecb"]
TODAY = dt.date(2026, 1, 10)


def test_idempotent_and_restatement_appends(conn):
    r1 = store.ingest(conn, ECB, xml("2026-01-05", **BASE), today=TODAY)
    assert (r1.status, r1.inserted) == ("ok", 4)
    r2 = store.ingest(conn, ECB, xml("2026-01-05", **{**BASE, "USD": "1.10"}), today=TODAY)   # same value, other scale
    assert (r2.inserted, r2.restated) == (0, 0)
    r3 = store.ingest(conn, ECB, xml("2026-01-05", **{**BASE, "USD": "1.1010"}), today=TODAY)
    assert (r3.inserted, r3.restated) == (1, 1)
    versions = conn.execute("select rate from fx_rate where quote = 'USD' and rate_date = '2026-01-05' "
                            "order by recorded_at").fetchall()
    assert [str(v) for (v,) in versions] == ["1.1000", "1.1010"]


def test_append_only_trigger(conn):
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("update fx_rate set rate = 2")
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("delete from fx_rate")


def test_rejected_payload_kept_and_provider_marked(conn):
    r = store.ingest(conn, ECB, xml("2026-01-06", **{**BASE, "JPY": "1700"}), today=TODAY)
    assert r.status == "rejected"
    n = conn.execute("select count(*) from fx_rate where rate_date = '2026-01-06'").fetchone()[0]
    assert n == 0
    fails, payload = conn.execute(
        "select s.consecutive_failures, p.payload from provider_status s, rejected_payload p "
        "where s.provider = 'ecb' and p.id = %s", (r.rejected_id,)).fetchone()
    assert fails == 1 and bytes(payload).startswith(b"<gesmes")


def test_fetch_failure_marks_stale_source(conn):
    r = store.fetch_failed(conn, providers.PROVIDERS["erapi"], providers.FetchError("HTTP 503"))
    assert r.status == "failed"
    stale = conn.execute("select coalesce(now() - s.last_success_at > p.stale_after, true) "
                         "from provider_status s join provider p on p.id = s.provider where s.provider = 'erapi'").fetchone()[0]
    assert stale is True
