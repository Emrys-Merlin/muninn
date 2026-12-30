"""The HTTP endpoints `/health` and `/status`, served from a thread."""

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

Check = Callable[[], tuple[bool, dict[str, Any]]]
"""Whether all is well (200, else 503), and the JSON body."""


def serve(port: int, routes: dict[str, Check], host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """Serve `routes` in a daemon thread; `shutdown()` and `server_close()` end it."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self) -> None:
            check = routes.get(self.path.partition("?")[0])
            if check is None:
                self.send_error(404)
                return
            ok, body = check()
            data = json.dumps(body).encode()
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        do_HEAD = do_GET

        def log_message(self, format: str, *args: Any) -> None:
            """Monitors poll often; their requests are not worth a log line."""

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
