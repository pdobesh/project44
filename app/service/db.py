"""PostgreSQL access for /items.

The connection comes from the libpq environment (PGHOST, PGPORT, PGUSER, PGPASSWORD,
PGDATABASE): libpq reads the password itself, this code never sees it. One short-lived
connection per request, so the service survives a restore (the database is dropped and
recreated under it) without a restart. Every statement is constant SQL with psycopg
parameters (%s), never string formatting.

A database failure is raised as DatabaseError with a fixed message: the driver's text can
carry the host name, the user or a row, and it must not reach a client or a log.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterator

try:  # the unit tests inject a fake connect function and do not need the driver
    import psycopg
except ImportError:  # pragma: no cover - exercised only where psycopg is missing
    psycopg = None  # type: ignore[assignment]

log = logging.getLogger("service.db")

# Arbitrary constant: serialises the creation of the table between concurrent requests.
SCHEMA_LOCK_ID = 44001

TABLE_EXISTS_SQL = "SELECT to_regclass('public.items') IS NOT NULL"
LOCK_SQL = "SELECT pg_advisory_xact_lock(%s)"
CREATE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS items ("
    "id bigserial PRIMARY KEY, "
    "name text NOT NULL, "
    "created_at timestamptz NOT NULL DEFAULT now())"
)
INSERT_SQL = "INSERT INTO items (name) VALUES (%s) RETURNING id, name, created_at"
LIST_SQL = "SELECT id, name, created_at FROM items ORDER BY id LIMIT %s"
# The same query the drills run with psql (node/backup-lib.sh DB_CHECKSUM_SQL): the
# checksum of the content, in id order.
CHECKSUM_SQL = (
    "SELECT count(*), coalesce(max(id), 0), "
    "coalesce(md5(string_agg(id || ':' || name || ':' || extract(epoch from created_at)::text, "
    "',' ORDER BY id)), 'empty') FROM items"
)


class DatabaseError(Exception):
    """Any database failure. The message is fixed and safe to log."""


@dataclass(frozen=True)
class Item:
    id: int
    name: str
    created_at: datetime

    def as_json(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "created_at": self.created_at.isoformat()}


def _default_connect(**kwargs: Any) -> Any:
    if psycopg is None:
        raise DatabaseError("database driver is not installed")
    return psycopg.connect(**kwargs)


class Database:
    def __init__(
        self,
        connect: Callable[..., Any] | None = None,
        errors: tuple[type[BaseException], ...] | None = None,
        connect_timeout_s: int = 3,
        statement_timeout_ms: int = 5_000,
    ) -> None:
        self._connect = connect or _default_connect
        if errors is not None:
            self._errors = errors
        else:
            self._errors = (psycopg.Error,) if psycopg is not None else ()
        # conninfo "" = everything from the PG* environment.
        self._kwargs: dict[str, Any] = {
            "autocommit": True,
            "connect_timeout": connect_timeout_s,
            "application_name": "app",
            "options": f"-c statement_timeout={int(statement_timeout_ms)}",
        }

    @contextmanager
    def _session(self) -> Iterator[Any]:
        """A connection with the table in place; any driver error becomes DatabaseError."""
        try:
            with self._connect(**self._kwargs) as conn:
                self._ensure_table(conn)
                yield conn
        except self._errors as exc:
            # Only the exception's class: its text may name the host, the user or a row.
            log.warning("database error: %s", type(exc).__name__)
            raise DatabaseError("database unavailable") from None

    @staticmethod
    def _ensure_table(conn: Any) -> None:
        with conn.cursor() as cur:
            cur.execute(TABLE_EXISTS_SQL)
            if cur.fetchone()[0]:
                return
        # Not there: a new database, or one that was just restored empty. The advisory
        # lock keeps two requests from creating it at the same moment.
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(LOCK_SQL, (SCHEMA_LOCK_ID,))
            cur.execute(CREATE_TABLE_SQL)

    def add_item(self, name: str) -> Item:
        with self._session() as conn, conn.cursor() as cur:
            cur.execute(INSERT_SQL, (name,))
            return Item(*cur.fetchone())

    def list_items(self, limit: int) -> list[Item]:
        with self._session() as conn, conn.cursor() as cur:
            cur.execute(LIST_SQL, (limit,))
            return [Item(*row) for row in cur.fetchall()]

    def checksum(self) -> dict[str, Any]:
        with self._session() as conn, conn.cursor() as cur:
            cur.execute(CHECKSUM_SQL)
            rows, max_id, checksum = cur.fetchone()
            return {"rows": int(rows), "max_id": int(max_id), "checksum": str(checksum)}
