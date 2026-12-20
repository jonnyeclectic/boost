# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Frontmatter as Claude Code reads it, and the plain subset boost reads alike.

boost decides what an update grants from the frontmatter. Each time it split
or parsed that text its own way, the host found another reading: a line
boost ended at U+2028 or ``\\x85`` (``str.splitlines``) and YAML kept whole,
a deny list boost split on a tab, ``yes`` read as false, a parse error that
made the host re-quote every line. Patching those one by one left the next.
So this module does not chase the host's parser; it names a subset of YAML
whose reading is not in doubt, and refuses everything else.

* :func:`host_cut` cuts the block and the body where Claude Code (2.1.337,
  ``EC`` and ``efs``) does: a leading U+FEFF dropped, no block unless
  ``---`` appears past the opening one, then the bundle's own regex, JS
  ``\\s`` and all. :func:`host_block` is its block.
* :func:`plain_block` is true only for a block in the positively defined
  subset :func:`read_plain` reads, where Bun's YAML (the host's parser) and
  boost agree by construction:

  - lines end in ``\\n`` or ``\\r\\n`` and in nothing else, and the block
    holds no tab, no other control or format character (U+FEFF, the bidi
    marks), no whitespace but U+0020, nothing unassigned;
  - every top-level key sits at column 0, once, spelled plain or quoted
    (a double-quoted key holds no backslash);
  - no plain key, at any depth, that Bun would type: one that opens like a
    number, or a null or boolean spelling (:func:`_key`);
  - no anchor, alias, tag, merge key, explicit key, directive or document
    marker anywhere, and no flow collection spanning lines;
  - a double-quoted scalar holds no backslash; a value never holds ``: ``
    or ends in ``:``, and a comment needs a space before its ``#``;
  - the keys in ``exact`` (by default :data:`GRANTING`) are read exactly:
    one-line scalars and flow collections, block mappings and sequences,
    scalars typed the way Bun types them (a number-like scalar is a plain
    decimal integer or refused). Other keys may also fold over lines or
    hold a ``|``/``>`` block, read only far enough to know where they end.

  A block that is not plain may still be fine YAML. It is only one boost
  cannot vouch for, so a caller that must not be wrong fails closed on it.
* :func:`truthy`, :func:`tool_list`, :func:`tokens` and :func:`shell` are
  the host's value readers (``Msr``/``Ie``, ``Q``, ``Bf``, ``ibi``), ported.
"""
from __future__ import annotations

import re
import unicodedata
from typing import NoReturn

#: What JS ``\\s`` matches. Python's ``\\s`` adds ``\\x1c``-``\\x1f`` and
#: ``\\x85`` and leaves out U+FEFF.
JS_SPACE = ("\t\n\v\f\r \xa0       "
            "         　"
            "﻿")

_JS_CLASS = "[%s]" % re.escape(JS_SPACE)

#: Claude Code's fence (``wV``), with JS ``\\s`` spelled out. Only through
#: :func:`host_block`, which runs the bundle's guard first.
_HOST_FENCE = re.compile(r"---%s*\n([\s\S]*?)---%s*\n?" % (_JS_CLASS, _JS_CLASS))

#: The keys whose values decide what a skill, a command or an agent is
#: granted: Claude Code's (hooks, shell, the tool lists and deny lists,
#: model invocation, an agent's MCP servers, Gemini CLI's spelling of them)
#: and boost's own (``mcp`` and ``requires``, which name servers boost offers
#: to register).
GRANTING = frozenset({
    "hooks", "shell", "allowed-tools", "tools", "disallowed-tools",
    "disallowedTools", "disable-model-invocation", "mcpServers",
    "mcp_servers", "mcp", "requires",
})

#: Past this many lines or characters a block is not read at all. The host
#: itself gives up on frontmatter past 64 KiB on its untrusted path.
MAX_LINES = 2000
MAX_CHARS = 65536

#: How deep flow collections may nest before a block stops being plain.
_FLOW_DEPTH = 16

#: A key: plain (letters, digits, ``_``, then ``.`` and ``-`` too), or
#: quoted with nothing YAML would decode.
_KEY = re.compile(r"""(\w[\w.-]*|"[^"\\]*"|'(?:[^']|'')*'):(?: +(.*))?""")

#: A scalar Bun may read as a number: refused unless it is a plain decimal
#: integer that both sides print the same way.
_NUMBERISH = re.compile(r"[-+]?\.?[0-9]")
_INT = re.compile(r"-?(?:0|[1-9][0-9]{0,14})")
_SPECIAL = re.compile(r"[-+]?\.(?:inf|Inf|INF|nan|NaN|NAN)")

#: What may not open a plain scalar. ``-`` may, when a character other than
#: a space follows it.
_NOT_FIRST = frozenset("?:,[]{}#&*!|>'\"%@`")

#: A block scalar's header: ``|`` or ``>``, a chomping sign, a comment.
_BLOCK_HEADER = re.compile(r"[|>][+-]?(?: +#.*)? *")

#: What may follow a closing quote or bracket: spaces, then a comment.
_AFTER = re.compile(r"(?: +#.*)? *")


class _Unplain(Exception):
    """A line outside the plain subset; ``args[0]`` is that line."""


class _Marker:
    """What a value's own line says when the value is not on it."""


#: No value on the line: what follows it (or nothing) is the value.
_EMPTY = _Marker()

#: A ``|``/``>`` header: the lines below are the value.
_BLOCK = _Marker()


class _RunsOn:
    """A quoted scalar that does not close on its own line."""

    def __init__(self, quote: str):
        self.quote = quote


def host_cut(text: str) -> tuple[str, str] | None:
    """The block and the body as Claude Code cuts them (``Dd``); None for none.

    The body is what its loader keeps, and runs commands from: everything
    after the closing ``---`` and the JS blanks after that, so it can start
    mid-line, right after a ``---`` inside a value. With no block the loader
    keeps the whole file, as written. The guard comes first (``efs``): with
    no ``---`` past the opening one there is no block, and the regex alone
    would retry from every newline of a long opening run.
    """
    text = text.removeprefix("\ufeff")
    if text.find("---", 3) < 0:
        return None
    m = _HOST_FENCE.match(text)
    return (m.group(1), text[m.end():]) if m else None


def host_block(text: str) -> str | None:
    """The frontmatter block as Claude Code cuts it; None for none."""
    cut = host_cut(text)
    return cut[0] if cut else None


def _allowed(ch: str) -> bool:
    """True for a character the plain subset may hold anywhere."""
    if " " <= ch <= "~":
        return True
    return ch >= "\xa0" and unicodedata.category(ch)[0] in "LMNPS"


def _lines(block: str) -> list[str]:
    """``block``'s lines, or :class:`_Unplain` on any character outside it."""
    if len(block) > MAX_CHARS:
        raise _Unplain(_line_at(block, MAX_CHARS))
    lone = re.search(r"\r(?!\n)", block)
    if lone:
        raise _Unplain(_line_at(block, lone.start()))
    lines = block.replace("\r\n", "\n").split("\n")
    # A final newline ends the last line; it does not start another.
    if len(lines) - (lines[-1] == "") > MAX_LINES:
        raise _Unplain(lines[MAX_LINES])
    for ln in lines:
        if not all(_allowed(ch) for ch in ln):
            raise _Unplain(ln)
    return lines


def _line_at(block: str, at: int) -> str:
    """The line of ``block`` that holds index ``at``."""
    start = block.rfind("\n", 0, at) + 1
    end = block.find("\n", at)
    return block[start:end if end >= 0 else len(block)]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _blank(line: str) -> bool:
    return not line.strip(" ")


def _comment(line: str) -> bool:
    return line.lstrip(" ").startswith("#")


def _key(raw: str, line: str) -> str:
    """A key as YAML reads it, quotes decoded; ``<<`` in quotes is refused,
    and so is a plain key Bun would type (:func:`_text_key`)."""
    if raw[0] == '"':
        key = raw[1:-1]
    elif raw[0] == "'":
        key = raw[1:-1].replace("''", "'")
    else:
        return _text_key(raw, line)
    if "<<" in key:
        raise _Unplain(line)
    return key


def _text_key(text: str, line: str) -> str:
    """A plain key, refused unless Bun reads it as this very text.

    Bun types a plain key as it types a value (``01`` and ``+1`` are the
    key "1", ``True`` is "true", ``1e3`` is "1000", ``~`` is "null") and
    keeps the last of two that type alike, so two keys here could be one
    to the host. Read as a gated value, ``text`` must come back as text:
    anything that opens like a number is refused, even ``1password``,
    which Bun keeps.
    """
    if not isinstance(_typed(text, True, line), str):
        raise _Unplain(line)
    return text


def _typed(text: str, exact: bool, line: str):
    """A plain scalar's value, typed as Bun types it."""
    if text in ("~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if _NUMBERISH.match(text) or _SPECIAL.fullmatch(text):
        if _INT.fullmatch(text):
            return int(text)
        if exact:
            raise _Unplain(line)
    return text


def _plain_ok(text: str, line: str) -> None:
    """Refuse a plain scalar YAML would not read as one piece of text."""
    if not text or text[0] in _NOT_FIRST or (text[0] == "-" and text[1:2] in ("", " ")):
        raise _Unplain(line)
    if ": " in text or text.endswith(":") or " #" in text:
        raise _Unplain(line)


def _quoted(s: str, i: int, line: str) -> tuple[str, int] | None:
    """The quoted scalar opening at ``s[i]``, and the index after it.

    None when it does not close on this line.
    """
    q = s[i]
    j = i + 1
    while True:
        k = s.find(q, j)
        if k < 0:
            if q == '"' and "\\" in s[i:]:
                raise _Unplain(line)
            return None
        if q == s[k + 1:k + 2] == "'":
            j = k + 2
            continue
        inner = s[i + 1:k]
        if q == '"':
            if "\\" in inner:
                raise _Unplain(line)
            return inner, k + 1
        return inner.replace("''", "'"), k + 1


class _Flow:
    """One line's flow collection, read with nothing left over."""

    def __init__(self, s: str, exact: bool, line: str):
        self.s, self.exact, self.line = s, exact, line

    def fail(self) -> NoReturn:
        raise _Unplain(self.line)

    def skip(self, i: int) -> int:
        while i < len(self.s) and self.s[i] == " ":
            i += 1
        return i

    def node(self, i: int, depth: int):
        if depth > _FLOW_DEPTH or i >= len(self.s):
            self.fail()
        ch = self.s[i]
        if ch in "[{":
            return self.collection(i, depth)
        if ch in "'\"":
            got = _quoted(self.s, i, self.line)
            if got is None:
                self.fail()
            return got
        j = i
        while j < len(self.s) and self.s[j] not in ",[]{}":
            if self.s[j] == ":" and self.s[j + 1:j + 2] in ("", " ", ",", "]", "}"):
                self.fail()
            j += 1
        text = self.s[i:j].rstrip(" ")
        _plain_ok(text, self.line)
        return _typed(text, self.exact, self.line), j

    def collection(self, i: int, depth: int):
        close = "]" if self.s[i] == "[" else "}"
        out: list | dict = [] if close == "]" else {}
        i = self.skip(i + 1)
        if self.s[i:i + 1] == close:
            return out, i + 1
        while True:
            if isinstance(out, dict):
                if i >= len(self.s) or self.s[i] in "[{":
                    self.fail()
                if self.s[i] in "'\"":
                    got = _quoted(self.s, i, self.line)
                    if got is None:
                        self.fail()
                    key, i = got
                else:
                    j = self.s.find(":", i)
                    key = self.s[i:j].rstrip(" ")
                    if j < 0 or any(c in key for c in ",[]{}"):
                        self.fail()
                    _plain_ok(key, self.line)
                    key = _text_key(key, self.line)
                    i = j
                if self.s[i:i + 2] != ": " or key in out or "<<" in key:
                    self.fail()
                value, i = self.node(self.skip(i + 2), depth + 1)
                out[key] = value
            else:
                value, i = self.node(i, depth + 1)
                out.append(value)
            i = self.skip(i)
            if self.s[i:i + 1] == close:
                return out, i + 1
            if self.s[i:i + 1] != ",":
                self.fail()
            i = self.skip(i + 1)
            if self.s[i:i + 1] in ("", close):
                self.fail()


def _inline(v: str, exact: bool, line: str):
    """What a value on a key's (or an item's) own line reads as.

    :data:`_EMPTY` for none, :data:`_BLOCK` for a block scalar's header, a
    :class:`_RunsOn` for a quote that closes on a later line, else the value.
    """
    if not v or v.startswith("#"):
        return _EMPTY
    if v[0] in "'\"":
        got = _quoted(v, 0, line)
        if got is None:
            if exact:
                raise _Unplain(line)
            return _RunsOn(v[0])
        value, end = got
        if not _AFTER.fullmatch(v[end:]):
            raise _Unplain(line)
        return value
    if v[0] in "[{":
        value, end = _Flow(v, exact, line).node(0, 0)
        if not _AFTER.fullmatch(v[end:]):
            raise _Unplain(line)
        return value
    if v[0] in "|>":
        if exact or not _BLOCK_HEADER.fullmatch(v):
            raise _Unplain(line)
        return _BLOCK
    cut = v.find(" #")
    text = (v[:cut] if cut >= 0 else v).rstrip(" ")
    _plain_ok(text, line)
    return _typed(text, exact, line)


def _item(text: str) -> bool:
    return text == "-" or text.startswith("- ")


class _Nested:
    """A block mapping or sequence under a key, over its content rows."""

    def __init__(self, rows: list[tuple[int, str, str]], exact: bool):
        self.rows, self.exact = rows, exact

    def node(self, i: int, ind: int):
        text = self.rows[i][1]
        if _item(text):
            return self.seq(i, ind)
        return self.mapping(i, ind, None)

    def after_scalar(self, i: int, ind: int) -> None:
        if i < len(self.rows) and self.rows[i][0] > ind:
            raise _Unplain(self.rows[i][2])

    def seq(self, i: int, ind: int):
        out = []
        while i < len(self.rows) and self.rows[i][0] == ind and _item(self.rows[i][1]):
            text, line = self.rows[i][1], self.rows[i][2]
            rest = text[1:].lstrip(" ")
            col = ind + len(text) - len(rest)
            if not rest or rest.startswith("#"):
                i += 1
                if i < len(self.rows) and self.rows[i][0] > ind:
                    value, i = self.node(i, self.rows[i][0])
                else:
                    value = None
            elif _item(rest):
                raise _Unplain(line)
            elif _KEY.fullmatch(rest):
                value, i = self.mapping(i, col, rest)
            else:
                value = self.scalar(rest, line)
                i += 1
                self.after_scalar(i, ind)
            out.append(value)
        if i < len(self.rows) and self.rows[i][0] > ind:
            raise _Unplain(self.rows[i][2])
        return out, i

    def scalar(self, v: str, line: str):
        value = _inline(v, self.exact, line)
        if isinstance(value, (_Marker, _RunsOn)):
            raise _Unplain(line)
        return value

    def mapping(self, i: int, ind: int, first: str | None):
        out: dict = {}
        while i < len(self.rows):
            if first is not None:
                text, first = first, None
            elif self.rows[i][0] != ind:
                if self.rows[i][0] > ind:
                    raise _Unplain(self.rows[i][2])
                break
            else:
                text = self.rows[i][1]
            line = self.rows[i][2]
            m = _KEY.fullmatch(text)
            if m is None:
                raise _Unplain(line)
            key = _key(m.group(1), line)
            if key in out:
                raise _Unplain(line)
            i += 1
            value = _inline(m.group(2) or "", self.exact, line)
            if value is _EMPTY:
                if i < len(self.rows) and self.rows[i][0] > ind:
                    value, i = self.node(i, self.rows[i][0])
                elif i < len(self.rows) and self.rows[i][0] == ind and _item(self.rows[i][1]):
                    value, i = self.seq(i, ind)
                else:
                    value = None
            elif isinstance(value, (_Marker, _RunsOn)):
                raise _Unplain(line)
            else:
                self.after_scalar(i, ind)
            out[key] = value
        return out, i


def _rows(lines: list[str]) -> list[tuple[int, str, str]]:
    """``(indent, text, line)`` for the lines that are neither blank nor comment."""
    return [(_indent(ln), ln.strip(" "), ln) for ln in lines
            if not _blank(ln) and not _comment(ln)]


def _nested(region: list[str], exact: bool, line: str):
    """A key's value from the lines under it, all of them read."""
    rows = _rows(region)
    if not rows:
        return None
    value, i = _Nested(rows, exact).node(0, rows[0][0])
    if i < len(rows):
        raise _Unplain(rows[i][2])
    return value


def _folded(region: list[str]) -> None:
    """Check a plain scalar's continuation lines; their text is not kept."""
    ended = False
    for ln in region:
        if _blank(ln):
            continue
        if _comment(ln):
            ended = True
            continue
        text = ln.strip(" ")
        if ended or _indent(ln) == 0 or text[0] in _NOT_FIRST or _item(text):
            raise _Unplain(ln)
        if ": " in text or text.endswith(":") or " #" in text:
            raise _Unplain(ln)


def _literal(region: list[str], line: str) -> None:
    """Check a ``|``/``>`` block's lines: indented alike, then only comments."""
    n = None
    ended = False
    for ln in region:
        if _blank(ln):
            if n is None and ln:
                raise _Unplain(line)
            continue
        ind = _indent(ln)
        if n is None:
            if ind == 0:
                raise _Unplain(ln)
            n = ind
        if ended or ind < n:
            if not _comment(ln):
                raise _Unplain(ln)
            ended = True


def _runs_on(region: list[str], quote: str, line: str) -> None:
    """Check a quoted scalar that closes on a later, indented line."""
    for k, ln in enumerate(region):
        if _blank(ln):
            continue
        if _indent(ln) == 0:
            raise _Unplain(ln)
        text = ln.strip(" ")
        if quote == '"' and "\\" in text:
            raise _Unplain(ln)
        close = _close(text, quote)
        if close is not None:
            rest = _rows(region[k + 1:])
            if not _AFTER.fullmatch(text[close:]) or rest:
                raise _Unplain(rest[0][2] if rest else ln)
            return
    raise _Unplain(line)


def _close(text: str, q: str) -> int | None:
    """Where a quote that opened on an earlier line closes in ``text``."""
    j = 0
    while True:
        k = text.find(q, j)
        if k < 0:
            return None
        if q == text[k + 1:k + 2] == "'":
            j = k + 2
            continue
        return k + 1


def _top(lines: list[str], exact: frozenset[str]) -> dict:
    """The root mapping: every key at column 0, each read to its end."""
    meta: dict = {}
    i = 0
    while i < len(lines):
        ln = lines[i]
        if _blank(ln) or _comment(ln):
            i += 1
            continue
        m = _KEY.fullmatch(ln)
        if m is None:
            raise _Unplain(ln)
        key = _key(m.group(1), ln)
        if key in meta:
            raise _Unplain(ln)
        # The key's lines run to the next one at column 0, or past column-0
        # list items when its value opens with one (``key:`` then ``- x``).
        j, first = i + 1, None
        while j < len(lines):
            nxt = lines[j]
            if not (_blank(nxt) or _comment(nxt)):
                first = _indent(nxt) if first is None else first
                if _indent(nxt) == 0 and not (first == 0 and _item(nxt)):
                    break
            j += 1
        region = lines[i + 1:j]
        strict = key in exact
        value = _inline(m.group(2) or "", strict, ln)
        if value is _EMPTY:
            value = _nested(region, strict, ln)
        elif value is _BLOCK:
            _literal(region, ln)
            value = None
        elif isinstance(value, _RunsOn):
            _runs_on(region, value.quote, ln)
            value = None
        elif _rows(region):
            # Only a plain scalar folds onto the lines below it, and not
            # after a comment: that ends it.
            head = m.group(2) or ""
            if strict or head[0] in "'\"[{" or " #" in head:
                raise _Unplain(_rows(region)[0][2])
            _folded(region)
            value = None
        meta[key] = value
        i = j
    return meta


def _read(block: str, exact: frozenset[str]) -> tuple[dict | None, str | None]:
    try:
        return _top(_lines(block), exact), None
    except _Unplain as e:
        return None, e.args[0]


def read_plain(block: str, exact: frozenset[str] = GRANTING) -> dict | None:
    """``block``'s top-level mapping, or None when it is not plain.

    The keys in ``exact`` hold the values Bun's YAML gives them. The others
    hold a value only when it sits on the key's own line; a folded, quoted
    or ``|``/``>`` value that runs on is None here, since what it says is
    not what this module vouches for.
    """
    return _read(block, exact)[0]


def plain_block(block: str, exact: frozenset[str] = GRANTING) -> bool:
    """True when :func:`read_plain` reads ``block`` (see the module doc)."""
    return _read(block, exact)[1] is None


def unplain_line(block: str, exact: frozenset[str] = GRANTING) -> str | None:
    """The first line that takes ``block`` out of the plain subset, if any."""
    return _read(block, exact)[1]


def _js_string(value) -> str:
    """``String(value)`` as JS writes it, for the values YAML gives.

    A list is its items' strings joined with commas, a null item as
    nothing, so ``String(["powershell"])`` is ``powershell``.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, list):
        return ",".join("" if v is None else _js_string(v) for v in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _js_trim(s: str) -> str:
    return s.strip(JS_SPACE)


def truthy(value) -> bool:
    """``disable-model-invocation`` as Claude Code reads it (``Msr``).

    A boolean is itself; a string or a number is true when, lowered and
    trimmed, it is ``1``, ``true``, ``yes`` or ``on`` (``Ie``); anything else
    (a list, a mapping, null) is false.
    """
    if isinstance(value, bool):
        return value
    if not isinstance(value, (str, int, float)):
        return False
    return _js_trim(_js_string(value).lower()) in ("1", "true", "yes", "on")


def tokens(items: list[str]) -> list[str]:
    """Claude Code's tool tokenizer (``Bf``), one item at a time.

    Splits on U+0020 and ``,`` outside parentheses, where a ``(`` opens and
    the next ``)`` closes (a flag, not a depth), and JS-trims each piece. A
    tab or NBSP is not a separator: ``Read<TAB>Bash`` is one entry.
    """
    out: list[str] = []
    for item in items:
        if not item:
            continue
        cur, inside = "", False
        for ch in item:
            if ch == "(":
                inside, cur = True, cur + ch
            elif ch == ")":
                inside, cur = False, cur + ch
            elif ch in ", " and not inside:
                if _js_trim(cur):
                    out.append(_js_trim(cur))
                cur = ""
            elif cur or _js_trim(ch):
                cur += ch
        if _js_trim(cur):
            out.append(_js_trim(cur))
    return out


def tool_list(value) -> list[str] | None:
    """A tool list as Claude Code reads it (``Q``).

    None for null or absent; ``[]`` for any other falsy value or one that is
    neither a string nor a list; a list keeps its strings only. A list that
    names ``*`` is ``["*"]``.
    """
    if value is None:
        return None
    if not value:
        return []
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = [v for v in value if isinstance(v, str)]
    else:
        return []
    got = tokens(items)
    return ["*"] if "*" in got else got


def shell(value) -> str | None:
    """The ``shell`` setting as Claude Code reads it (``ibi``)."""
    if value is None:
        return None
    name = _js_trim(_js_string(value)).lower()
    return name if name in ("bash", "powershell") else None
