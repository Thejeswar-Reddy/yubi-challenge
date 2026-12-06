"""Thin, dependency-light DB access layer supporting SQLite (fallback) and PostgreSQL.

SQL is written once with '?' placeholders (translated to %s for psycopg2) and kept portable:
ISO-8601 TEXT timestamps, INTEGER booleans, JSON stored as TEXT, ON CONFLICT DO NOTHING upserts.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence


class Tx:
    """Statement executor bound to one connection / transaction."""

    def __init__(self, conn: Any, dialect: str):
        self._conn, self.dialect = conn, dialect

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.dialect == "postgres" else sql

    def _cursor(self) -> Any:
        if self.dialect == "postgres":
            from psycopg2.extras import RealDictCursor  # type: ignore
            return self._conn.cursor(cursor_factory=RealDictCursor)
        return self._conn.cursor()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        cur = self._cursor()
        try:
            cur.execute(self._sql(sql), tuple(params))
            return cur.rowcount
        finally:
            cur.close()

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cur = self._cursor()
        try:
            cur.execute(self._sql(sql), tuple(params))
            return [dict(r) for r in cur.fetchall()]
        finally:
            cur.close()

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        rows = self.fetchall(sql, params)
        return rows[0] if rows else None


class Database:
    def __init__(self, url: str, pool_size: int = 16):
        self.url = url
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        if url.startswith("sqlite:///"):
            self.dialect = "sqlite"
            self._path = url[len("sqlite:///"):]
            if self._path in ("", ":memory:"):
                raise ValueError("in-memory SQLite is not supported (use a file path)")
            Path(self._path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        elif url.startswith(("postgresql://", "postgres://")):
            self.dialect = "postgres"
            from psycopg2.pool import ThreadedConnectionPool  # type: ignore
            self._pool = ThreadedConnectionPool(1, pool_size, dsn=url)
        else:
            raise ValueError(f"unsupported DATABASE_URL scheme: {url.split(':')[0]}")

    # -- sqlite per-thread connections -----------------------------------------------------
    def _sqlite_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._path, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
            with self._lock:
                self._all.append(conn)
        return conn

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        """Atomic read-write unit of work (BEGIN IMMEDIATE on SQLite; READ COMMITTED on PostgreSQL)."""
        if self.dialect == "sqlite":
            conn = self._sqlite_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield Tx(conn, "sqlite")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        else:
            conn = self._pool.getconn()
            try:
                conn.autocommit = False
                yield Tx(conn, "postgres")
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                self._pool.putconn(conn)

    @contextmanager
    def read(self) -> Iterator[Tx]:
        if self.dialect == "sqlite":
            yield Tx(self._sqlite_conn(), "sqlite")
        else:
            conn = self._pool.getconn()
            try:
                conn.autocommit = True
                yield Tx(conn, "postgres")
            finally:
                self._pool.putconn(conn)

    def ping(self) -> bool:
        try:
            with self.read() as tx:
                return tx.fetchone("SELECT 1 AS ok") is not None
        except Exception:
            return False

    def close(self) -> None:
        if self.dialect == "sqlite":
            with self._lock:
                for conn in self._all:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                self._all.clear()
            self._local = threading.local()
        else:
            self._pool.closeall()
