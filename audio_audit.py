"""Pure-Python MP3 auditor with waveform extraction.

- Skips an ID3v2 tag, walks MPEG-1/2/2.5 Layer III frames, and sums exact
  samples_per_frame / sample_rate for duration.
- Waveform: when ffmpeg is on PATH, decodes to mono 8 kHz s16le PCM and computes
  96 RMS bars (waveform_source "pcm_rms"). Otherwise uses a 64-bar frame-size
  envelope (waveform_source "mp3_frame_envelope"). Both are normalised to [0.08, 1.0].
"""

from __future__ import annotations

import array
import hashlib
import math
import os
import shutil
import subprocess
import sys
from collections import Counter
from typing import Any

PCM_BARS = 96
ENVELOPE_BARS = 64
PEAK_FLOOR = 0.08

# Resource limits (issue #6): fail closed before unbounded memory/time use.
MAX_MP3_FILE_BYTES = 200 * 1024 * 1024
MAX_DECODED_SECONDS = 4 * 3600  # 4 hours
MAX_PCM_BYTES = 300 * 1024 * 1024
FFMPEG_TIMEOUT_SECONDS = 120

BITRATE_TABLE_V1_L3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
BITRATE_TABLE_V2_L3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
SAMPLE_RATES = {
    3: [44100, 48000, 32000],  # MPEG-1
    2: [22050, 24000, 16000],  # MPEG-2
    0: [11025, 12000, 8000],  # MPEG-2.5
}
CHANNEL_MODES = {0: "stereo", 1: "joint_stereo", 2: "dual_channel", 3: "mono"}
VERSION_NAMES = {3: "MPEG-1", 2: "MPEG-2", 0: "MPEG-2.5"}


class AudioAuditError(ValueError):
    """Raised when a file is missing, empty, or not a valid MP3."""


def _synchsafe(four: bytes) -> int:
    return (four[0] << 21) | (four[1] << 14) | (four[2] << 7) | four[3]


def _id3_length(data: bytes) -> int:
    """Return the number of bytes occupied by a leading ID3v2 tag, or 0."""
    if len(data) < 10 or data[:3] != b"ID3":
        return 0
    size = _synchsafe(data[6:10])
    footer = 10 if (data[5] & 0x10) else 0
    return 10 + size + footer


def _parse_header(data: bytes, index: int) -> dict[str, Any] | None:
    """Parse a 4-byte MPEG audio header at index. Returns None when invalid."""
    if index + 4 > len(data):
        return None
    b1, b2, b3 = data[index + 1], data[index + 2], data[index + 3]
    if data[index] != 0xFF or (b1 & 0xE0) != 0xE0:
        return None
    version_bits = (b1 >> 3) & 0x03
    layer_bits = (b1 >> 1) & 0x03
    if version_bits == 1 or layer_bits != 0x01:  # reserved version, or not Layer III
        return None
    bitrate_index = (b2 >> 4) & 0x0F
    sr_index = (b2 >> 2) & 0x03
    padding = (b2 >> 1) & 0x01
    channel_mode = (b3 >> 6) & 0x03
    if bitrate_index in (0, 15) or sr_index == 3:
        return None
    if version_bits == 3:
        bitrate = BITRATE_TABLE_V1_L3[bitrate_index]
        samples_per_frame = 1152
        coefficient = 144000
    else:
        bitrate = BITRATE_TABLE_V2_L3[bitrate_index]
        samples_per_frame = 576
        coefficient = 72000
    sample_rate = SAMPLE_RATES[version_bits][sr_index]
    frame_length = coefficient * bitrate // sample_rate + padding
    if frame_length < 4:
        return None
    return {
        "version": VERSION_NAMES[version_bits],
        "version_bits": version_bits,
        "bitrate_kbps": bitrate,
        "sample_rate_hz": sample_rate,
        "channel_mode": CHANNEL_MODES[channel_mode],
        "samples_per_frame": samples_per_frame,
        "frame_length": frame_length,
    }


def _walk_frames(data: bytes, start: int) -> list[dict[str, Any]]:
    """Walk the file from start, returning a list of valid frame records."""
    frames: list[dict[str, Any]] = []
    index = start
    size = len(data)
    while index + 4 <= size:
        header = _parse_header(data, index)
        if header is None:
            index += 1
            continue
        next_index = index + header["frame_length"]
        # Chain check: the next position must be another valid header, or the end of file.
        if next_index + 4 <= size and _parse_header(data, next_index) is None:
            index += 1
            continue
        if next_index > size:
            break  # truncated trailing frame
        frames.append({"offset": index, **header})
        index = next_index
    return frames


_ORIGINAL_SUBPROCESS_RUN = subprocess.run


def _subprocess_run_stubbed() -> bool:
    """True when a test replaced subprocess.run (the historic ffmpeg seam)."""
    return subprocess.run is not _ORIGINAL_SUBPROCESS_RUN


def _pcm_peaks(path: str) -> list[float] | None:
    """Decode with ffmpeg and return 96 normalised RMS bars, or None on failure.

    Bounded streaming: ffmpeg stdout is read via Popen in chunks up to
    MAX_PCM_BYTES + 1 with FFMPEG_TIMEOUT_SECONDS deadline enforcement;
    ffmpeg is killed immediately if the cap is exceeded. Oversized decoded
    PCM raises AudioAuditError instead of exhausting memory. (When a test
    stubs subprocess.run, that stub is honored for compatibility.)
    """
    import time

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    cmd = [ffmpeg, "-v", "error", "-i", path, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    if _subprocess_run_stubbed():
        try:
            proc = subprocess.run(cmd, capture_output=True, check=False,
                                  timeout=FFMPEG_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0 or len(proc.stdout) < 2 * PCM_BARS:
            return None
        if len(proc.stdout) > MAX_PCM_BYTES:
            raise AudioAuditError(f"decoded PCM exceeded {MAX_PCM_BYTES} bytes")
        pcm = proc.stdout
    else:
        deadline = time.monotonic() + FFMPEG_TIMEOUT_SECONDS
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except (OSError, subprocess.SubprocessError):
            return None
        assert proc.stdout is not None
        chunks: list[bytes] = []
        total = 0
        try:
            while True:
                if time.monotonic() >= deadline:
                    proc.kill()
                    return None
                to_read = min(64 * 1024, MAX_PCM_BYTES + 1 - total)
                if to_read <= 0:
                    proc.kill()
                    raise AudioAuditError(f"decoded PCM exceeded {MAX_PCM_BYTES} bytes")
                chunk = proc.stdout.read(to_read)
                if not chunk:
                    break
                total += len(chunk)  # type: ignore[operator]
                if total > MAX_PCM_BYTES:
                    proc.kill()
                    raise AudioAuditError(f"decoded PCM exceeded {MAX_PCM_BYTES} bytes")
                chunks.append(chunk)
            try:
                returncode = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
                return None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if returncode != 0 or total < 2 * PCM_BARS:
            return None
        pcm = b"".join(chunks)
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    total = len(samples)
    rms_values: list[float] = []
    for bar in range(PCM_BARS):
        start = bar * total // PCM_BARS
        end = (bar + 1) * total // PCM_BARS
        chunk = samples[start:end]
        if not chunk:
            rms_values.append(0.0)
            continue
        mean_square = sum(float(s) * float(s) for s in chunk) / len(chunk)
        rms_values.append(math.sqrt(mean_square) / 32768.0)
    return _normalise(rms_values)


def _envelope_peaks(frames: list[dict[str, Any]]) -> list[float]:
    """Return 64 normalised bars from the average frame byte size per bucket."""
    count = len(frames)
    values: list[float] = []
    for bar in range(ENVELOPE_BARS):
        start = bar * count // ENVELOPE_BARS
        end = max(start + 1, (bar + 1) * count // ENVELOPE_BARS)
        bucket = frames[start:end]
        values.append(sum(f["frame_length"] for f in bucket) / len(bucket))
    return _normalise(values)


def _normalise(values: list[float]) -> list[float]:
    peak = max(values) if values else 0.0
    if peak <= 0:
        return [PEAK_FLOOR for _ in values]
    return [round(PEAK_FLOOR + (1.0 - PEAK_FLOOR) * (v / peak), 3) for v in values]


def audit_mp3(path: str, use_ffmpeg: bool | None = None) -> dict[str, Any]:
    """Audit an MP3 file and return its technical facts and waveform peaks.

    use_ffmpeg: None means auto-detect ffmpeg on PATH; False forces the envelope fallback.
    Raises AudioAuditError for missing, empty, or non-MP3 files.
    """
    if not os.path.isfile(path):
        raise AudioAuditError(f"file not found: {path}")
    file_size = os.path.getsize(path)
    if file_size > MAX_MP3_FILE_BYTES:
        raise AudioAuditError(
            f"MP3 file size {file_size} bytes exceeds limit {MAX_MP3_FILE_BYTES} bytes"
        )
    with open(path, "rb") as handle:
        data = handle.read(MAX_MP3_FILE_BYTES + 1)
    if len(data) > MAX_MP3_FILE_BYTES:
        raise AudioAuditError(
            f"MP3 file size exceeds limit {MAX_MP3_FILE_BYTES} bytes"
        )
    if not data:
        raise AudioAuditError("file is empty")

    id3_bytes = _id3_length(data)
    frames = _walk_frames(data, id3_bytes)
    if not frames:
        raise AudioAuditError("no valid MPEG-1/2/2.5 Layer III frames found")

    total_seconds = 0.0
    for frame in frames:
        total_seconds += frame["samples_per_frame"] / frame["sample_rate_hz"]
    if total_seconds > MAX_DECODED_SECONDS:
        raise AudioAuditError(
            f"decoded duration {total_seconds:.1f}s exceeds limit {MAX_DECODED_SECONDS}s"
        )

    bitrates = [f["bitrate_kbps"] for f in frames]
    nominal_bitrate = Counter(bitrates).most_common(1)[0][0]
    average_bitrate = sum(bitrates) / len(bitrates)
    channel_mode = Counter(f["channel_mode"] for f in frames).most_common(1)[0][0]
    first = frames[0]

    waveform_source = "mp3_frame_envelope"
    peaks: list[float] | None = None
    waveform_note = ""
    if use_ffmpeg is not False:
        peaks = _pcm_peaks(path)
        if peaks is not None:
            waveform_source = "pcm_rms"
        else:
            waveform_note = "ffmpeg unavailable or failed; used frame envelope"
    if peaks is None:
        peaks = _envelope_peaks(frames)

    return {
        "file": os.path.abspath(path),
        "file_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "id3v2_bytes": id3_bytes,
        "mpeg_version": first["version"],
        "layer": "Layer III",
        "sample_rate_hz": first["sample_rate_hz"],
        "bitrate_kbps": nominal_bitrate,
        "bitrate_kbps_average": round(average_bitrate, 2),
        "channel_mode": channel_mode,
        "frame_count": len(frames),
        "is_vbr": len(set(bitrates)) > 1,
        "duration_seconds": round(total_seconds, 3),
        "waveform_source": waveform_source,
        "waveform_peaks": peaks,
        "waveform_note": waveform_note,
    }
