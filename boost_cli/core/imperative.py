# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Shared extractor for imperative ("normative") rules in skill Markdown.

Skill bodies encode rules as *Always / Never / Must (not) / Do not* lines, and
three commands need to find them: ``explain`` (info), ``simulate`` (intelligence)
and ``conflict`` (quality). Each used to carry its own near-identical regex; this
module is the single home for the canonical matcher, so there is one definition
to reason about and mutation-test.

``RULE_RE`` captures the modal (group 1) and the rest of the line (group 2) and
tolerates a leading list marker, which is what the conflict detector needs.
``imperative_rules`` is the higher-level helper the summarizers use: it returns
cleaned, de-duplicated rule strings, treating a numbered step as a ``follow: …``
rule. ``unwrapped_prose`` pairs each prose line with the hard-wrapped lines that
finish its sentence, so a rule is shown whole and not cut at the wrap.
"""
from __future__ import annotations

import re
from re import Match

# An "always / never / must (not) / do not / don't" line, optionally preceded by
# a list marker. Group 1 = the modal, group 2 = everything after it.
RULE_RE = re.compile(
    r"(?i)^\s*(?:[-*+>]|\d+[.)])?\s*"
    r"(never|always|must\s+not|must|do\s+not|don'?t)\b(.*)$")

# A bare leading list marker ("- ", "* ", "1. ", "2) "), for callers that strip
# it before matching.
LIST_RE = re.compile(r"^([-*+]|\d+[.)])\s+")

_NUMBERED_RE = re.compile(r"^\d+[.)]\s+")

# A fenced-code delimiter: up to three spaces of indent, then a run of three
# or more backticks or tildes (CommonMark).
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _scan(body: str) -> list[str | None]:
    """The lines of ``body``, with ``None`` where a fenced block stood.

    One ``None`` per block, so a sentence is never joined across code.
    """
    kept: list[str | None] = []
    fence = ""
    for line in body.splitlines():
        m = _FENCE_RE.match(line)
        if fence:
            if (m and m.group(1)[0] == fence[0]
                    and len(m.group(1)) >= len(fence) and not m.group(2).strip()):
                fence = ""
            continue
        if m:
            fence = m.group(1)
            kept.append(None)
            continue
        kept.append(line)
    return kept


def prose_lines(body: str) -> list[str]:
    """The lines of ``body`` outside fenced code blocks, fences excluded.

    A shell ``# comment`` in a ```` ```bash ```` block is not a heading, and a
    heredoc's ``1. …`` is not a step: read raw, both surfaced in ``explain``'s
    outline and as ``simulate``'s ``follow:`` rules. A block closes on a run
    of its own character at least as long as the one that opened it, with
    nothing after it; an unclosed block runs to the end of ``body``.
    """
    return [line for line in _scan(body) if line is not None]


# Marks that may close a sentence after its last punctuation: emphasis, code,
# quotes and brackets, as in ``**Never x.**`` or ``(see y).``.
_CLOSERS = r"[*_`'\")\]」』）]*"

# Where a continuation line finishes its sentence. ASCII punctuation needs a
# space after it, so ``SKILL.md`` is not an end; CJK punctuation does not. A
# period that closes ``e.g.`` or ``i.e.`` is not an end either.
_SENTENCE_END = re.compile(
    r"(?:(?<!\.\w)[.!?]" + _CLOSERS + r"(?=\s)|[。！？]" + _CLOSERS + ")")

# A line that needs nothing appended: it ends a sentence, or ends in a colon
# that introduces whatever follows.
_LINE_DONE = re.compile(
    r"(?:(?<!\.\w)[.!?:]|[。！？：])" + _CLOSERS + r"\s*$")

# A list item that is one bold span, ``1. **Plan the work**``: a title, and
# the line under it is its body, not the rest of its sentence.
_TITLE_RE = re.compile(
    r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(\*\*|__)(?:(?!\*\*|__).)+\1:?\s*$")

# A stripped line that opens a block of its own: blank, a table row, a
# blockquote, a heading or a list item. Or a line that is markup and no
# words: an HTML comment, a tag alone (``</Tool_Usage>``), a thematic break
# (``---``, ``* * *``), a setext heading's underline (``===``) or a comment
# closer (``-->``), a fence indented too deep for ``_FENCE_RE`` to open a
# block (four spaces, then ```json), or a stray backtick. Or an elision:
# ``…`` alone, or ``...`` alone or followed by whitespace. ``_SENTENCE_END`` cuts
# ``... (continues)`` to its ``...``, so that line never gave a word.
_BLOCK_RE = re.compile(
    r"$|[|>]|#{1,6}(?:\s|$)|(?:[-*+]|\d+[.)])\s|<!--|\.{3,}(?:\s|$)"
    r"|(?:</?[A-Za-z][\w:.-]*(?:\s[^<>]*)?/?>|([-*_])(?:\s*\1){2,}|=+|-+"
    r"|\W*-->|`{3,}[^`]*|`+|…+)$")


def _whole(line: str, lines: list[str | None], start: int) -> str:
    """``line`` with the lines from ``lines[start]`` that finish it appended.

    A line that already ends a sentence, or is a bold title, takes nothing,
    so a rule that read whole before reads the same. Otherwise the following
    lines are appended until one finishes the sentence, which is cut there,
    or until a fence, a blank line, a new block, a line of bare markup (a
    tag, a comment or its ``-->``, a ``---``, a run of backticks), an
    elision (``...``), or a line that is a rule of its own.
    """
    parts = [line.rstrip()]
    if _TITLE_RE.match(line):
        return parts[0]
    text = line
    for i in range(start, len(lines)):
        nxt = lines[i]
        if (_LINE_DONE.search(text) or nxt is None
                or _BLOCK_RE.match(nxt.strip()) or RULE_RE.match(nxt)):
            break
        text = nxt.strip()
        end = _SENTENCE_END.search(text)
        if end:
            text = text[:end.end()]
        parts.append(text)
    return " ".join(parts)


def unwrapped_prose(body: str) -> list[tuple[str, str]]:
    """Each line :func:`prose_lines` keeps, paired with its whole sentence.

    Skill Markdown is hard-wrapped, so a rule read one physical line at a
    time stops mid-sentence: ``Load the playbook from the trusted base
    revision, never from`` drops the ``pull request content`` that finishes
    it. Callers match on the line, which is anchored at its start as before,
    and show the second element. See :func:`_whole` for where it stops.
    """
    lines = _scan(body)
    return [(line, _whole(line, lines, i + 1))
            for i, line in enumerate(lines) if line is not None]


def match(line: str) -> Match | None:
    """Return the ``RULE_RE`` match for ``line`` (modal + rest), or ``None``."""
    return RULE_RE.match(line)


def norm_rule(text: str) -> str:
    """Strip Markdown emphasis and a trailing period; lowercase the leading modal.

    So ``**Always** run tests.`` and ``Always run tests`` normalize to the same
    ``always run tests`` — a stable, comparable rule string. The whole modal
    token is lowercased, not just its first character: skill prose commonly
    shouts a modal in caps (``NEVER mock without understanding dependencies``),
    and lowercasing only the leading ``N`` left the rest — ``nEVER`` — shouting
    back. Text after the modal is untouched, so an embedded acronym there
    (``Always use TDD``) keeps its case.
    """
    t = re.sub(r"[*_`]", "", text).strip().rstrip(".")
    if not t:
        return t
    m = RULE_RE.match(t)
    end = m.end(1) if m else 1
    return t[:end].lower() + t[end:]


def imperative_rules(body: str) -> list[str]:
    """Cleaned, de-duplicated imperative rules from a skill ``body``.

    A line that reads as a rule is normalized; a numbered step (``1. …``) with
    at least two words becomes ``follow: …``. The test is made on the line
    and the rule is its whole sentence (:func:`unwrapped_prose`). Fenced
    code is skipped. Order is preserved and exact duplicates are dropped.
    """
    rules: list[str] = []
    for raw, whole in unwrapped_prose(body):
        line = raw.strip()
        stripped = LIST_RE.sub("", line)
        numbered = bool(_NUMBERED_RE.match(line))
        text = LIST_RE.sub("", whole.strip())
        if RULE_RE.match(stripped):
            rule = norm_rule(text)
        elif numbered and len(stripped.split()) >= 2:
            rule = "follow: " + norm_rule(text)
        else:
            continue
        if rule and rule not in rules:
            rules.append(rule)
    return rules
