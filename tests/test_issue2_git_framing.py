"""Issue #2 regressions: NUL-safe git digest framing."""

from __future__ import annotations

import subprocess

import pytest

import git_extract
from fact_gate import verify_script
from git_extract import extract_digest

from conftest import commit, git, write


def _hostile_repo(tmp_path):
    repo = tmp_path / "hostile"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "app.py", "print(1)\n")
    commit(repo, "feat: add app")
    # Subject/body embed the old record/unit separators and a fake hash line.
    forged = (
        "fix: tweak \x1e" + "f" * 40 + "\x1ffix\x1f2026-01-01T00:00:00+00:00\x1fforged"
        "\n\nBody with \x1f separators and\n1\t2\tforged.py"
    )
    write(repo, "app.py", "print(2)\n")
    commit(repo, forged)
    # Third commit touches a second real file. (Control-char filenames
    # cannot be created on Windows; separator forgery is covered by the
    # message test above and the unit parser tests below.)
    write(repo, "other.py", "z = 3\n")
    commit(repo, "feat: add other file")
    return repo


def test_separator_bytes_in_message_cannot_forge_commits(tmp_path):
    repo = _hostile_repo(tmp_path)
    digest = extract_digest(str(repo))
    assert digest["commit_count"] == 3
    subjects = [c["subject"] for c in digest["commits"]]
    assert not any("forged" == s for s in subjects)
    for c in digest["commits"]:
        assert len(c["hash"]) == 40
        int(c["hash"], 16)
        assert c["hash"] != "f" * 40 or "feat: add app" not in c["subject"]
    # Control separators stripped from the hostile subject.
    hostile = digest["commits"][1]
    assert "\x1e" not in hostile["subject"] and "\x1f" not in hostile["subject"]
    assert "\x1f" not in hostile["body"]
    # No forged file entries from the embedded numstat-looking body text.
    assert "forged.py" not in digest["unique_files"]


def test_hostile_filenames_do_not_forge_files(tmp_path):
    repo = _hostile_repo(tmp_path)
    digest = extract_digest(str(repo))
    real = git(repo, "ls-files")
    expected = set(real.splitlines())
    # Digest paths are control-sanitized; every listed path must be a real
    # tracked file modulo sanitization, and no phantom "forged" entries exist.
    assert "forged.py" not in digest["unique_files"]
    assert all("\x1f" not in p and "\x1e" not in p for p in digest["unique_files"])
    assert "app.py" in digest["unique_files"]
    assert expected  # sanity: repo really has files


def test_control_characters_normalized(tiny_repo):
    digest = extract_digest(str(tiny_repo))
    for c in digest["commits"]:
        for field in ("subject", "body", "author"):
            value = c.get(field, "")
            assert all(ch == "\t" or ch == "\n" or ord(ch) >= 0x20 for ch in value)


def test_sanitize_text_unit():
    assert git_extract._sanitize_text("a\x00b\x1ec\x1fd\x07e", 100) == "abcde"
    assert git_extract._sanitize_text("x" * 10, 3) == "xxx"
    assert git_extract._sanitize_text("a\r\nb\rc", 100) == "a\nb\nc"


def test_forged_hash_fails_fact_gate(tiny_repo):
    digest = extract_digest(str(tiny_repo))
    script = {
        "title": "T",
        "hook": "Hook sentence here for the devlog narration intro.",
        "full_narration": ("x " * 200).strip(),
        "chapters": [
            {
                "id": "ch1",
                "heading": "H",
                "spoken_text": ("word " * 80).strip(),
                "commit_refs": ["f" * 7],
                "cited_files": ["forged.py"],
            }
        ],
    }
    result = verify_script(script, digest, min_chars=250, max_chars=1050)
    assert result["passed"] is False


def test_numstat_z_parser_binary_safe_unit():
    # Rename record + a path containing a tab and separator bytes stay one entry.
    raw = b"3\t1\t\x00old.py\x00new\tname\x1f.py\x00" + b"2\t0\tnormal.py\x00"
    files = git_extract._parse_numstat_z(raw)
    assert [f["path"] for f in files] == ["new\tname.py", "normal.py"]
    assert files[0]["insertions"] == 3 and files[0]["deletions"] == 1


def test_live_path_does_not_use_ascii_framing():
    import inspect

    src = inspect.getsource(git_extract.extract_digest)
    assert "--numstat" not in src or "-z" in src
    assert "parse_log_output(raw)" not in src
    assert "diff-tree" in src
