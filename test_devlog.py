"""Offline pytest suite for day10-git-devlog-audio. No live GMI calls are made."""

from __future__ import annotations

import array
import datetime as dt
import email.message
import hashlib
import io
import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request

import pytest

import audio_audit
import devlog
import fact_gate
import git_extract
import gmi_clients
import serve
from audio_audit import AudioAuditError, audit_mp3
from fact_gate import assign_chapter_timings, prorated_tts_cost, verify_script
from git_extract import GitExtractError, extract_digest
from gmi_clients import GMIAPIError, GMIConfigError, GMIError, GMITimeoutError

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE_IDENTITY = {
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}
PIPE_SUBJECT = 'fix(parser): handle pipes | and "quotes" in subjects'
EXPECTED_SUBJECTS = [
    "feat: add git extractor",
    PIPE_SUBJECT,
    "docs: write README",
    "test: add pytest suite",
    "chore: add scratch file",
    "chore: remove scratch file",
]
TEST_KEY = "test-key-not-real-123"


# ---------------------------------------------------------------- helpers

def git(repo, *args):
    env = dict(os.environ)
    env.update(FIXTURE_IDENTITY)
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return proc.stdout


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--no-gpg-sign", "-m", message)


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def sample_repo(tmp_path):
    repo = tmp_path / "sample-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "git_extract.py", "print('one')\n")
    write(repo, ".env", "GMI_API_KEY=secret\n")
    commit(repo, "feat: add git extractor")
    write(repo, "git_extract.py", "print('one')\nprint('two')\n")
    commit(repo, PIPE_SUBJECT + "\n\nBody line with detail.")
    write(repo, "README.md", "# Sample\n\nHello.\n")
    commit(repo, "docs: write README")
    write(repo, "test_devlog.py", "def test_x():\n    assert True\n")
    commit(repo, "test: add pytest suite")
    write(repo, "scratch.txt", "temp\n")
    commit(repo, "chore: add scratch file")
    (repo / "scratch.txt").unlink()
    commit(repo, "chore: remove scratch file")
    return repo


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, dict):
            payload = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self._buf = io.BytesIO(payload)

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeUrlopen:
    def __init__(self, *behaviors):
        self.behaviors = list(behaviors)
        self.calls = []

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        if not self.behaviors:
            raise AssertionError("unexpected extra network call")
        behavior = self.behaviors.pop(0)
        if isinstance(behavior, BaseException):
            raise behavior
        return FakeResponse(behavior)


def http_error(code, body=b"{}"):
    return urllib.error.HTTPError("https://example.invalid/x", code, "err", email.message.Message(), io.BytesIO(body))


def make_clock(values):
    iterator = iter(values)
    return lambda: next(iterator)


@pytest.fixture
def no_network(monkeypatch):
    calls = []

    def blocked(*args, **kwargs):
        calls.append(args)
        raise AssertionError("network call attempted")

    monkeypatch.setattr(urllib.request, "urlopen", blocked)
    return calls


def mpeg1_bitrate(index):
    return audio_audit.BITRATE_TABLE_V1_L3[index]


def make_mp3_bytes(frames=100, id3=False, mpeg2=False, channel=0, bitrate_indices=None):
    out = bytearray()
    if id3:
        out += b"ID3\x04\x00\x00\x00\x00\x00\x0a" + b"\x00" * 10
    for i in range(frames):
        if mpeg2:
            header = bytes([0xFF, 0xF3, (8 << 4) | 0, channel << 6])
            length = 72000 * 64 // 22050
        else:
            index = bitrate_indices[i] if bitrate_indices else 9
            header = bytes([0xFF, 0xFB, (index << 4) | 0, channel << 6])
            length = 144000 * mpeg1_bitrate(index) // 44100
        out += header + bytes(length - 4)
    return bytes(out)


def chat_result(content, prompt=1200, completion=900):
    return {
        "request_id": "chat_req_1",
        "model": gmi_clients.SCRIPT_MODEL,
        "content": content,
        "reasoning_chars": 0,
        "finish_reason": "stop",
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "elapsed_seconds": 5.2,
        "cost_usd": gmi_clients.micro_usd_for_tokens(prompt, completion) / 1_000_000,
        "cost_micro_usd": gmi_clients.micro_usd_for_tokens(prompt, completion),
    }


CH1 = ("The project starts by reading git history. The extractor pulls commit subjects, dates, "
       "and per file line counts from a local repository. It drops any file that looks like a secret, "
       "such as an env file.")
CH2 = ("Next, the fact gate checks the script against the digest. Every commit hash the script mentions "
       "must exist in the history, and every file it cites must be a real file in the repository. "
       "Anything else stops the run before text to speech is called.")
CH3 = ("Last, the studio shows the narration next to the commit timeline. Chapter timings come from the "
       "spoken length, so each section lines up with the audio when it plays. The README explains the run steps.")
HOOK = "This devlog walks through the recent commits in a small sample repository."


def grounded_script(digest):
    shorts = [c["short_hash"] for c in digest["commits"]]
    chapters = [
        {"id": "ch1", "heading": "Reading the history", "spoken_text": CH1,
         "commit_refs": shorts[0:2], "cited_files": ["git_extract.py"]},
        {"id": "ch2", "heading": "Checking the facts", "spoken_text": CH2,
         "commit_refs": shorts[2:4], "cited_files": ["README.md"]},
        {"id": "ch3", "heading": "Showing the result", "spoken_text": CH3,
         "commit_refs": shorts[4:6], "cited_files": ["test_devlog.py"]},
    ]
    return {
        "title": "Sample devlog",
        "hook": HOOK,
        "full_narration": "\n\n".join([HOOK, CH1, CH2, CH3]),
        "chapters": chapters,
    }


def fake_digest():
    commits = []
    for index, short in enumerate(["a1b2c3d", "e4f5a6b", "c7d8e9f"]):
        full = short + str(index) * 33
        commits.append({
            "hash": full, "short_hash": short, "date": "2026-11-01T10:00:00+00:00",
            "subject": f"feat: change {index}", "body": "", "category": "feat",
            "files": [{"path": "git_extract.py", "insertions": 1, "deletions": 0, "binary": False}],
            "files_changed": 1, "insertions": 1, "deletions": 0,
        })
    return {"repo_name": "demo", "branch": "main", "commits": commits, "commit_count": 3,
            "unique_files": ["README.md", "git_extract.py", "test_devlog.py"],
            "date_start": "", "date_end": "", "total_files_touched": 3,
            "total_insertions": 3, "total_deletions": 0, "top_files": []}


# ---------------------------------------------------------------- git_extract

def test_extract_commit_count_and_chronological_order(sample_repo):
    digest = extract_digest(str(sample_repo), limit=12)
    assert digest["commit_count"] == 6
    assert [c["subject"] for c in digest["commits"]] == EXPECTED_SUBJECTS


def test_hash_fields_have_expected_lengths(sample_repo):
    digest = extract_digest(str(sample_repo))
    for commit in digest["commits"]:
        assert len(commit["hash"]) == 40
        assert len(commit["short_hash"]) == 7
        assert commit["hash"].startswith(commit["short_hash"])
        dt.datetime.fromisoformat(commit["date"])


def test_pipe_and_quote_subject_survives_parsing(sample_repo):
    digest = extract_digest(str(sample_repo))
    pipe = [c for c in digest["commits"] if c["subject"] == PIPE_SUBJECT]
    assert len(pipe) == 1
    assert pipe[0]["body"] == "Body line with detail."
    assert pipe[0]["category"] == "fix"


def test_categories_from_conventional_prefixes(sample_repo):
    digest = extract_digest(str(sample_repo))
    assert [c["category"] for c in digest["commits"]] == [
        "feat", "fix", "docs", "test", "chore", "chore"]


def test_category_keyword_fallback_and_default():
    assert git_extract.infer_category("Add a new parser") == "feat"
    assert git_extract.infer_category("Repair the broken loader") == "fix"
    assert git_extract.infer_category("Tidy up stuff") == "chore"


def test_insertions_deletions_and_totals(sample_repo):
    digest = extract_digest(str(sample_repo))
    assert digest["total_insertions"] == 8
    assert digest["total_deletions"] == 1
    assert digest["total_files_touched"] == 6
    first = digest["commits"][0]
    assert first["files"] == [{"path": "git_extract.py", "insertions": 1, "deletions": 0, "binary": False}]


def test_env_file_is_excluded(sample_repo):
    digest = extract_digest(str(sample_repo))
    assert ".env" not in digest["unique_files"]
    for commit in digest["commits"]:
        assert all(f["path"] != ".env" for f in commit["files"])


def test_unique_files_are_sorted_and_deletions_kept(sample_repo):
    digest = extract_digest(str(sample_repo))
    assert digest["unique_files"] == ["README.md", "git_extract.py", "scratch.txt", "test_devlog.py"]


def test_top_files_ordered_by_churn(sample_repo):
    digest = extract_digest(str(sample_repo))
    assert digest["top_files"][0]["path"] == "README.md"
    assert digest["top_files"][0]["churn"] == 3


def test_repo_summary_fields(sample_repo):
    digest = extract_digest(str(sample_repo))
    assert digest["repo_name"] == "sample-repo"
    assert digest["branch"] == "main"
    assert digest["date_start"] <= digest["date_end"]


def test_limit_keeps_most_recent_commits(sample_repo):
    digest = extract_digest(str(sample_repo), limit=2)
    assert [c["subject"] for c in digest["commits"]] == ["chore: add scratch file", "chore: remove scratch file"]


def test_since_is_forwarded_to_git(sample_repo, monkeypatch):
    seen = []
    original = git_extract._run_git

    def spy(repo, args):
        seen.append(list(args))
        return original(repo, args)

    monkeypatch.setattr(git_extract, "_run_git", spy)
    extract_digest(str(sample_repo), since="2999-01-01")
    log_calls = [args for args in seen if args and args[0] == "log"]
    assert log_calls and "--since=2999-01-01" in log_calls[0]


def test_binary_file_is_flagged(tmp_path):
    repo = tmp_path / "bin-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02\x03")
    commit(repo, "feat: add blob")
    digest = extract_digest(str(repo))
    entry = digest["commits"][0]["files"][0]
    assert entry["path"] == "blob.bin"
    assert entry["binary"] is True
    assert entry["insertions"] == 0 and entry["deletions"] == 0


def test_rename_reports_new_path(tmp_path):
    repo = tmp_path / "rename-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "a.py", "x = 1\n" * 5)
    commit(repo, "feat: add a")
    git(repo, "mv", "a.py", "b.py")
    commit(repo, "refactor: rename a to b")
    digest = extract_digest(str(repo))
    assert "b.py" in digest["unique_files"]


def test_empty_repo_raises(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    with pytest.raises(GitExtractError):
        extract_digest(str(repo))


def test_non_repo_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(GitExtractError):
        extract_digest(str(plain))


def test_zero_limit_rejected(sample_repo):
    with pytest.raises(GitExtractError):
        extract_digest(str(sample_repo), limit=0)


def test_missing_git_executable(monkeypatch, sample_repo):
    def missing(*args, **kwargs):
        raise FileNotFoundError("git")
    monkeypatch.setattr(git_extract.subprocess, "run", missing)
    with pytest.raises(GitExtractError):
        extract_digest(str(sample_repo))


def test_sensitive_path_patterns():
    assert git_extract.is_sensitive_path(".env")
    assert git_extract.is_sensitive_path("config/.env.local")
    assert git_extract.is_sensitive_path("secrets/db_secret.json")
    assert git_extract.is_sensitive_path("auth_token.txt")
    assert git_extract.is_sensitive_path("keys/server.pem")
    assert git_extract.is_sensitive_path("cert.key")
    assert not git_extract.is_sensitive_path("src/app.py")
    assert not git_extract.is_sensitive_path("README.md")


def test_rename_resolution_unit():
    assert git_extract._resolve_rename("src/{old => new}/a.py") == "src/new/a.py"
    assert git_extract._resolve_rename("a.py => b.py") == "b.py"


def test_parse_log_output_handles_control_free_text():
    raw = ("\x1e" + "f" * 40 + "\x1f" + "fffffff" + "\x1f" + "2026-01-01T00:00:00+00:00" + "\x1f"
           + "fix: a | pipe \"quote\"" + "\x1f" + "" + "\x1f" + "\n1\t2\tfile.py\n")
    commits = git_extract.parse_log_output(raw)
    assert commits[0]["subject"] == 'fix: a | pipe "quote"'
    assert commits[0]["files"] == [{"path": "file.py", "insertions": 1, "deletions": 2, "binary": False}]


def test_cli_writes_json_file(sample_repo, tmp_path):
    out_file = tmp_path / "digest.json"
    code = git_extract.main(["--repo", str(sample_repo), "--limit", "3", "--out", str(out_file)])
    assert code == 0
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["commit_count"] == 3


def test_cli_missing_repo_returns_error(tmp_path, capsys):
    code = git_extract.main(["--repo", str(tmp_path / "nope")])
    assert code == 2
    assert "error" in capsys.readouterr().err


# ---------------------------------------------------------------- fact_gate

def test_valid_grounded_script_passes(sample_repo):
    digest = extract_digest(str(sample_repo))
    result = verify_script(grounded_script(digest), digest)
    assert result["passed"] is True, result["errors"]
    assert result["grounded_commit_count"] == 6
    assert result["total_repo_commits"] == 6
    assert result["grounded_file_count"] == 3
    assert result["coverage_ratio"] == 1.0
    assert result["errors"] == []


def test_rejects_hallucinated_commit_hash(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["commit_refs"] = ["deadbee"]
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("deadbee" in e for e in result["errors"])


def test_accepts_long_prefix_of_full_hash(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["commit_refs"] = [digest["commits"][0]["hash"][:12]]
    assert verify_script(script, digest)["passed"] is True


def test_rejects_short_prefix_of_full_hash(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["commit_refs"] = [digest["commits"][0]["hash"][:4]]
    assert verify_script(script, digest)["passed"] is False


def test_rejects_hallucinated_file(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][1]["cited_files"] = ["imaginary_module.py"]
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("imaginary_module.py" in e for e in result["errors"])


def test_rejects_code_fence(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["spoken_text"] = "Here is code ```python print(1)``` for you."
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("markdown_code_fence" in e for e in result["errors"])


def test_rejects_markdown_bold_and_heading(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["spoken_text"] = "This is **bold** text."
    assert verify_script(script, digest)["passed"] is False
    script = grounded_script(digest)
    script["chapters"][0]["spoken_text"] = "## Heading in speech"
    assert verify_script(script, digest)["passed"] is False


def test_rejects_raw_url(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][2]["spoken_text"] = "See https://example.com for details."
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("raw_url" in e for e in result["errors"])


def test_rejects_raw_full_hash_in_speech(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["spoken_text"] = "The commit " + digest["commits"][0]["hash"] + " added it."
    assert verify_script(script, digest)["passed"] is False


def test_rejects_em_dash(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["spoken_text"] = "The extractor \u2014 a small tool \u2014 reads history."
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("em_dash" in e for e in result["errors"])


def test_rejects_en_dash(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["spoken_text"] = "Lines 10\u201320 changed."
    assert verify_script(script, digest)["passed"] is False


@pytest.mark.parametrize("phrase", [
    "This is a game-changer for the team.",
    "The result is revolutionary.",
    "It gives blazing fast builds.",
    "This will unlock new value.",
    "We supercharge the loop.",
    "Let us delve into the code.",
])
def test_rejects_hype_words(sample_repo, phrase):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][1]["spoken_text"] = phrase
    script["full_narration"] = "\n\n".join([HOOK, CH1, phrase, CH3])
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("hype_word" in e or "hygiene" in e for e in result["errors"])


def test_rejects_too_short_narration(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["full_narration"] = "Too short."
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("narration length" in e for e in result["errors"])


def test_rejects_too_long_narration(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["full_narration"] = "word " * 300
    result = verify_script(script, digest)
    assert result["passed"] is False


def test_rejects_chapter_count_out_of_range(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"] = script["chapters"][:1]
    assert verify_script(script, digest)["passed"] is False
    script = grounded_script(digest)
    extra = [dict(script["chapters"][0], id=f"x{i}") for i in range(4)]
    script["chapters"] = script["chapters"] + extra
    assert verify_script(script, digest)["passed"] is False


def test_rejects_missing_required_fields(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    del script["hook"]
    result = verify_script(script, digest)
    assert result["passed"] is False
    assert any("hook" in e for e in result["errors"])


def test_rejects_missing_chapter_field(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    del script["chapters"][0]["cited_files"]
    assert verify_script(script, digest)["passed"] is False


def test_rejects_non_object_script(sample_repo):
    digest = extract_digest(str(sample_repo))
    result = verify_script(["not", "an", "object"], digest)
    assert result["passed"] is False


def test_coverage_warning_when_commits_unreferenced(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][1]["commit_refs"] = []
    script["chapters"][2]["commit_refs"] = []
    result = verify_script(script, digest)
    assert result["passed"] is True
    assert result["covered_commits"] == 2
    assert result["coverage_ratio"] == round(2 / 6, 4)
    assert any("coverage" in w for w in result["warnings"])


def test_full_narration_derived_when_missing(sample_repo):
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    del script["full_narration"]
    result = verify_script(script, digest)
    assert result["full_narration"].startswith(HOOK)
    assert any("derived" in w for w in result["warnings"])


def test_prorated_tts_cost_exact_math():
    assert prorated_tts_cost("x" * 820)["estimated_tts_micro_usd"] == 49200
    assert prorated_tts_cost("x" * 820)["estimated_tts_usd"] == 0.0492
    assert prorated_tts_cost("")["estimated_tts_micro_usd"] == 0


def test_verification_reports_exact_cost(sample_repo):
    digest = extract_digest(str(sample_repo))
    result = verify_script(grounded_script(digest), digest)
    chars = len(result["full_narration"])
    assert result["narration_chars"] == chars
    assert result["estimated_tts_micro_usd"] == chars * 60


def test_timings_are_contiguous_and_proportional():
    chapters = [{"spoken_text": "a" * 100}, {"spoken_text": "b" * 300}, {"spoken_text": "c" * 100}]
    timed = assign_chapter_timings(chapters, 50.0)
    assert [c["start_sec"] for c in timed] == [0.0, 10.0, 40.0]
    assert [c["end_sec"] for c in timed] == [10.0, 40.0, 50.0]
    assert chapters[0].get("start_sec") is None


def test_timings_rounding_to_two_decimals():
    chapters = [{"spoken_text": "x"}, {"spoken_text": "x"}, {"spoken_text": "x"}]
    timed = assign_chapter_timings(chapters, 10.0)
    assert [c["end_sec"] for c in timed] == [3.33, 6.67, 10.0]
    assert timed[-1]["end_sec"] == 10.0


def test_timings_reject_non_positive_duration():
    with pytest.raises(ValueError):
        assign_chapter_timings([{"spoken_text": "x"}], 0)


# ---------------------------------------------------------------- gmi_clients

def test_strip_think_removes_block_and_counts():
    block = "<think>plan</think>"
    cleaned, removed = gmi_clients.strip_think(block + "Final answer")
    assert cleaned == "Final answer"
    assert removed == len(block)


def test_strip_think_unclosed_block():
    cleaned, removed = gmi_clients.strip_think("Answer <think>still thinking")
    assert cleaned == "Answer"
    assert removed > 0


def test_strip_think_empty_input():
    assert gmi_clients.strip_think("") == ("", 0)


def test_extract_json_plain():
    assert gmi_clients.extract_json_object('{"a": 1}') == {"a": 1}


def test_extract_json_fenced_block():
    text = "```json\n{\"title\": \"x\"}\n```"
    assert gmi_clients.extract_json_object(text) == {"title": "x"}


def test_extract_json_embedded_in_prose():
    text = 'Here you go: {"title": "x", "chapters": []} thanks'
    assert gmi_clients.extract_json_object(text)["title"] == "x"


def test_extract_json_after_think_block():
    assert gmi_clients.extract_json_object("<think>hmm {}</think>{\"ok\": true}") == {"ok": True}


def test_extract_json_rejects_non_object():
    with pytest.raises(ValueError):
        gmi_clients.extract_json_object("no json here")
    with pytest.raises(ValueError):
        gmi_clients.extract_json_object("[1, 2]")


def test_load_api_key_missing_and_present():
    with pytest.raises(GMIConfigError):
        gmi_clients.load_api_key({})
    with pytest.raises(GMIConfigError):
        gmi_clients.load_api_key({"GMI_API_KEY": "   "})
    assert gmi_clients.load_api_key({"GMI_API_KEY": "  k123 "}) == "k123"


def test_redact_removes_key_and_bearer():
    text = gmi_clients.redact("token sk-123 and Bearer abc.def", api_key="sk-123")
    assert "sk-123" not in text
    assert "abc.def" not in text
    assert "REDACTED" in text


def test_user_agent_constant():
    assert gmi_clients.USER_AGENT == "day10-git-devlog-audio/1.0"


def test_micro_usd_math_matches_list_prices():
    assert gmi_clients.micro_usd_for_tokens(1000, 400) == 842
    assert gmi_clients.micro_usd_for_tokens(0, 0) == 0


def test_build_tts_payload_string_enums():
    payload = gmi_clients.build_tts_payload("Hello there.")
    assert set(payload) == {"text", "voice_id", "speed", "vol", "pitch", "emotion", "language_boost",
                            "format", "audio_sample_rate", "bitrate", "channel"}
    assert payload["voice_id"] == "English_Steadymentor"
    assert payload["audio_sample_rate"] == "44100"
    assert payload["bitrate"] == "128000"
    assert payload["channel"] == "2"
    assert payload["format"] == "mp3"
    assert isinstance(payload["audio_sample_rate"], str)
    assert isinstance(payload["bitrate"], str)
    assert isinstance(payload["channel"], str)


@pytest.mark.parametrize("kwargs", [
    {"voice_id": "Unknown_Voice"},
    {"speed": 3.0},
    {"audio_format": "wav"},
    {"audio_sample_rate": "48000"},
    {"bitrate": "96000"},
    {"channel": "3"},
    {"emotion": "bored"},
])
def test_build_tts_payload_rejects_bad_values(kwargs):
    with pytest.raises(ValueError):
        gmi_clients.build_tts_payload("Hello there.", **kwargs)


def test_build_tts_payload_rejects_empty_text():
    with pytest.raises(ValueError):
        gmi_clients.build_tts_payload("   ")


def test_chat_completion_success_fields(monkeypatch):
    content = "<think>reasoning here</think>{\"title\": \"t\"}"
    payload = {
        "id": "req_chat_1",
        "model": gmi_clients.SCRIPT_MODEL,
        "choices": [{"message": {"role": "assistant", "content": content, "reasoning_content": "abc"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 400, "total_tokens": 1400},
    }
    fake = FakeUrlopen(payload)
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    result = gmi_clients.call_chat_completion(gmi_clients.SCRIPT_MODEL, [{"role": "user", "content": "x"}], TEST_KEY)
    assert result["content"] == '{"title": "t"}'
    assert result["reasoning_chars"] == 3 + len("<think>reasoning here</think>")
    assert result["request_id"] == "req_chat_1"
    assert result["prompt_tokens"] == 1000
    assert result["completion_tokens"] == 400
    assert result["cost_micro_usd"] == 842
    assert result["cost_usd"] == 0.000842
    assert result["finish_reason"] == "stop"
    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request.get_method() == "POST"
    assert request.full_url == gmi_clients.CHAT_COMPLETIONS_URL
    assert request.get_header("User-agent") == "day10-git-devlog-audio/1.0"
    assert request.get_header("Authorization") == "Bearer " + TEST_KEY
    body = json.loads(request.data.decode("utf-8"))
    assert body["temperature"] == 0.0
    assert body["max_tokens"] == 4096


def test_chat_completion_never_retries_http_500(monkeypatch):
    fake = FakeUrlopen(http_error(500), {"choices": []})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMIAPIError):
        gmi_clients.call_chat_completion(gmi_clients.SCRIPT_MODEL, [], TEST_KEY)
    assert len(fake.calls) == 1


def test_chat_completion_never_retries_timeout(monkeypatch):
    fake = FakeUrlopen(TimeoutError("timed out"), {"choices": []})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMIAPIError):
        gmi_clients.call_chat_completion(gmi_clients.SCRIPT_MODEL, [], TEST_KEY)
    assert len(fake.calls) == 1


def test_chat_completion_error_redacts_key(monkeypatch):
    body = json.dumps({"error": "bad key " + TEST_KEY}).encode("utf-8")
    monkeypatch.setattr(urllib.request, "urlopen", FakeUrlopen(http_error(401, body)))
    with pytest.raises(GMIAPIError) as info:
        gmi_clients.call_chat_completion(gmi_clients.SCRIPT_MODEL, [], TEST_KEY)
    assert TEST_KEY not in str(info.value)


def test_chat_completion_missing_choices(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", FakeUrlopen({"id": "x"}))
    with pytest.raises(GMIAPIError):
        gmi_clients.call_chat_completion(gmi_clients.SCRIPT_MODEL, [], TEST_KEY)


def test_submit_tts_posts_once_with_exact_body(monkeypatch):
    fake = FakeUrlopen({"request_id": "tts_req_1", "status": "pending"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    payload = gmi_clients.build_tts_payload("Hello there.")
    response = gmi_clients.submit_tts_request(payload, TEST_KEY)
    assert response["request_id"] == "tts_req_1"
    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request.get_method() == "POST"
    assert request.full_url == gmi_clients.TTS_BASE_URL
    body = json.loads(request.data.decode("utf-8"))
    assert body["model"] == "minimax-tts-speech-2.8-turbo"
    assert body["payload"]["audio_sample_rate"] == "44100"
    assert body["payload"]["bitrate"] == "128000"
    assert body["payload"]["channel"] == "2"


def test_submit_tts_never_retries_http_500(monkeypatch):
    fake = FakeUrlopen(http_error(500), {"request_id": "late"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMIAPIError):
        gmi_clients.submit_tts_request(gmi_clients.build_tts_payload("Hi."), TEST_KEY)
    assert len(fake.calls) == 1


def test_submit_tts_never_retries_timeout(monkeypatch):
    fake = FakeUrlopen(TimeoutError("slow"), {"request_id": "late"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMIAPIError):
        gmi_clients.submit_tts_request(gmi_clients.build_tts_payload("Hi."), TEST_KEY)
    assert len(fake.calls) == 1


def test_submit_tts_requires_request_id(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", FakeUrlopen({"status": "pending"}))
    with pytest.raises(GMIAPIError):
        gmi_clients.submit_tts_request(gmi_clients.build_tts_payload("Hi."), TEST_KEY)


def test_poll_tolerates_three_transient_errors(monkeypatch):
    success = {"status": "success", "outcome": {"media_urls": [{"id": "1", "url": "https://cdn.example.test/a.mp3"}]}}
    fake = FakeUrlopen(urllib.error.URLError("reset"), TimeoutError("slow"), http_error(503), success)
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    result = gmi_clients.poll_tts_request("r1", TEST_KEY, poll_interval=0, max_wait=100,
                                          sleep=lambda s: None, clock=lambda: 0.0)
    assert result["status"] == "success"
    assert len(fake.calls) == 4


def test_poll_gives_up_after_four_transient_errors(monkeypatch):
    fake = FakeUrlopen(urllib.error.URLError("a"), urllib.error.URLError("b"),
                       urllib.error.URLError("c"), urllib.error.URLError("d"), {"status": "success"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMIAPIError):
        gmi_clients.poll_tts_request("r1", TEST_KEY, poll_interval=0, max_wait=100,
                                     sleep=lambda s: None, clock=lambda: 0.0)
    assert len(fake.calls) == 4


def test_poll_fails_on_failed_status(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", FakeUrlopen({"status": "failed"}))
    with pytest.raises(GMIAPIError):
        gmi_clients.poll_tts_request("r1", TEST_KEY, poll_interval=0, max_wait=100,
                                     sleep=lambda s: None, clock=lambda: 0.0)


def test_poll_fails_fast_on_client_error(monkeypatch):
    fake = FakeUrlopen(http_error(404), {"status": "success"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMIAPIError):
        gmi_clients.poll_tts_request("r1", TEST_KEY, poll_interval=0, max_wait=100,
                                     sleep=lambda s: None, clock=lambda: 0.0)
    assert len(fake.calls) == 1


def test_poll_times_out(monkeypatch):
    fake = FakeUrlopen({"status": "running"}, {"status": "running"}, {"status": "running"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(GMITimeoutError):
        gmi_clients.poll_tts_request("r1", TEST_KEY, poll_interval=0, max_wait=300,
                                     sleep=lambda s: None, clock=make_clock([0.0, 10.0, 400.0]))
    assert len(fake.calls) == 2


def test_extract_audio_url_variants():
    assert gmi_clients.extract_audio_url(
        {"outcome": {"media_urls": [{"id": "1", "url": "https://cdn/x.mp3"}]}}) == "https://cdn/x.mp3"
    assert gmi_clients.extract_audio_url(
        {"outcome": {"media_urls": ["https://cdn/y.flac"]}}) == "https://cdn/y.flac"
    assert gmi_clients.extract_audio_url({"outcome": {"audio_url": "https://cdn/z.mp3"}}) == "https://cdn/z.mp3"
    assert gmi_clients.extract_audio_url(
        {"data": {"outcome": {"media_urls": [{"url": "https://cdn/w.mp3?x=1"}]}}}) == "https://cdn/w.mp3?x=1"


def test_extract_audio_url_prefers_audio_extension():
    response = {"outcome": {"media_urls": [{"url": "https://a/thumb.png"}, {"url": "https://a/out.mp3"}]}}
    assert gmi_clients.extract_audio_url(response) == "https://a/out.mp3"


def test_extract_audio_url_missing_returns_none():
    assert gmi_clients.extract_audio_url({}) is None
    assert gmi_clients.extract_audio_url({"outcome": {}}) is None
    assert gmi_clients.extract_audio_url({"outcome": {"media_urls": [{"id": "1"}]}}) is None
    assert gmi_clients.extract_audio_url("not a dict") is None


def test_download_file_streams_and_hashes(monkeypatch, tmp_path):
    body = b"ID3-test-bytes" * 1000
    monkeypatch.setattr(urllib.request, "urlopen", FakeUrlopen(body))
    dest = tmp_path / "sub" / "out.mp3"
    # Issue #3: downloads are domain-allowlisted; cdn.example.test stands in
    # for a GMI/CDN host via the explicit allowlist parameter.
    result = gmi_clients.download_file("https://cdn.example.test/out.mp3", str(dest),
                                        allowed_hosts=("cdn.example.test",))
    assert dest.read_bytes() == body
    assert result["bytes"] == len(body)
    assert result["sha256"] == hashlib.sha256(body).hexdigest()


def test_download_http_error_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", FakeUrlopen(http_error(404)))
    with pytest.raises(GMIAPIError):
        gmi_clients.download_file("https://cdn.example.test/out.mp3", str(tmp_path / "x.mp3"),
                                  allowed_hosts=("cdn.example.test",))


# ---------------------------------------------------------------- audio_audit

def test_audit_mpeg1_exact_metadata(tmp_path):
    path = tmp_path / "a.mp3"
    data = make_mp3_bytes(frames=100)
    path.write_bytes(data)
    audio = audit_mp3(str(path), use_ffmpeg=False)
    assert audio["frame_count"] == 100
    assert audio["sample_rate_hz"] == 44100
    assert audio["bitrate_kbps"] == 128
    assert audio["channel_mode"] == "stereo"
    assert audio["mpeg_version"] == "MPEG-1"
    assert audio["layer"] == "Layer III"
    assert audio["duration_seconds"] == round(100 * 1152 / 44100, 3)
    assert audio["is_vbr"] is False
    assert audio["file_bytes"] == len(data)
    assert audio["id3v2_bytes"] == 0


def test_audit_skips_id3v2_header(tmp_path):
    path = tmp_path / "id3.mp3"
    path.write_bytes(make_mp3_bytes(frames=100, id3=True))
    audio = audit_mp3(str(path), use_ffmpeg=False)
    assert audio["id3v2_bytes"] == 20
    assert audio["frame_count"] == 100
    assert audio["duration_seconds"] == round(100 * 1152 / 44100, 3)


def test_audit_mpeg2_22050(tmp_path):
    path = tmp_path / "m2.mp3"
    path.write_bytes(make_mp3_bytes(frames=50, mpeg2=True))
    audio = audit_mp3(str(path), use_ffmpeg=False)
    assert audio["mpeg_version"] == "MPEG-2"
    assert audio["sample_rate_hz"] == 22050
    assert audio["bitrate_kbps"] == 64
    assert audio["frame_count"] == 50
    assert audio["duration_seconds"] == round(50 * 576 / 22050, 3)


def test_audit_mono_channel(tmp_path):
    path = tmp_path / "mono.mp3"
    path.write_bytes(make_mp3_bytes(frames=10, channel=3))
    assert audit_mp3(str(path), use_ffmpeg=False)["channel_mode"] == "mono"


def test_audit_vbr_detection(tmp_path):
    path = tmp_path / "vbr.mp3"
    path.write_bytes(make_mp3_bytes(frames=20, bitrate_indices=[9, 10] * 10))
    audio = audit_mp3(str(path), use_ffmpeg=False)
    assert audio["is_vbr"] is True
    assert audio["bitrate_kbps"] in (128, 160)
    assert audio["frame_count"] == 20


def test_audit_sha256_matches(tmp_path):
    path = tmp_path / "s.mp3"
    data = make_mp3_bytes(frames=5)
    path.write_bytes(data)
    assert audit_mp3(str(path), use_ffmpeg=False)["sha256"] == hashlib.sha256(data).hexdigest()


def test_audit_envelope_waveform_without_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_audit.shutil, "which", lambda name: None)
    path = tmp_path / "w.mp3"
    path.write_bytes(make_mp3_bytes(frames=200))
    audio = audit_mp3(str(path))
    assert audio["waveform_source"] == "mp3_frame_envelope"
    assert len(audio["waveform_peaks"]) == 64
    assert all(0.08 <= p <= 1.0 for p in audio["waveform_peaks"])
    assert audio["waveform_note"]


def test_audit_envelope_when_forced(tmp_path):
    path = tmp_path / "f.mp3"
    path.write_bytes(make_mp3_bytes(frames=30))
    audio = audit_mp3(str(path), use_ffmpeg=False)
    assert audio["waveform_source"] == "mp3_frame_envelope"
    assert len(audio["waveform_peaks"]) == 64


def test_audit_pcm_waveform_with_mocked_ffmpeg(tmp_path, monkeypatch):
    path = tmp_path / "p.mp3"
    path.write_bytes(make_mp3_bytes(frames=30))
    samples = array.array("h", [10000] * 4800 + [0] * 4800)

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=samples.tobytes(), stderr=b"")

    monkeypatch.setattr(audio_audit.shutil, "which", lambda name: "/fake/ffmpeg")
    monkeypatch.setattr(audio_audit.subprocess, "run", fake_run)
    audio = audit_mp3(str(path))
    assert audio["waveform_source"] == "pcm_rms"
    assert len(audio["waveform_peaks"]) == 96
    assert audio["waveform_peaks"][0] > audio["waveform_peaks"][-1]
    assert max(audio["waveform_peaks"]) == 1.0
    assert min(audio["waveform_peaks"]) == 0.08


def test_audit_pcm_failure_falls_back(tmp_path, monkeypatch):
    path = tmp_path / "pf.mp3"
    path.write_bytes(make_mp3_bytes(frames=30))

    def failing_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"boom")

    monkeypatch.setattr(audio_audit.shutil, "which", lambda name: "/fake/ffmpeg")
    monkeypatch.setattr(audio_audit.subprocess, "run", failing_run)
    audio = audit_mp3(str(path))
    assert audio["waveform_source"] == "mp3_frame_envelope"
    assert len(audio["waveform_peaks"]) == 64


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_audit_real_ffmpeg_if_available(tmp_path):
    path = tmp_path / "real.mp3"
    path.write_bytes(make_mp3_bytes(frames=100))
    audio = audit_mp3(str(path))
    assert audio["waveform_source"] in ("pcm_rms", "mp3_frame_envelope")
    assert len(audio["waveform_peaks"]) in (96, 64)


def test_audit_rejects_empty_file(tmp_path):
    path = tmp_path / "empty.mp3"
    path.write_bytes(b"")
    with pytest.raises(AudioAuditError):
        audit_mp3(str(path))


def test_audit_rejects_missing_file(tmp_path):
    with pytest.raises(AudioAuditError):
        audit_mp3(str(tmp_path / "missing.mp3"))


def test_audit_rejects_non_mp3_bytes(tmp_path):
    path = tmp_path / "junk.mp3"
    path.write_bytes(b"this is not audio at all" * 20)
    with pytest.raises(AudioAuditError):
        audit_mp3(str(path))


def test_audit_ignores_truncated_trailing_frame(tmp_path):
    path = tmp_path / "trunc.mp3"
    path.write_bytes(make_mp3_bytes(frames=40) + b"\xff\xfb\x90\x00" + b"\x00" * 5)
    audio = audit_mp3(str(path), use_ffmpeg=False)
    assert audio["frame_count"] == 40


def test_parse_header_rejects_invalid_layer_bitrate_and_version():
    assert audio_audit._parse_header(b"\xff\xfd\x90\x00", 0) is None
    assert audio_audit._parse_header(b"\xff\xfb\x00\x00", 0) is None
    assert audio_audit._parse_header(b"\xff\xeb\x90\x00", 0) is None


# ---------------------------------------------------------------- serve

def test_parse_range_variants():
    assert serve.parse_range("bytes=0-", 10) == (0, 9)
    assert serve.parse_range("bytes=-3", 10) == (7, 9)
    assert serve.parse_range("bytes=0-100", 10) == (0, 9)
    assert serve.parse_range("bytes=10-", 10) is None
    assert serve.parse_range("bytes=-0", 10) is None
    with pytest.raises(ValueError):
        serve.parse_range("items=0-1", 10)
    with pytest.raises(ValueError):
        serve.parse_range("bytes=0-1,3-4", 10)


def test_mime_types_are_explicit():
    assert serve.mime_for("a.mp3") == "audio/mpeg"
    assert serve.mime_for("a.json") == "application/json"
    assert serve.mime_for("a.html").startswith("text/html")
    assert serve.mime_for("a.css").startswith("text/css")
    assert serve.mime_for("a.js").startswith("application/javascript")
    assert serve.mime_for("a.png") == "image/png"


def test_server_refuses_non_loopback_host(tmp_path):
    with pytest.raises(ValueError):
        serve.make_server(str(tmp_path), port=0, host="0.0.0.0")


@pytest.fixture
def running_server(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (tmp_path / "secret.txt").write_text("outside root", encoding="utf-8")
    (site / "index.html").write_text("<html>hi</html>", encoding="utf-8")
    (site / "app.js").write_text("console.log(1)", encoding="utf-8")
    (site / "style.css").write_text("body{}", encoding="utf-8")
    (site / "data.json").write_text("{}", encoding="utf-8")
    (site / "img.png").write_bytes(b"\x89PNG")
    audio = bytes(range(256)) * 4
    (site / "devlog.mp3").write_bytes(audio)
    srv = serve.make_server(str(site), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        yield {"base": f"http://127.0.0.1:{port}", "audio": audio}
    finally:
        srv.shutdown()
        srv.server_close()


def _get(url, headers=None, method="GET"):
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    return urllib.request.urlopen(request, timeout=10)


def test_full_mp3_get_has_accept_ranges(running_server):
    with _get(running_server["base"] + "/devlog.mp3") as resp:
        assert resp.status == 200
        assert resp.headers["Accept-Ranges"] == "bytes"
        assert resp.headers["Content-Type"] == "audio/mpeg"
        assert resp.read() == running_server["audio"]


def test_range_request_returns_206(running_server):
    with _get(running_server["base"] + "/devlog.mp3", headers={"Range": "bytes=0-9"}) as resp:
        assert resp.status == 206
        assert resp.headers["Content-Range"] == "bytes 0-9/1024"
        assert resp.headers["Content-Length"] == "10"
        assert resp.read() == running_server["audio"][0:10]


def test_open_ended_and_suffix_ranges(running_server):
    with _get(running_server["base"] + "/devlog.mp3", headers={"Range": "bytes=1000-"}) as resp:
        assert resp.status == 206
        assert resp.headers["Content-Range"] == "bytes 1000-1023/1024"
        assert resp.read() == running_server["audio"][1000:]
    with _get(running_server["base"] + "/devlog.mp3", headers={"Range": "bytes=-16"}) as resp:
        assert resp.read() == running_server["audio"][-16:]


def test_unsatisfiable_range_returns_416(running_server):
    with pytest.raises(urllib.error.HTTPError) as info:
        _get(running_server["base"] + "/devlog.mp3", headers={"Range": "bytes=2000-3000"})
    assert info.value.code == 416
    assert info.value.headers["Content-Range"] == "bytes */1024"


def test_malformed_range_is_ignored(running_server):
    with _get(running_server["base"] + "/devlog.mp3", headers={"Range": "bytes=abc"}) as resp:
        assert resp.status == 200
        assert resp.read() == running_server["audio"]


def test_head_request_reports_length_without_body(running_server):
    with _get(running_server["base"] + "/devlog.mp3", method="HEAD") as resp:
        assert resp.status == 200
        assert resp.headers["Content-Length"] == "1024"
        assert resp.read() == b""


def test_mime_types_over_http(running_server):
    base = running_server["base"]
    with _get(base + "/data.json") as resp:
        assert resp.headers["Content-Type"] == "application/json"
    with _get(base + "/style.css") as resp:
        assert resp.headers["Content-Type"].startswith("text/css")
    with _get(base + "/app.js") as resp:
        assert resp.headers["Content-Type"].startswith("application/javascript")
    with _get(base + "/img.png") as resp:
        assert resp.headers["Content-Type"] == "image/png"


def test_root_serves_index(running_server):
    with _get(running_server["base"] + "/") as resp:
        assert resp.read() == b"<html>hi</html>"


def test_missing_file_is_404(running_server):
    with pytest.raises(urllib.error.HTTPError) as info:
        _get(running_server["base"] + "/nope.mp3")
    assert info.value.code == 404


def test_path_traversal_is_blocked(running_server):
    with pytest.raises(urllib.error.HTTPError) as info:
        _get(running_server["base"] + "/%2e%2e/secret.txt")
    assert info.value.code == 404


# ---------------------------------------------------------------- devlog

PRICING_PATH = os.path.join(HERE, "pricing_snapshot.json")


def test_pricing_snapshot_exact_values():
    with open(PRICING_PATH, encoding="utf-8") as handle:
        data = json.load(handle)
    assert data["captured_date"] == "2026-11-28"
    assert data["pricing_basis"] == "GMI Cloud list price snapshot (2026-11-28), GMI-hosted models only"
    chat = data["models"]["Qwen/Qwen3.6-35B-A3B"]
    assert chat["prompt_per_token_usd"] == 0.000000248
    assert chat["completion_per_token_usd"] == 0.000001485
    tts = data["models"]["minimax-tts-speech-2.8-turbo"]
    assert tts["per_character_micro_usd"] == 60


def test_parse_args_defaults():
    args = devlog.parse_args([])
    assert args.mode == "dry-run"
    assert args.limit == 12
    assert args.voice == "English_Steadymentor"
    assert args.speed == 1.0
    assert args.max_chars == 1050
    assert args.max_spend_usd == 0.15
    assert args.outputs_dir == "outputs"


@pytest.mark.parametrize("argv", [
    ["--live", "--dry-run"],
    ["--live", "--audit-only"],
    ["--serve", "--live"],
])
def test_modes_are_mutually_exclusive(argv):
    with pytest.raises(SystemExit) as info:
        devlog.parse_args(argv)
    assert info.value.code == 2


@pytest.mark.parametrize("argv", [
    ["--limit", "0"],
    ["--speed", "3"],
    ["--voice", "Nobody"],
    ["--max-chars", "100"],
    ["--max-spend-usd", "0"],
])
def test_invalid_arguments_rejected(argv):
    with pytest.raises(SystemExit) as info:
        devlog.parse_args(argv)
    assert info.value.code == 2


def test_spend_cap_micro_conversion():
    assert devlog.spend_cap_micro(0.15) == 150000


def test_dry_run_writes_plan_with_zero_network(sample_repo, tmp_path, no_network):
    out = tmp_path / "out"
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out)])
    assert code == 0
    assert no_network == []
    plan = json.loads((out / "dry_run_plan.json").read_text(encoding="utf-8"))
    assert plan["mode"] == "dry-run"
    assert plan["network_calls"] == 0
    assert plan["repo"]["commit_count"] == 6
    assert plan["estimate"]["within_cap"] is True
    assert plan["estimate"]["total_worst_micro_usd"] < 150000
    assert plan["models"]["script"] == "Qwen/Qwen3.6-35B-A3B"
    digest = json.loads((out / "git_digest.json").read_text(encoding="utf-8"))
    assert digest["commit_count"] == 6


def test_dry_run_refuses_when_over_cap(sample_repo, tmp_path, no_network):
    out = tmp_path / "out"
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out), "--max-spend-usd", "0.0001"])
    assert code == devlog.EXIT_SPEND_CAP
    assert no_network == []
    plan = json.loads((out / "dry_run_plan.json").read_text(encoding="utf-8"))
    assert plan["estimate"]["within_cap"] is False


def test_worst_case_estimate_components():
    messages = devlog.build_messages(fake_digest(), 1050)
    estimate = devlog.worst_case_estimate(messages, 1050)
    assert estimate["tts_worst_micro_usd"] == 1050 * 60
    assert estimate["total_worst_micro_usd"] == estimate["stage1_worst_micro_usd"] + estimate["tts_worst_micro_usd"]
    assert estimate["completion_tokens_max"] == 4096


def test_build_messages_forbid_invention_and_list_hashes():
    messages = devlog.build_messages(fake_digest(), 1050)
    system = messages[0]["content"]
    assert "Never invent" in system
    assert "game-changer" in system
    # Untrusted metadata is fenced (issue #7); unwrap it before JSON parsing.
    user_text = messages[1]["content"]
    payload = user_text.split(devlog.UNTRUSTED_FENCE_OPEN, 1)[1].rsplit(devlog.UNTRUSTED_FENCE_CLOSE, 1)[0]
    user = json.loads(payload)
    assert "a1b2c3d" in [c["short_hash"] for c in user["commits"]]


def test_live_missing_key_exits_3(sample_repo, tmp_path, monkeypatch, no_network):
    monkeypatch.delenv("GMI_API_KEY", raising=False)
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(tmp_path / "o"), "--live"])
    assert code == devlog.EXIT_CONFIG
    assert no_network == []


def test_live_refuses_before_network_when_over_cap(sample_repo, tmp_path, monkeypatch, no_network):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    out = tmp_path / "o"
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out), "--live",
                        "--max-spend-usd", "0.0001"])
    assert code == devlog.EXIT_SPEND_CAP
    assert no_network == []
    partial = (out / "partial_run.json").read_text(encoding="utf-8")
    assert TEST_KEY not in partial


def test_live_stage1_http_error_exits_5_without_tts(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    monkeypatch.setattr(devlog, "call_chat_completion", lambda *a, **k: (_ for _ in ()).throw(GMIAPIError("boom")))
    tts_calls = []
    monkeypatch.setattr(devlog, "submit_tts_request", lambda *a, **k: tts_calls.append(a))
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(tmp_path / "o"), "--live"])
    assert code == devlog.EXIT_STAGE1
    assert tts_calls == []


def test_live_non_json_script_exits_5(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    monkeypatch.setattr(devlog, "call_chat_completion", lambda *a, **k: chat_result("I cannot comply."))
    tts_calls = []
    monkeypatch.setattr(devlog, "submit_tts_request", lambda *a, **k: tts_calls.append(a))
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(tmp_path / "o"), "--live"])
    assert code == devlog.EXIT_STAGE1
    assert tts_calls == []


def test_live_fact_gate_abort_prevents_tts_spend(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    script["chapters"][0]["commit_refs"] = ["deadbee"]
    monkeypatch.setattr(devlog, "call_chat_completion", lambda *a, **k: chat_result(json.dumps(script)))
    tts_calls = []
    monkeypatch.setattr(devlog, "submit_tts_request", lambda *a, **k: tts_calls.append(a))
    out = tmp_path / "o"
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out), "--live"])
    assert code == devlog.EXIT_FACT_GATE
    assert tts_calls == []
    partial = json.loads((out / "partial_run.json").read_text(encoding="utf-8"))
    assert partial["stage"] == "fact_gate"
    assert any("deadbee" in e for e in partial["verification"]["errors"])


def test_live_tts_failure_exits_7(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    digest = extract_digest(str(sample_repo))
    monkeypatch.setattr(devlog, "call_chat_completion",
                        lambda *a, **k: chat_result(json.dumps(grounded_script(digest))))
    monkeypatch.setattr(devlog, "submit_tts_request", lambda *a, **k: (_ for _ in ()).throw(GMIAPIError("tts down")))
    downloads = []
    monkeypatch.setattr(devlog, "download_file", lambda *a, **k: downloads.append(a))
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(tmp_path / "o"), "--live"])
    assert code == devlog.EXIT_STAGE2
    assert downloads == []


def _mock_full_live(monkeypatch, digest, script, tts_record):
    monkeypatch.setattr(devlog, "call_chat_completion",
                        lambda *a, **k: chat_result(json.dumps(script), prompt=1200, completion=900))

    def fake_submit(payload, api_key, **kwargs):
        tts_record["payload"] = payload
        return {"request_id": "tts_req_1"}

    def fake_poll(request_id, api_key, **kwargs):
        tts_record["polled"] = request_id
        return {"status": "success",
                "outcome": {"media_urls": [{"id": "m1", "url": "https://cdn.example.test/devlog.mp3"}]}}

    def fake_download(url, dest_path, **kwargs):
        data = make_mp3_bytes(frames=100)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with open(dest_path, "wb") as handle:
            handle.write(data)
        return {"path": dest_path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    monkeypatch.setattr(devlog, "submit_tts_request", fake_submit)
    monkeypatch.setattr(devlog, "poll_tts_request", fake_poll)
    monkeypatch.setattr(devlog, "download_file", fake_download)


def test_mocked_end_to_end_live_run(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    digest = extract_digest(str(sample_repo))
    script = grounded_script(digest)
    record = {}
    _mock_full_live(monkeypatch, digest, script, record)
    out = tmp_path / "outputs"
    code = devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out), "--live"])
    assert code == devlog.EXIT_OK

    bundle = json.loads((out / "devlog_bundle.json").read_text(encoding="utf-8"))
    assert bundle["schema_version"] == 1
    assert bundle["mode"] == "live"
    for key in ("created_at", "repo", "script", "verification", "audio", "gmi_run"):
        assert key in bundle
    assert bundle["repo"]["commit_count"] == 6
    assert bundle["repo"]["name"] == "sample-repo"
    assert len(bundle["repo"]["commits"]) == 6
    assert bundle["verification"]["passed"] is True
    assert bundle["verification"]["grounded_commit_count"] == 6
    assert bundle["verification"]["total_repo_commits"] == 6
    assert bundle["audio"]["file"] == "out/devlog.mp3" or bundle["audio"]["file"].endswith("devlog.mp3")
    assert bundle["audio"]["voice_id"] == "English_Steadymentor"
    assert bundle["audio"]["frame_count"] == 100
    assert bundle["audio"]["sample_rate_hz"] == 44100
    assert bundle["audio"]["bitrate_kbps"] == 128
    assert bundle["audio"]["channel_mode"] == "stereo"
    assert bundle["audio"]["waveform_source"] in ("pcm_rms", "mp3_frame_envelope")
    assert bundle["audio"]["waveform_peaks"]
    chapters = bundle["script"]["chapters"]
    assert chapters[0]["start_sec"] == 0.0
    assert chapters[-1]["end_sec"] == round(bundle["audio"]["duration_seconds"], 2)
    for prev, nxt in zip(chapters, chapters[1:]):
        assert prev["end_sec"] == nxt["start_sec"]

    narration = bundle["script"]["full_narration"]
    assert bundle["script"]["narration_chars"] == len(narration)
    assert record["payload"]["text"] == narration
    assert record["payload"]["voice_id"] == "English_Steadymentor"
    assert record["payload"]["audio_sample_rate"] == "44100"
    assert record["payload"]["bitrate"] == "128000"
    assert record["payload"]["channel"] == "2"
    assert record["polled"] == "tts_req_1"

    stages = bundle["gmi_run"]["stages"]
    assert stages[0]["list_price_micro_usd"] == gmi_clients.micro_usd_for_tokens(1200, 900)
    assert stages[1]["list_price_micro_usd"] == len(narration) * 60
    assert bundle["gmi_run"]["total_list_price_micro_usd"] == (
        stages[0]["list_price_micro_usd"] + stages[1]["list_price_micro_usd"])
    assert bundle["gmi_run"]["pricing_basis"].startswith("GMI Cloud list price snapshot (2026-11-28)")

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["verification_passed"] is True
    assert any(a.get("path") == "devlog.mp3" for a in manifest["artifacts"])

    for name in ("devlog_bundle.json", "manifest.json", "git_digest.json"):
        assert TEST_KEY not in (out / name).read_text(encoding="utf-8")


def test_audit_only_refreshes_bundle(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    digest = extract_digest(str(sample_repo))
    record = {}
    _mock_full_live(monkeypatch, digest, grounded_script(digest), record)
    out = tmp_path / "outputs"
    assert devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out), "--live"]) == 0
    code = devlog.main(["--audit-only", "--outputs-dir", str(out)])
    assert code == devlog.EXIT_OK
    bundle = json.loads((out / "devlog_bundle.json").read_text(encoding="utf-8"))
    assert "audited_at" in bundle
    assert bundle["verification"]["passed"] is True


def test_audit_only_detects_tampered_narration(sample_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GMI_API_KEY", TEST_KEY)
    digest = extract_digest(str(sample_repo))
    record = {}
    _mock_full_live(monkeypatch, digest, grounded_script(digest), record)
    out = tmp_path / "outputs"
    assert devlog.main(["--repo", str(sample_repo), "--outputs-dir", str(out), "--live"]) == 0
    bundle_path = out / "devlog_bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle["script"]["full_narration"] = bundle["script"]["full_narration"] + " A stray \u2014 dash."
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    code = devlog.main(["--audit-only", "--outputs-dir", str(out)])
    assert code == devlog.EXIT_FACT_GATE


def test_audit_only_missing_bundle_exits_8(tmp_path):
    code = devlog.main(["--audit-only", "--outputs-dir", str(tmp_path / "empty")])
    assert code == devlog.EXIT_AUDIT


def test_serve_mode_uses_port_8010(monkeypatch):
    seen = {}

    def fake_serve(argv):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(devlog.serve, "main", fake_serve)
    assert devlog.main(["--serve"]) == 0
    assert seen["argv"][:2] == ["--port", "8010"]
    assert serve.HOST == "127.0.0.1"


def test_git_failure_returns_exit_9(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert devlog.main(["--repo", str(plain), "--outputs-dir", str(tmp_path / "o")]) == devlog.EXIT_GIT
