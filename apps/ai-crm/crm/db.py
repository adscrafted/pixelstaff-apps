"""Postgres access: one pool, plain SQL. `tx()` opens a transaction; q/one/val inside it reuse that connection."""
from __future__ import annotations

import contextvars
import json
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).parent / "migrations"
_pool: ConnectionPool | None = None
_conn: contextvars.ContextVar = contextvars.ContextVar("conn", default=None)


def connect(dsn: str) -> None:
    global _pool
    if _pool:
        _pool.close()
    _pool = ConnectionPool(dsn, min_size=1, max_size=8, open=True, kwargs={"row_factory": dict_row,
                                                                            "autocommit": True})
    with _pool.connection() as c:
        c.execute("SELECT pg_advisory_lock(4711)")       # two instances starting together migrate one at a time
        try:
            for m in sorted(MIGRATIONS.glob("*.sql")):
                c.execute(m.read_text())
        finally:
            c.execute("SELECT pg_advisory_unlock(4711)")


def close() -> None:
    global _pool
    if _pool:
        _pool.close()
        _pool = None


@contextmanager
def tx():
    """A transaction; nested calls join the outer one."""
    if _conn.get() is not None:
        yield _conn.get()
        return
    with _pool.connection() as c:
        with c.transaction():
            tok = _conn.set(c)
            try:
                yield c
            finally:
                _conn.reset(tok)


def _adapt(args):
    return tuple(Jsonb(a) if isinstance(a, dict) or (isinstance(a, list) and a and isinstance(a[0], dict))
                 else a for a in args)


def q(sql: str, *args) -> list[dict]:
    with tx() as c:
        cur = c.execute(sql, _adapt(args) if args else None)    # no args: a literal % stays a %
        return cur.fetchall() if cur.description else []


def one(sql: str, *args) -> dict | None:
    rows = q(sql, *args)
    return rows[0] if rows else None


def val(sql: str, *args):
    r = one(sql, *args)
    return next(iter(r.values())) if r else None


def js(v) -> Jsonb:
    return Jsonb(v)


def dumps(v) -> str:
    return json.dumps(v, default=str)
