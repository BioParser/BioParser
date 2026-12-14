"""Process liveness for the workers.

A separate thread serves GET /health. A long job does not block it. If the
process is wedged badly enough that this thread cannot answer, the probe fails
and the platform can restart the container.
"""

from __future__ import annotations

import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

_HEALTH_PATH = "/health"
_HEALTH_BODY = b'{"status":"ok"}'
_REQUEST_TIMEOUT_SECONDS = 5.0
_MAX_CONCURRENT_REQUESTS = 16


class _HealthHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    timeout = _REQUEST_TIMEOUT_SECONDS

    def do_GET(self) -> None:
        if urlparse(self.path).path != _HEALTH_PATH:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(_HEALTH_BODY)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(_HEALTH_BODY)

    def log_message(self, format: str, *args: object) -> None:
        return


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], max_concurrent: int) -> None:
        self._slots = threading.Semaphore(max_concurrent)
        super().__init__(server_address, _HealthHandler)

    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: object
    ) -> None:
        if not self._slots.acquire(blocking=False):
            self.close_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: object
    ) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class LivenessServer:
    """HTTP liveness probe. `port` 0 asks the OS for a free port."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._httpd: ThreadingHTTPServer | None = None

    @property
    def port(self) -> int:
        return self._port

    def start(self) -> None:
        httpd = _BoundedThreadingHTTPServer(
            ("0.0.0.0", self._port),  # noqa: S104 - container liveness probe listener
            _MAX_CONCURRENT_REQUESTS,
        )
        self._httpd = httpd
        self._port = int(httpd.server_address[1])
        threading.Thread(target=httpd.serve_forever, name="liveness", daemon=True).start()

    def close(self) -> None:
        httpd = self._httpd
        if httpd is None:
            return
        self._httpd = None
        httpd.shutdown()
        httpd.server_close()
