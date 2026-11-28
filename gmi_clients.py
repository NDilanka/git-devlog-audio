"""Stdlib-only clients for GMI Cloud chat completions and the MiniMax TTS request queue.

Spend safety rules:
- POST requests are NEVER retried (chat completions and TTS submission).
- GET polling tolerates up to MAX_CONSECUTIVE_POLL_ERRORS consecutive transient errors.
- The API key is never logged or persisted; use redact() on any text shown to humans.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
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


def _read_json(response: Any) -> dict[str, Any]:
    raw = response.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(raw) if raw else {}
    except ValueError as exc:
        raise GMIAPIError("response was not valid JSON") from exc
    if not isinstance(data, dict):
        raise GMIAPIError("unexpected non-object JSON response")
    return data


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
        with urllib.request.urlopen(request, timeout=timeout) as response:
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
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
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
        with urllib.request.urlopen(request, timeout=timeout) as response:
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
            with urllib.request.urlopen(request, timeout=timeout) as response:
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


def _walk_urls(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            found.append(value)
    elif isinstance(value, dict):
        for key in ("url", "audio_url", "media_url"):
            if isinstance(value.get(key), str) and value[key].startswith(("http://", "https://")):
                found.append(value[key])
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_urls(item))
    return found


def extract_audio_url(response: dict[str, Any]) -> str | None:
    """Return the audio/media URL from a completed TTS response, or None.

    Looks at outcome.media_urls (list of {id, url} dicts or list of strings),
    then outcome.audio_url. Prefers .mp3 and .flac URLs.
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
    if isinstance(outcome.get("audio_url"), str) and outcome["audio_url"].startswith(("http://", "https://")):
        urls.append(outcome["audio_url"])
    if not urls:
        return None
    for url in urls:
        path = url.split("?", 1)[0].lower()
        if path.endswith((".mp3", ".flac")):
            return url
    return urls[0]


def download_file(url: str, dest_path: str, timeout: float = 120.0) -> dict[str, Any]:
    """Stream a URL to dest_path. Returns {path, bytes, sha256}."""
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, open(dest_path, "wb") as handle:
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                total += len(chunk)
    except urllib.error.HTTPError as exc:
        raise GMIAPIError(f"download failed: HTTP {exc.code}", status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GMIAPIError(f"download transport error: {exc}") from None
    if total == 0:
        raise GMIAPIError("download returned zero bytes")
    return {"path": os.path.abspath(dest_path), "bytes": total, "sha256": digest.hexdigest()}
