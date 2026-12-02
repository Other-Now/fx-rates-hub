"""Connections, migrations, tenants."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from pathlib import Path

import psycopg

DEFAULT_DSN = "postgresql://fxhub:fxhub@localhost:5433/fxhub"
SCOPES = {"rates:read", "conversions:write", "conversions:read"}


def connect(dsn: str | None = None) -> psycopg.Connection:
    return psycopg.connect(dsn or os.environ.get("FXHUB_DB", DEFAULT_DSN), autocommit=True)


def migrations_dir() -> Path:
    env = os.environ.get("FXHUB_MIGRATIONS")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for p in [here.parents[2] / "db" / "migrations", Path("/app/db/migrations")]:
        if p.is_dir():
            return p
    raise FileNotFoundError("db/migrations not found; set FXHUB_MIGRATIONS")


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply db/migrations/V<n>__*.sql in order, once each, under an advisory lock."""
    applied: list[str] = []
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('fxhub-migrate'))")
        conn.execute("create table if not exists schema_migration (version int primary key, name text not null, "
                     "applied_at timestamptz not null default now())")
        done = {v for (v,) in conn.execute("select version from schema_migration")}
        files = sorted(migrations_dir().glob("V*__*.sql"), key=lambda p: int(re.match(r"V(\d+)__", p.name).group(1)))
        for f in files:
            v = int(re.match(r"V(\d+)__", f.name).group(1))
            if v in done:
                continue
            conn.execute(f.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migration (version, name) values (%s, %s)", (v, f.name))
            applied.append(f.name)
    return applied


def add_tenant(conn, name: str, providers: list[str], scopes: list[str]) -> tuple[int, str]:
    """Create (or extend) a tenant and issue a new API key. Returns (tenant_id, key); only the hash is stored."""
    bad = set(scopes) - SCOPES
    if bad:
        raise ValueError(f"unknown scopes {sorted(bad)}; valid: {sorted(SCOPES)}")
    key = "fxh_" + secrets.token_urlsafe(24)
    with conn.transaction():
        tid = conn.execute("insert into tenant (name) values (%s) on conflict (name) do update set name = excluded.name "
                           "returning id", (name,)).fetchone()[0]
        for p in providers:
            conn.execute("insert into entitlement (tenant_id, provider) values (%s, %s) on conflict do nothing", (tid, p))
        conn.execute("insert into api_key (tenant_id, prefix, key_hash, scopes) values (%s, %s, %s, %s)",
                     (tid, key[:8], hashlib.sha256(key.encode()).digest(), scopes))
    return tid, key
