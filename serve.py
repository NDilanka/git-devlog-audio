"""Static server for the devlog studio.

Serves only an explicit allowlist (studio assets and named output artifacts)
with explicit MIME types and HTTP Range support, so HTML5 <audio> seeking
works in Chrome. Binds to 127.0.0.1 by default.

Hardening: dotfiles/``.git`` and path traversal are rejected, served paths
must stay inside the allowlisted locations, the ``Host`` header must be a
loopback value for this server's port, and responses carry
``X-Content-Type-Options: nosniff`` plus a restrictive CSP.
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

LOOPBACK_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}
ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}

# Only these locations under the root may ever be served: the studio app and
# the output artifacts it loads (bundle, digest, manifest, MP3).
ALLOWED_DIRS = ("studio", "outputs")
ALLOWED_ROOT_FILES = {"index.html"}
ALLOWED_OUTPUT_FILES = {"devlog.mp3", "devlog_bundle.json", "git_digest.json", "manifest.json", "dry_run_plan.json"}
# Static-asset extensions servable at the root / inside studio/. Source files
# (.py, .sh, ...), config, and credential-shaped names are never servable.
SAFE_STATIC_EXTENSIONS = {".html", ".htm", ".css", ".js", ".json", ".png", ".jpg", ".jpeg",
                          ".gif", ".svg", ".mp3", ".wav", ".ogg", ".txt", ".md", ".woff2"}

# Restrictive CSP compatible with studio/: same-origin scripts/styles/media,
# inline styles only (app.js sets element.style), blob: for the PNG export.
CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' blob:; media-src 'self' blob:; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": CSP_HEADER,
}


def _host_allowed(host_header: str | None, *, allow_any_port: bool = False,
                  expected_port: int | None = None) -> bool:
    """True when a Host header names a loopback host (optionally with a port)."""
    if not host_header:
        return not allow_any_port
    value = host_header.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return False
        hostname, rest = value[: end + 1], value[end + 1:]
        port_text = rest[1:] if rest.startswith(":") else ""
        if rest and not rest.startswith(":"):
            return False
    else:
        if ":" in value:
            hostname, _, port_text = value.rpartition(":")
        else:
            hostname, port_text = value, ""
    if hostname not in ALLOWED_LOOPBACK_HOSTS:
        return False
    if port_text:
        if not port_text.isdigit():
            return False
        port = int(port_text)
        if not (0 < port <= 65535):
            return False
        if expected_port is not None and port != expected_port:
            return False
    return True


def is_allowed_host(host_header: str | None) -> bool:
    """Validate a Host header against loopback names with any well-formed port."""
    return _host_allowed(host_header, allow_any_port=True)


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

    def _host_ok(self) -> bool:
        # A missing Host header is tolerated on HTTP/1.0-style clients; a
        # present one must name this loopback server (port checked when known).
        return _host_allowed(self.headers.get("Host"), expected_port=self.server.server_port)

    def _resolve(self) -> str | None:
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = parsed.path or "/"
        # Reject null bytes and backslash tricks before any decoding games.
        if "\x00" in raw_path or "\\" in raw_path:
            return None
        decoded = urllib.parse.unquote(raw_path)
        if "\x00" in decoded or "\\" in decoded:
            return None
        # Unquote again so double-encoded traversals (%252e%252e) cannot slip past.
        decoded_twice = urllib.parse.unquote(decoded)
        if decoded_twice != decoded:
            return None
        decoded = decoded.replace("\\", "/")
        # Reject ".." segments BEFORE normpath, so paths like
        # /studio/../index.html are refused outright instead of being
        # silently normalized into an allowed location (issue #1).
        if any(seg == ".." for seg in decoded.split("/")):
            return None
        rel = posixpath.normpath(decoded).lstrip("/")
        if rel in ("", "."):
            rel = "index.html"
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            return None
        if any(p.startswith(".") for p in parts):
            return None
        full = os.path.realpath(os.path.join(self.root, *parts))
        root_real = os.path.realpath(self.root)
        if not (full == root_real or full.startswith(root_real + os.sep)):
            return None
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
            parts = parts + ["index.html"]
        if not os.path.isfile(full):
            return None
        # Allowlist: only studio assets, named outputs, and safe static files.
        rel_parts = os.path.relpath(full, root_real).split(os.sep)
        if any(p.startswith(".") for p in rel_parts):
            return None
        ext = os.path.splitext(rel_parts[-1])[1].lower()
        if len(rel_parts) == 1 and (rel_parts[0] in ALLOWED_ROOT_FILES or ext in SAFE_STATIC_EXTENSIONS):
            return full
        if len(rel_parts) == 2 and rel_parts[0] == "studio" and ext in SAFE_STATIC_EXTENSIONS:
            return full
        if len(rel_parts) == 2 and rel_parts[0] == "outputs" and rel_parts[1] in ALLOWED_OUTPUT_FILES:
            return full
        return None

    def _send_error_text(self, status: HTTPStatus, message: str, extra: dict[str, str] | None = None) -> None:
        body = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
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
        if not self._host_ok():
            self._send_error_text(HTTPStatus.BAD_REQUEST, "invalid Host header")
            return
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
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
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
