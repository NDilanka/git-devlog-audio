"""Deterministic fact gate for LLM-generated devlog scripts.

Runs BEFORE any paid TTS call. Checks structure, commit and file grounding,
spoken-text hygiene, length, and the exact prorated TTS list cost.
Standard library only.
"""

from __future__ import annotations

import copy
import re
from typing import Any

MIN_CHARS_DEFAULT = 250
MAX_CHARS_DEFAULT = 1150
MIN_CHAPTERS = 2
MAX_CHAPTERS = 6
TTS_MICRO_USD_PER_CHAR = 60  # $0.060 per 1,000 characters (list price 2026-11-28)

REQUIRED_SCRIPT_FIELDS = ["title", "hook", "chapters"]
REQUIRED_CHAPTER_FIELDS = ["id", "heading", "spoken_text", "commit_refs", "cited_files"]

HYGIENE_PATTERNS: list[tuple[str, str]] = [
    ("markdown_code_fence", r"```"),
    ("markdown_bold", r"\*\*"),
    ("markdown_heading", r"##"),
    ("raw_url", r"https?://|www\."),
    ("raw_full_hash", r"\b[0-9a-fA-F]{40}\b"),
    ("em_dash", "\u2014"),
    ("en_dash", "\u2013"),
]

HYPE_WORDS = ["game-changer", "revolutionary", "blazing fast", "unlock", "supercharge", "delve"]
HYPE_PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in HYPE_WORDS) + r")\b",
    flags=re.IGNORECASE,
)


def _check(checks: list[dict[str, Any]], name: str, passed: bool, detail: str) -> None:
    checks.append({"name": name, "passed": bool(passed), "detail": detail})


def _commit_index(git_digest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map every accepted reference form to the commit it names."""
    index: dict[str, dict[str, Any]] = {}
    for commit in git_digest.get("commits", []):
        short = commit.get("short_hash", "")
        full = commit.get("hash", "")
        if short:
            index[short.lower()] = commit
        if full:
            index[full.lower()] = commit
    return index


def match_commit_ref(ref: str, git_digest: dict[str, Any]) -> dict[str, Any] | None:
    """Return the commit a reference names, or None.

    Accepts the exact short_hash, the exact full hash, or a prefix of the full
    hash of at least 7 characters. Matching is case-insensitive.
    """
    if not isinstance(ref, str) or not ref:
        return None
    needle = ref.strip().lower()
    for commit in git_digest.get("commits", []):
        short = str(commit.get("short_hash", "")).lower()
        full = str(commit.get("hash", "")).lower()
        if needle == short or needle == full:
            return commit
        if len(needle) >= 7 and full.startswith(needle):
            return commit
    return None


def prorated_tts_cost(text: str) -> dict[str, Any]:
    """Exact prorated MiniMax TTS list cost: len(text) * 60 micro-USD."""
    chars = len(text)
    micro = chars * TTS_MICRO_USD_PER_CHAR
    return {
        "characters": chars,
        "estimated_tts_micro_usd": micro,
        "estimated_tts_usd": round(micro / 1_000_000, 6),
    }


def _derive_full_narration(script: dict[str, Any]) -> str:
    parts: list[str] = []
    hook = script.get("hook")
    if isinstance(hook, str) and hook.strip():
        parts.append(hook.strip())
    for chapter in script.get("chapters", []) or []:
        if isinstance(chapter, dict) and isinstance(chapter.get("spoken_text"), str):
            text = chapter["spoken_text"].strip()
            if text:
                parts.append(text)
    return "\n\n".join(parts)


def scan_spoken_hygiene(text: str) -> list[str]:
    """Return a list of hygiene violation labels found in spoken text."""
    problems: list[str] = []
    for label, pattern in HYGIENE_PATTERNS:
        if re.search(pattern, text):
            problems.append(label)
    for match in HYPE_PATTERN.finditer(text):
        problems.append(f"hype_word:{match.group(1).lower()}")
    return problems


def verify_script(
    script: Any,
    git_digest: dict[str, Any],
    min_chars: int = MIN_CHARS_DEFAULT,
    max_chars: int = MAX_CHARS_DEFAULT,
) -> dict[str, Any]:
    """Run every deterministic check and return a verification dict.

    Returned keys: passed, checks, errors, warnings, grounded_commit_count,
    grounded_file_count, total_repo_commits, covered_commits, coverage_ratio,
    narration_chars, estimated_tts_micro_usd, estimated_tts_usd, full_narration.
    """
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    total_commits = len(git_digest.get("commits", []))
    unique_files = set(git_digest.get("unique_files", []))
    result: dict[str, Any] = {
        "passed": False,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "grounded_commit_count": 0,
        "grounded_file_count": 0,
        "total_repo_commits": total_commits,
        "covered_commits": 0,
        "coverage_ratio": 0.0,
        "narration_chars": 0,
        "estimated_tts_micro_usd": 0,
        "estimated_tts_usd": 0.0,
        "full_narration": "",
    }

    if not isinstance(script, dict):
        errors.append("script must be a JSON object")
        _check(checks, "structure", False, "script is not an object")
        return result

    # 1. Required top-level fields.
    missing = [f for f in REQUIRED_SCRIPT_FIELDS if f not in script]
    bad_top = [f for f in ("title", "hook") if f in script and not (isinstance(script[f], str) and script[f].strip())]
    if missing or bad_top:
        detail = []
        if missing:
            detail.append("missing: " + ", ".join(missing))
        if bad_top:
            detail.append("empty or non-string: " + ", ".join(bad_top))
        errors.append("script fields invalid (" + "; ".join(detail) + ")")
        _check(checks, "required_fields", False, "; ".join(detail))
    else:
        _check(checks, "required_fields", True, "title, hook, chapters present")

    chapters = script.get("chapters")
    if not isinstance(chapters, list) or not (MIN_CHAPTERS <= len(chapters) <= MAX_CHAPTERS):
        count = len(chapters) if isinstance(chapters, list) else "non-list"
        errors.append(f"chapters must be a list of {MIN_CHAPTERS}..{MAX_CHAPTERS} items (got {count})")
        _check(checks, "chapter_count", False, f"got {count}")
        chapters = chapters if isinstance(chapters, list) else []
    else:
        _check(checks, "chapter_count", True, f"{len(chapters)} chapters")

    # 2. Chapter field validation and grounding.
    grounded_commits: set[str] = set()
    grounded_files: set[str] = set()
    seen_ids: set[str] = set()
    field_problems: list[str] = []
    hallucinated_hashes: list[str] = []
    hallucinated_files: list[str] = []
    hygiene_problems: list[str] = []
    spoken_parts: list[str] = []

    for position, chapter in enumerate(chapters, start=1):
        if not isinstance(chapter, dict):
            field_problems.append(f"chapter {position} is not an object")
            continue
        for field in REQUIRED_CHAPTER_FIELDS:
            if field not in chapter:
                field_problems.append(f"chapter {position} missing {field}")
        chapter_id = chapter.get("id")
        if isinstance(chapter_id, str):
            if chapter_id in seen_ids:
                field_problems.append(f"duplicate chapter id {chapter_id}")
            seen_ids.add(chapter_id)
        spoken = chapter.get("spoken_text")
        if not isinstance(spoken, str) or not spoken.strip():
            field_problems.append(f"chapter {position} spoken_text empty")
            spoken = ""
        spoken_parts.append(spoken)
        refs = chapter.get("commit_refs")
        if not isinstance(refs, list):
            field_problems.append(f"chapter {position} commit_refs must be a list")
            refs = []
        for ref in refs:
            commit = match_commit_ref(ref, git_digest)
            if commit is None:
                hallucinated_hashes.append(str(ref))
            else:
                grounded_commits.add(commit["hash"])
        cited = chapter.get("cited_files")
        if not isinstance(cited, list):
            field_problems.append(f"chapter {position} cited_files must be a list")
            cited = []
        for path in cited:
            if isinstance(path, str) and path in unique_files:
                grounded_files.add(path)
            else:
                hallucinated_files.append(str(path))
        for label in scan_spoken_hygiene(spoken):
            hygiene_problems.append(f"chapter {position}: {label}")

    if field_problems:
        errors.extend(field_problems)
        _check(checks, "chapter_fields", False, "; ".join(field_problems))
    else:
        _check(checks, "chapter_fields", True, "all chapter fields present and well-typed")

    if hallucinated_hashes:
        errors.append("hallucinated commit refs: " + ", ".join(hallucinated_hashes))
        _check(checks, "commit_grounding", False, "unknown refs: " + ", ".join(hallucinated_hashes))
    else:
        _check(checks, "commit_grounding", True, f"{len(grounded_commits)} distinct commits grounded")

    if hallucinated_files:
        errors.append("hallucinated cited files: " + ", ".join(hallucinated_files))
        _check(checks, "file_grounding", False, "unknown files: " + ", ".join(hallucinated_files))
    else:
        _check(checks, "file_grounding", True, f"{len(grounded_files)} distinct files grounded")

    # 3. Full narration and length.
    full_narration = script.get("full_narration")
    if not isinstance(full_narration, str) or not full_narration.strip():
        full_narration = _derive_full_narration(script)
        warnings.append("full_narration missing; derived from hook and chapter spoken_text")
    result["full_narration"] = full_narration
    narration_chars = len(full_narration)
    result["narration_chars"] = narration_chars

    if narration_chars < min_chars or narration_chars > max_chars:
        errors.append(f"narration length {narration_chars} outside [{min_chars}, {max_chars}]")
        _check(checks, "narration_length", False, f"{narration_chars} chars outside [{min_chars}, {max_chars}]")
    else:
        _check(checks, "narration_length", True, f"{narration_chars} chars within [{min_chars}, {max_chars}]")

    # 4. Spoken hygiene on hook, chapter spoken text, and full narration.
    hygiene_sources = [("hook", str(script.get("hook", "")))] + [("full_narration", full_narration)]
    for label, text in hygiene_sources:
        for problem in scan_spoken_hygiene(text):
            hygiene_problems.append(f"{label}: {problem}")
    hygiene_problems = list(dict.fromkeys(hygiene_problems))
    if hygiene_problems:
        errors.append("spoken hygiene violations: " + ", ".join(hygiene_problems))
        _check(checks, "spoken_hygiene", False, ", ".join(hygiene_problems))
    else:
        _check(checks, "spoken_hygiene", True, "no markdown, raw URLs, raw hashes, dashes, or hype words")

    # 5. Coverage (warning only).
    covered = len(grounded_commits)
    ratio = round(covered / total_commits, 4) if total_commits else 0.0
    result["covered_commits"] = covered
    result["coverage_ratio"] = ratio
    if total_commits and covered < total_commits:
        warnings.append(f"coverage {covered}/{total_commits} commits referenced")
    _check(checks, "coverage", True, f"{covered}/{total_commits} commits covered ({ratio})")

    # 6. Cost.
    cost = prorated_tts_cost(full_narration)
    result["estimated_tts_micro_usd"] = cost["estimated_tts_micro_usd"]
    result["estimated_tts_usd"] = cost["estimated_tts_usd"]
    _check(checks, "tts_cost", True, f"{cost['estimated_tts_micro_usd']} micro-USD for {narration_chars} chars")

    result["grounded_commit_count"] = len(grounded_commits)
    result["grounded_file_count"] = len(grounded_files)
    result["passed"] = not errors
    return result


def assign_chapter_timings(chapters: list[dict[str, Any]], total_duration_seconds: float) -> list[dict[str, Any]]:
    """Return copies of chapters with contiguous start_sec and end_sec.

    Boundaries are weighted by spoken character count, rounded to 2 decimals,
    start at 0.0, and end exactly at total_duration_seconds (rounded).
    """
    if total_duration_seconds is None or total_duration_seconds <= 0:
        raise ValueError("total_duration_seconds must be positive")
    total = round(float(total_duration_seconds), 2)
    output = [copy.deepcopy(ch) for ch in chapters]
    if not output:
        return output
    weights = [len(str(ch.get("spoken_text", ""))) for ch in output]
    total_weight = sum(weights)
    if total_weight <= 0:
        weights = [1] * len(output)
        total_weight = len(output)

    cumulative = 0
    previous_end = 0.0
    last = len(output) - 1
    for index, chapter in enumerate(output):
        cumulative += weights[index]
        if index == last:
            end = total
        else:
            end = round(total * cumulative / total_weight, 2)
        chapter["start_sec"] = round(previous_end, 2)
        chapter["end_sec"] = round(end, 2)
        previous_end = end
    return output
