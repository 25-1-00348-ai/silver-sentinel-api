"""Postgres access: one transaction per request, bounded to fit Vercel's 10 s.

Worst case: the last statement starts just before DEADLINE_S and runs for
STATEMENT_MS, which is 8.5 s.
"""
import time
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.string import TextLoader

from .codes import Op
from .http import ApiError

CONNECT_TIMEOUT_S = 3
DEADLINE_S = 6.0
STATEMENT_MS = 2500
LOCK_MS = 2000


class Tx:
    def __init__(self, conn, deadline):
        self._conn = conn
        self._deadline = deadline

    def _execute(self, sql, params):
        if time.monotonic() > self._deadline:
            raise ApiError(Op.TIMEOUT)
        return self._conn.execute(sql, params)

    def all(self, sql, params=()):
        return self._execute(sql, params).fetchall()

    def one(self, sql, params=()):
        return self._execute(sql, params).fetchone()

    def run(self, sql, params=()):
        return self._execute(sql, params).rowcount


class Database:
    def __init__(self, url):
        self.url = url

    @contextmanager
    def transaction(self):
        if not self.url:
            raise ApiError(Op.UNAVAILABLE)
        deadline = time.monotonic() + DEADLINE_S
        # prepare_threshold=None: required by Supabase's transaction pooler.
        with psycopg.connect(self.url, connect_timeout=CONNECT_TIMEOUT_S,
                             row_factory=dict_row, prepare_threshold=None) as conn:
            conn.adapters.register_loader("uuid", TextLoader)  # uuids compare as str
            with conn.transaction():
                conn.execute(f"SET LOCAL statement_timeout = {STATEMENT_MS}")
                conn.execute(f"SET LOCAL lock_timeout = {LOCK_MS}")
                yield Tx(conn, deadline)


def lock(tx, name):
    """Serialize work on one name until the transaction ends."""
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (name,))
