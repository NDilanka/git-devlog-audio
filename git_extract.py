"""Extract structured commit and diff telemetry from a local git repository.

Uses only the Python standard library. Output is a plain dict (JSON-serialisable)
called the "git digest".

Privacy / trust model: only commit metadata (subjects, bodies, author name
and email, dates, per-file path/insertion/deletion stats, repo name, branch)
leaves this machine when a digest is sent to a model. File *contents* never
leave the machine. Commit metadata is attacker-controlled text from the
repository history, so it is treated as untrusted data: control characters
are stripped, lengths are capped, sensitive paths are dropped (and counted
in ``redaction_summary``), and callers must fence it as untrusted content
when building prompts (see ``devlog.build_messages``).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from typing import Any

# NUL-separated fields (%x00) are unambiguous: git forbids NUL bytes in commit
# metadata and (with -z) in filenames, so embedded separator/newline bytes in
# messages or paths cannot forge extra fields, commits, or files. The old
# \x1e/\x1f framing was forgeable because subjects/bodies can contain those
# bytes and git only rejects NUL. LOG_FORMAT kept for backwards compatibility
# only; it is no longer used for parsing.
LOG_FORMAT = "%x1e%H%x1f%h%x1f%aI%x1f%s%x1f%b%x1f"
COMMIT_FIELDS = ("%H", "%h", "%aI", "%s", "%an", "%ae", "%b")

# Resource limits (issue #6). Exceeding any cap fails closed with a clear error.
GIT_TIMEOUT_SECONDS = 60
MAX_GIT_OUTPUT_BYTES = 20 * 1024 * 1024
MAX_COMMITS = 500
MAX_FILES_PER_COMMIT = 1000
MAX_SUBJECT_CHARS = 500
MAX_BODY_CHARS = 5000
MAX_PATH_CHARS = 1000
MAX_AUTHOR_CHARS = 200

SENSITIVE_PATTERNS = [
    ".env", ".env.*", "*secret*", "*token*", "*credential*", "*.pem", "*.key",
    "*.pfx", "*.p12", "*.kdbx", "*.keystore", "*.jks", "*.pkcs12",
    ".netrc", ".npmrc", ".pypirc", ".dockercfg",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", "known_hosts*",
    "authorized_keys*",
]
# Directory components that always mark a path as credential material.
SENSITIVE_DIR_COMPONENTS = {".ssh", ".aws", ".gnupg", ".kube"}
# Note: plain `config.json` / `.dockerignore` are intentionally NOT here —
# ordinary app config must not be redacted. `.docker/config.json` is caught
# by the explicit `.docker`-directory rule in is_sensitive_path().
SENSITIVE_BASENAMES = {
    ".env", ".netrc", ".npmrc", ".pypirc", ".dockercfg", "credentials",
    "known_hosts", "authorized_keys",
}

CATEGORY_PREFIXES = ["feat", "fix", "test", "docs", "refactor", "chore"]
CATEGORY_KEYWORDS = [
    ("test", ["test", "pytest", "spec"]),
    ("docs", ["doc", "readme", "tutorial"]),
    ("fix", ["fix", "bug", "patch", "repair"]),
    ("feat", ["add", "feature", "implement", "create", "introduce"]),
    ("refactor", ["refactor", "cleanup", "rename", "restructure"]),
]


class GitExtractError(RuntimeError):
    """Raised when git cannot be run or the repository is invalid."""


def _run_git_bytes(repo: str, args: list[str], *, timeout: float = GIT_TIMEOUT_SECONDS,
                   max_bytes: int = MAX_GIT_OUTPUT_BYTES) -> bytes:
    """Run git with bounded stdout: stream chunks, kill past `max_bytes`.

    Uses Popen so memory is never unbounded: at most `max_bytes + 1` bytes
    are held, the deadline is enforced while reading, and the child is
    killed immediately when the cap is exceeded or the deadline passes.
    """
    import time

    if _subprocess_run_stubbed():
        cmd = ["git", "-C", repo] + args
        try:
            proc = subprocess.run(cmd, capture_output=True, check=False, timeout=timeout)
        except FileNotFoundError as exc:
            raise GitExtractError("git executable not found on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitExtractError(f"git {' '.join(args)} timed out after {timeout} seconds") from exc
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip() if isinstance(proc.stderr, (bytes, bytearray)) else str(proc.stderr or "")
            raise GitExtractError(f"git {' '.join(args)} failed: {stderr}")
        out = proc.stdout
        raw = bytes(out) if isinstance(out, (bytes, bytearray)) else str(out or "").encode("utf-8")
        if len(raw) > max_bytes:
            raise GitExtractError(f"git {' '.join(args)} output exceeded {max_bytes} bytes")
        return raw

    cmd = ["git", "-C", repo] + args
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise GitExtractError("git executable not found on PATH") from exc
    assert proc.stdout is not None
    chunks: list[bytes] = []
    total = 0
    returncode: int | None = None
    try:
        while True:
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                proc.kill()
                raise GitExtractError(f"git {' '.join(args)} timed out after {timeout} seconds")
            # Read at most one byte past the cap so overflow is detected
            # without ever buffering unbounded output.
            to_read = min(64 * 1024, max_bytes + 1 - total)
            if to_read <= 0:
                proc.kill()
                raise GitExtractError(f"git {' '.join(args)} output exceeded {max_bytes} bytes")
            chunk = proc.stdout.read(to_read)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                proc.kill()
                raise GitExtractError(f"git {' '.join(args)} output exceeded {max_bytes} bytes")
            chunks.append(chunk)
        try:
            returncode = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            raise GitExtractError(f"git {' '.join(args)} timed out after {timeout} seconds") from exc
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if returncode != 0:
        raise GitExtractError(f"git {' '.join(args)} failed with exit code {returncode}")
    return b"".join(chunks)


_ORIGINAL_SUBPROCESS_RUN = subprocess.run


def _subprocess_run_stubbed() -> bool:
    """True when a test replaced subprocess.run (the historic git test seam)."""
    return subprocess.run is not _ORIGINAL_SUBPROCESS_RUN


def _run_git(repo: str, args: list[str], *, timeout: float = GIT_TIMEOUT_SECONDS,
             max_bytes: int = MAX_GIT_OUTPUT_BYTES) -> str:
    # Honor a test stub on subprocess.run (existing suite seam); production
    # always uses the bounded Popen path in _run_git_bytes.
    if _subprocess_run_stubbed():
        cmd = ["git", "-C", repo] + args
        try:
            proc = subprocess.run(cmd, capture_output=True, check=False, timeout=timeout)
        except FileNotFoundError as exc:
            raise GitExtractError("git executable not found on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitExtractError(f"git {' '.join(args)} timed out after {timeout} seconds") from exc
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip() if isinstance(proc.stderr, (bytes, bytearray)) else str(proc.stderr or "")
            raise GitExtractError(f"git {' '.join(args)} failed: {stderr}")
        out = proc.stdout
        if isinstance(out, (bytes, bytearray)):
            return bytes(out).decode("utf-8", errors="replace")
        return str(out or "")
    return _run_git_bytes(repo, args, timeout=timeout, max_bytes=max_bytes).decode("utf-8", errors="replace")


def _sanitize_text(value: str, max_chars: int, *, counter: list[int] | None = None) -> str:
    """Strip control characters (keeping tab/newline) and cap length.

    When `counter` (a one-element list) is given, it is incremented by 1
    whenever this call actually truncates the cleaned text to `max_chars`.
    """
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(ch if (ch in "\t\n" or ord(ch) >= 0x20) else "" for ch in normalized)
    if len(cleaned) > max_chars:
        if counter is not None:
            counter[0] += 1
        cleaned = cleaned[:max_chars]
    return cleaned


def is_sensitive_path(path: str) -> bool:
    """Return True when a file path looks like a secret or credential file."""
    normalized = path.replace("\\", "/")
    parts = [p for p in normalized.lower().split("/") if p not in ("", ".")]
    name = parts[-1] if parts else ""
    full = "/".join(parts)
    if any(p in SENSITIVE_DIR_COMPONENTS for p in parts[:-1]):
        return True
    if normalized.lower().startswith((".ssh/", ".aws/", ".gnupg/", ".kube/")):
        return True
    if name in SENSITIVE_BASENAMES:
        return True
    if name.startswith(".env"):
        return True
    if name == "kubeconfig" or name.startswith("kubeconfig."):
        return True
    if full == ".docker/config.json" or full.endswith("/.docker/config.json"):
        return True
    if name == "config.json" and ".docker" in parts:
        return True
    for pattern in SENSITIVE_PATTERNS:
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(full, pattern):
            return True
    return False


def infer_category(subject: str) -> str:
    """Infer a commit category from a conventional prefix, else from keywords."""
    text = subject.strip()
    match = re.match(r"^([a-zA-Z]+)(\([^)]*\))?!?:", text)
    if match:
        prefix = match.group(1).lower()
        if prefix in CATEGORY_PREFIXES:
            return prefix
    lowered = text.lower()
    for category, keywords in CATEGORY_KEYWORDS:
        for keyword in keywords:
            if keyword in lowered:
                return category
    return "chore"


def _parse_numstat_line(line: str) -> dict[str, Any] | None:
    """Legacy (non -z) numstat line parser, kept for existing callers/tests."""
    parts = line.split("\t")
    if len(parts) != 3:
        return None
    ins_raw, del_raw, path = parts
    binary = ins_raw == "-" or del_raw == "-"
    insertions = 0 if binary else int(ins_raw)
    deletions = 0 if binary else int(del_raw)
    # Renames appear as "old => new" or "{old => new}/x"; keep the new path.
    if " => " in path:
        path = _resolve_rename(path)
    return {"path": path, "insertions": insertions, "deletions": deletions, "binary": binary}


def _parse_numstat_z(raw: bytes, *, trunc_counter: list[int] | None = None) -> list[dict[str, Any]]:
    """Parse ``git diff-tree --numstat -z`` output.

    Records are NUL-terminated: ``ins\\tdel\\tpath\\0`` for normal entries and
    ``ins\\tdel\\t\\0oldpath\\0newpath\\0`` for renames. Paths are binary-safe
    (no quoting, no newline/tab framing), so hostile names cannot forge entries.
    """
    files: list[dict[str, Any]] = []
    tokens = raw.split(b"\x00")
    index = 0
    while index < len(tokens):
        head = tokens[index]
        index += 1
        if not head.strip():
            continue
        parts = head.split(b"\t", 2)
        if len(parts) != 3:
            raise GitExtractError("malformed git numstat -z output")
        ins_raw, del_raw, path_raw = parts
        binary = ins_raw == b"-" or del_raw == b"-"
        try:
            insertions = 0 if binary else int(ins_raw)
            deletions = 0 if binary else int(del_raw)
        except ValueError as exc:
            raise GitExtractError("malformed git numstat counters") from exc
        if path_raw == b"":
            # Rename/copy: next two NUL-separated tokens are old and new paths.
            if index + 1 >= len(tokens):
                raise GitExtractError("truncated git numstat -z rename record")
            _old_raw = tokens[index]
            path_raw = tokens[index + 1]
            index += 2
        path = _sanitize_text(path_raw.decode("utf-8", errors="replace"), MAX_PATH_CHARS,
                              counter=trunc_counter)
        if not path:
            continue
        files.append({"path": path, "insertions": insertions, "deletions": deletions, "binary": binary})
        if len(files) > MAX_FILES_PER_COMMIT:
            raise GitExtractError(f"commit exceeded max files per commit ({MAX_FILES_PER_COMMIT})")
    return files


def _resolve_rename(path: str) -> str:
    brace = re.match(r"^(.*)\{(.*) => (.*)\}(.*)$", path)
    if brace:
        prefix, _old, new, suffix = brace.groups()
        return (prefix + new + suffix).replace("//", "/")
    return path.split(" => ", 1)[1]


def parse_log_output(raw: str) -> list[dict[str, Any]]:
    """Legacy parser for the old \\x1e/\\x1f-framed ``git log`` output.

    Kept only for backwards compatibility with existing tests/callers. The
    live extraction path (``extract_digest``) uses NUL-separated per-commit
    fields plus ``diff-tree --numstat -z`` and never trusts this framing:
    a subject/body containing \\x1e or \\x1f can forge fields here, which is
    exactly issue #2. Control characters are still stripped from results.
    """
    commits: list[dict[str, Any]] = []
    for record in raw.split("\x1e"):
        if not record.strip():
            continue
        fields = record.split("\x1f")
        if len(fields) < 6:
            continue
        full_hash, short_hash, date, subject, body = fields[0], fields[1], fields[2], fields[3], fields[4]
        numstat_text = "\x1f".join(fields[5:])
        files: list[dict[str, Any]] = []
        for line in numstat_text.splitlines():
            line = line.strip("\r")
            if not line.strip():
                continue
            parsed = _parse_numstat_line(line)
            if parsed is not None:
                parsed["path"] = _sanitize_text(parsed["path"], MAX_PATH_CHARS)
                files.append(parsed)
        commits.append(
            {
                "hash": full_hash.strip(),
                "short_hash": full_hash.strip()[:7],
                "date": date.strip(),
                "subject": _sanitize_text(subject.strip(), MAX_SUBJECT_CHARS),
                "body": _sanitize_text(body.strip(), MAX_BODY_CHARS),
                "files": files,
            }
        )
    return commits


def _finalize_commit(commit: dict[str, Any]) -> dict[str, Any]:
    kept = [f for f in commit["files"] if not is_sensitive_path(f["path"])]
    commit["redacted_file_count"] = len(commit["files"]) - len(kept)
    commit["files"] = kept
    commit["files_changed"] = len(kept)
    commit["insertions"] = sum(f["insertions"] for f in kept)
    commit["deletions"] = sum(f["deletions"] for f in kept)
    commit["category"] = infer_category(commit["subject"])
    return commit


def _current_branch(repo: str) -> str:
    try:
        branch = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    except GitExtractError:
        return "unknown"
    return branch or "unknown"


def extract_digest(repo: str = ".", limit: int = 12, since: str | None = None) -> dict[str, Any]:
    """Build the git digest for a repository.

    limit: maximum number of commits to inspect (newest first from git).
    since: optional git --since expression.

    Parsing is NUL-safe by construction: ``git log`` yields only full hashes
    (structural, attacker-proof selection), each commit's metadata comes from
    a separate ``git show -s --format=%x00...`` call split on NUL (which git
    forbids in subjects/bodies/authors), and per-commit stats come from
    ``git diff-tree --numstat -z``. Embedded \\x1e/\\x1f/newline bytes in a
    message or filename therefore land inside a single field and are then
    control-stripped; they can never fabricate a commit or file entry.
    """
    if limit < 1:
        raise GitExtractError("limit must be at least 1")
    if limit > MAX_COMMITS:
        raise GitExtractError(f"limit exceeds max commits ({MAX_COMMITS})")
    repo_path = os.path.abspath(repo)
    _run_git(repo_path, ["rev-parse", "--is-inside-work-tree"])

    log_args = ["log", "-n", str(limit), "--format=%H", "--no-color"]
    if since:
        log_args.append(f"--since={since}")
    hashes = [h.strip() for h in _run_git(repo_path, log_args).splitlines() if h.strip()]
    if len(hashes) > MAX_COMMITS:
        raise GitExtractError(f"git history exceeded max commits ({MAX_COMMITS})")

    trunc_counter: list[int] = [0]
    commits: list[dict[str, Any]] = []
    for full_hash in hashes:
        if not re.fullmatch(r"[0-9a-fA-F]{7,64}", full_hash):
            continue
        fmt = "%x00".join(COMMIT_FIELDS)
        meta_raw = _run_git_bytes(
            repo_path, ["show", "-s", f"--format={fmt}", "--no-color", full_hash])
        fields = meta_raw.decode("utf-8", errors="replace").rstrip("\n").split("\x00")
        # git appends a trailing newline after the last field; strip only that.
        if len(fields) != len(COMMIT_FIELDS):
            raise GitExtractError(f"unexpected git show output for commit {full_hash[:7]}")
        _real_hash, short_hash, date, subject, author, author_email, body = fields
        full_hash = _real_hash.strip()
        numstat_raw = _run_git_bytes(
            repo_path,
            ["diff-tree", "--root", "--no-commit-id", "--numstat", "-z", "-r", "-M", full_hash],
        )
        files = _parse_numstat_z(numstat_raw, trunc_counter=trunc_counter)
        commits.append(
            {
                "hash": full_hash,
                "short_hash": (short_hash.strip() or full_hash[:7])[:7],
                "date": date.strip(),
                "subject": _sanitize_text(subject.strip(), MAX_SUBJECT_CHARS, counter=trunc_counter),
                "body": _sanitize_text(body.strip(), MAX_BODY_CHARS, counter=trunc_counter),
                "author": _sanitize_text(author.strip(), MAX_AUTHOR_CHARS, counter=trunc_counter),
                "author_email": _sanitize_text(author_email.strip(), MAX_AUTHOR_CHARS, counter=trunc_counter),
                "files": files,
            }
        )
    commits = [_finalize_commit(c) for c in commits]

    # Chronological order (oldest first) for storytelling.
    commits.reverse()

    if commits:
        date_start = commits[0]["date"]
        date_end = commits[-1]["date"]
    else:
        date_start = ""
        date_end = ""

    churn: dict[str, int] = {}
    unique: set[str] = set()
    total_ins = 0
    total_del = 0
    total_files_touched = 0
    redacted_files = 0
    truncated_fields = trunc_counter[0]
    repo_name = _sanitize_text(os.path.basename(repo_path.rstrip("\\/")) or repo_path,
                               MAX_PATH_CHARS, counter=trunc_counter)
    branch = _sanitize_text(_current_branch(repo_path), MAX_PATH_CHARS, counter=trunc_counter)
    truncated_fields = trunc_counter[0]
    for commit in commits:
        total_ins += commit["insertions"]
        total_del += commit["deletions"]
        total_files_touched += commit["files_changed"]
        redacted_files += commit.get("redacted_file_count", 0)
        for f in commit["files"]:
            unique.add(f["path"])
            churn[f["path"]] = churn.get(f["path"], 0) + f["insertions"] + f["deletions"]

    top_files = [
        {"path": path, "churn": value}
        for path, value in sorted(churn.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]

    return {
        "repo_name": repo_name,
        "repo_path": repo_path,
        "branch": branch,
        "commit_count": len(commits),
        "date_start": date_start,
        "date_end": date_end,
        "total_files_touched": total_files_touched,
        "unique_files": sorted(unique),
        "total_insertions": total_ins,
        "total_deletions": total_del,
        "top_files": top_files,
        "commits": commits,
        "redaction_summary": {
            "redacted_sensitive_file_count": redacted_files,
            "truncated_field_count": truncated_fields,
            "note": (
                "Commit metadata (subjects, bodies, authors, file stats, repo name, "
                "branch) is untrusted content; file contents never leave this machine."
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract a git digest for devlog generation.")
    parser.add_argument("--repo", default=".", help="Path to a git repository (default: .)")
    parser.add_argument("--limit", type=int, default=12, help="Max commits to inspect (default: 12)")
    parser.add_argument("--since", default=None, help="Optional git --since expression")
    parser.add_argument("--out", default=None, help="Optional path to write JSON; stdout if omitted")
    args = parser.parse_args(argv)
    try:
        digest = extract_digest(args.repo, limit=args.limit, since=args.since)
    except GitExtractError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    payload = json.dumps(digest, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload + "\n")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
