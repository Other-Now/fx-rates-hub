"""Shared bench helpers: start/stop the API jar, database handles, percentiles."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingest"))

PG_HOST = os.environ.get("FXHUB_PG_HOST", "localhost")
PG_PORT = int(os.environ.get("FXHUB_PG_PORT", "5433"))
ADMIN = os.environ.get("FXHUB_ADMIN_DB", f"postgresql://agentq:agentq@{PG_HOST}:{PG_PORT}/postgres")
JAR = Path(os.environ.get("FXHUB_JAR", ROOT / "api" / "target" / "fxhub-api.jar"))
RESULTS = Path(os.environ.get("FXHUB_RESULTS_DIR", ROOT / "results"))


def owner_dsn(db: str) -> str:
    return f"postgresql://fxhub:fxhub@{PG_HOST}:{PG_PORT}/{db}"


def fresh_db(name: str) -> psycopg.Connection:
    from fxhub import db
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f"drop database if exists {name} with (force)")
        a.execute(f"create database {name} owner fxhub")
    conn = db.connect(owner_dsn(name))
    db.migrate(conn)
    return conn


def java() -> str:
    jh = os.environ.get("JAVA_HOME")
    return str(Path(jh) / "bin" / "java") if jh else (shutil.which("java") or "java")


class Api:
    """The real jar in a child process."""

    def __init__(self, db: str, port: int, user: str = "fxhub_api", extra: dict | None = None, pool: int = 10):
        self.port, self.base = port, f"http://127.0.0.1:{port}"
        env = dict(os.environ,
                   PORT=str(port),
                   FXHUB_JDBC_URL=f"jdbc:postgresql://{PG_HOST}:{PG_PORT}/{db}?stringtype=unspecified",
                   FXHUB_DB_USER=user, FXHUB_DB_PASSWORD=user, FXHUB_POOL_SIZE=str(pool),
                   FXHUB_CURSOR_SECRET="bench-cursor-secret-0123456789")
        args = [java(), "-Xmx512m"] + [f"-D{k}={v}" for k, v in (extra or {}).items()] + ["-jar", str(JAR)]
        RESULTS.mkdir(parents=True, exist_ok=True)
        self.log = open(RESULTS / f".api-{port}.log", "w")
        self.proc = subprocess.Popen(args, env=env, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                if httpx.get(self.base + "/actuator/health/readiness", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError(f"API exited, see {self.log.name}")
            time.sleep(0.5)
        raise RuntimeError("API did not become ready")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.stop()


def pct(xs: list[float], p: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def write(name: str, text: str) -> None:
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / name).write_text(text, encoding="utf-8")
    print(text)
