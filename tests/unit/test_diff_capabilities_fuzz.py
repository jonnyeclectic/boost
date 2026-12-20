# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the capabilities differential fuzz stays wired and reproducible.

The fuzz itself needs Bun and a Claude Code binary, so it is a script
(``tests/fuzz/diff_capabilities.py``, see ``tests/fuzz/README.md``). Here, in
the normal suite: its generator is deterministic in the seed and reaches the
shapes it exists for (the cut, the BOM, the separators, each command form),
and boost's real read paths run over a slice of it without raising. And a
recorded slice of what the fuzz found, with Claude Code's verdict on each,
keeps every class it closed closed without Bun.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent.parent / "fuzz"
_SLICE = Path(__file__).resolve().parent / "data" / "capabilities_host_slice.json"


@pytest.fixture(scope="module")
def fuzz():
    sys.path.insert(0, str(_HERE))
    try:
        spec = importlib.util.spec_from_file_location(
            "diff_capabilities", _HERE / "diff_capabilities.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["diff_capabilities"] = module
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_HERE))
    return module


def test_the_generator_is_deterministic_in_its_seed(fuzz):
    first = list(fuzz.texts(7, 300))
    assert first == list(fuzz.texts(7, 300))
    assert first != list(fuzz.texts(8, 300))
    assert len(first) == 300


@pytest.mark.parametrize("shape", [
    "---!`",                  # a command right after a closing ---
    "\n---\n\ufeff",          # a BOM opening the block
    "\r\n", "```!", "~~~\n", "\n...\n", "Done!`", "(!`", "`x` !`",
    *["---" + sep for sep in ("\u2028", "\u3000", "\ufeff")],
])
def test_it_reaches_each_shape_it_exists_for(fuzz, shape):
    texts = "\x00".join(t for _n, t in fuzz.texts(19, 3000))
    assert shape in texts


def test_it_reaches_every_line_break_python_alone_splits_on(fuzz):
    seen = set("".join(t for _n, t in fuzz.texts(19, 3000)))
    assert set(fuzz.SEPS) <= seen


def test_it_reaches_hooks_and_shell_keys(fuzz):
    texts = [t for _n, t in fuzz.texts(19, 3000)]
    assert sum("\nhooks:" in t for t in texts) > 300
    assert sum("\nshell:" in t for t in texts) > 200
    assert sum("\n\ufeffhooks" in t or "\n\ufeffshell" in t for t in texts) > 30


def test_the_seeds_come_first(fuzz):
    got = list(fuzz.cases(19, 2))
    assert [t for _i, t in got[:len(fuzz.SEEDS)]] == fuzz.SEEDS
    assert [i for i, _t in got[len(fuzz.SEEDS):]] == [0, 1]


def test_boost_reads_a_slice_through_its_real_paths(fuzz, sandbox):
    boost = fuzz.Boost(sandbox)
    seen = [boost.paths(t) for _n, t in fuzz.texts(19, 200)]
    assert all(set(p) == {"install", "skill_copy", "workflow_stash"} for p in seen)
    assert any(p["install"] for p in seen)
    assert not all(p["install"] for p in seen)


def test_boost_counts_shell_on_every_text_claude_code_ran(fuzz, sandbox):
    # Each row ran a command or loaded hooks or a shell in Claude Code, and
    # each was a miss on some boost path in round 3 or before it: install, a
    # skill's store copy, a workflow's quarantine stash.
    rows = json.loads(_SLICE.read_text(encoding="utf-8"))["rows"]
    assert len(rows) == 190
    assert all(r["hooks"] or r["shell"] or r["commands"] for r in rows)
    boost = fuzz.Boost(sandbox)
    missed = [(r["id"], path) for r in rows
              for path, refused in boost.paths(r["text"]).items()
              if not refused]
    assert missed == []
