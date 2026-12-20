# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the update gate's differential fuzz stays wired and reproducible.

The fuzz itself needs Bun and a Claude Code binary, so it is a script
(``tests/fuzz/diff_update_gate.py``, see ``tests/fuzz/README.md``). Here, in
the normal suite: its generator is deterministic in the seed and reaches the
characters it exists for, every committed seed (a host grant a review found)
gets a reason from the gate, and a slice of generated pairs runs through the
gate without raising.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "fuzz" / "diff_update_gate.py"


@pytest.fixture(scope="module")
def fuzz():
    spec = importlib.util.spec_from_file_location("diff_update_gate", _PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["diff_update_gate"] = module
    spec.loader.exec_module(module)
    return module


def test_the_generator_is_deterministic_in_its_seed(fuzz):
    first = list(fuzz.pairs(7, 300))
    assert first == list(fuzz.pairs(7, 300))
    assert first != list(fuzz.pairs(8, 300))
    assert len(first) == 300


def test_it_reaches_every_character_it_exists_for(fuzz):
    seen = set()
    for _n, _mode, old, new in fuzz.pairs(18, 3000):
        seen.update(old or "")
        seen.update(new or "")
    wanted = {c for c in fuzz.ODD + fuzz.PUNCT if len(c) == 1}
    assert wanted <= seen


def test_it_reaches_keys_bun_types_and_pairs_it_reads_as_one(fuzz):
    # An event or server name Bun types (`01` is the key "1") in about one
    # block in six, and a pair of them it collapses (`01` and `1`).
    texts = [t for _n, _m, old, new in fuzz.pairs(18, 3000)
             for t in (old, new) if t]
    for key in fuzz.TYPED:
        assert any("\n  %s:" % key in t or "{%s:" % key in t
                   or " %s: " % key in t for t in texts), key
    pairs = [(a, b) for a, b in fuzz.COLLIDE
             if any(("  %s:" % a) in t and ("  %s:" % b) in t for t in texts)]
    assert len(pairs) >= 3


def test_both_modes_and_a_missing_old_side_occur(fuzz):
    rows = list(fuzz.pairs(18, 3000))
    assert {mode for _n, mode, _o, _new in rows} == {"skill", "agent"}
    assert any(old is None for _n, _m, old, _new in rows)


#: What the host replay says each committed seed grants. Seed 12 pads the
#: fences with U+2028, which Claude Code's fence takes as JS ``\\s``: the
#: block it reads ends before the hook, so nothing is granted there. Seeds
#: 14 to 18 are round 3's review: two server names Bun reads as one
#: (mcpServers), the skill loader's guard lifted three ways (allowed, and
#: hooks for the last), and the agent loader's (agentLoads).
_HOST_GRANTS = [True] * 12 + [False, True] + [True] * 5


@pytest.mark.parametrize("i", range(len(_HOST_GRANTS)))
def test_each_committed_seed_asks_exactly_when_the_host_grants(fuzz, i):
    mode, old, new = fuzz.SEEDS[i]
    assert bool(fuzz.boost_reasons(mode, old, new)) is _HOST_GRANTS[i]


def test_the_seed_list_is_the_one_tested(fuzz):
    assert len(fuzz.SEEDS) == len(_HOST_GRANTS)


def test_a_slice_of_generated_pairs_runs_through_the_gate(fuzz):
    asked = sum(bool(fuzz.boost_reasons(mode, old, new))
                for _n, mode, old, new in fuzz.pairs(18, 2000))
    assert 0 < asked < 2000
