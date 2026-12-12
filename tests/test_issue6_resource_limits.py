"""Issue #6 regressions: resource limits on git, downloads/API, audio."""

from __future__ import annotations

import email.message
import io
import json
import subprocess

import pytest

import audio_audit
import git_extract
import gmi_clients
from audio_audit import AudioAuditError
from git_extract import GitExtractError, extract_digest
from gmi_clients import GMIAPIError

from conftest import commit, write


def _mp3(frames=10):
    out = bytearray()
    for _ in range(frames):
        header = bytes([0xFF, 0xFB, (9 << 4) | 0, 0])
        length = 144000 * 128 // 44100
        out += header + bytes(length - 4)
    return bytes(out)


def test_git_timeout_passed_to_subprocess(tiny_repo, monkeypatch):
    seen = {}

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(git_extract.subprocess, "run", spy)
    digest = extract_digest(str(tiny_repo))
    assert digest["commit_count"] == 0
    assert seen.get("timeout") == git_extract.GIT_TIMEOUT_SECONDS
    assert seen.get("capture_output") is True


def test_git_timeout_expired_surfaces_as_clear_error(tiny_repo, monkeypatch):
    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0] if args else "git", timeout=kwargs.get("timeout"))

    monkeypatch.setattr(git_extract.subprocess, "run", boom)
    with pytest.raises(GitExtractError, match="timed out"):
        extract_digest(str(tiny_repo))


def test_git_limit_cap(tiny_repo):
    with pytest.raises(GitExtractError, match="max commits"):
        extract_digest(str(tiny_repo), limit=git_extract.MAX_COMMITS + 1)


def test_subject_and_path_length_caps(tmp_path):
    repo = tmp_path / "long"
    repo.mkdir()
    from conftest import git

    git(repo, "init", "-q", "-b", "main")
    write(repo, "a.py", "x=1\n")
    commit(repo, "feat: " + "s" * 2000)
    digest = extract_digest(str(repo))
    assert len(digest["commits"][0]["subject"]) <= git_extract.MAX_SUBJECT_CHARS


def test_too_many_files_per_commit_cap(tmp_path):
    repo = tmp_path / "many"
    repo.mkdir()
    from conftest import git

    git(repo, "init", "-q", "-b", "main")
    for i in range(git_extract.MAX_FILES_PER_COMMIT + 5):
        write(repo, f"f{i:04d}.py", "x=1\n")
    commit(repo, "feat: many files")
    with pytest.raises(GitExtractError, match="max files"):
        extract_digest(str(repo))


def test_api_response_byte_cap():
    class BigResp:
        def read(self, n=-1):
            return b"x" * (64 * 1024)

    with pytest.raises(GMIAPIError, match="exceeded"):
        gmi_clients._read_json(BigResp())


def test_download_byte_cap_unit(monkeypatch, tmp_path):
    # Covered end-to-end in issue3; here assert the constant default exists.
    assert gmi_clients.MAX_DOWNLOAD_BYTES == 50 * 1024 * 1024


def test_mp3_file_size_cap(tmp_path, monkeypatch):
    path = tmp_path / "big.mp3"
    path.write_bytes(b"\xff\xfb" + b"\x00" * 100)
    monkeypatch.setattr(audio_audit, "MAX_MP3_FILE_BYTES", 10)
    with pytest.raises(AudioAuditError, match="exceeds limit"):
        audio_audit.audit_mp3(str(path), use_ffmpeg=False)


def test_mp3_duration_cap(tmp_path, monkeypatch):
    path = tmp_path / "long.mp3"
    path.write_bytes(_mp3(frames=100))  # ~2.6s of audio
    monkeypatch.setattr(audio_audit, "MAX_DECODED_SECONDS", 0.1)
    with pytest.raises(AudioAuditError, match="duration"):
        audio_audit.audit_mp3(str(path), use_ffmpeg=False)


def test_mp3_within_caps_ok(tmp_path):
    path = tmp_path / "ok.mp3"
    path.write_bytes(_mp3(frames=20))
    result = audio_audit.audit_mp3(str(path), use_ffmpeg=False)
    assert result["frame_count"] == 20


def test_ffmpeg_timeout_and_pcm_cap_wired(monkeypatch):
    seen = {}

    class Done:
        returncode = 0
        stdout = b"\x01\x00" * (audio_audit.MAX_PCM_BYTES // 2 + 100)
        stderr = b""

    def fake_run(args, **kwargs):
        seen.update(kwargs)
        return Done()

    monkeypatch.setattr(audio_audit.shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(audio_audit.subprocess, "run", fake_run)
    with pytest.raises(AudioAuditError, match="decoded PCM"):
        audio_audit._pcm_peaks("whatever.mp3")
    assert seen.get("timeout") == audio_audit.FFMPEG_TIMEOUT_SECONDS
