"""service.db with a fake connection: the SQL it sends, how it fails, what it hides."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from service import db as dbmod
from service.db import Database, DatabaseError

WHEN = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


class FakeDriverError(Exception):
    """Stands in for psycopg.Error."""


class FakeCursor:
    def __init__(self, conn: "FakeConnection") -> None:
        self.conn = conn
        self._result: list[tuple] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def execute(self, sql: str, params: tuple | None = None) -> None:
        self.conn.statements.append((sql, params))
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise FakeDriverError("connection to server at 10.0.0.9 failed: password for user app")
        if sql == dbmod.TABLE_EXISTS_SQL:
            self._result = [(self.conn.table_exists,)]
        elif sql == dbmod.CREATE_TABLE_SQL:
            self.conn.table_exists = True
            self._result = []
        elif sql == dbmod.INSERT_SQL:
            self._result = [(7, params[0], WHEN)]
        elif sql == dbmod.LIST_SQL:
            self._result = [(1, "a", WHEN), (2, "b", WHEN)][: params[0]]
        elif sql == dbmod.CHECKSUM_SQL:
            self._result = [(2, 2, "abc123")]
        else:
            self._result = []

    def fetchone(self) -> tuple:
        return self._result[0]

    def fetchall(self) -> list[tuple]:
        return self._result


class FakeTransaction:
    def __init__(self, conn: "FakeConnection") -> None:
        self.conn = conn

    def __enter__(self) -> None:
        self.conn.statements.append(("BEGIN", None))

    def __exit__(self, *exc) -> bool:
        self.conn.statements.append(("COMMIT", None))
        return False


class FakeConnection:
    def __init__(self, table_exists: bool = True, fail_on: str = "") -> None:
        self.table_exists = table_exists
        self.fail_on = fail_on
        self.statements: list[tuple[str, tuple | None]] = []
        self.closed = False

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc) -> bool:
        self.closed = True
        return False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)


def make_db(conn: FakeConnection | Exception):
    calls: list[dict] = []

    def connect(**kwargs):
        calls.append(kwargs)
        if isinstance(conn, Exception):
            raise conn
        return conn

    return Database(connect=connect, errors=(FakeDriverError,)), calls


def test_add_item_uses_a_parameter_and_returns_the_row():
    conn = FakeConnection()
    db, _ = make_db(conn)
    item = db.add_item("x'); DROP TABLE items; --")
    assert item.id == 7 and item.name == "x'); DROP TABLE items; --"
    insert = [s for s in conn.statements if s[0] == dbmod.INSERT_SQL]
    assert insert == [(dbmod.INSERT_SQL, ("x'); DROP TABLE items; --",))]
    assert conn.closed


def test_list_items_passes_the_limit_as_a_parameter():
    conn = FakeConnection()
    db, _ = make_db(conn)
    assert [i.name for i in db.list_items(1)] == ["a"]
    assert (dbmod.LIST_SQL, (1,)) in conn.statements


def test_checksum_has_the_documented_shape():
    db, _ = make_db(FakeConnection())
    assert db.checksum() == {"rows": 2, "max_id": 2, "checksum": "abc123"}


def test_values_travel_as_parameters_never_inside_the_sql():
    conn = FakeConnection(table_exists=False)
    db, _ = make_db(conn)
    db.add_item("needle-123")
    db.list_items(777)
    for sql, params in conn.statements:
        assert "needle-123" not in sql and "777" not in sql
        if params is not None:
            assert "%s" in sql


def test_missing_table_is_created_once_under_an_advisory_lock():
    conn = FakeConnection(table_exists=False)
    db, _ = make_db(conn)
    db.list_items(10)
    sqls = [s for s, _ in conn.statements]
    assert sqls.index("BEGIN") < sqls.index(dbmod.LOCK_SQL) < sqls.index(dbmod.CREATE_TABLE_SQL)
    assert sqls.index(dbmod.CREATE_TABLE_SQL) < sqls.index("COMMIT")
    conn.statements.clear()
    db.list_items(10)
    assert dbmod.CREATE_TABLE_SQL not in [s for s, _ in conn.statements]


def test_existing_table_is_left_alone():
    conn = FakeConnection(table_exists=True)
    db, _ = make_db(conn)
    db.list_items(10)
    assert dbmod.CREATE_TABLE_SQL not in [s for s, _ in conn.statements]


def test_connection_options():
    db, calls = make_db(FakeConnection())
    db.checksum()
    assert calls == [{"autocommit": True, "connect_timeout": 3, "application_name": "app",
                      "options": "-c statement_timeout=5000"}]


@pytest.mark.parametrize("conn", [
    FakeDriverError("connection to server at 10.0.0.9 failed: password for user app"),
    FakeConnection(fail_on="INSERT"),
])
def test_driver_errors_become_a_fixed_message(conn):
    db, _ = make_db(conn)
    with pytest.raises(DatabaseError) as err:
        db.add_item("n")
    assert str(err.value) == "database unavailable"
    assert err.value.__cause__ is None and err.value.__suppress_context__


def test_driver_error_text_is_not_logged(caplog):
    db, _ = make_db(FakeDriverError("connection to server at 10.0.0.9 failed: password for user app"))
    with caplog.at_level("DEBUG"), pytest.raises(DatabaseError):
        db.checksum()
    text = caplog.text
    assert "FakeDriverError" in text
    assert "10.0.0.9" not in text and "password" not in text


def test_errors_that_are_not_the_drivers_are_not_swallowed():
    db, _ = make_db(ValueError("bug"))
    with pytest.raises(ValueError):
        db.checksum()


def test_without_the_driver_the_failure_is_a_database_error(monkeypatch):
    monkeypatch.setattr(dbmod, "psycopg", None)
    with pytest.raises(DatabaseError):
        Database().checksum()
