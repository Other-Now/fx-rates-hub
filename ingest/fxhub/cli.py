"""fxhub command line.

  fxhub migrate
  fxhub ingest ecb|fawaz|erapi [--date D] [--history hist|hist-90d] [--file PATH] [--accept-moves]
  fxhub backfill fawaz --days 60 | --dir fixtures/fawaz
  fxhub run [--interval 3600] [--metrics-port 9100]      # loop over all providers, serve /metrics
  fxhub tenant NAME --providers ecb,fawaz --scopes rates:read,conversions:write
  fxhub release REJECTED_ID                              # re-ingest a quarantined payload, skipping the move check
  fxhub status
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import signal
import sys
import threading
from pathlib import Path

import httpx

from . import db, obs, store
from .providers import PROVIDERS, FetchError, fetch

log = logging.getLogger("fxhub")


def _ingest_one(conn, pid: str, tag: str | None = None, file: str | None = None, accept_moves: bool = False,
                client: httpx.Client | None = None) -> store.Result:
    prov = PROVIDERS[pid]
    if file:
        body = Path(file).read_bytes()
    else:
        try:
            with obs.tracer.start_as_current_span("fetch", attributes={"fx.provider": pid}):
                body = fetch(prov.url(tag), client)
        except FetchError as e:
            return store.fetch_failed(conn, prov, e)
    return store.ingest(conn, prov, body, accept_moves=accept_moves)


def cmd_run(conn, interval: float, port: int) -> None:
    from prometheus_client import start_http_server
    start_http_server(port)
    store.refresh_gauges(conn)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    with httpx.Client(timeout=20.0, follow_redirects=True, headers={"User-Agent": "fx-rates-hub/0.1"}) as client:
        while not stop.is_set():
            for pid in PROVIDERS:
                try:
                    with obs.tracer.start_as_current_span("poll", attributes={"fx.provider": pid}):
                        _ingest_one(conn, pid, client=client)
                except Exception:  # noqa: BLE001 - one provider must not stop the loop
                    log.exception("ingest crashed", extra={"provider": pid})
            store.refresh_gauges(conn)
            stop.wait(interval)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fxhub")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    p = sub.add_parser("ingest")
    p.add_argument("provider", choices=PROVIDERS)
    p.add_argument("--date")
    p.add_argument("--history", choices=["hist", "hist-90d"])
    p.add_argument("--file")
    p.add_argument("--accept-moves", action="store_true")
    p = sub.add_parser("backfill")
    p.add_argument("provider", choices=["fawaz"])
    p.add_argument("--days", type=int, default=60)
    p.add_argument("--dir")
    p = sub.add_parser("run")
    p.add_argument("--interval", type=float, default=3600)
    p.add_argument("--metrics-port", type=int, default=9100)
    p = sub.add_parser("tenant")
    p.add_argument("name")
    p.add_argument("--providers", required=True)
    p.add_argument("--scopes", default="rates:read,conversions:write,conversions:read")
    p = sub.add_parser("release")
    p.add_argument("rejected_id", type=int)
    sub.add_parser("status")
    a = ap.parse_args(argv)

    obs.setup()
    conn = db.connect()
    try:
        if a.cmd == "migrate":
            print(json.dumps({"applied": db.migrate(conn)}))
        elif a.cmd == "ingest":
            r = _ingest_one(conn, a.provider, a.date or a.history, a.file, a.accept_moves)
            print(json.dumps(vars(r), default=str))
            return 0 if r.status == "ok" else 2
        elif a.cmd == "backfill":
            files = sorted(Path(a.dir).glob("*.json")) if a.dir else None
            if files:
                results = [store.ingest(conn, PROVIDERS["fawaz"], f.read_bytes()) for f in files]
            else:
                today = dt.datetime.now(dt.timezone.utc).date()
                results = [_ingest_one(conn, "fawaz", (today - dt.timedelta(days=i)).isoformat())
                           for i in range(a.days, -1, -1)]
            print(json.dumps({s: sum(r.status == s for r in results) for s in ("ok", "rejected", "failed")}))
        elif a.cmd == "run":
            cmd_run(conn, a.interval, a.metrics_port)
        elif a.cmd == "tenant":
            tid, key = db.add_tenant(conn, a.name, a.providers.split(","), a.scopes.split(","))
            print(json.dumps({"tenant_id": tid, "api_key": key}))
        elif a.cmd == "release":
            row = conn.execute("select provider, payload from rejected_payload where id = %s and released_at is null",
                               (a.rejected_id,)).fetchone()
            if not row:
                print("no such unreleased payload", file=sys.stderr)
                return 1
            r = store.ingest(conn, PROVIDERS[row[0]], bytes(row[1]), accept_moves=True)
            if r.status == "ok":
                conn.execute("update rejected_payload set released_at = now() where id = %s", (a.rejected_id,))
            print(json.dumps(vars(r), default=str))
        elif a.cmd == "status":
            for row in conn.execute(
                    """select s.provider, s.last_success_at, s.consecutive_failures, s.last_error,
                              coalesce(now() - s.last_success_at > p.stale_after, true) as stale
                       from provider_status s join provider p on p.id = s.provider order by 1"""):
                print(json.dumps(dict(zip(["provider", "last_success_at", "failures", "last_error", "stale"], row)),
                                 default=str))
    finally:
        conn.close()
        obs.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
