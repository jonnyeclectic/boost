# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Property test (Hypothesis) for `boost lint --triggers`: text whose
letters are mostly Latin is read as English, whatever else is in it.

Each description is English words with other things mixed in: CJK nouns
and CJK when-forms, Greek, Cyrillic and Arabic letters used as symbols,
Latin ligatures, fullwidth and mathematical Latin letters, and CJK
punctuation. The generator counts letters itself, one per character
``str.isalpha`` calls a letter and by the pool the character came from,
and adds plain English words until the Latin ones are at least as many as
the rest. On such text whether `triggerlint` gives the no-when-clause note
must be exactly what :data:`REFERENCE` says, with no CJK form, fold or
script share able to move it.

It lives under ``tests/functional`` with the other Hypothesis tests, out of
mutmut's ``tests/unit`` selection. Runs are derandomised and bounded.
"""
from __future__ import annotations

import re
from collections.abc import Callable

import pytest

pytest.importorskip("hypothesis")
from hypothesis import given, settings
from hypothesis import strategies as st

from boost_cli.core import listing, triggerlint

#: main's WHEN (e441fe744) as it was written, then round 1's "Use this
#: skill for/to/if". Spelled out rather than read from `triggerlint`, so a
#: change there cannot carry the reference along with it.
REFERENCE = re.compile(
    r"\bwhen(?:ever)?\b|\buse(?:\s+(?:this|it))?\s+(?:for|to|if)\b"
    r"|\bif\s+the\s+user\b|\btrigger"
    r"|\buse\s+(?:this|it)\s+skill\s+(?:for|to|if)\b", re.IGNORECASE)

#: English words and phrases, among them every word REFERENCE is built
#: from, its near misses, and words with "fi", "fl", "ff" in them.
WORDS = [
    "reviews", "pull", "requests", "exports", "reports", "billing",
    "dashboards", "quota", "config", "files", "workflow", "offline",
    "final", "flags", "staff", "notes", "database", "objects", "and", "the",
    "use", "Use", "USE", "this", "it", "skill", "for", "to", "if", "when",
    "When", "whenever", "trigger", "Triggers", "user", "somewhen",
    "usefulness", "those", "daily", "Use this skill for", "Use this skill to",
    "use it skill if", "Use this skill daily", "Use when", "if the user",
    "Use those for", "use skill for", "Use\n  this\n  skill\n  for",
]
#: CJK nouns, and CJK when-forms, alone or inside nouns and quotes.
CJK = [
    "使用时段", "使用频率", "定时触发器", "队列触发器", "实时使用量", "剩余配额",
    "場合によって", "場合", "触发器", "使用时间", "同時に", "时使用", "需要时使用",
    "使用此技能", "的时候", "触发词：", "触发：", "場合に", "場合は", "ときに", "時に",
    "할 때", "사용하세요", "保存する場合は確認してください", "設定を保存しました",
    "ｶﾞｲﾄﾞ",
]
#: Letters of other scripts used as symbols. ﷺ and ﷻ fold to whole
#: Arabic phrases; µ folds to the Greek μ, ℵ to the Hebrew א.
SYMBOLS = ["α", "β", "Ω", "μ", "Δ", "λ", "Й", "Ж", "Щ", "ع", "ﷺ", "ﷻ", "ﷲ",
           "µ", "ℵ"]
#: CJK punctuation: no letters.
PUNCTUATION = ["・", "・・・・・・・・", "。", "、", "「", "」", "゠", "〜", "（", "）"]
LIGATURES = {"fi": "ﬁ", "fl": "ﬂ", "ff": "ﬀ", "ffi": "ﬃ", "ffl": "ﬄ"}
SEPARATORS = [" ", ", ", ". ", "\n  ", " / ", " — "]


def _fullwidth(word: str) -> str:
    return "".join(chr(ord(c) + 0xfee0) if c.isascii() and c.isalpha()
                   else c for c in word)


def _math_bold(word: str) -> str:
    return "".join(chr(0x1d41a + ord(c) - 97) if "a" <= c <= "z" else
                   chr(0x1d400 + ord(c) - 65) if "A" <= c <= "Z" else c
                   for c in word)


def _ligatures(word: str) -> str:
    for plain in sorted(LIGATURES, key=len, reverse=True):
        word = word.replace(plain, LIGATURES[plain])
    return word


def _plain(word: str) -> str:
    return word


_SETTINGS: list[Callable[[str], str]] = [
    _plain, _fullwidth, _math_bold, _ligatures]
_latin = st.tuples(st.sampled_from(WORDS), st.sampled_from(_SETTINGS)).map(
    lambda p: (p[1](p[0]), True))
_other = st.one_of(st.sampled_from(CJK), st.sampled_from(SYMBOLS),
                   st.sampled_from(PUNCTUATION)).map(lambda t: (t, False))


def _latin_majority(drawn: tuple[list[tuple[str, bool]], list[str]]) -> str:
    """The drawn tokens, padded with English until their Latin letters are
    at least as many as the rest and at least one, each counted once by the
    pool it was drawn from; joined by the drawn separators in turn."""
    tokens, seps = drawn
    latin = sum(sum(map(str.isalpha, t)) for t, is_latin in tokens
                if is_latin)
    other = sum(sum(map(str.isalpha, t)) for t, is_latin in tokens
                if not is_latin)
    words = [t for t, _ in tokens]
    while latin < max(other, 1):
        words.append("notes")
        latin += 5
    return "".join(w + seps[i % len(seps)]
                   for i, w in enumerate(words)).strip()


LATIN_MAJORITY = st.tuples(
    st.lists(st.one_of(_latin, _other), min_size=1, max_size=24),
    st.lists(st.sampled_from(SEPARATORS), min_size=1, max_size=24),
).map(_latin_majority)


@settings(derandomize=True, max_examples=600, deadline=None)
@given(LATIN_MAJORITY)
def test_latin_majority_reads_as_english(desc):
    assert len(desc) < listing.CAP
    kinds = [n["kind"] for n in triggerlint.notes(
        {"name": "x", "description": desc}, "x")]
    assert (triggerlint.NO_WHEN in kinds) == (REFERENCE.search(desc) is None)
