"""Round-2 audit regressions: README table, download URL/CT, traversal,
truncation counting, config.json denylist precision, bounded streaming."""

from __future__ import annotations

import email.message
import io
import os
import threading
import urllib.error
import urllib.request

import pytest

import audio_audit
import git_extract
import gmi_clients
import serve
from audio_audit import AudioAuditError
from git_extract import GitExtractError, extract_digest, is_sensitive_path

from conftest import commit, git, write

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --- Defect 1: README table intact -----------------------------------------

def test_readme_privacy_after_table():
    text = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    privacy_at = text.index("## Privacy: what leaves the machine")
    last_row_at = text.index("| `test_devlog.py` |")
    assert last_row_at < privacy_at
    table_block = text[text.index("| File | Role |"):privacy_at]
    assert "| `gmi_clients.py` |" in table_block
    assert "| `git_extract.py` |" in table_block


# --- Defect 2: extract_audio_url + missing Content-Type ---------------------

def test_extract_audio_url_rejects_http_link_local():
    resp = {"outcome": {"media_urls": [{"url": "http://169.254.169.254/latest/meta-data/x.mp3"}]}}
    assert gmi_clients.extract_audio_url(resp) is None


def test_extract_audio_url_rejects_https_ip_literal():
    resp = {"outcome": {"media_urls": [{"url": "https://169.254.169.254/x.mp3"}]}}
    assert gmi_clients.extract_audio_url(resp) is None


def test_extract_audio_url_rejects_http_even_on_good_host():
    resp = {"outcome": {"audio_url": "http://api.gmi.cloud/x.mp3"}}
    assert gmi_clients.extract_audio_url(resp) is None


def test_extract_audio_url_rejects_loopback_ip():
    for url in ("https://127.0.0.1/x.mp3", "https://[::1]/x.mp3"):
        resp = {"outcome": {"media_urls": [url]}}
        assert gmi_clients.extract_audio_url(resp) is None, url


def test_extract_audio_url_still_accepts_https_hostname():
    resp = {"outcome": {"media_urls": [{"url": "https://cdn.gmicloud.ai/x.mp3"}]}}
    assert gmi_clients.extract_audio_url(resp) == "https://cdn.gmicloud.ai/x.mp3"


class _Resp:
    def __init__(self, body=b"audio-bytes", headers=None, url="https://cdn.gmicloud.ai/out.mp3"):
        self._buf = io.BytesIO(body)
        self.headers = headers
        self._url = url

    def read(self, n=-1):
        return self._buf.read(n)

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, resp):
        self.resp = resp

    def open(self, request, timeout=None):
        return self.resp


def test_download_missing_content_type_with_real_headers_rejected(monkeypatch, tmp_path):
    headers = email.message.Message()  # real headers object, no Content-Type
    monkeypatch.setattr(gmi_clients.urllib.request, "build_opener",
                        lambda *a, **k: _Opener(_Resp(headers=headers)))
    dest = tmp_path / "out.mp3"
    with pytest.raises(gmi_clients.GMIAPIError):
        gmi_clients.download_file("https://cdn.gmicloud.ai/out.mp3", str(dest))
    assert not dest.exists()
    assert not (tmp_path / "out.mp3.tmp").exists()


def test_download_empty_content_type_with_real_headers_rejected(monkeypatch, tmp_path):
    headers = email.message.Message()
    headers["Content-Type"] = ""
    monkeypatch.setattr(gmi_clients.urllib.request, "build_opener",
                        lambda *a, **k: _Opener(_Resp(headers=headers)))
    with pytest.raises(gmi_clients.GMIAPIError):
        gmi_clients.download_file("https://cdn.gmicloud.ai/out.mp3", str(tmp_path / "o.mp3"))


def test_download_no_headers_stub_still_works(monkeypatch, tmp_path):
    monkeypatch.setattr(gmi_clients.urllib.request, "build_opener",
                        lambda *a, **k: _Opener(_Resp(headers=None)))
    dest = tmp_path / "out.mp3"
    result = gmi_clients.download_file("https://cdn.gmicloud.ai/out.mp3", str(dest))
    assert dest.read_bytes() == b"audio-bytes"
    assert result["bytes"] == len(b"audio-bytes")


# --- Defect 3: pre-normpath traversal ---------------------------------------

@pytest.fixture()
def _site(tmp_path):
    root = tmp_path / "site"
    (root / "studio").mkdir(parents=True)
    (root / "studio" / "index.html").write_text("<html>s</html>", encoding="utf-8")
    (root / "index.html").write_text("<html>r</html>", encoding="utf-8")
    srv = serve.make_server(str(root), port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def _code(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=10) as r:
            r.read()
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_dotdot_segment_rejected_before_normpath(_site):
    assert _code(_site + "/studio/../index.html") in (403, 404)
    assert _code(_site + "/studio/%2e%2e/index.html") in (403, 404)


def test_legit_studio_index_still_served(_site):
    assert _code(_site + "/studio/index.html") == 200
    assert _code(_site + "/index.html") == 200


# --- Defect 4a: truncation counting -----------------------------------------

def test_sanitize_counter_increments_only_on_truncation():
    counter = [0]
    git_extract._sanitize_text("short", 100, counter=counter)
    assert counter[0] == 0
    out = git_extract._sanitize_text("x" * 500, 10, counter=counter)
    assert out == "x" * 10
    assert counter[0] == 1


def test_truncated_field_count_increments_for_long_subject(tmp_path):
    repo = tmp_path / "longsubj"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "a.py", "x=1\n")
    commit(repo, "feat: " + "s" * 2000)
    digest = extract_digest(str(repo))
    assert len(digest["commits"][0]["subject"]) <= git_extract.MAX_SUBJECT_CHARS
    assert digest["redaction_summary"]["truncated_field_count"] >= 1


def test_truncated_field_count_zero_for_normal_repo(tiny_repo):
    digest = extract_digest(str(tiny_repo))
    assert digest["redaction_summary"]["truncated_field_count"] == 0


# --- Defect 4b: config.json precision ---------------------------------------

def test_app_config_json_not_sensitive():
    assert not is_sensitive_path("app/config.json")
    assert not is_sensitive_path("config.json")


def test_docker_and_ssh_config_still_sensitive():
    assert is_sensitive_path(".docker/config.json")
    assert is_sensitive_path(".ssh/config")
    assert is_sensitive_path(".aws/config")
    assert is_sensitive_path(".kube/config")
    assert is_sensitive_path("deploy/.docker/config.json")


def test_app_config_json_survives_digest(tmp_path):
    repo = tmp_path / "cfg"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "app/config.json", "{}\n")
    write(repo, ".docker/config.json", "{}\n")
    write(repo, "app.py", "x=1\n")
    commit(repo, "feat: add config")
    digest = extract_digest(str(repo))
    assert "app/config.json" in digest["unique_files"]
    assert ".docker/config.json" not in digest["unique_files"]
    assert digest["redaction_summary"]["redacted_sensitive_file_count"] >= 1


# --- Defect 4c: bounded streaming -------------------------------------------

def test_run_git_bytes_honors_byte_cap(tiny_repo):
    with pytest.raises(GitExtractError, match="exceeded"):
        git_extract._run_git_bytes(str(tiny_repo), ["log", "--format=%H"], max_bytes=10)


def test_run_git_bytes_timeout_error(tiny_repo):
    with pytest.raises(GitExtractError, match="timed out"):
        git_extract._run_git_bytes(str(tiny_repo), ["log"], timeout=0.0)


def test_pcm_peaks_bounded_streaming_kills_on_overflow(monkeypatch):
    import array as _array

    monkeypatch.setattr(audio_audit, "MAX_PCM_BYTES", 1024)
    monkeypatch.setattr(audio_audit.shutil, "which", lambda _: "/fake/ffmpeg")

    class FakeStdout:
        def __init__(self):
            self._sent = 0

        def read(self, n=-1):
            if self._sent >= 4096:
                return b""
            self._sent += 4096
            return b"\x01\x00" * 2048

    class FakeProc:
        def __init__(self):
            self.stdout = FakeStdout()
            self.stderr = io.BytesIO(b"")
            self.returncode = 0
            self.killed = False

        def kill(self):
            self.killed = True

        def poll(self):
            return 0 if self.killed else None

        def wait(self, timeout=None):
            return 0

    proc = FakeProc()
    monkeypatch.setattr(audio_audit.subprocess, "Popen", lambda *a, **k: proc)
    with pytest.raises(AudioAuditError, match="decoded PCM"):
        audio_audit._pcm_peaks("x.mp3")
    assert proc.killed is True


def test_pcm_peaks_uses_popen_in_production(monkeypatch):
    import inspect

    src = inspect.getsource(audio_audit._pcm_peaks)
    assert "subprocess.Popen" in src
    assert "MAX_PCM_BYTES + 1" in src
    gsrc = inspect.getsource(git_extract._run_git_bytes)
    assert "subprocess.Popen" in gsrc
    assert "max_bytes + 1" in gsrc
