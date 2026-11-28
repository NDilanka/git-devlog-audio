"""Static server for the devlog studio.

Serves the repository root with explicit MIME types and HTTP Range support, so
HTML5 <audio> seeking works in Chrome. Binds to 127.0.0.1 by default.
"""

from __future__ import annotations

import argparse
import os
import posixpath
import sys
import urllib.parse
from http import HTTPStatus
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from typing import Any

HOST = "127.0.0.1"
DEFAULT_PORT = 8010

MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".json": "application/json",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}
CHUNK = 64 * 1024


def mime_for(path: str) -> str:
    """Return the MIME type for a path, defaulting to application/octet-stream."""
    return MIME_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """Parse a single 'bytes=' range. Returns (start, end) inclusive, or None if unsatisfiable.

    Raises ValueError for malformed headers.
    """
    if not header.startswith("bytes="):
        raise ValueError("unsupported range unit")
    spec = header[len("bytes="):].strip()
    if "," in spec:
        raise ValueError("multiple ranges not supported")
    if "-" not in spec:
        raise ValueError("malformed range")
    first, last = spec.split("-", 1)
    if first == "":
        # Suffix range: last N bytes.
        if not last.isdigit():
            raise ValueError("malformed suffix range")
        length = int(last)
        if length == 0:
            return None
        start = max(0, size - length)
        end = size - 1
    else:
        if not first.isdigit():
            raise ValueError("malformed range start")
        start = int(first)
        if last == "":
            end = size - 1
        elif last.isdigit():
            end = min(int(last), size - 1)
        else:
            raise ValueError("malformed range end")
    if start >= size or start > end:
        return None
    return start, end


class DevlogHandler(BaseHTTPRequestHandler):
    server_version = "day10-devlog/1.0"
    root: str = os.getcwd()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        return

    def _resolve(self) -> str | None:
        parsed = urllib.parse.urlsplit(self.path)
        rel = posixpath.normpath(urllib.parse.unquote(parsed.path)).lstrip("/")
        if rel in ("", "."):
            rel = "index.html"
        full = os.path.realpath(os.path.join(self.root, *rel.split("/")))
        root_real = os.path.realpath(self.root)
        if not (full == root_real or full.startswith(root_real + os.sep)):
            return None
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
        return full if os.path.isfile(full) else None

    def _send_error_text(self, status: HTTPStatus, message: str, extra: dict[str, str] | None = None) -> None:
        body = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802 - stdlib naming
        self._serve(head_only=True)

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        self._serve(head_only=False)

    def _serve(self, head_only: bool) -> None:
        path = self._resolve()
        if path is None:
            self._send_error_text(HTTPStatus.NOT_FOUND, "not found")
            return
        size = os.path.getsize(path)
        content_type = mime_for(path)
        range_header = self.headers.get("Range")
        start, end, status = 0, size - 1, HTTPStatus.OK
        extra = {"Accept-Ranges": "bytes"}
        if range_header:
            try:
                parsed = parse_range(range_header, size)
            except ValueError:
                parsed = "malformed"
            if parsed is None or parsed == "malformed":
                if parsed is None:
                    self._send_error_text(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, "range not satisfiable",
                                          {"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
                    return
                # Malformed ranges are ignored per RFC 9110; serve the full body.
            else:
                start, end = parsed
                status = HTTPStatus.PARTIAL_CONTENT
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        if head_only:
            return
        with open(path, "rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(CHUNK, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(chunk)


def make_server(root: str, port: int = DEFAULT_PORT, host: str = HOST) -> ThreadingHTTPServer:
    """Create a server bound to host:port serving root. Pass port=0 for an ephemeral port."""
    if host != "127.0.0.1" and host != "localhost":
        raise ValueError("server must bind to 127.0.0.1 or localhost")
    handler = type("BoundDevlogHandler", (DevlogHandler,), {"root": os.path.abspath(root)})
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the devlog studio on 127.0.0.1.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port (default: 8010)")
    parser.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)),
                        help="Directory to serve (default: this project)")
    args = parser.parse_args(argv)
    server = make_server(args.root, args.port)
    host, port = server.server_address[:2]
    print(f"Serving {args.root} at http://{host}:{port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
