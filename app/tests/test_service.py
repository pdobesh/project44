import json
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from service import main
from service.main import Config, build_server


def _start(config: Config):
    config.port = 0  # let the OS pick a free port
    server = build_server(config, host="127.0.0.1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture
def make_server():
    servers = []

    def factory(**kwargs):
        server, url = _start(Config(**kwargs))
        servers.append(server)
        return server, url

    yield factory
    for s in servers:
        s.shutdown()
        s.server_close()


def get(url: str):
    """Return (status, headers, body) without raising on 4xx/5xx."""
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


# -- config -------------------------------------------------------------------

def test_config_defaults_drill_hooks_off():
    cfg = Config.from_env({})
    assert cfg.drill_hooks is False
    assert cfg.port == 8080
    assert cfg.version == "dev"


@pytest.mark.parametrize("value,expected", [("on", True), ("ON", True), (" on ", True),
                                            ("off", False), ("true", False), ("1", False)])
def test_config_drill_hooks_only_exact_on(value, expected):
    assert Config.from_env({"DRILL_HOOKS": value}).drill_hooks is expected


# -- /health ------------------------------------------------------------------

def test_health_ok_reports_version(make_server):
    _, url = make_server(version="abc123")
    status, headers, body = get(url + "/health")
    assert status == 200
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"status": "ok", "version": "abc123"}


def test_health_fails_when_flag_file_exists_and_hooks_on(make_server, tmp_path: Path):
    flag = tmp_path / "fail"
    _, url = make_server(drill_hooks=True, health_fail_file=flag)
    assert get(url + "/health")[0] == 200
    flag.touch()
    status, _, body = get(url + "/health")
    assert status == 503
    assert json.loads(body)["status"] == "failing"
    flag.unlink()
    assert get(url + "/health")[0] == 200


def test_flag_file_ignored_when_hooks_off(make_server, tmp_path: Path):
    flag = tmp_path / "fail"
    flag.touch()
    _, url = make_server(drill_hooks=False, health_fail_file=flag)
    assert get(url + "/health")[0] == 200


def test_head_has_no_body(make_server):
    _, url = make_server()
    req = urllib.request.Request(url + "/health", method="HEAD")
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.status == 200
        assert r.read() == b""


# -- /work --------------------------------------------------------------------

def test_work_with_explicit_latency(make_server):
    _, url = make_server()
    status, _, body = get(url + "/work?ms=30")
    assert status == 200
    assert json.loads(body)["worked_ms"] == 30


def test_work_default_latency_in_range(make_server):
    _, url = make_server()
    status, _, body = get(url + "/work")
    assert status == 200
    assert 20 <= json.loads(body)["worked_ms"] <= 200


@pytest.mark.parametrize("q", ["ms=abc", "ms=-1", "ms=5001", "ms=999999"])
def test_work_rejects_bad_input(make_server, q):
    _, url = make_server()
    assert get(f"{url}/work?{q}")[0] == 400


# -- /debug/alloc -------------------------------------------------------------

def test_alloc_hidden_when_hooks_off(make_server):
    server, url = make_server(drill_hooks=False)
    assert get(url + "/debug/alloc?mb=1")[0] == 404
    assert server.state.ballast == []


def test_alloc_holds_memory_when_hooks_on(make_server):
    server, url = make_server(drill_hooks=True)
    status, _, body = get(url + "/debug/alloc?mb=2")
    assert status == 200
    assert json.loads(body) == {"allocated_mb": 2, "held_mb": 2}
    status, _, body = get(url + "/debug/alloc?mb=3")
    assert json.loads(body)["held_mb"] == 5
    assert sum(len(b) for b in server.state.ballast) == 5 * 1024 * 1024
    _, _, metrics = get(url + "/metrics")
    assert "drill_alloc_bytes 5.24288e+06" in metrics


@pytest.mark.parametrize("q", ["", "mb=0", "mb=x", "mb=100000"])
def test_alloc_rejects_bad_input(make_server, q):
    _, url = make_server(drill_hooks=True)
    assert get(f"{url}/debug/alloc?{q}")[0] == 400


def test_alloc_total_is_capped(make_server, monkeypatch):
    monkeypatch.setattr(main, "MAX_ALLOC_MB", 3)
    server, url = make_server(drill_hooks=True)
    assert get(url + "/debug/alloc?mb=2")[0] == 200
    status, _, body = get(url + "/debug/alloc?mb=2")
    assert status == 409
    assert json.loads(body)["held_mb"] == 2
    assert sum(len(b) for b in server.state.ballast) == 2 * 1024 * 1024


# -- overload protection ------------------------------------------------------

def test_busy_limit_rejects_work_but_not_probes(make_server):
    server, url = make_server(drill_hooks=True)
    server.state.busy = threading.BoundedSemaphore(1)
    assert server.state.busy.acquire(blocking=False)  # simulate one slow request
    try:
        assert get(url + "/work?ms=0")[0] == 503
        assert get(url + "/debug/alloc?mb=1")[0] == 503
        assert get(url + "/health")[0] == 200
        assert get(url + "/metrics")[0] == 200
    finally:
        server.state.busy.release()
    assert get(url + "/work?ms=0")[0] == 200


def test_idle_connection_is_closed_after_timeout(make_server, monkeypatch):
    monkeypatch.setattr(main.Handler, "timeout", 0.3)
    server, _ = make_server()
    with socket.create_connection(server.server_address[:2], timeout=5) as s:
        started = time.monotonic()
        assert s.recv(1) == b""  # server closes without us sending anything
        assert time.monotonic() - started < 3


# -- /metrics -----------------------------------------------------------------

def test_metrics_prometheus_format(make_server):
    _, url = make_server(version="v9")
    get(url + "/health")
    get(url + "/work?ms=0")
    get(url + "/nope")
    status, headers, body = get(url + "/metrics")
    assert status == 200
    assert headers["Content-Type"].startswith("text/plain; version=")
    assert "# TYPE http_requests_total counter" in body
    assert 'http_requests_total{code="200",method="GET",path="/health"} 1.0' in body
    assert 'http_requests_total{code="404",method="GET",path="other"} 1.0' in body
    assert 'http_request_duration_seconds_bucket{le="0.005",path="/work"}' in body
    assert 'app_info{version="v9"} 1.0' in body


def test_unknown_paths_do_not_create_label_cardinality(make_server):
    _, url = make_server()
    for i in range(5):
        get(f"{url}/random-{i}")
    _, _, body = get(url + "/metrics")
    assert "random-" not in body


def test_servers_have_isolated_registries(make_server):
    _, url_a = make_server(version="a")
    _, url_b = make_server(version="b")
    get(url_a + "/health")
    _, _, body_b = get(url_b + "/metrics")
    assert 'app_info{version="b"}' in body_b
    assert 'app_info{version="a"}' not in body_b
    assert 'path="/health"' not in body_b
