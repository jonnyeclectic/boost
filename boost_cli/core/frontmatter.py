# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Minimal YAML-frontmatter parser for SKILL.md files (stdlib only).

Supports the subset actually used by skill files:
  ---
  name: brainstorming
  description: Structured ideation &
    divergent-thinking facilitation      # folded continuation lines
  version: 1.4.0
  tags: [ideation, thinking]             # flow lists
  requires:
    - other-skill                        # block lists
  ---
"""
from __future__ import annotations

import json
import re
from contextlib import suppress

BOM = "\ufeff"


def split(text: str) -> tuple[str, str]:
    """Return (frontmatter_block, body). Frontmatter block may be "".

    A leading UTF-8 byte-order mark is dropped first. Windows editors
    (Notepad among them) write one, and left in place it hides the opening
    ``---`` from the check below, so a file with a valid fence read as having
    no frontmatter at all: its description became ``\\ufeff---`` and its
    version 0.0.0. Stripping it here, rather than in each reader, keeps
    ``catalog`` and ``rag`` assembling the same body, so the content digest
    stays in parity (tests/unit/test_content_identity.py).
    """
    text = text.removeprefix(BOM)
    if not text.startswith("---"):
        return "", text
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return "", text
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:]).lstrip("\n")
    return "", text


# The one-line diagnosis for `unclosed()` below — shared so a caller can
# recognise and filter the note `util.score_skill` emits for the same fault
# rather than re-typing the string (and risking the two drifting apart).
UNCLOSED_NOTE = "frontmatter is not closed (no terminating ---)"


def unclosed(text: str) -> bool:
    """True if `text` opens a frontmatter fence but never closes it.

    `split()` falls back to "no frontmatter at all" for this case — the block
    comes back "" and every field it would have carried reads as absent. That
    misdiagnoses a real syntax error (a missing closing `---`/`...`) as three
    unrelated missing-field errors, so callers that want to tell the two apart
    check this first: a file that never opens a fence (doesn't start with
    `---`) is legitimately frontmatter-less, but one that opens and never
    closes is broken and should say so once, not by omission three times over.
    """
    text = text.removeprefix(BOM)
    if not text.startswith("---"):
        return False
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return False
    return not any(line.strip() in ("---", "...") for line in lines[1:])


#: What a double-quoted scalar must not hold raw beyond what JSON escapes:
#: DEL and the C1 controls (``\x85`` among them, which ends a line), the two
#: Unicode line separators, and a byte-order mark. JSON leaves all of them
#: as they are with ``ensure_ascii=False``.
_DUMP_UNPRINTABLE = re.compile("[\x7f-\x9f\u2028\u2029\ufeff]")

#: A character that cannot sit in a bare scalar: every control but tab,
#: and everything `_DUMP_UNPRINTABLE` names.
_BARE_UNSAFE = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\ufeff]")


def _dump_escape(s: str) -> str:
    """Escape `s` for a double-quoted scalar; `_dump_unescape` inverts this.

    JSON's escapes are YAML's, so a JSON string body is a valid double-quoted
    scalar once the characters JSON leaves raw are escaped too. Writing only
    ``\\``, ``"`` and newline was enough while the reader decoded only
    those; it decodes every escape now, and a description holding ``\r``
    (typed as an escape upstream) was written back raw, where it ends the
    line for every YAML reader and for ``str.splitlines``.
    """
    return _DUMP_UNPRINTABLE.sub(lambda m: "\\u%04x" % ord(m.group()),
                                 json.dumps(s, ensure_ascii=False)[1:-1])


#: YAML 1.2's double-quoted escapes (spec 5.7) that stand for one character.
_YAML_ESCAPES = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n",
    "v": "\v", "f": "\f", "r": "\r", "e": "\x1b", " ": " ", '"': '"',
    "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028",
    "P": "\u2029",
}

#: One escape: a backslash and the character it guards, or a hex code point.
#: A backslash before anything else is not an escape and stays as written.
_DUMP_ESCAPE = re.compile(
    r'\\(u([Dd][89ABab][0-9A-Fa-f]{2})\\u([Dd][C-Fc-f][0-9A-Fa-f]{2})'
    r'|x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|[0abt\tnvfre "/\\NLP_])')


def _unescape_one(m: re.Match) -> str:
    """One escape `_DUMP_ESCAPE` matched, as the character it stands for."""
    e = m.group(1)
    if m.group(2):
        # A UTF-16 surrogate pair, as `json.dumps` writes anything past
        # U+FFFF: YAML has `\\U` for that, but readers take the pair too.
        return chr(0x10000 + ((int(m.group(2), 16) - 0xD800) << 10)
                   + int(m.group(3), 16) - 0xDC00)
    if len(e) == 1:
        return _YAML_ESCAPES[e]
    cp = int(e[1:], 16)
    # A lone surrogate cannot be written out as UTF-8, and a code point past
    # U+10FFFF does not exist: either stays as the text the file holds.
    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
        return m.group(0)
    return chr(cp)


def _dump_unescape(s: str) -> str:
    """Read a double-quoted scalar's inside: every YAML 1.2 escape.

    The inverse of `_dump_escape`, which writes three of them. The others are
    what other tools write: PyYAML's long-line style is ``\\u2014`` and an
    escaped space after an escaped line break, and 214 real descriptions
    showed ``\\u`` escapes as text.

    A regex rather than a hand-stepped ``while i < n`` scan, because of what a
    mutant of the scan did: ``i += 1`` mutated to ``i = 1`` re-appends one
    character forever. Measured locally it grew 2.3 GB -> 5.0 GB in 6 s,
    against a wall-clock timeout of ~70 s for the 62 tests that reach it
    (mutmut bounds time, never memory) -- enough to exhaust a 16 GB runner,
    which matches how `mutation-shard (5)` died with "The runner has received a
    shutdown signal" on #1189. ``re.sub`` walks left to right, consuming each
    escape pair whole: the same reading, with no counter to mutate.
    """
    return _DUMP_ESCAPE.sub(_unescape_one, s)


def _unquote(q: str, inner: str) -> str:
    """A quoted scalar's text, given its quote and what sits between them.

    A single-quoted scalar has one escape, ``''`` for a quote: 366 real
    descriptions read "the user''s photos" before it was decoded.
    """
    return _dump_unescape(inner) if q == '"' else inner.replace("''", "'")


#: A quoted scalar that closes on its own line, with an optional comment
#: after the closing quote. Group 1 is what sits between the quotes.
_CLOSED = {
    "'": re.compile(r"'((?:[^']|'')*)'(?:\s+#.*)?", re.DOTALL),
    '"': re.compile(r'"((?:[^"\\]|\\.)*)"(?:\s+#.*)?', re.DOTALL),
}


#: A quoted mapping key: the quote closes and a colon follows it.
_QUOTED_KEY = re.compile(r"""(?:'(?:[^']|'')*'|"(?:[^"\\]|\\.)*")\s*:(?:\s|$)""")


def _closes(line: str, q: str) -> bool:
    """Whether a continuation ``line`` ends a scalar quoted with ``q``.

    Its last character must be the quote, and not one escaped: in single
    quotes the trailing run of quotes is odd (``''`` is a quote, not an end),
    and in double quotes the backslashes before it are even.
    """
    if not line.endswith(q):
        return False
    body = line[:-1]
    if q == "'":
        return (len(body) - len(body.rstrip("'"))) % 2 == 0
    return (len(body) - len(body.rstrip("\\"))) % 2 == 0


def _flow_join(parts: list[str], q: str) -> str | None:
    """A multi-line quoted scalar from its opening line and continuations.

    Lines join with one space, as YAML folds them; a blank line does too here,
    where YAML would keep a line break, because every reader of a description
    shows it on one line. In double quotes a line ending in an unescaped
    backslash is an escaped line break and joins with nothing. ``None`` when
    the scalar never closes, so the caller keeps the plain fold.

    One join at the end, as `_fold_join` does: building the string a line at a
    time re-copied it per line, and PyYAML's long-line style ends every line
    in a backslash. Only the parity of a line's own trailing backslashes is
    read: a run that spans the join keeps the later line's parity, because an
    escaped break removes one backslash from an odd run, leaving an even one.
    """
    pieces = [parts[0]]
    for line in parts[1:]:
        last = pieces[-1]
        if q == '"' and (len(last) - len(last.rstrip("\\"))) % 2:
            pieces[-1] = last[:-1]
        else:
            pieces.append(" ")
        pieces.append(line)
    text = "".join(pieces)
    if not _closes(text[1:], q):
        return None
    return _unquote(q, text[1:-1]).strip()


_BLOCK_SCALAR_TOKENS = frozenset({"|", "|-", "|+", ">", ">-", ">+"})


def _needs_quoting(s: str) -> bool:
    """True if dumping `s` bare would not read back as this same string.

    Mirrors every branch in `_scalar`/`parse_block` that treats an unquoted
    scalar specially: a flow list (``[...]``), a block-scalar opener, the
    true/false/null/``~`` keywords, a numeral `_scalar` would coerce
    losslessly, or a value already wrapped the way `_scalar` unwraps a
    quoted one. Only meant for values that are already Python `str` —
    `dump()` never calls this for a real int/float/bool, which already round
    trip correctly unquoted.
    """
    if s == "":
        return False
    if s != s.strip():
        return True
    if "\n" in s or ":" in s or "#" in s or _BARE_UNSAFE.search(s):
        return True
    if s in _BLOCK_SCALAR_TOKENS:
        return True
    if s.startswith("[") and s.endswith("]"):
        return True
    # A bare value cannot start with a quote: the reader takes it to open one.
    if s[0] in "'\"":
        return True
    low = s.lower()
    if low in ("true", "false", "null") or s == "~":
        return True
    with suppress(ValueError):
        int(s)
        return True
    with suppress(ValueError):
        float(s)
        return True
    return False


def _scalar(raw: str):
    s = raw.strip()
    if not s:
        return ""
    # Closed only by a quote that is not itself escaped: `'ends with ''` and
    # `"ends with \"` open a value that goes on to the next line. A comment
    # may follow the closing quote, as YAML allows.
    if s[0] in "'\"":
        closed = _CLOSED[s[0]].fullmatch(s)
        if closed:
            return _unquote(s[0], closed.group(1))
    # YAML 1.2 core schema only: true/false and null/~. The 1.1 aliases
    # (yes/no/on/off, none) are NOT coerced — they are ordinary English words
    # that legitimately appear as a skill's name or tag ("on", "none"), and
    # silently turning them into bool/None leaks the wrong type into search
    # and ranking meta.
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null" or s == "~":
        return None
    # Numbers are coerced ONLY when the coercion is lossless — that is, when
    # str() of the result gives back exactly what the author wrote. A number
    # whose text carries information the numeric type cannot hold stays a
    # string, because every consumer of frontmatter (`version`, tags, names)
    # reads these values back as text.
    #
    # This is not hypothetical. `version: 1.10` is ten patch releases past 1.1,
    # but float("1.10") is 1.1 and str(1.1) is "1.1" — so boost read a skill
    # published at 1.10 as 1.1, decided 1.1 < 1.9, and never offered the update.
    # `boost outdated` reported "everything up to date" while the tap was nine
    # releases ahead. Leading zeros (`007` -> 7) and exponents (`1e5` -> 100000.0)
    # corrupt the same way. Found by the parser fuzz harness (tests/fuzz/).
    with suppress(ValueError):
        n = int(s)
        if str(n) == s:
            return n
    with suppress(ValueError):
        f = float(s)
        if str(f) == s:
            return f
    return s


def _flow_list(s: str):
    inner = s.strip()[1:-1]
    if not inner.strip():
        return []
    return [_scalar(part) for part in _split_commas(inner)]


def _split_commas(s: str):
    parts, buf, quote = [], "", None
    for ch in s:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "'\"":
            buf += ch
            quote = ch
        elif ch == ",":
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf)
    return parts


def _value(v: str):
    """A `key: value` line's value: flow list, block-scalar opener or scalar.

    Returns ``_BLOCK`` for a ``|``/``>`` opener, whose content the caller
    collects (or skips) from the indented lines that follow.
    """
    v = v.strip()
    # strip trailing comments on unquoted scalars
    if v and not v.startswith(("'", '"', "[")) and " #" in v:
        v = v.split(" #", 1)[0].strip()
    if v.startswith("[") and v.endswith("]"):
        return _flow_list(v)
    if v in _BLOCK_SCALAR_TOKENS:
        return _BLOCK
    return _scalar(v)


_BLOCK = object()


def _fold_join(parts: list[str], strip: bool) -> str:
    """One folded scalar from its head and continuation lines.

    Called once per folded key, when the key closes. Rebuilding the string at
    every continuation line (``prev + " " + line``) made a 160,000-line
    description cost 12.8 s to tap and ~40 s per ``boost info``: quadratic in
    the file. ``.strip()`` only ever trims the edges, so stripping once here
    reads exactly as stripping after every line did; ``strip`` is False when
    every line folded through the one branch that never stripped, which keeps
    a quoted head's own edge spaces.
    """
    joined = " ".join(parts)
    return joined.strip() if strip else joined


def _is_item(line: str) -> bool:
    return line.startswith("- ") or line == "-"


def parse_block(block: str) -> dict:
    """Parse a frontmatter block into a dict. Best-effort, never raises.

    Top-level keys sit at the indent of the first key line (column 0 in any
    real file). A `k: v` line deeper than that is never a top-level field:
    reading it as one let `author: {name: Jane Doe}` rename the skill to
    jane-doe and `metadata: {version: "2.0"}` set its version. Under a key with
    no value of its own it is one entry of a nested map, kept as a dict under
    that key (`meta["author"] == {"name": "Jane Doe"}`): a scalar, a flow list
    or a block list per entry. Anything deeper than that one level, and an
    indented `k: v` under a key that already has a value, is skipped.
    """
    # Continuation lines per folded key, joined once by `_fold_join` when the
    # key closes. While a key folds, ``meta[key]`` holds a non-empty stand-in
    # (its first non-empty piece), so the truthiness checks below read the
    # folded state; ``settle`` writes the real value before anything else uses it.
    folds: dict[str | None, list[str]] = {}
    stripped: set[str | None] = set()   # keys folded by a branch that strips
    # A key whose quoted value did not close on its own line, by its quote;
    # `open_key` is the one whose lines are still inside that quote.
    quotes: dict[str | None, str] = {}
    open_key: str | None = None

    def fold(k: str | None, line: str, strip: bool = True) -> None:
        parts = folds.get(k)
        if parts is None:
            parts = folds[k] = [meta[k]]
        parts.append(line)
        if strip:
            stripped.add(k)
        if not meta[k]:
            meta[k] = line

    def settle(k: str | None) -> None:
        parts = folds.pop(k, None)
        q = quotes.pop(k, None)
        if parts is not None:
            joined = _flow_join(parts, q) if q else None
            meta[k] = joined if joined is not None else _fold_join(
                parts, k in stripped)
        stripped.discard(k)
    meta: dict = {}
    key = None
    in_block = False       # inside a | / > block scalar
    block_indent = 0       # indent of the key line that opened it
    top_indent: int | None = None
    nest: dict | None = None   # the nested map being filled, under `key`
    nest_indent = 0            # column of that map's own keys
    nest_key: str | None = None
    skipping = False       # inside an indented subtree that is not modelled
    for raw in block.splitlines():
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        # block-scalar content: every deeper-indented line folds in verbatim
        if in_block:
            if indent > block_indent:
                if isinstance(meta.get(key), str):
                    fold(key, line)
                continue
            in_block = False
        # Inside an open quote every deeper line is text, whatever it looks
        # like: `#42`, `- item` and `k: v` included.
        if (open_key is not None and top_indent is not None
                and indent > top_indent):
            fold(open_key, line, strip=False)
            if _closes(line, quotes[open_key]):
                open_key = None
            continue
        if line.startswith("#"):
            continue
        if top_indent is not None and indent > top_indent:
            if skipping:
                continue
            # A quoted value may start on the line after its key, as in
            # `description:` then `  "Solve competition math…`. A quoted
            # *key* (`"version": "2.0"`) opens a nested map entry instead.
            # Only the first line can: a key that has folded a line, or
            # opened a map, no longer holds "".
            if (meta.get(key) == "" and line[0] in "'\""
                    and not _QUOTED_KEY.match(line)):
                meta[key] = val = _scalar(line)
                if val == line:
                    quotes[key], open_key = line[0], key
                continue
            # A deeper line under a key holding a non-empty plain string is a
            # folded continuation even when it carries ": " — a multi-line
            # plain scalar cannot open a mapping in YAML. Skipping it here
            # truncated "Use this skill when\n  reviewing code: it checks…"
            # to its first line, and dropped every line after it.
            prev = meta.get(key)
            if not _is_item(line) and isinstance(prev, str) and prev:
                fold(key, line, strip=False)
                continue
            if nest is None and not _is_item(line) and ":" in line:
                if meta.get(key) not in ("", None):
                    skipping = True
                    continue
                nest = meta[key] = {}
                nest_indent, nest_key = indent, None
            if nest is not None:
                if indent == nest_indent and not _is_item(line) and ":" in line:
                    nk, _, nv = line.partition(":")
                    nest_key = nk.strip()
                    val = _value(nv)
                    if val is _BLOCK:   # nested block scalar: not modelled
                        nest[nest_key], nest_key = "", None
                    else:
                        nest[nest_key] = val
                elif (_is_item(line) and indent >= nest_indent
                      and nest_key is not None):
                    prev = nest.get(nest_key)
                    if not isinstance(prev, list):
                        prev = nest[nest_key] = [] if prev in ("", None) else [prev]
                    prev.append(_scalar(line[1:].strip()))
                continue
        else:
            nest, skipping, open_key = None, False, None
        # block-list item under the current key
        if _is_item(line):
            if key is None:
                continue
            settle(key)
            if not isinstance(meta.get(key), list):
                meta[key] = [] if meta.get(key) in ("", None) else [meta[key]]
            meta[key].append(_scalar(line[1:].strip()))
            continue
        # folded continuation of the previous plain scalar
        if indent > 0 and ":" not in line and key is not None:
            if isinstance(meta.get(key), str):
                fold(key, line)
            continue
        if ":" not in line:
            continue
        if top_indent is None:
            top_indent = indent
        k, _, v = line.partition(":")
        key = k.strip()
        folds.pop(key, None)   # a repeated key replaces its earlier value
        stripped.discard(key)
        quotes.pop(key, None)
        val = _value(v)
        if val is _BLOCK:
            meta[key] = ""  # block scalar: folded from the indented lines below
            in_block, block_indent = True, indent
        else:
            meta[key] = val
            # `_scalar` hands back a quoted value it could not close as
            # written: its lines continue below, inside the quote.
            head = v.strip()
            if val == head and head[:1] in ("'", '"'):
                quotes[key], open_key = head[0], key
    for pending in list(folds):
        settle(pending)
    # A quote that opened and took no line after it: read a malformed
    # one-liner as the old reader did, between its first and last quotes
    # (`'Say 'hi''` is "Say 'hi'", `"C:\"` is `C:\`).
    for qk, q in quotes.items():
        qv = meta.get(qk)
        if isinstance(qv, str) and len(qv) >= 2 and qv[-1] == q:
            meta[qk] = _unquote(q, qv[1:-1])
    return meta


def parse(text: str) -> tuple[dict, str]:
    """Parse a SKILL.md's text -> (frontmatter dict, markdown body)."""
    block, body = split(text)
    return (parse_block(block) if block else {}), body


def tags_of(meta) -> list[str]:
    """``tags:`` off third-party frontmatter as a list of strings.

    A list and a comma string (``tags: a, b`` or a lone ``tags: testing``) are
    both common in real repos; anything else reads as "no tags". Iterating the
    raw value instead split a scalar string into single characters, and a
    ``tags: {a: 1}`` must not raise. Case is kept; callers that facet fold it.
    """
    if not isinstance(meta, dict):
        return []
    raw = meta.get("tags")
    if isinstance(raw, (str, int, float)) and not isinstance(raw, bool):
        raw = str(raw).split(",")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(t).strip() for t in raw
            if isinstance(t, (str, int, float)) and not isinstance(t, bool)
            and str(t).strip()]


def _dump_item(v) -> str:
    """Render one scalar the way `dump()` would, quoting only when needed."""
    if isinstance(v, str) and _needs_quoting(v):
        return '"%s"' % _dump_escape(v)
    return str(v)


def dump(meta: dict) -> str:
    """Serialize a dict back to a frontmatter block (--- fenced).

    A string scalar is quoted (and ``\\``/``"``/``\\n`` escaped) whenever
    leaving it bare would change what `parse()` reads back — see
    `_needs_quoting`. A real int/float/bool/None never goes through that
    check: those already round-trip unquoted via `_scalar`'s own coercions.
    """
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, dict):
            # the one level of nested map `parse_block` models
            lines.append("%s:" % k)
            for nk, nv in v.items():
                _dump_field(lines, nk, nv, "  ")
        else:
            _dump_field(lines, k, v, "")
    lines.append("---")
    return "\n".join(lines)


def _dump_field(lines: list[str], k, v, pad: str) -> None:
    if isinstance(v, list):
        lines.append("%s%s:" % (pad, k))
        lines.extend("%s  - %s" % (pad, _dump_item(item)) for item in v)
    elif isinstance(v, bool):
        lines.append("%s%s: %s" % (pad, k, "true" if v else "false"))
    elif v is None:
        lines.append("%s%s:" % (pad, k))
    else:
        lines.append("%s%s: %s" % (pad, k, _dump_item(v)))


def splice_field(text: str, key: str, value) -> str:
    """Return `text` with top-level frontmatter key `key` set to `value`,
    changing that one line and no other byte.

    :func:`set_field` rebuilds the file around the block it edits: it drops a
    BOM, turns CRLF into LF, and puts a blank line after the closing fence.
    That is fine for `evolve`, which writes a revision anyway, and wrong for a
    copy whose only difference from its source is meant to be one field. Here
    each line keeps its own ending, and a key the block lacks goes in just
    before the closing fence with the ending the fence line uses. Returns
    `text` unchanged when it has no closed frontmatter block.
    """
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].removeprefix(BOM).strip() != "---":
        return text
    close = next((i for i in range(1, len(lines))
                  if lines[i].strip() in ("---", "...")), None)
    if close is None:       # unclosed: there is no block to edit
        return text
    formatted = "%s: %s" % (key, _dump_item(value))
    for i in range(1, close):
        body = lines[i].rstrip("\r\n")
        if (body[:1] not in (" ", "\t") and ":" in body
                and body.split(":", 1)[0].strip() == key):
            lines[i] = formatted + lines[i][len(body):]
            return "".join(lines)
    fence = lines[close]
    lines.insert(close, formatted + (fence[len(fence.rstrip("\r\n")):] or "\n"))
    return "".join(lines)


def set_field(text: str, key: str, value) -> str:
    """Return `text` with top-level frontmatter key `key` set to `value`,
    leaving every other line of the block byte-identical.

    A full parse -> dict -> `dump()` round trip rewrites every field through
    `dump()`'s own quoting rules, not just the one that changed — turning
    ``description: "Use before ..."`` into ``description: Use before ...``
    in a diff the caller never asked for. `evolve`'s heuristic revision only
    ever bumps ``version``, so it edits that one line in place instead.
    Falls back to returning `text` unchanged when it has no frontmatter
    block to splice into.
    """
    block, body = split(text)
    if not block:
        return text
    formatted = _dump_item(value)
    lines = block.splitlines()
    for i, raw in enumerate(lines):
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if indent == 0 and ":" in line and line.split(":", 1)[0].strip() == key:
            lines[i] = "%s: %s" % (key, formatted)
            break
    else:
        lines.append("%s: %s" % (key, formatted))
    return "---\n%s\n---\n\n%s" % ("\n".join(lines), body)


def with_block(text: str, fields: dict) -> str:
    """`text` with a frontmatter block of `fields` when its own is empty or absent.

    `set_field` leaves a text with no block unchanged, by contract, so
    `evolve`'s heuristic revision of a SKILL.md without frontmatter bumped
    nothing: it wrote an empty ``---``/``---`` fence over the body instead,
    reported "→ v0.0.0", and every later evolve found that empty fence and
    bumped nothing again. Seeding a block first gives `set_field` one to
    splice into. A text whose block holds anything comes back as it is, so
    a skill with frontmatter keeps every byte of it. An unclosed fence
    counts as no block, as `split` reads it: the new block goes above it and
    its lines stay in the body, as they were.
    """
    block, body = split(text)
    if block:
        return text
    return dump(fields) + "\n\n" + body
