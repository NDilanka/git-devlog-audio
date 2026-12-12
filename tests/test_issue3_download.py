"""Issue #3 regressions: TTS download hardening."""

from __future__ import annotations

import email.message
import hashlib
import io
import os
import urllib.error
import urllib.request

import pytest

import gmi_clients
from gmi_clients import GMIAPIError

BODY = b"ID3-test-audio-bytes" * 200
ALLOW = ("cdn.gmi-test.example",)


class _Resp:
    def __init__(self, body=BODY, content_type="audio/mpeg", url="https://cdn.gmi-test.example/out.mp3"):
        self._buf = io.BytesIO(body)
        self.headers = email.message.Message()
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        self._url = url

    def read(self, n=-1):
        return self._buf.read(n)

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _DownloadOpener:
    """Fake opener.open used via monkeypatched build_opener."""

    def __init__(self, behavior):
        self.behavior = behavior
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.behavior, BaseException):
            raise self.behavior
        return self.behavior


def _install(monkeypatch, behavior):
    opener = _DownloadOpener(behavior)
    monkeypatch.setattr(gmi_clients.urllib.request, "build_opener", lambda *a, **k: opener)
    return opener


def test_https_only_and_allowlist_unit():
    gmi_clients.validate_download_url("https://cdn.gmicloud.ai/a.mp3")
    gmi_clients.validate_download_url("https://api.gmi-serving.com/a.mp3")
    gmi_clients.validate_download_url("https://media.gmi.cloud/a.mp3")
    for bad in (
        "http://cdn.gmicloud.ai/a.mp3",
        "file:///etc/passwd",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/a.mp3",
        "https://evil.example/a.mp3",
        "https://gmi.cloud/a.mp3",
        "ftp://cdn.gmicloud.ai/a.mp3",
    ):
        with pytest.raises(GMIAPIError):
            gmi_clients.validate_download_url(bad)


def test_custom_allowlist_for_tests():
    gmi_clients.validate_download_url("https://cdn.gmi-test.example/a.mp3", allowlist=ALLOW)
    with pytest.raises(GMIAPIError):
        gmi_clients.validate_download_url("https://other.example/a.mp3", allowlist=ALLOW)


def test_download_rejects_http_and_arbitrary_host(monkeypatch, tmp_path):
    _install(monkeypatch, _Resp())
    dest = tmp_path / "out.mp3"
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file("http://cdn.gmicloud.ai/out.mp3", str(dest))
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file("https://169.254.169.254/x.mp3", str(dest))
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file("https://evil.example/out.mp3", str(dest))
    assert not dest.exists()
    assert not (tmp_path / "out.mp3.tmp").exists()


def test_download_success_atomic_rename(monkeypatch, tmp_path):
    _install(monkeypatch, _Resp())
    dest = tmp_path / "sub" / "out.mp3"
    result = gmi_clients.download_file(
        "https://cdn.gmi-test.example/out.mp3", str(dest), allowed_hosts=ALLOW)
    assert dest.read_bytes() == BODY
    assert result["bytes"] == len(BODY)
    assert result["sha256"] == hashlib.sha256(BODY).hexdigest()
    assert not (tmp_path / "sub" / "out.mp3.tmp").exists()


def test_download_rejects_non_audio_content_type(monkeypatch, tmp_path):
    _install(monkeypatch, _Resp(content_type="text/html; charset=utf-8"))
    dest = tmp_path / "out.mp3"
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file(
            "https://cdn.gmi-test.example/out.mp3", str(dest), allowed_hosts=ALLOW)
    assert not dest.exists()
    assert not (tmp_path / "out.mp3.tmp").exists()


def test_download_size_cap_cleans_tmp(monkeypatch, tmp_path):
    _install(monkeypatch, _Resp(body=b"x" * 5000))
    dest = tmp_path / "out.mp3"
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file(
            "https://cdn.gmi-test.example/out.mp3", str(dest),
            max_bytes=1024, allowed_hosts=ALLOW)
    assert not dest.exists()
    assert not (tmp_path / "out.mp3.tmp").exists()


def test_download_http_error_cleans_tmp(monkeypatch, tmp_path):
    err = urllib.error.HTTPError(
        "https://cdn.gmicloud.ai/x.mp3", 404, "no", email.message.Message(), io.BytesIO(b""))
    _install(monkeypatch, err)
    dest = tmp_path / "out.mp3"
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file("https://cdn.gmicloud.ai/out.mp3", str(dest))
    assert not dest.exists()
    assert not (tmp_path / "out.mp3.tmp").exists()


def test_download_redirect_to_disallowed_host_rejected():
    handler = gmi_clients._DownloadRedirectHandler(("cdn.gmi-test.example",))
    req = urllib.request.Request("https://cdn.gmi-test.example/a.mp3")
    with pytest.raises(GMIAPIError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/b.mp3")
    with pytest.raises(GMIAPIError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://cdn.gmi-test.example/b.mp3")


def test_download_redirect_same_allowlist_ok():
    handler = gmi_clients._DownloadRedirectHandler(("*.gmicloud.ai",))
    req = urllib.request.Request("https://cdn.gmicloud.ai/a.mp3")
    new = handler.redirect_request(req, None, 302, "Found", {}, "https://media.gmicloud.ai/b.mp3")
    assert new is not None
    assert new.full_url == "https://media.gmicloud.ai/b.mp3"
