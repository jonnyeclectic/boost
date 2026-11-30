# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the free-threaded canary runs its suite in parallel inside 25 minutes.

``compat.yml``'s ``canary (3.14t free-threaded)`` ran the suite serially under
a 15-minute limit. Its runs took 8.0-14.7 min from 2026-11-23 to 2026-11-29,
and on 2026-11-30 run 46341904303 was cancelled at "exceeded the maximum
execution time of 15m0s", which turned the whole compat run red and opened
#1405. ``floors`` hit the same ceiling for the same reason and got this fix in
a29d5939; ``tests/unit/test_floors_workflow.py`` pins that one. Each xdist
worker is its own free-threaded interpreter, so the leg still tests 3.14t.
"""

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

COMPAT = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "compat.yml"


def test_the_canary_suite_runs_parallel_inside_25_minutes():
    job = yaml.safe_load(COMPAT.read_text(encoding="utf-8"))["jobs"]["canary"]
    assert job["timeout-minutes"] >= 25

    runs = [
        s["run"] for s in job["steps"]
        if "pytest tests/unit tests/functional" in s.get("run", "")
    ]
    assert len(runs) == 1
    run = runs[0]

    pytest_line = next(
        ln for ln in run.splitlines() if "pytest tests/unit tests/functional" in ln
    )
    assert "-n auto" in pytest_line
    assert not re.search(r"(?<!\S)-q(?!\S)", pytest_line)

    install_line = next(ln for ln in run.splitlines() if "pip -q install pytest" in ln)
    assert "pytest-xdist" in install_line
