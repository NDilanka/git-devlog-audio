"""Stdlib-only clients for GMI Cloud chat completions and the MiniMax TTS request queue.

Spend safety rules:
- POST requests are NEVER retried (chat completions and TTS submission).
- GET polling tolerates up to MAX_CONSECUTIVE_POLL_ERRORS consecutive transient errors.
- The API key is never logged or persisted; use redact() on any text shown to humans.
- ``Authorization`` is stripped on any cross-origin redirect, and HTTPS ->
  HTTP downgrade redirects fail closed.
- Audio downloads are HTTPS-only, domain-allowlisted, size-capped, checked
  for an audio Content-Type, and atomically renamed from a ``.tmp`` file.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

CHAT_COMPLETIONS_URL = "https://api.gmi-serving.com/v1/chat/completions"
TTS_BASE_URL = "https://console.gmicloud.ai/api/v1/ie/requestqueue/apikey/requests"
TTS_MODEL = "minimax-tts-speech-2.8-turbo"
SCRIPT_MODEL = "Qwen/Qwen3.6-35B-A3B"
USER_AGENT = "day10-git-devlog-audio/1.0"
MAX_CONSECUTIVE_POLL_ERRORS = 3

PROMPT_MICRO_USD_PER_TOKEN = 0.248  # $0.248 / 1M tokens
COMPLETION_MICRO_USD_PER_TOKEN = 1.485  # $1.485 / 1M tokens

# Resource limits (issue #6) and prompt caps (issue #5).
MAX_API_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_PROMPT_CHARS = 100_000
MAX_PROMPT_BYTES = 400_000
MAX_USAGE_TOKENS = 10_000_000

AUDIO_CONTENT_TYPES = {
    "audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/wave",
    "audio/ogg", "audio/mp4", "audio/aac", "audio/flac", "audio/x-flac",
}
# Hosts a TTS audio download may come from. Patterns: exact host or "*.suffix".
DEFAULT_DOWNLOAD_ALLOWLIST = (
    "api.gmi.cloud", "api.gmi-serving.com", "console.gmicloud.ai",
    "*.gmi.cloud", "*.gmicloud.ai", "*.gmi-serving.com",
)

VOICE_IDS = [
    "English_Steadymentor",
    "English_expressive_narrator",
    "English_CalmWoman",
    "English_Trustworth_Man",
    "English_Gentle-voiced_man",
    "English_CaptivatingStoryteller",
    "English_FriendlyPerson",
]
TTS_FORMATS = ["mp3", "flac"]
TTS_SAMPLE_RATES = ["8000", "16000", "22050", "24000", "32000", "44100"]
TTS_BITRATES = ["32000", "64000", "128000", "256000"]
TTS_CHANNELS = ["1", "2"]
TTS_EMOTIONS = ["auto", "calm", "happy", "sad", "angry", "fearful", "disgusted", "surprised"]

_THINK_BLOCK = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)


class GMIError(RuntimeError):
    """Base error for GMI client failures."""


class GMIConfigError(GMIError):
    """Missing or invalid configuration, such as an absent API key."""


class GMIAPIError(GMIError):
    """HTTP or transport failure from a GMI endpoint."""

    def __init__(self, message: str, status: int | None = None, transient: bool = False):
        super().__init__(message)
        self.status = status
        self.transient = transient


class GMITimeoutError(GMIError):
    """Polling exceeded max_wait."""


def load_api_key(environ: dict[str, str] | None = None) -> str:
    """Read GMI_API_KEY from the environment. Raises GMIConfigError when absent."""
    env = os.environ if environ is None else environ
    key = (env.get("GMI_API_KEY") or "").strip()
    if not key:
        raise GMIConfigError("GMI_API_KEY is not set")
    return key


def redact(text: Any, api_key: str | None = None) -> str:
    """Remove API keys and bearer tokens from text before it is shown or stored."""
    result = "" if text is None else str(text)
    if api_key:
        result = result.replace(api_key, "***REDACTED***")
    result = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***REDACTED***", result, flags=re.IGNORECASE)
    return result


def strip_think(content: str) -> tuple[str, int]:
    """Remove <think>...</think> blocks. Returns (clean_text, removed_reasoning_chars).

    An unclosed <think> swallows the rest of the text.
    """
    if not content:
        return "", 0
    removed = 0

    def _count(match: re.Match[str]) -> str:
        nonlocal removed
        removed += len(match.group(0))
        return ""

    cleaned = _THINK_BLOCK.sub(_count, content)
    open_index = cleaned.lower().find("<think>")
    if open_index != -1:
        removed += len(cleaned) - open_index
        cleaned = cleaned[:open_index]
    return cleaned.strip(), removed


def micro_usd_for_tokens(prompt_tokens: int, completion_tokens: int) -> int:
    """List price in micro-USD for the chat model, rounded to nearest micro-USD."""
    micro = prompt_tokens * PROMPT_MICRO_USD_PER_TOKEN + completion_tokens * COMPLETION_MICRO_USD_PER_TOKEN
    return int(round(micro))


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from LLM output.

    Handles plain JSON, fenced json blocks, and JSON embedded in prose.
    Raises ValueError if no object can be parsed.
    """
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    cleaned, _ = strip_think(text)
    candidates: list[str] = [cleaned]
    for block in re.findall(r"```(?:json|JSON)?\s*(.*?)```", cleaned, flags=re.DOTALL):
        candidates.append(block.strip())
    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except (ValueError, TypeError):
            pass
    for candidate in candidates:
        for match in re.finditer(r"\{", candidate):
            try:
                value, _ = decoder.raw_decode(candidate[match.start():])
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("no JSON object found in LLM output")


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }


def _read_bounded(response: Any, max_bytes: int = MAX_API_RESPONSE_BYTES) -> bytes:
    """Read a response body in chunks, failing closed past max_bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(64 * 1024)
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise GMIAPIError(f"response exceeded {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _read_json(response: Any) -> dict[str, Any]:
    raw = _read_bounded(response)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(raw) if raw else {}
    except ValueError as exc:
        raise GMIAPIError("response was not valid JSON") from exc
    if not isinstance(data, dict):
        raise GMIAPIError("unexpected non-object JSON response")
    return data


def _validate_usage_value(name: str, value: Any) -> int:
    """Validate one usage count: non-negative finite int within sane bounds."""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise GMIAPIError(f"invalid usage value for {name}: {value!r}")
    if isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            raise GMIAPIError(f"invalid usage value for {name}: {value!r}")
        value = int(value)
    if not isinstance(value, int):
        raise GMIAPIError(f"invalid usage value for {name}: {type(value).__name__}")
    if value < 0 or value > MAX_USAGE_TOKENS:
        raise GMIAPIError(f"usage value for {name} out of bounds: {value}")
    return value


def validate_prompt_text(messages: list[dict[str, str]]) -> None:
    """Enforce hard prompt caps before any spend (issue #5)."""
    total_chars = 0
    total_bytes = 0
    for message in messages:
        content = message.get("content") or ""
        if not isinstance(content, str):
            raise GMIAPIError("prompt message content must be text")
        total_chars += len(content)
        total_bytes += len(content.encode("utf-8"))
    if total_chars > MAX_PROMPT_CHARS or total_bytes > MAX_PROMPT_BYTES:
        raise GMIAPIError(
            f"prompt exceeds size caps ({total_chars} chars, {total_bytes} bytes; "
            f"max {MAX_PROMPT_CHARS} chars / {MAX_PROMPT_BYTES} bytes)"
        )


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, host, port


class _AuthStrippingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that never forwards Authorization across origins.

    Fails closed on HTTPS -> HTTP downgrade. Same-origin redirects keep
    headers per stdlib behaviour; any scheme/host/port change strips
    Authorization from both ``headers`` and ``unredirected_hdrs``.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        old_scheme, old_host, old_port = _origin(req.full_url)
        new_scheme, new_host, new_port = _origin(newurl)
        if old_scheme == "https" and new_scheme == "http":
            raise GMIAPIError("refusing HTTPS to HTTP redirect downgrade")
        if new_scheme not in ("http", "https"):
            raise GMIAPIError(f"refusing redirect to non-HTTP scheme: {new_scheme!r}")
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        if (old_scheme, old_host, old_port) != (new_scheme, new_host, new_port):
            for store in (new_req.headers, getattr(new_req, "unredirected_hdrs", {})):
                for key in list(store.keys()):
                    if key.lower() == "authorization":
                        del store[key]
        return new_req


_ORIGINAL_URLOPEN = urllib.request.urlopen


def _urlopen_stubbed() -> bool:
    """True when a test has replaced urllib.request.urlopen (the historic seam)."""
    return urllib.request.urlopen is not _ORIGINAL_URLOPEN


def _open_with_redirect_policy(request: urllib.request.Request, timeout: float):
    """Open a request with the auth-stripping redirect handler.

    Production always uses the hardened opener. When a test stubs
    ``urllib.request.urlopen`` that stub is honored instead, so offline
    tests keep working without weakening the production path.
    """
    if _urlopen_stubbed():
        return urllib.request.urlopen(request, timeout=timeout)
    opener = urllib.request.build_opener(_AuthStrippingRedirectHandler())
    return opener.open(request, timeout=timeout)


def _http_error_message(exc: urllib.error.HTTPError, api_key: str) -> str:
    try:
        body = exc.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - body is best-effort diagnostics only
        body = ""
    return redact(f"HTTP {exc.code}: {body[:500]}", api_key)


def call_chat_completion(
    model: str,
    messages: list[dict[str, str]],
    api_key: str,
    max_tokens: int = 4096,
    temperature: float = 0.0,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Make ONE chat completion POST. Never retried.

    Returns a dict with request_id, model, content (think-stripped), reasoning_chars,
    finish_reason, prompt_tokens, completion_tokens, total_tokens, elapsed_seconds,
    cost_usd, and cost_micro_usd.
    """
    validate_prompt_text(messages)
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    request = urllib.request.Request(
        CHAT_COMPLETIONS_URL,
        data=json.dumps(body).encode("utf-8"),
        headers=_headers(api_key),
        method="POST",
    )
    started = time.monotonic()
    try:
        with _open_with_redirect_policy(request, timeout=timeout) as response:
            data = _read_json(response)
    except urllib.error.HTTPError as exc:
        raise GMIAPIError(_http_error_message(exc, api_key), status=exc.code, transient=False) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GMIAPIError(redact(f"chat completion transport error: {exc}", api_key)) from None
    elapsed = round(time.monotonic() - started, 3)

    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GMIAPIError("chat completion response missing choices[0].message") from exc
    raw_content = message.get("content") or ""
    content, think_chars = strip_think(raw_content)
    reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
    reasoning_chars = len(reasoning) + think_chars

    usage = data.get("usage") or {}
    if not isinstance(usage, dict):
        raise GMIAPIError("chat completion response usage was not an object")
    prompt_tokens = _validate_usage_value("prompt_tokens", usage.get("prompt_tokens"))
    completion_tokens = _validate_usage_value("completion_tokens", usage.get("completion_tokens"))
    total_tokens = _validate_usage_value("total_tokens", usage.get("total_tokens"))
    if total_tokens == 0:
        total_tokens = prompt_tokens + completion_tokens
    elif total_tokens < prompt_tokens + completion_tokens:
        raise GMIAPIError("usage total_tokens is smaller than prompt + completion tokens")
    micro = micro_usd_for_tokens(prompt_tokens, completion_tokens)

    return {
        "request_id": str(data.get("id") or ""),
        "model": str(data.get("model") or model),
        "content": content,
        "reasoning_chars": reasoning_chars,
        "finish_reason": (data.get("choices") or [{}])[0].get("finish_reason"),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "elapsed_seconds": elapsed,
        "cost_usd": round(micro / 1_000_000, 6),
        "cost_micro_usd": micro,
    }


def build_tts_payload(
    text: str,
    voice_id: str = "English_Steadymentor",
    speed: float = 1.0,
    vol: float = 1.0,
    pitch: int = 0,
    emotion: str = "auto",
    language_boost: str = "auto",
    audio_format: str = "mp3",
    audio_sample_rate: str = "44100",
    bitrate: str = "128000",
    channel: str = "2",
) -> dict[str, Any]:
    """Build and validate the MiniMax TTS payload. Numeric enums are STRINGS."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    if voice_id not in VOICE_IDS:
        raise ValueError(f"unsupported voice_id: {voice_id}")
    if not (0.5 <= float(speed) <= 2.0):
        raise ValueError("speed must be within 0.5..2.0")
    if audio_format not in TTS_FORMATS:
        raise ValueError(f"unsupported format: {audio_format}")
    if str(audio_sample_rate) not in TTS_SAMPLE_RATES:
        raise ValueError(f"unsupported audio_sample_rate: {audio_sample_rate}")
    if str(bitrate) not in TTS_BITRATES:
        raise ValueError(f"unsupported bitrate: {bitrate}")
    if str(channel) not in TTS_CHANNELS:
        raise ValueError(f"unsupported channel: {channel}")
    if emotion not in TTS_EMOTIONS:
        raise ValueError(f"unsupported emotion: {emotion}")
    return {
        "text": text,
        "voice_id": voice_id,
        "speed": float(speed),
        "vol": float(vol),
        "pitch": int(pitch),
        "emotion": emotion,
        "language_boost": language_boost,
        "format": audio_format,
        "audio_sample_rate": str(audio_sample_rate),
        "bitrate": str(bitrate),
        "channel": str(channel),
    }


def _extract_request_id(data: dict[str, Any]) -> str:
    for candidate in (data.get("request_id"), data.get("id")):
        if candidate:
            return str(candidate)
    nested = data.get("data")
    if isinstance(nested, dict):
        for candidate in (nested.get("request_id"), nested.get("id")):
            if candidate:
                return str(candidate)
    return ""


def submit_tts_request(payload: dict[str, Any], api_key: str, timeout: float = 60.0) -> dict[str, Any]:
    """Send ONE TTS submission POST. Never retried. Returns the response dict plus request_id."""
    body = {"model": TTS_MODEL, "payload": payload}
    request = urllib.request.Request(
        TTS_BASE_URL,
        data=json.dumps(body).encode("utf-8"),
        headers=_headers(api_key),
        method="POST",
    )
    try:
        with _open_with_redirect_policy(request, timeout=timeout) as response:
            data = _read_json(response)
    except urllib.error.HTTPError as exc:
        raise GMIAPIError(_http_error_message(exc, api_key), status=exc.code, transient=False) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GMIAPIError(redact(f"TTS submit transport error: {exc}", api_key)) from None
    request_id = _extract_request_id(data)
    if not request_id:
        raise GMIAPIError("TTS submit response contained no request_id")
    data["request_id"] = request_id
    return data


def _status_of(data: dict[str, Any]) -> str:
    status = data.get("status")
    if status is None and isinstance(data.get("data"), dict):
        status = data["data"].get("status")
    return str(status or "").lower()


def poll_tts_request(
    request_id: str,
    api_key: str,
    poll_interval: float = 2.0,
    max_wait: float = 300.0,
    timeout: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Poll a TTS request until it succeeds or fails.

    Tolerates up to MAX_CONSECUTIVE_POLL_ERRORS consecutive transient errors
    (network errors, timeouts, HTTP 429 and 5xx). Raises GMIAPIError on a failed
    job or too many errors, and GMITimeoutError when max_wait is exceeded.
    """
    url = f"{TTS_BASE_URL}/{request_id}"
    started = clock()
    consecutive_errors = 0
    while True:
        request = urllib.request.Request(url, headers=_headers(api_key), method="GET")
        try:
            with _open_with_redirect_policy(request, timeout=timeout) as response:
                data = _read_json(response)
            consecutive_errors = 0
        except urllib.error.HTTPError as exc:
            transient = exc.code == 429 or exc.code >= 500
            if not transient:
                raise GMIAPIError(_http_error_message(exc, api_key), status=exc.code) from None
            consecutive_errors += 1
            if consecutive_errors > MAX_CONSECUTIVE_POLL_ERRORS:
                raise GMIAPIError(f"poll failed {consecutive_errors} times in a row", status=exc.code) from None
            data = None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            consecutive_errors += 1
            if consecutive_errors > MAX_CONSECUTIVE_POLL_ERRORS:
                raise GMIAPIError("poll failed with repeated transport errors", transient=True) from None
            data = None

        if data is not None:
            status = _status_of(data)
            if status in ("success", "succeeded", "completed", "complete", "done"):
                return data
            if status in ("failed", "failure", "error", "cancelled", "canceled"):
                raise GMIAPIError(redact(f"TTS request {request_id} ended with status {status}", api_key))

        if clock() - started >= max_wait:
            raise GMITimeoutError(f"TTS request {request_id} did not finish within {max_wait} seconds")
        sleep(poll_interval)


def _host_is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_safe_audio_candidate(url: Any) -> bool:
    """HTTPS-only, hostname-not-IP-literal check for TTS response URLs (issue #3).

    Rejects `http://` downgrades and IP-literal hosts such as
    `169.254.169.254` (link-local metadata), `127.0.0.1`, or `::1`.
    """
    if not isinstance(url, str):
        return False
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        return False
    host = (parts.hostname or "").lower()
    if not host or _host_is_ip_literal(host):
        return False
    return True


def _walk_urls(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        if _is_safe_audio_candidate(value):
            found.append(value)
    elif isinstance(value, dict):
        for key in ("url", "audio_url", "media_url"):
            if _is_safe_audio_candidate(value.get(key)):
                found.append(value[key])
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_urls(item))
    return found


def extract_audio_url(response: dict[str, Any]) -> str | None:
    """Return the audio/media URL from a completed TTS response, or None.

    Looks at outcome.media_urls (list of {id, url} dicts or list of strings),
    then outcome.audio_url. Prefers .mp3 and .flac URLs. Only `https://`
    URLs with a non-IP-literal hostname are accepted (issue #3).
    """
    if not isinstance(response, dict):
        return None
    outcome = response.get("outcome")
    if not isinstance(outcome, dict) and isinstance(response.get("data"), dict):
        outcome = response["data"].get("outcome")
    if not isinstance(outcome, dict):
        return None
    urls: list[str] = []
    urls.extend(_walk_urls(outcome.get("media_urls")))
    if _is_safe_audio_candidate(outcome.get("audio_url")):
        urls.append(outcome["audio_url"])
    if not urls:
        return None
    for url in urls:
        path = url.split("?", 1)[0].lower()
        if path.endswith((".mp3", ".flac")):
            return url
    return urls[0]


def validate_download_url(url: str, *, allowlist: tuple[str, ...] | list[str] | None = None) -> str:
    """Validate a TTS download URL: HTTPS only, allowlisted host, no IP literals.

    Returns the normalized host. Raises GMIAPIError on any violation, which
    rejects arbitrary hosts and private/link-local addresses such as
    169.254.169.254 (they are IP literals and never on the allowlist).
    """
    patterns = tuple(p.lower() for p in (allowlist if allowlist is not None else DEFAULT_DOWNLOAD_ALLOWLIST))
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        raise GMIAPIError(f"download URL must use https: {parts.scheme or '(none)'}")
    host = (parts.hostname or "").lower()
    if not host:
        raise GMIAPIError("download URL has no host")
    if _host_is_ip_literal(host):
        raise GMIAPIError(f"download URL host must be a domain name, not an IP literal: {host}")
    for pattern in patterns:
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return host
        elif host == pattern:
            return host
    raise GMIAPIError(f"download URL host is not allowlisted: {host}")
    return host


def _response_content_type(response: Any) -> str:
    headers = getattr(response, "headers", None) or getattr(response, "hdrs", None)
    if headers is None:
        return ""
    try:
        value = headers.get("Content-Type", "") if hasattr(headers, "get") else ""
    except Exception:  # noqa: BLE001 - malformed header containers are hostile input
        return ""
    return (value or "").split(";", 1)[0].strip().lower()


class _DownloadRedirectHandler(_AuthStrippingRedirectHandler):
    """Redirect policy for audio downloads: every hop must stay HTTPS and
    on the download allowlist. No Authorization is sent to downloads at all,
    but the shared base handler still guards downgrades if one appears."""

    def __init__(self, allowlist: tuple[str, ...] | None = None):
        super().__init__()
        self._allowlist = allowlist

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        validate_download_url(newurl, allowlist=self._allowlist)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_file(
    url: str,
    dest_path: str,
    timeout: float = 120.0,
    *,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    allowed_hosts: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Download URL to dest_path atomically. Returns {path, bytes, sha256}.

    HTTPS + domain allowlist enforced (initial URL and every redirect hop),
    audio Content-Type required, cumulative size cap enforced while
    streaming, and the body lands in ``dest_path + '.tmp'`` first; the final
    path is replaced only after all checks pass. The temp file is removed on
    any failure so no partial/corrupt artifact is left behind.
    """
    validate_download_url(url, allowlist=allowed_hosts)
    dest_abs = os.path.abspath(dest_path)
    dest_dir = os.path.dirname(dest_abs)
    os.makedirs(dest_dir, exist_ok=True)
    tmp_path = dest_abs + ".tmp"
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(
        _DownloadRedirectHandler(tuple(p.lower() for p in allowed_hosts) if allowed_hosts else None))
    try:
        opened = (urllib.request.urlopen(request, timeout=timeout) if _urlopen_stubbed()
                  else opener.open(request, timeout=timeout))
        with opened as response:
            # Re-validate the final URL in case a transport followed a hop
            # without invoking our handler (e.g. mocked urlopen in tests).
            final_url = getattr(response, "geturl", lambda: url)() or url
            validate_download_url(final_url, allowlist=allowed_hosts)
            content_type = _response_content_type(response)
            # Fail closed when a real headers object exists: its Content-Type
            # must be an audio type, even if the header is empty/missing.
            # Stub responses without `.headers` (None) keep working in tests.
            has_real_headers = getattr(response, "headers", None) is not None
            if has_real_headers:
                if content_type not in AUDIO_CONTENT_TYPES:
                    raise GMIAPIError(f"download Content-Type is not audio: {content_type or '(missing)'}")
            elif content_type and content_type not in AUDIO_CONTENT_TYPES:
                raise GMIAPIError(f"download Content-Type is not audio: {content_type}")
            with open(tmp_path, "wb") as handle:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise GMIAPIError(f"download exceeded {max_bytes} bytes")
                    handle.write(chunk)
                    digest.update(chunk)
    except GMIAPIError:
        _remove_quietly(tmp_path)
        raise
    except urllib.error.HTTPError as exc:
        _remove_quietly(tmp_path)
        raise GMIAPIError(f"download failed: HTTP {exc.code}", status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _remove_quietly(tmp_path)
        raise GMIAPIError(f"download transport error: {exc}") from None
    if total == 0:
        _remove_quietly(tmp_path)
        raise GMIAPIError("download returned zero bytes")
    os.replace(tmp_path, dest_abs)
    return {"path": dest_abs, "bytes": total, "sha256": digest.hexdigest()}


def _remove_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
