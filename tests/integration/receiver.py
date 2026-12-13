# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An HTTP(S) endpoint that records every request it gets, for the webhook tests.

A real server on a loopback socket, so the transport under test goes through
its own HTTP client, TLS included, exactly as it does in production. Each test
takes a fresh path, and can script the statuses the path answers with (``503``
twice, then ``200``), headers on its error answers (``Retry-After``,
``Location``) or a delay, to drive the transport's retry, redirect and timeout
handling.
"""

from __future__ import annotations

import ssl
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes
    at: float
    # What the receiver answered.
    status: int = 0

    def header(self, name: str) -> str | None:
        """A header's value, matched without regard to case."""
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return None


@dataclass
class Route:
    """What one path answers: scripted statuses first, then ``final``."""

    statuses: list[int] = field(default_factory=list)
    final: int = 200
    delay_s: float = 0.0
    # When set, a request without exactly this Authorization header gets 401.
    authorization: str | None = None
    # Extra headers on every answer that is not a 2xx (Retry-After, Location).
    headers: dict[str, str] = field(default_factory=dict)
    requests: list[Request] = field(default_factory=list)


class Receiver:
    """A running HTTP or HTTPS server; ``url(route)`` is a fresh endpoint on it."""

    def __init__(self, server: ThreadingHTTPServer, scheme: str) -> None:
        self._server = server
        self._scheme = scheme
        self._routes: dict[str, Route] = {}
        self._lock = threading.Lock()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        name = "localhost" if self._scheme == "https" else host
        return f"{self._scheme}://{name}:{port}"

    def route(
        self,
        *,
        statuses: list[int] | None = None,
        final: int = 200,
        delay_s: float = 0.0,
        authorization: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[str, Route]:
        """A new path and its route; the URL is ``base_url + path``."""
        path = f"/hook/{uuid.uuid4().hex}"
        route = Route(
            statuses=list(statuses or []),
            final=final,
            delay_s=delay_s,
            authorization=authorization,
            headers=dict(headers or {}),
        )
        with self._lock:
            self._routes[path] = route
        return path, route

    def url(self, path: str) -> str:
        return self.base_url + path

    def handle(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, dict[str, str]]:
        """Record the request; return the status to answer with and extra headers."""
        with self._lock:
            route = self._routes.get(path.split("?", 1)[0])
            if route is None:
                return 404, {}
            # Recorded on arrival (status 0 until answered), so a client that gives
            # up on a slow answer still shows its attempt.
            index = len(route.requests)
            route.requests.append(Request(method, path, headers, body, time.monotonic()))
        if route.delay_s:
            time.sleep(route.delay_s)
        with self._lock:
            request = route.requests[index]
            if route.authorization is not None and request.header("Authorization") != (
                route.authorization
            ):
                status = 401
            else:
                status = route.statuses.pop(0) if route.statuses else route.final
            route.requests[index] = replace(request, status=status)
        return status, ({} if 200 <= status < 300 else dict(route.headers))


def _handler(receiver_box: list[Receiver]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            receiver = receiver_box[0]
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, extra = receiver.handle(
                self.command, self.path, dict(self.headers.items()), body
            )
            payload = b'{"detail": "scripted answer"}' if status >= 400 else b"{}"
            try:
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass  # the client gave up (a timeout test)

        do_POST = do_PUT = do_GET = _serve

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


@contextmanager
def running_receiver(
    *, cert_file: str | None = None, key_file: str | None = None
) -> Iterator[Receiver]:
    """Serve on a free loopback port, over TLS when a certificate is given."""
    box: list[Receiver] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(box))
    server.daemon_threads = True
    scheme = "http"
    if cert_file and key_file:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_file, key_file)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
    receiver = Receiver(server, scheme)
    box.append(receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield receiver
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
