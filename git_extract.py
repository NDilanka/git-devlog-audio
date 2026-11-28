"""Extract structured commit and diff telemetry from a local git repository.

Uses only the Python standard library. Output is a plain dict (JSON-serialisable)
called the "git digest".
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

RECORD_SEP = "\x1e"
UNIT_SEP = "\x1f"

# Format: record separator, then unit-separated fields, then a newline before numstat.
LOG_FORMAT = "%x1e%H%x1f%h%x1f%aI%x1f%s%x1f%b%x1f"

SENSITIVE_PATTERNS = [".env", ".env.*", "*secret*", "*token*", "*.pem", "*.key"]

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


def _run_git(repo: str, args: list[str]) -> str:
    cmd = ["git", "-C", repo] + args
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitExtractError("git executable not found on PATH") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitExtractError(f"git {' '.join(args)} failed: {stderr}")
    return proc.stdout.decode("utf-8", errors="replace")


def is_sensitive_path(path: str) -> bool:
    """Return True when a file path looks like a secret or credential file."""
    name = os.path.basename(path).lower()
    full = path.lower()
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


def _resolve_rename(path: str) -> str:
    brace = re.match(r"^(.*)\{(.*) => (.*)\}(.*)$", path)
    if brace:
        prefix, _old, new, suffix = brace.groups()
        return (prefix + new + suffix).replace("//", "/")
    return path.split(" => ", 1)[1]


def parse_log_output(raw: str) -> list[dict[str, Any]]:
    """Parse the output of git log with LOG_FORMAT and --numstat.

    Returns commits in the order git printed them (newest first).
    """
    commits: list[dict[str, Any]] = []
    for record in raw.split(RECORD_SEP):
        if not record.strip():
            continue
        fields = record.split(UNIT_SEP)
        if len(fields) < 6:
            continue
        full_hash, short_hash, date, subject, body = fields[0], fields[1], fields[2], fields[3], fields[4]
        numstat_text = fields[5]
        files: list[dict[str, Any]] = []
        for line in numstat_text.splitlines():
            line = line.strip("\r")
            if not line.strip():
                continue
            parsed = _parse_numstat_line(line)
            if parsed is not None:
                files.append(parsed)
        commits.append(
            {
                "hash": full_hash.strip(),
                "short_hash": full_hash.strip()[:7],
                "date": date.strip(),
                "subject": subject.strip(),
                "body": body.strip(),
                "files": files,
            }
        )
    return commits


def _finalize_commit(commit: dict[str, Any]) -> dict[str, Any]:
    kept = [f for f in commit["files"] if not is_sensitive_path(f["path"])]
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
    """
    if limit < 1:
        raise GitExtractError("limit must be at least 1")
    repo_path = os.path.abspath(repo)
    _run_git(repo_path, ["rev-parse", "--is-inside-work-tree"])

    args = ["log", "-n", str(limit), "--numstat", f"--format={LOG_FORMAT}", "--no-color"]
    if since:
        args.append(f"--since={since}")
    raw = _run_git(repo_path, args)
    parsed = parse_log_output(raw)
    commits = [_finalize_commit(c) for c in parsed]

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
    for commit in commits:
        total_ins += commit["insertions"]
        total_del += commit["deletions"]
        total_files_touched += commit["files_changed"]
        for f in commit["files"]:
            unique.add(f["path"])
            churn[f["path"]] = churn.get(f["path"], 0) + f["insertions"] + f["deletions"]

    top_files = [
        {"path": path, "churn": value}
        for path, value in sorted(churn.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]

    return {
        "repo_name": os.path.basename(repo_path.rstrip("\\/")) or repo_path,
        "repo_path": repo_path,
        "branch": _current_branch(repo_path),
        "commit_count": len(commits),
        "date_start": date_start,
        "date_end": date_end,
        "total_files_touched": total_files_touched,
        "unique_files": sorted(unique),
        "total_insertions": total_ins,
        "total_deletions": total_del,
        "top_files": top_files,
        "commits": commits,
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
