"""Shared fixtures/helpers for security regression tests (issues #1-#8)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

# Tests live in tests/ but import the top-level modules from the repo root.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FIXTURE_IDENTITY = {
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}


def git(repo, *args, text=True):
    env = dict(os.environ)
    env.update(FIXTURE_IDENTITY)
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=text, env=env, check=False
    )
    if proc.returncode != 0:
        stderr = proc.stderr if text else proc.stderr.decode("utf-8", errors="replace")
        raise AssertionError(stderr)
    return proc.stdout


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--no-gpg-sign", "-m", message)


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tiny_repo(tmp_path):
    repo = tmp_path / "tiny-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "app.py", "print('one')\n")
    commit(repo, "feat: add app")
    write(repo, "app.py", "print('one')\nprint('two')\n")
    commit(repo, "fix: tweak app")
    return repo
