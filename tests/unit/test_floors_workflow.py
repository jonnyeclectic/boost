# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the floors job runs its suite in parallel inside a 25-minute budget.

Two scheduled ``floors`` jobs (2026-11-02 and 2026-11-23) were cancelled at
"exceeded the maximum execution time of 15m0s". The suite took 134 s in
September and 624-811 s in November, and ran serially while ``ci.yml`` uses
``-n auto``. The timeout is what fixes the cancellations; ``-n auto`` is
runway. A trailing ``-q`` is wrong too: addopts already carries ``-q``, and
``-qq`` hides the "N passed" line.
"""

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

FLOORS = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "floors.yml"


def test_the_floors_suite_runs_parallel_inside_25_minutes():
    job = yaml.safe_load(FLOORS.read_text(encoding="utf-8"))["jobs"]["lowest"]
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

    install_line = next(ln for ln in run.splitlines() if "pip -q install -e ." in ln)
    assert "pytest-xdist" in install_line
