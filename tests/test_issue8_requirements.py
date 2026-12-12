"""Issue #8 regressions: pinned test dependency, stdlib-only runtime note."""

from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _requirements_text():
    with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as handle:
        return handle.read()


def test_pytest_exactly_pinned():
    text = _requirements_text()
    assert "pytest==9.1.1" in text
    assert not re.search(r"pytest\s*>=", text)
    assert not re.search(r"pytest\s*~=", text)


def test_stdlib_only_runtime_documented():
    text = _requirements_text().lower()
    assert "standard library" in text
    assert "zero" in text and "runtime" in text
    assert "test" in text


def test_no_unpinned_runtime_deps():
    lines = [
        ln.strip() for ln in _requirements_text().splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    assert lines == ["pytest==9.1.1"]
