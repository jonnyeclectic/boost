# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Notes on a skill's listing text, for `boost lint --triggers`.

An agent decides whether to load a skill from its listing text alone: the
``description``, with ``when_to_use`` appended, cut at :data:`listing.CAP`
characters by Claude Code (see :mod:`listing`). A description that says what
a skill is but never when to use it often never fires. Of the 38,764 skill
descriptions in boost's catalogue, 9,499 (24.5%) have no when-clause that
the rules for :data:`NO_WHEN` below find. Four notes:

* :data:`NO_WHEN`: no when-clause anywhere. A non-empty ``when_to_use``
  is a when-clause whatever its wording. Otherwise the text's letters,
  each character counted once (:func:`_letters`), decide what reads it.
  :data:`WHEN` reads English in any text, and where Latin letters are at
  least as many as all the others it alone decides. :data:`CJK_WHEN` reads
  a few common Chinese, Japanese and Korean forms, only where CJK letters
  outnumber all the others. Text whose letters are mostly in another script
  that matches neither gets no note: the regexes cannot tell whether it has
  one. So Latin-script text in another language ("Úsalo cuando ...") is
  read as English and noted, and so is CJK prose whose letters are mostly
  English names, even where it has a CJK when-clause.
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
import unicodedata
from pathlib import Path

from . import frontmatter, listing

NO_WHEN = "no-when-clause"
WHEN_CUT = "when-clause-cut"
THIN = "thin-description"
PUSHY = "selection-pushing"
#: Fewer content words than this is a thin description.
MIN_CONTENT_WORDS = 8
#: A when-clause in English: "use when", "whenever", "use this to", "use
#: this skill for", "if the user", "triggers on". Whitespace is ``\s+``
#: because a folded YAML line keeps its line break.
WHEN = re.compile(r"\bwhen(?:ever)?\b"
                  r"|\buse(?:\s+(?:this|it)(?:\s+skill)?)?\s+(?:for|to|if)\b"
                  r"|\bif\s+the\s+user\b|\btrigger", re.IGNORECASE)
#: Hangul syllables that end in ㄹ, the ending a verb takes before 때.
_RIEUL = "".join(chr(c) for c in range(0xAC08, 0xD7A4, 28))
#: A when-clause in Chinese, Japanese or Korean. Chinese: 时使用 / 使用时 /
#: 的时候 ("use when", "when using", "when"), 时触发 / 触发此 ("triggers
#: when", "trigger this"), 触发词 / 触发关键词 / 触发条件 / 触发方式 /
#: 触发场景 / 触发： (what triggers it) and 使用此技能 ("use this skill").
#: Japanese: 場合に / 場合は / 場合、 / 場合。 / ときに / 時に ("when", "in
#: the case"). Korean: 때 after a verb's ㄹ ending ("when doing") and
#: 사용하세요 ("use it"). A bare noun does not match (触发器, "a trigger";
#: 場合, "case"; 이 때문에, "because of this"), but a noun built on a form
#: does (使用时段, "usage period"; 定时触发器, "timer trigger"; 同時に, "at
#: once"). :func:`_clause_start` reads it only where most letters are CJK,
#: text that is never noted as having no when-clause, so the most such a
#: noun can do is call a clause cut that is not there.
CJK_WHEN = re.compile(
    r"时使用|使用时|的时候|时\s*触发|触发此"
    r"|触发(?:词|关键词|条件|方式|场景|\s*[：:])|使用此技能"
    r"|場合[には、。]|ときに|時に"
    r"|[" + _RIEUL + r"]\s*때|사용하세요")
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


def _is_letter(ch: str) -> bool:
    return unicodedata.category(ch)[0] == "L"


def _letters(text: str) -> tuple[int, int, int]:
    """``text``'s letters as (Latin, CJK, other script). Each character
    counts once if Unicode calls it a letter, and not at all otherwise, so
    a combining mark or CJK punctuation such as ・ counts for nothing. NFKC
    only says which script a compatibility character is in: ﬁ and a
    fullwidth Ａ are one Latin letter each, ﷺ one Arabic letter, and a
    halfwidth ｶ one CJK one. A character whose fold holds no letter is
    placed by itself."""
    latin = cjk = other = 0
    for ch in filter(_is_letter, text):
        ch = next(filter(_is_letter, unicodedata.normalize("NFKC", ch)), ch)
        if _CJK.match(ch):
            cjk += 1
        elif unicodedata.name(ch, "").startswith("LATIN "):
            latin += 1
        else:
            other += 1
    return latin, cjk, other


def _unreadable(letters: tuple[int, int, int]) -> bool:
    """Whether most of these letters are in scripts other than Latin; a tie
    is read as Latin. :data:`WHEN` cannot say such text has no
    when-clause."""
    latin, cjk, other = letters
    return cjk + other > latin


def _clause_start(joined: str, desc: str, when_to_use: str,
                  letters: tuple[int, int, int]) -> int | None:
    """Where the first when-clause starts in ``joined``, or None.

    :data:`CJK_WHEN` counts only where CJK ``letters`` outnumber all the
    others; anywhere else :data:`WHEN` alone decides. ``when_to_use`` starts
    one past the description: :func:`listing.cost` joins the two with a
    space.
    """
    latin, cjk, other = letters
    patterns = [WHEN, CJK_WHEN] if cjk > latin + other else [WHEN]
    starts = [m.start() for m in (p.search(joined) for p in patterns) if m]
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
    letters = _letters(joined)
    start = _clause_start(joined, desc, when_to_use, letters)
    if start is None:
        if not _unreadable(letters):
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
