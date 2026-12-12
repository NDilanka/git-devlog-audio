"""Issue #5 regressions: spend threshold is an estimate, prompt/usage bounds."""

from __future__ import annotations

import email.message
import io
import json
import math
import urllib.request

import pytest

import devlog
import gmi_clients
from gmi_clients import GMIAPIError

KEY = "test-key-not-real-123"


def test_max_spend_help_wording_is_estimate_not_hard_cap():
    import inspect

    src = inspect.getsource(devlog.parse_args)
    assert "Client-side estimate threshold" in src
    assert "NOT a" in src and "hard cap" in src


def test_conservative_token_ratio():
    assert devlog.CONSERVATIVE_CHARS_PER_TOKEN == 2
    assert devlog.TOKEN_SAFETY_MARGIN >= 1.25
    messages = [{"role": "user", "content": "x" * 1000}]
    est = devlog.worst_case_estimate(messages, 1050)
    # 1000 chars at 2 chars/token * 1.25 margin = 625 tokens (vs 334 at 3).
    assert est["prompt_tokens_estimate"] == 625


def test_prompt_caps_in_build_messages():
    big = {
        "repo_name": "r" * 1,
        "branch": "main",
        "unique_files": ["f" * 100] * 3000,
        "commits": [
            {"short_hash": "abc1234", "date": "2026-01-01", "category": "feat",
             "subject": "s" * 400, "files": [{"path": "p" * 900}]}
            for _ in range(300)
        ],
    }
    with pytest.raises(ValueError):
        devlog.build_messages(big, 1050)


def test_prompt_caps_in_worst_case_estimate():
    messages = [{"role": "user", "content": "x" * (devlog.MAX_PROMPT_CHARS + 1)}]
    with pytest.raises(ValueError):
        devlog.worst_case_estimate(messages, 1050)


def test_validate_prompt_text_byte_cap():
    # Each 'é' is 2 bytes UTF-8: chars under cap but bytes over byte cap.
    content = "é" * 250_000
    assert len(content) > devlog.MAX_PROMPT_CHARS  # chars cap also trips; use smaller below
    msgs = [{"role": "user", "content": "é" * 90_000}]
    assert len(("é" * 90_000).encode("utf-8")) == 180_000 < gmi_clients.MAX_PROMPT_BYTES
    gmi_clients.validate_prompt_text(msgs)  # within both caps
    over = [{"role": "user", "content": "é" * 300_000}]
    with pytest.raises(GMIAPIError):
        gmi_clients.validate_prompt_text(over)


class _ChatResp:
    def __init__(self, payload):
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))
        self.headers = email.message.Message()

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _chat_payload(usage):
    return {
        "id": "r1",
        "model": gmi_clients.SCRIPT_MODEL,
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
        "usage": usage,
    }


class _Opener:
    def __init__(self, payload):
        self.payload = payload

    def open(self, request, timeout=None):
        return _ChatResp(self.payload)


def _call(monkeypatch, usage):
    monkeypatch.setattr(
        gmi_clients.urllib.request, "build_opener",
        lambda *a, **k: _Opener(_chat_payload(usage)))
    return gmi_clients.call_chat_completion(
        gmi_clients.SCRIPT_MODEL, [{"role": "user", "content": "hi"}], KEY)


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": -1, "completion_tokens": 10, "total_tokens": 9},
    {"prompt_tokens": "many", "completion_tokens": 10, "total_tokens": 20},
    {"prompt_tokens": 10, "completion_tokens": float("inf"), "total_tokens": 20},
    {"prompt_tokens": 10, "completion_tokens": float("nan"), "total_tokens": 20},
    {"prompt_tokens": 99_000_000, "completion_tokens": 10, "total_tokens": 99_000_010},
    {"prompt_tokens": True, "completion_tokens": 10, "total_tokens": 11},
    {"prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 50},
    {"prompt_tokens": 1.5, "completion_tokens": 10, "total_tokens": 11},
])
def test_invalid_usage_rejected(monkeypatch, usage):
    with pytest.raises(GMIAPIError):
        _call(monkeypatch, usage)


def test_valid_usage_accepted(monkeypatch):
    result = _call(monkeypatch, {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150})
    assert result["prompt_tokens"] == 100
    assert result["completion_tokens"] == 50


def test_observed_cost_warning_emitted(tiny_repo, tmp_path, monkeypatch, capsys):
    import os
    from conftest import commit, write

    monkeypatch.setenv("GMI_API_KEY", KEY)
    digest = devlog.extract_digest(str(tiny_repo))

    def expensive_chat(*a, **k):
        return {
            "request_id": "r-expensive", "model": gmi_clients.SCRIPT_MODEL,
            "content": json.dumps(_script(digest)),
            "reasoning_chars": 0, "finish_reason": "stop",
            "prompt_tokens": 1000, "completion_tokens": 900, "total_tokens": 1900,
            "elapsed_seconds": 1.0,
            "cost_usd": 0.01,
            "cost_micro_usd": 10_000_000,  # $10 observed >> $0.15 threshold
        }

    monkeypatch.setattr(devlog, "call_chat_completion", expensive_chat)
    # Stop before TTS spend: stage1 + tts exceeds cap -> EXIT_SPEND_CAP path,
    # but the observed-cost warning must already have been emitted.
    code = devlog.main(["--repo", str(tiny_repo), "--outputs-dir", str(tmp_path / "o"),
                        "--live", "--max-spend-usd", "0.15"])
    err = capsys.readouterr().err
    assert "WARNING" in err
    assert "observed stage 1 cost" in err
    assert "not a provider-enforced hard cap" in err
    assert code == devlog.EXIT_SPEND_CAP


def _script(digest):
    shorts = [c["short_hash"] for c in digest["commits"]]
    spoken = " ".join(["The history shows steady progress on the app."] * 6)
    return {
        "title": "T",
        "hook": "A short devlog about recent commits in this repository.",
        "full_narration": spoken,
        "chapters": [
            {"id": "ch1", "heading": "Start", "spoken_text": spoken,
             "commit_refs": shorts[:1], "cited_files": ["app.py"]},
            {"id": "ch2", "heading": "End", "spoken_text": spoken,
             "commit_refs": shorts[1:2], "cited_files": ["app.py"]},
        ],
    }
