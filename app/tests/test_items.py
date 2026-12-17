"""/items over HTTP with a fake Database: validation, status codes, failure handling."""

from __future__ import annotations

import http.client
import json
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

from service.db import DatabaseError, Item
from service.main import MAX_NAME_CHARS, Config, build_server

WHEN = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


class FakeDb:
    def __init__(self) -> None:
        self.items: list[Item] = []
        self.down = False
        self.limits: list[int] = []

    def _check(self) -> None:
        if self.down:
            raise DatabaseError("database unavailable")

    def add_item(self, name: str) -> Item:
        self._check()
        item = Item(len(self.items) + 1, name, WHEN)
        self.items.append(item)
        return item

    def list_items(self, limit: int) -> list[Item]:
        self._check()
        self.limits.append(limit)
        return self.items[:limit]

    def checksum(self) -> dict:
        self._check()
        return {"rows": len(self.items), "max_id": len(self.items), "checksum": "fake"}


@pytest.fixture
def served():
    started = []

    def factory(db=None):
        db = db or FakeDb()
        cfg = Config(port=0)
        server = build_server(cfg, host="127.0.0.1", db=db)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return db, f"http://127.0.0.1:{server.server_address[1]}"

    yield factory
    for s in started:
        s.shutdown()
        s.server_close()


def call(url: str, method: str = "GET", body: bytes | None = None, headers: dict | None = None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def post(url: str, payload) -> tuple[int, object]:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return call(url + "/items", "POST", raw, {"Content-Type": "application/json"})


def test_post_creates_a_row(served):
    db, url = served()
    code, body = post(url, {"name": "first"})
    assert code == 201
    assert body == {"id": 1, "name": "first", "created_at": "2026-12-17T12:00:00+00:00"}
    assert [i.name for i in db.items] == ["first"]


def test_name_boundaries(served):
    db, url = served()
    assert post(url, {"name": "x" * MAX_NAME_CHARS})[0] == 201
    assert post(url, {"name": "x" * (MAX_NAME_CHARS + 1)})[0] == 400
    assert post(url, {"name": ""})[0] == 400
    assert len(db.items) == 1


@pytest.mark.parametrize("payload", [
    b'{"name": "\\ud800"}', b'{"name": "a\\udfffb"}',
    {}, {"name": 5}, {"name": None}, {"name": ["a"]}, {"name": "a\x00b"}, ["name"], "name", 5,
    b"not json", b"{",
])
def test_bad_bodies_are_400_and_store_nothing(served, payload):
    db, url = served()
    code, body = post(url, payload)
    assert code == 400 and "error" in body
    assert db.items == []


def test_post_without_content_length_is_411_and_an_empty_body_is_400(served):
    db, url = served()
    host, port = url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    conn.putrequest("POST", "/items")
    conn.endheaders()  # no Content-Length, no body
    assert conn.getresponse().status == 411
    conn.close()
    assert call(url + "/items", "POST", b"")[0] == 400
    assert db.items == []


def test_oversized_body_is_413_and_not_read_into_the_database(served):
    db, url = served()
    code, _ = post(url, b'{"name": "' + b"a" * 5000 + b'"}')
    assert code == 413
    assert db.items == []


def test_list_default_and_limit(served):
    db, url = served()
    for n in ("a", "b", "c"):
        post(url, {"name": n})
    code, body = call(url + "/items")
    assert code == 200 and [i["name"] for i in body["items"]] == ["a", "b", "c"]
    assert db.limits[-1] == 100
    code, body = call(url + "/items?limit=2")
    assert [i["name"] for i in body["items"]] == ["a", "b"]


@pytest.mark.parametrize("q", ["limit=0", "limit=1001", "limit=-1", "limit=abc", "limit="])
def test_list_rejects_bad_limits(served, q):
    db, url = served()
    code, body = call(url + "/items?" + q)
    assert code == 400 and "error" in body
    assert db.limits == []


def test_checksum(served):
    db, url = served()
    post(url, {"name": "a"})
    assert call(url + "/items/checksum") == (200, {"rows": 1, "max_id": 1, "checksum": "fake"})


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/items", None), ("GET", "/items/checksum", None), ("POST", "/items", b'{"name":"a"}'),
])
def test_database_down_is_a_plain_500(served, method, path, body):
    db, url = served()
    db.down = True
    headers = {"Content-Type": "application/json"} if body else {}
    code, payload = call(url + path, method, body, headers)
    assert code == 500
    assert payload == {"error": "database unavailable"}


def test_health_does_not_depend_on_the_database(served):
    db, url = served()
    db.down = True
    assert call(url + "/health")[0] == 200


def test_database_errors_are_counted_and_paths_stay_bounded(served):
    db, url = served()
    db.down = True
    call(url + "/items")
    with urllib.request.urlopen(url + "/metrics", timeout=5) as r:
        text = r.read().decode()
    assert "db_errors_total 1.0" in text
    assert 'http_requests_total{code="500",method="GET",path="/items"} 1.0' in text


def test_post_elsewhere_is_405_or_404(served):
    _, url = served()
    assert call(url + "/health", "POST", b"{}")[0] == 405
    assert call(url + "/nothing", "POST", b"{}")[0] == 404


def test_a_slow_body_does_not_hold_a_database_slot(served):
    import service.main as m

    db, url = served()
    host, port = url.removeprefix("http://").split(":")
    stalled = []
    for _ in range(m.MAX_DB_BUSY + 2):  # more stalled uploads than database slots
        c = http.client.HTTPConnection(host, int(port), timeout=5)
        c.putrequest("POST", "/items")
        c.putheader("Content-Length", "20")
        c.endheaders()
        c.send(b'{"na')  # the rest never arrives while the test runs
        stalled.append(c)
    try:
        assert call(url + "/items")[0] == 200
        assert post(url, {"name": "after"})[0] == 201
    finally:
        for c in stalled:
            c.close()


def test_busy_limit_on_the_database_routes(served):
    import service.main as m

    gate = threading.Event()
    entered = threading.Semaphore(0)

    class Slow(FakeDb):
        def checksum(self):
            entered.release()
            gate.wait(10)
            return super().checksum()

    _, url = served(Slow())
    results: list[int] = []
    threads = [
        threading.Thread(target=lambda: results.append(call(url + "/items/checksum")[0]))
        for _ in range(m.MAX_DB_BUSY)
    ]
    for t in threads:
        t.start()
    for _ in threads:  # every slot is taken once each request is inside checksum()
        assert entered.acquire(timeout=5)
    extra = call(url + "/items/checksum")
    gate.set()
    for t in threads:
        t.join()
    assert extra[0] == 503
    assert results.count(200) == m.MAX_DB_BUSY


@pytest.mark.skipif(not os.environ.get("PGHOST"), reason="needs a PostgreSQL server (PGHOST)")
def test_round_trip_against_a_real_database():
    """gitops.yml runs this in kind with the database of namespace db."""
    from service.db import Database

    db = Database()
    before = db.checksum()["rows"]
    item = db.add_item("integration-test")
    assert item.id > 0
    assert db.checksum()["rows"] == before + 1
    assert any(i.id == item.id for i in db.list_items(1000))
