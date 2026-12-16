"""Small HTTP service for the GitOps demo.

Endpoints:
  GET /health            liveness/readiness; 503 when the drill flag file exists
  GET /metrics           Prometheus text format
  GET /work?ms=N         simulated work with latency (random 20-200 ms by default)
  GET /debug/alloc?mb=N  drill: allocate and keep N MiB (only with DRILL_HOOKS=on)

Standard library HTTP server plus prometheus_client: few dependencies, small image,
nothing that writes to the root filesystem.
"""

from __future__ import annotations

import json
import logging
import os
import random
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

log = logging.getLogger("service")

KNOWN_PATHS = ("/health", "/metrics", "/work", "/debug/alloc")
MAX_WORK_MS = 5_000
MAX_ALLOC_MB = 4_096  # per request and in total
MAX_BUSY = 64  # concurrent /work and /debug/alloc requests; probes are never limited
SOCKET_TIMEOUT_S = 15  # idle or slow clients cannot hold a thread forever


@dataclass
class Config:
    port: int = 8080
    version: str = "dev"
    drill_hooks: bool = False
    health_fail_file: Path = Path("/tmp/health-fail")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Config":
        env = dict(os.environ if env is None else env)
        return cls(
            port=int(env.get("PORT", "8080")),
            version=env.get("APP_VERSION", "dev"),
            drill_hooks=env.get("DRILL_HOOKS", "off").strip().lower() == "on",
            health_fail_file=Path(env.get("HEALTH_FAIL_FILE", "/tmp/health-fail")),
        )


@dataclass
class State:
    """Everything a handler needs. One per server, so tests stay isolated."""

    config: Config
    registry: CollectorRegistry = field(default_factory=CollectorRegistry)
    ballast: list[bytearray] = field(default_factory=list)
    ballast_lock: threading.Lock = field(default_factory=threading.Lock)
    busy: threading.BoundedSemaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(MAX_BUSY)
    )

    def __post_init__(self) -> None:
        r = self.registry
        self.requests = Counter(
            "http_requests_total", "HTTP requests.", ["method", "path", "code"], registry=r
        )
        self.latency = Histogram(
            "http_request_duration_seconds",
            "HTTP request latency.",
            ["path"],
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
            registry=r,
        )
        self.ballast_bytes = Gauge(
            "drill_alloc_bytes", "Memory held by /debug/alloc.", registry=r
        )
        info = Gauge("app_info", "Build information.", ["version"], registry=r)
        info.labels(version=self.config.version).set(1)


class Handler(BaseHTTPRequestHandler):
    server_version = "service"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_S

    @property
    def state(self) -> State:
        return self.server.state  # type: ignore[attr-defined]

    # -- plumbing ----------------------------------------------------------

    def log_message(self, fmt: str, *args) -> None:  # route access log to logging
        log.debug("%s %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self._code = code

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload).encode() + b"\n", "application/json")

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        started = time.perf_counter()
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path.rstrip("/") or "/"
        self._code = 500
        try:
            route = {
                "/health": self._health,
                "/metrics": self._metrics,
                "/work": self._work,
                "/debug/alloc": self._alloc,
            }.get(path)
            if route is None:
                self._json(404, {"error": "not found"})
            elif path in ("/work", "/debug/alloc"):
                if not self.state.busy.acquire(blocking=False):
                    self._json(503, {"error": "busy"})
                    return
                try:
                    route(query)
                finally:
                    self.state.busy.release()
            else:
                route(query)
        except Exception:  # never let a handler kill the thread silently
            log.exception("request failed: %s", self.path)
            if not self.wfile.closed:
                self._json(500, {"error": "internal"})
        finally:
            label = path if path in KNOWN_PATHS else "other"
            self.state.requests.labels(self.command, label, str(self._code)).inc()
            self.state.latency.labels(label).observe(time.perf_counter() - started)

    # -- routes ------------------------------------------------------------

    def _health(self, _query: dict) -> None:
        cfg = self.state.config
        if cfg.drill_hooks and cfg.health_fail_file.exists():
            self._json(503, {"status": "failing", "version": cfg.version,
                             "reason": f"drill flag {cfg.health_fail_file}"})
            return
        self._json(200, {"status": "ok", "version": cfg.version})

    def _metrics(self, _query: dict) -> None:
        self._send(200, generate_latest(self.state.registry), CONTENT_TYPE_LATEST)

    def _work(self, query: dict) -> None:
        try:
            ms = int(query["ms"][0]) if "ms" in query else random.randint(20, 200)
        except ValueError:
            self._json(400, {"error": "ms must be an integer"})
            return
        if not 0 <= ms <= MAX_WORK_MS:
            self._json(400, {"error": f"ms must be between 0 and {MAX_WORK_MS}"})
            return
        time.sleep(ms / 1000)
        self._json(200, {"worked_ms": ms, "version": self.state.config.version})

    def _alloc(self, query: dict) -> None:
        if not self.state.config.drill_hooks:
            self._json(404, {"error": "not found"})
            return
        try:
            mb = int(query.get("mb", ["0"])[0])
        except ValueError:
            self._json(400, {"error": "mb must be an integer"})
            return
        if not 0 < mb <= MAX_ALLOC_MB:
            self._json(400, {"error": f"mb must be between 1 and {MAX_ALLOC_MB}"})
            return
        size = mb * 1024 * 1024
        with self.state.ballast_lock:
            held = sum(len(b) for b in self.state.ballast)
            if held + size > MAX_ALLOC_MB * 1024 * 1024:
                self._json(409, {"error": f"would exceed {MAX_ALLOC_MB} MiB in total",
                                 "held_mb": held // (1024 * 1024)})
                return
            chunk = bytearray(size)
            # Touch every page so the memory is really resident, not just reserved.
            for i in range(0, size, 4096):
                chunk[i] = 1
            self.state.ballast.append(chunk)
            total = held + size
        self.state.ballast_bytes.set(total)
        self._json(200, {"allocated_mb": mb, "held_mb": total // (1024 * 1024)})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], state: State):
        super().__init__(address, Handler)
        self.state = state


def build_server(config: Config, host: str = "0.0.0.0") -> Server:
    return Server((host, config.port), State(config))


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )
    config = Config.from_env()
    server = build_server(config)

    def stop(signum, _frame) -> None:
        log.info("signal %s, shutting down", signum)
        # shutdown() blocks until serve_forever returns, so call it from another thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    # As PID 1 in a container, Python ignores SIGTERM unless it has a handler.
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    log.info("listening on :%d version=%s drill_hooks=%s",
             config.port, config.version, config.drill_hooks)
    server.serve_forever()
    server.server_close()
    log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
