"""Issue #1 regressions: studio server hardening."""

from __future__ import annotations

import threading
import urllib.error
import urllib.request

import pytest

import serve


@pytest.fixture()
def site(tmp_path):
    root = tmp_path / "site"
    (root / "studio").mkdir(parents=True)
    (root / "outputs").mkdir()
    (root / ".git").mkdir()
    (root / "studio" / "index.html").write_text("<html>studio</html>", encoding="utf-8")
    (root / "studio" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (root / "studio" / "styles.css").write_text("body{}", encoding="utf-8")
    (root / "index.html").write_text("<html>root</html>", encoding="utf-8")
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
    (root / "devlog.py").write_text("# source must not be served\n", encoding="utf-8")
    (root / "outputs" / "devlog.mp3").write_bytes(b"\xff\xfb" + b"\x00" * 100)
    (root / "outputs" / "devlog_bundle.json").write_text("{}", encoding="utf-8")
    (root / "outputs" / "random.json").write_text("{}", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    srv = serve.make_server(str(root), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        yield {"base": f"http://127.0.0.1:{port}", "port": port, "root": root}
    finally:
        srv.shutdown()
        srv.server_close()


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def _code(url, headers=None):
    try:
        with _get(url, headers) as resp:
            resp.read()
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_dotfiles_and_git_rejected(site):
    for path in ("/.env", "/.git/config", "/.gitignore", "/.git/", "/%2egit/config"):
        assert _code(site["base"] + path) in (403, 404), path


def test_path_traversal_rejected(site):
    for path in (
        "/../outside.txt",
        "/%2e%2e/outside.txt",
        "/%2e%2e%2foutside.txt",
        "/studio/%2e%2e/%2e%2e/outside.txt",
        "/..%5coutside.txt",
        "/%252e%252e/outside.txt",
        "/studio/..\\outside.txt",
    ):
        assert _code(site["base"] + path) in (403, 404), path


def test_allowlist_legitimate_studio_and_outputs_served(site):
    with _get(site["base"] + "/studio/index.html") as resp:
        assert resp.status == 200
        assert b"studio" in resp.read()
    with _get(site["base"] + "/outputs/devlog.mp3") as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "audio/mpeg"
    with _get(site["base"] + "/outputs/devlog_bundle.json") as resp:
        assert resp.status == 200


def test_non_allowlisted_files_not_served(site):
    # Source files and arbitrary outputs are outside the allowlist.
    assert _code(site["base"] + "/devlog.py") == 404
    assert _code(site["base"] + "/outputs/random.json") == 404


def test_host_header_validation(site):
    assert _code(site["base"] + "/studio/index.html", {"Host": "evil.com"}) in (400, 403)
    assert _code(site["base"] + "/studio/index.html",
                 {"Host": f"127.0.0.1:{site['port']}"}) == 200
    assert _code(site["base"] + "/studio/index.html", {"Host": "localhost"}) == 200


def test_host_header_unit():
    assert serve.is_allowed_host("127.0.0.1")
    assert serve.is_allowed_host("localhost:8010")
    assert serve.is_allowed_host("[::1]:8010")
    assert not serve.is_allowed_host("evil.com")
    assert not serve.is_allowed_host("127.0.0.1.evil.com")
    assert not serve.is_allowed_host("example.com:8010")
    assert not serve.is_allowed_host("")
    assert not serve.is_allowed_host(None)


def test_security_headers_present(site):
    with _get(site["base"] + "/studio/index.html") as resp:
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "default-src 'self'" in csp
        assert "object-src 'none'" in csp
    # Error responses carry them too.
    try:
        _get(site["base"] + "/.env")
        raise AssertionError("expected error")
    except urllib.error.HTTPError as exc:
        assert exc.headers.get("X-Content-Type-Options") == "nosniff"
        assert exc.headers.get("Content-Security-Policy")
