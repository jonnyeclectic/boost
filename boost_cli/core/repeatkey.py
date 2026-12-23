# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The key `boost absorb` counts a repeated request by, in any script.

absorb turns a request typed three or more times into a standing rule, so
two sentences must share a key exactly when they are the same request. The
key used to keep only ``[a-z0-9]``. A Russian or Chinese sentence then had
no key at all — five identical requests read as "no recurring patterns" —
and a Cyrillic sentence keyed on its code tokens alone, so "используй git
push --force на main" (use it) and "никогда не используй ..." (never use
it) were one request seen three times.

Kept out of commands/intelligence.py so the mutation gate, which targets
boost_cli/core, covers it.
"""
from __future__ import annotations

import re
import unicodedata

# Scripts written without spaces between words: Thai and Lao, Myanmar,
# Khmer, the Japanese kana and iteration marks, and the CJK ideographs
# (unified, extension A, compatibility, halfwidth katakana, extensions B-G).
# A sentence in one is a single whitespace "word", so the word floor below
# would drop every one of them; each is counted at two characters a word.
_UNSPACED = re.compile(
    "[฀-໿က-႟ក-៿々-〇぀-ヿ"
    "㐀-䶿一-鿿豈-﫿ｦ-ﾟ"
    "\U00020000-\U0003134f]")

#: The fewest and most words a request may have, and its fewest characters.
#: Below the floor is "continue", "fix the tests"; above it is a paste.
MIN_WORDS, MAX_WORDS, MIN_CHARS = 4, 30, 15


def key(text: str) -> str:
    """``text`` lowercased, with all but letters, digits and marks as spaces.

    Letters, digits and combining marks are kept in every script, so
    Cyrillic, Greek, CJK and accented Latin count as the words they are; a
    mark is kept with its letter, since Devanagari's vowel signs are part of
    the word (``\\w`` would split ``हिन्दी`` into three). NFC first, so an
    ``é`` typed as one code point and as ``e`` plus an accent is one key.
    The apostrophe stays (``don't``). Everything else — punctuation, ``_``,
    symbols — becomes a space and runs of space become one, so for ASCII
    text this is exactly the ``[^a-z0-9\\s']`` key absorb always had.
    """
    # lower(), the case rule absorb always had, not casefold(): that would
    # also fold ``ß`` to ``ss`` and a final ``ς`` to ``σ``.
    folded = unicodedata.normalize("NFC", text.lower())
    kept = "".join(ch if ch == "'" or unicodedata.category(ch)[0] in "LNM"
                   else " " for ch in folded)
    return " ".join(kept.split())


def long_enough(k: str) -> bool:
    """Whether key ``k`` is the size of a request worth a standing rule.

    ``MIN_WORDS``..``MAX_WORDS`` words and at least ``MIN_CHARS`` characters,
    where a character of a script written without spaces counts as half a
    word and as two characters — what a word of Chinese or Japanese takes,
    about — so the floor asks the same of a request in either. Eight such
    characters clear it and seven do not; for a key with none of them this
    is the plain word and character count.
    """
    dense = len(_UNSPACED.findall(k))
    words = len(_UNSPACED.sub(" ", k).split()) + (dense + 1) // 2
    return MIN_WORDS <= words <= MAX_WORDS and len(k) + dense >= MIN_CHARS
