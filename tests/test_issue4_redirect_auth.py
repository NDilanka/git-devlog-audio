"""Issue #4 regressions: Authorization stripped cross-origin; no downgrades."""

from __future__ import annotations

import urllib.request

import pytest

import gmi_clients
from gmi_clients import GMIAPIError


def _req(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    return req


def test_cross_origin_redirect_strips_authorization():
    handler = gmi_clients._AuthStrippingRedirectHandler()
    req = _req("https://api.gmi-serving.com/v1/x", {"Authorization": "Bearer secret-key"})
    # Make sure the header also exists in unredirected storage (POST-like path).
    req.unredirected_hdrs["Authorization"] = "Bearer secret-key"
    new = handler.redirect_request(
        req, None, 302, "Found", {}, "https://console.gmicloud.ai/other")
    assert new is not None
    assert new.get_header("Authorization") is None
    assert all(k.lower() != "authorization" for k in new.unredirected_hdrs)


def test_cross_port_redirect_strips_authorization():
    handler = gmi_clients._AuthStrippingRedirectHandler()
    req = _req("http://127.0.0.1:8010/a", {"Authorization": "Bearer k"})
    new = handler.redirect_request(
        req, None, 302, "Found", {}, "http://localhost:8010/b")
    assert new is not None
    assert new.get_header("Authorization") is None


def test_same_origin_redirect_keeps_authorization():
    handler = gmi_clients._AuthStrippingRedirectHandler()
    req = _req("https://api.gmi-serving.com/v1/x", {"Authorization": "Bearer k"})
    new = handler.redirect_request(
        req, None, 302, "Found", {}, "https://api.gmi-serving.com/v1/y")
    assert new is not None
    assert new.get_header("Authorization") == "Bearer k"


def test_https_to_http_downgrade_blocked():
    handler = gmi_clients._AuthStrippingRedirectHandler()
    req = _req("https://api.gmi-serving.com/v1/x", {"Authorization": "Bearer k"})
    with pytest.raises(GMIAPIError):
        handler.redirect_request(
            req, None, 302, "Found", {}, "http://api.gmi-serving.com/v1/y")


def test_redirect_to_non_http_scheme_blocked():
    handler = gmi_clients._AuthStrippingRedirectHandler()
    req = _req("https://api.gmi-serving.com/v1/x", {"Authorization": "Bearer k"})
    with pytest.raises(GMIAPIError):
        handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/passwd")


def test_case_insensitive_authorization_strip():
    handler = gmi_clients._AuthStrippingRedirectHandler()
    req = _req("https://a.example/x", {"Authorization": "Bearer k"})
    req.headers["authorization"] = "Bearer k"
    new = handler.redirect_request(
        req, None, 307, "Temporary Redirect", {}, "https://b.example/y")
    assert new is not None
    assert new.get_header("Authorization") is None
    assert all(k.lower() != "authorization" for k in new.headers)
