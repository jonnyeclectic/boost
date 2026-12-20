# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Notes on a skill's listing text, for `boost lint --triggers`.

An agent decides whether to load a skill from its listing text alone: the
``description``, with ``when_to_use`` appended, cut at :data:`listing.CAP`
characters by Claude Code (see :mod:`listing`). A description that says what
a skill is but never when to use it often never fires. Of the 38,764 skill
descriptions in boost's catalogue, 9,432 (24.3%) match none of :data:`WHEN`
as it stands. Four notes:

* :data:`NO_WHEN`: no when-clause anywhere. A non-empty ``when_to_use``
  is a when-clause whatever its wording. :data:`WHEN` reads English and a
  few common Chinese, Japanese and Korean forms, so text mostly in another
  script that matches none of them gets no note: the regex cannot tell
  whether it has one. Latin-script text in another language ("Úsalo
  cuando ...") is read as English, and is noted.
* :data:`WHEN_CUT`: the first when-clause starts at or past :data:`listing.CAP`
  in the joined text, so Claude Code never shows it.
* :data:`THIN`: the text only repeats the name, or has fewer than
  :data:`MIN_CONTENT_WORDS` words outside :data:`STOPWORDS`, with every
  :data:`CHARS_PER_WORD` Chinese, Japanese or Korean characters counting as
  one.
* :data:`PUSHY`: "always use this", "use this first", "for any task" and
  the like, which can make an agent pick the skill for requests it does not
  fit. Emphasis counts even when a when-clause follows it ("You MUST use
  this when ..."): Anthropic's "Prompting best practices" (platform.claude.com,
  build-with-claude/prompt-engineering) says Claude Opus 4.5 and 4.6 "might
  now overtrigger" on tools or skills prompted that way, and to write "Use
  this tool when..." instead. So the note says to drop the words, which is
  right for a scoped use too. "for any task" counts only where it ends its
  clause; "for any task involving PDFs" is scoped by what follows.

These are notes, not errors: a regex cannot tell a good description from a
bad one, so `boost lint` fails on them only under ``--strict``. A skill with
``disable-model-invocation: true`` gets none: its description never reaches
the listing (the same real-``true`` reading :func:`listing.cost` takes). A
missing description, or a SKILL.md that is absent, unreadable or never closes
its fence, gets none either: lint reports those itself.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import frontmatter, listing

NO_WHEN = "no-when-clause"
WHEN_CUT = "when-clause-cut"
THIN = "thin-description"
PUSHY = "selection-pushing"
#: Fewer content words than this is a thin description.
MIN_CONTENT_WORDS = 8
#: A when-clause: "use when", "whenever", "use this to", "use this skill
#: for", "if the user", "triggers on". Whitespace is ``\s+`` because a folded
#: YAML line keeps its line break. Then the common Chinese, Japanese and
#: Korean forms: 时使用 ("use when"), 使用此技能 ("use this skill"), 触发
#: ("trigger"), 場合 / ときに / 時に使用 ("when", "use when"), 할 때
#: ("when doing") and 사용하세요 ("use it").
WHEN = re.compile(r"\bwhen(?:ever)?\b"
                  r"|\buse(?:\s+(?:this|it)(?:\s+skill)?)?\s+(?:for|to|if)\b"
                  r"|\bif\s+the\s+user\b|\btrigger"
                  r"|时使用|使用此技能|触发|場合|ときに|時に使用|할\s*때|사용하세요",
                  re.IGNORECASE)
#: Phrasing that presses an agent to pick the skill. "must use it only
#: when", "sparingly" or "with care" narrows rather than presses. "for any
#: task" counts only at the end of its clause (punctuation, a spaced dash,
#: or the end), so whatever follows it ("involving PDFs", "to audit", "in a
#: sprint board") scopes it.
PUSHING = re.compile(
    r"\b(?:always|must)\s+use\s+(?:this|it)\b"
    r"(?!(?:\s+skill)?\s+(?:only|sparingly|carefully|with\s+care)\b)"
    r"|\buse\s+(?:this|it)(?:\s+skill)?\s+first\b"
    r"|\b(?:for|before|starting)\s+(?:any|every|all)\s+"
    r"(?:tasks?|requests?|responses?|conversations?)"
    r"(?=\s*(?:[.,;:!?)\u2014\u2013]|--|$)|\s+-\s)", re.IGNORECASE)
#: Words that say nothing about what a skill does.
STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "nor", "of", "to", "for", "in",
    "on", "at", "by", "with", "from", "into", "as", "is", "are", "was",
    "were", "be", "been", "it", "its", "this", "that", "these", "those",
    "you", "your", "we", "our", "they", "their", "i", "me", "my", "use",
    "uses", "used", "using", "when", "whenever", "if", "then", "than", "so",
    "do", "does", "can", "could", "will", "would", "should", "may", "might",
    "must", "not", "no", "any", "all", "every", "each", "some", "via",
})
#: A word: letters and digits, with ``'`` kept inside one ("user's").
_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*")
#: A CJK character: Han, Hiragana, Katakana or Hangul. Chinese and Japanese
#: put no space between words, so :data:`_WORD` read a whole clause of them
#: as one; these count by character instead.
_CJK = re.compile(r"[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u4dbf"
                  r"\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f]")
#: CJK characters that count as one content word. Where a tap ships one
#: skill's description in English and in Chinese or Japanese, the translation
#: spends a median 2.4 characters per English content word (261 Chinese and
#: 208 Japanese pairs in boost's 479-tap catalogue, most of them from one
#: tap; 1.9 and 2.4 on the 20-repo eval corpus), and Korean 2.3 Hangul (22
#: pairs). Rounding down errs toward not calling a description thin.
CHARS_PER_WORD = 2
#: A letter outside the Latin script (Basic Latin to Latin Extended-B, and
#: Latin Extended Additional, which holds Vietnamese).
_NON_LATIN = re.compile(r"[^\W\d_\u0000-\u024f\u1e00-\u1eff]")

_NO_WHEN_NOTE = 'no when-clause ("Use when ...") — an agent may never pick it'
_NAME_ONLY_NOTE = "description only repeats the name — say what it does"


def _text(value) -> str:
    """A frontmatter value as listing text; anything but a string is absent."""
    return value.strip() if isinstance(value, str) else ""


def _words(text: str) -> list[str]:
    """``text`` as lowercase words; ``-`` and ``_`` split them."""
    return _WORD.findall(text.lower())


def content_words(text: str) -> list[str]:
    """The words of ``text`` outside :data:`STOPWORDS`, lowercase, in order.
    CJK characters are left out: :func:`_thin_note` counts them apart."""
    return [w for w in _words(_CJK.sub(" ", text)) if w not in STOPWORDS]


def _unreadable(text: str) -> bool:
    """Whether most of ``text`` is in scripts other than Latin: its CJK
    characters, :data:`CHARS_PER_WORD` to a word, and its words holding a
    non-Latin letter outnumber the rest. :data:`WHEN` cannot say such text
    has no when-clause; a tie is read as Latin."""
    words = _words(_CJK.sub(" ", text))
    other = sum(1 for w in words if _NON_LATIN.search(w))
    return (len(_CJK.findall(text)) // CHARS_PER_WORD + other
            > len(words) - other)


def _clause_start(joined: str, desc: str, when_to_use: str) -> int | None:
    """Where the first when-clause starts in ``joined``, or None.

    ``when_to_use`` starts one past the description: :func:`listing.cost`
    joins the two with a space.
    """
    starts = []
    match = WHEN.search(joined)
    if match:
        starts.append(match.start())
    if when_to_use:
        starts.append(len(desc) + 1)
    return min(starts) if starts else None


def _thin_note(joined: str, name: str) -> str | None:
    if _words(joined) == _words(name):
        return _NAME_ONLY_NOTE
    count = len(content_words(joined))
    chars = len(_CJK.findall(joined))
    if count + chars // CHARS_PER_WORD >= MIN_CONTENT_WORDS:
        return None
    if chars:
        return ("description has %d content word%s and %d CJK character%s "
                "(%d count as a word), fewer than %d — say more about what "
                "it does" % (count, _s(count), chars, _s(chars),
                             CHARS_PER_WORD, MIN_CONTENT_WORDS))
    return ("description has %d content word%s, fewer than %d — say more "
            "about what it does" % (count, _s(count), MIN_CONTENT_WORDS))


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def notes(meta: dict, dirname: str) -> list[dict[str, str]]:
    """``[{"kind", "note"}]`` for one skill's parsed frontmatter, in the
    order no/cut when-clause, thin, pushing. ``dirname`` names the skill
    when ``meta`` has no ``name``, as Claude Code does."""
    desc = _text(meta.get("description"))
    if not desc or meta.get("disable-model-invocation") is True:
        return []
    when_to_use = _text(meta.get("when_to_use"))
    joined = " ".join(p for p in (desc, when_to_use) if p)
    out = []
    start = _clause_start(joined, desc, when_to_use)
    if start is None:
        if not _unreadable(joined):
            out.append({"kind": NO_WHEN, "note": _NO_WHEN_NOTE})
    elif start >= listing.CAP:
        out.append({"kind": WHEN_CUT, "note": (
            "when-clause starts at character %d, past the %d Claude Code "
            "shows — move it earlier"
            % (start + 1, listing.CAP))})
    thin = _thin_note(joined, _text(meta.get("name")) or dirname)
    if thin:
        out.append({"kind": THIN, "note": thin})
    pushing = PUSHING.search(joined)
    if pushing:
        out.append({"kind": PUSHY, "note": (
            '"%s" can make an agent pick it for requests it does not fit — '
            'drop those words and let a when-clause decide'
            % " ".join(pushing.group().split()))})
    return out


def check(skill_dir: Path) -> list[dict[str, str]]:
    """:func:`notes` for the skill in ``skill_dir``; ``[]`` when its SKILL.md
    is missing, unreadable or never closes its fence. A nameless skill is
    named from the absolute path, so `boost lint .` uses the real directory.
    """
    try:
        text = (Path(skill_dir) / "SKILL.md").read_text(encoding="utf-8",
                                                        errors="replace")
    except OSError:
        return []
    if frontmatter.unclosed(text):
        return []
    return notes(frontmatter.parse(text)[0],
                 os.path.basename(os.path.abspath(skill_dir)))
