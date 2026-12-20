# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""What a skill can do — declared, detected, and gated by policy.

boost already blocks installs by name/tap/quality (:mod:`policy`). This is the
next question a governance-minded team asks: not *which* skill, but *what it is
allowed to make the agent do*. A skill is a bundle of instructions an agent
executes; least-privilege means the user's policy can refuse one that expects a
capability they don't grant — the network, a shell, the filesystem.

Two signals, deliberately kept separate:

* **declared** — a ``capabilities:`` frontmatter field the skill author writes.
  Trustworthy in the honest case and the basis for the default policy check:
  enforcing declared capabilities has no false positives, because the author
  said so.
* **detected** — a heuristic scan of the skill's text for capability *tells*
  (a ``curl`` command, a fenced ``bash`` block, an ``rm``). Useful for audit and
  for catching a skill that under-declares, but fuzzy — an example URL in prose
  reads as "network". Frontmatter Claude Code runs as a command (``hooks``,
  ``shell``) counts as a detected shell too. So detected capabilities gate an
  install only under an explicit opt-in (``policy
  enforce_detected_capabilities``), never by default.

What Claude Code runs was read off its 2.1.337 bundle, so the next person can
re-check it against a newer release: ``OLe`` collects a skill's commands,
matching ``VFr`` (the inline !`cmd`) on the text after ``rmt`` blanks plain
code spans, and ``KFr`` (a ```` ```! ```` block, not read here). ``efs``
cuts the frontmatter at the first ``---`` anywhere, and ``Bun.YAML.parse``
reads it. See :data:`_INLINE_COMMAND` and
:func:`detect_meta` for where boost reads more than that, and why.

The vocabulary is intentionally tiny and coarse. Three buckets a user actually
reasons about ("I don't want anything on this machine touching the network")
beat a sprawling taxonomy nobody configures.
"""
from __future__ import annotations

import re

from . import frontmatter, imperative

NETWORK = "network"
SHELL = "shell"
FILESYSTEM = "filesystem"
KNOWN: tuple[str, ...] = (NETWORK, SHELL, FILESYSTEM)

# Aliases an author might write for a bucket, folded to the canonical name.
_ALIASES = {
    "net": NETWORK, "http": NETWORK, "url": NETWORK, "web": NETWORK,
    "internet": NETWORK, "download": NETWORK,
    "sh": SHELL, "bash": SHELL, "command": SHELL, "commands": SHELL,
    "exec": SHELL, "subprocess": SHELL, "process": SHELL,
    "fs": FILESYSTEM, "file": FILESYSTEM, "files": FILESYSTEM,
    "disk": FILESYSTEM, "write": FILESYSTEM,
}

# Detection tells, per bucket. Specific enough that ordinary prose does not trip
# them, coarse enough to catch the obvious cases; case-insensitive.
_TELLS = {
    NETWORK: [
        r"https?://", r"\bcurl\b", r"\bwget\b", r"\bfetch\s*\(", r"\brequests\.",
        r"\burllib\b", r"\bwebhook\b", r"\bwss?://", r"\bhttpx\b",
    ],
    SHELL: [
        r"```(?:ba)?sh\b", r"```shell\b", r"```console\b", r"\bsubprocess\b",
        r"\bos\.system\b", r"\bshell\s*=\s*true\b", r"\|\s*(?:ba)?sh\b",
        r"\bsh\s+-c\b", r"\$\([^)]", r"\bpopen\b",
    ],
    FILESYSTEM: [
        r"\brm\s+-", r"\bmkdir\b", r"\bchmod\b", r"\bunlink\b",
        r"\bos\.remove\b", r"\bshutil\.(?:rmtree|copy|move)\b",
        r"\bwrite_text\b", r"\bopen\([^)]*['\"][wa]", r"\brmdir\b",
    ],
}
_COMPILED = {cap: [re.compile(p, re.IGNORECASE) for p in pats]
             for cap, pats in _TELLS.items()}

# Claude Code's inline command, !`cmd`: it runs when the skill loads and its
# output is spliced into the prompt. The `!` must start a token, at a line
# start or after whitespace, `(` or `:`, so the end of a word (`Done!`) or a
# `!` closing inline code (`$!`, `!!`, `^!`) is not one. Backtick pairing is
# deliberately not consulted: a stray backtick earlier on the line would
# pair with the command's own and hide it.
#
# Read off the Claude Code 2.1.337 bundle, where `OLe` collects the commands:
# it matches `VFr`, /(?<=^|\s)!`([^`]+)`/gm, over the whole text after `rmt`
# blanks the code spans that no `!` leads. So the command may run over several
# lines, and the `!` may follow anything JS's `\s` matches: Python's `\s` has
# all of that but U+FEFF, which is added here. `rmt` only ever removes a match,
# so skipping it reads more, never less. `(` and `:` are boost's own
# additions, and also only read more. `^` is the start of the text: every
# later line start follows a line break, which `\s` already matches. The
# command is a lookahead, so a match is the `!` alone: one read from inside
# a fence, which can run lines on to the next backtick, cannot swallow a
# command after the fence.
_INLINE_COMMAND = re.compile(r"(?:^|(?<=[\s\ufeff(:]))!(?=`[^`]+`)")

# A Markdown line and its ending. CommonMark ends a line only at \n, \r\n or
# \r. Python's splitlines also breaks at U+2028, \x85, \x1c and others, which
# would let a run of backticks after one of them open a fence that no
# Markdown reader sees.
_MD_LINE = re.compile(r"([^\r\n]*)(?:\r\n|\r|\n|\Z)")

# JS's `\s`, exactly: the two languages disagree on U+FEFF (JS only) and on
# \x1c-\x1f and \x85 (Python only), and Claude Code's regexes are JS.
_JS_SPACE = (r"[\t\n\v\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f"
             r"\u205f\u3000\ufeff]")

# Claude Code's frontmatter, as `efs` (2.1.337) cuts it after dropping a BOM:
# the opening `---`, then everything up to the first `---` anywhere, not only
# on a line of its own. Where boost's reader closes the block can differ.
_HOST_FRONTMATTER = re.compile(
    r"---%s*\n([\s\S]*?)---%s*\n?" % (_JS_SPACE, _JS_SPACE))


def declared(meta: dict) -> set[str]:
    """Canonical capabilities a skill's frontmatter declares.

    Accepts a list or a comma-separated string; folds known aliases; drops
    anything it does not recognize (surfaced separately by :func:`unknown`), so
    a typo can never silently grant or deny.
    """
    return {c for c in _normalize(_raw(meta)) if c in KNOWN}


def unknown(meta: dict) -> set[str]:
    """Declared capability names that are not in the known vocabulary."""
    return {c for c in _normalize(_raw(meta)) if c not in KNOWN}


def _raw(meta: dict):
    val = meta.get("capabilities")
    if val in (None, "", False):
        return []
    if isinstance(val, list):
        return [str(x) for x in val]
    return str(val).split(",")


def fold(item) -> str:
    """The bucket ``item`` names: an alias folded, anything else as written.

    Lower-cased and stripped, so ``" Bash "`` is ``shell``; a name outside
    the vocabulary comes back as itself, for the caller to judge against
    :data:`KNOWN`.
    """
    s = str(item).strip().lower()
    return _ALIASES.get(s, s)


def _normalize(items) -> set[str]:
    return {name for name in map(fold, items) if name}


def detect(text: str) -> set[str]:
    """Capabilities a heuristic scan finds evidence of in ``text``.

    Advisory: a match means "this looks like it uses X", not "it is allowed to".
    Used for audit/info and, only under the opt-in strict flag, for enforcement.
    ``text`` is the file as written, frontmatter and all.
    """
    return _detect(text, _host_split(text)[1])


def _detect(text: str, body: int) -> set[str]:
    """:func:`detect`, with fences read from offset ``body`` on."""
    found: set[str] = set()
    for cap, patterns in _COMPILED.items():
        if any(p.search(text) for p in patterns):
            found.add(cap)
    if _runs_inline_command(text, body):
        found.add(SHELL)
    return found


def _runs_inline_command(text: str, body: int) -> bool:
    """Whether ``text`` holds a Claude Code !`cmd` outside fenced code.

    A fenced block holds examples, so a command whose ``!`` sits inside one
    is not counted. The match runs over the whole text, as Claude Code's
    does, and is judged by where its ``!`` sits. Fences are read from
    offset ``body`` on (:func:`_fenced_spans`).
    """
    fenced = _fenced_spans(text, body)
    return any(not any(start <= at < end for start, end in fenced)
               for at in _inline_commands(text))


def _inline_commands(text: str):
    """The offset of each ``!`` in ``text`` that starts an inline command."""
    return (m.start() for m in _INLINE_COMMAND.finditer(text))


def _host_split(text: str) -> tuple[str, int]:
    """Claude Code's frontmatter block in ``text``, and where its body starts.

    ``("", 0)`` when it reads no frontmatter. A leading BOM is dropped first,
    as Claude Code's ``EC`` does.
    """
    m = _HOST_FRONTMATTER.match(text, 1 if text.startswith("\ufeff") else 0)
    return (m.group(1), m.end()) if m else ("", 0)


def _fenced_spans(text: str, body: int = 0) -> list[tuple[int, int]]:
    """The ``(start, end)`` offsets of each fenced block's inside.

    Fences are read from offset ``body`` on: a fence line in the frontmatter
    is YAML text, and read as Markdown it opened a fence that never closed.
    Only the lines between the fences count; the fence lines themselves
    are not code. A block closes on a run of its own character at least as
    long as the one that opened it, with nothing after it. An unclosed block
    runs to the end of the text. A backtick fence whose info string holds a
    backtick is not a fence (CommonMark), so ```` ``` `x` ```` opens nothing.
    """
    spans: list[tuple[int, int]] = []
    fence, start = "", 0
    for m in _MD_LINE.finditer(text, body):
        f = imperative.FENCE_RE.match(m.group(1))
        if not fence:
            if f and not (f.group(1)[0] == "`" and "`" in f.group(2)):
                fence, start = f.group(1), m.end()
        elif (f and f.group(1)[0] == fence[0]
              and len(f.group(1)) >= len(fence) and not f.group(2).strip()):
            spans.append((start, m.start()))
            fence = ""
    if fence:
        spans.append((start, len(text)))
    return spans


# The strings a frontmatter value can read as and still provably hold nothing:
# blank, `{}` or `[]`, each with an optional comment after a space. The
# reader keeps `hooks: {Stop: [...]}` and `hooks: [] # none` as their text.
_EMPTY_TEXT = re.compile(r"(?:\{\s*\}|\[\s*\])?(?:\s+#.*)?")

# An anchor or a tag written before a key: `&k hooks:` and `!!str hooks:` are
# both the key `hooks` to a YAML parser, and the reader keeps them as written.
_KEY_PROPERTIES = re.compile(r"^(?:[&!]\S*\s+)+")

# A key that starts like YAML the reader does not model: a flow mapping or
# list, an alias, an explicit `?` key, an anchor or tag with nothing after it.
# What it names cannot be read off it, so it might be `hooks`.
_OPAQUE_KEY_START = tuple("{[*?&!")

# Keys whose value can make Claude Code run a command. `<<` merges another
# mapping's keys in, so it can bring a `hooks` key with it.
_RUNS_KEYS = ("hooks", "shell", "<<")


def _key_name(key) -> str | None:
    """The name a YAML parser reads ``key`` as, or None if it can't be told.

    The reader keeps a key as written: quotes, escapes, anchors and tags
    included. A double-quoted key holding an escape (`"ho\\u006fks"`) is
    None rather than decoded, and so is an empty key or one in
    :data:`_OPAQUE_KEY_START`.
    """
    k = _KEY_PROPERTIES.sub("", str(key).strip())
    if len(k) >= 2 and k[0] == k[-1] and k[0] in "'\"":
        # Single quotes have no escapes but ``''``, which no name looked for
        # holds; double quotes have many, and decoding them is not worth it.
        inner = k[1:-1]
        return None if k[0] == '"' and "\\" in inner else inner
    return None if not k or k.startswith(_OPAQUE_KEY_START) else k


def _filled(value) -> bool:
    """Whether a frontmatter value might hold something, as the reader kept it.

    A non-empty mapping or list does. So does any string that is not blank,
    `{}` or `[]`: the reader folds YAML it does not model into a string, so
    `hooks: # events` with a mapping under it arrives as
    ``"# events Stop: [...]"``, and an anchor, a tag or an alias as text too.
    A bool, a number or None holds no command.
    """
    if isinstance(value, (dict, list)):
        return bool(value)
    if isinstance(value, str):
        return not _EMPTY_TEXT.fullmatch(value.strip())
    return False


def detect_meta(meta: dict) -> set[str]:
    """Capabilities a skill's frontmatter shows it will exercise.

    Claude Code runs a skill's ``hooks`` as commands on agent events while the
    skill is active, and ``shell`` names the shell its !`cmd` lines run in.
    Either means a shell runs with no fenced bash block anywhere in the text,
    which :func:`detect` cannot see.

    It fails closed, because ``meta`` comes from boost's own minimal reader
    and Claude Code parses the same block as full YAML (Bun.YAML.parse in
    2.1.337). A comment after ``hooks:``, an anchor, a tag, a quoted or
    escaped key, a flow mapping over several lines, a merge key and an alias
    all give Claude Code a real hooks mapping while the reader keeps text, or
    a key spelled another way. So a ``hooks``, ``shell`` or ``<<`` value
    counts unless it provably holds nothing (:func:`_filled`), whatever way
    the key is spelled (:func:`_key_name`), and so does a key that cannot be
    read at all. ``shell: true`` counts too; a bool ``hooks`` does not.
    """
    for key, value in meta.items():
        name = _key_name(key)
        if name == "shell" and value is True:
            return {SHELL}
        if (name is None or name in _RUNS_KEYS) and _filled(value):
            return {SHELL}
    return set()


def _flow_root(block: str) -> bool:
    """Whether a frontmatter ``block`` is one flow mapping holding something.

    With its ``{`` on a line of its own, the reader drops that line and folds
    a ``hooks`` key inside into another key's value, so :func:`detect_meta`
    never sees it. Such a block counts whatever it holds.
    """
    lines = [line for line in block.splitlines()
             if not line.lstrip().startswith("#")]
    head = _KEY_PROPERTIES.sub("", " ".join(lines).strip())
    return head.startswith("{") and not _EMPTY_TEXT.fullmatch(head)


def detected(meta: dict, text: str, *, raw: bool = True) -> set[str]:
    """What a skill shows evidence of, in its text or its frontmatter.

    ``meta`` is boost's reading of the frontmatter. ``text`` is the file as
    written, unless ``raw`` is False: then it is the body boost's reader
    left once it split the frontmatter off. Raw text is also cut where
    Claude Code cuts it (:func:`_host_split`), and the block it reads there
    is read too, since the two can end in different places: either counting
    is enough. A body is never cut again. One that opens with a ``---`` rule
    is Markdown, and cut as frontmatter it moved where fences start, hiding
    a command, and read a link definition as a key nobody can name.
    """
    if not raw:
        return _detect(text, 0) | detect_meta(meta)
    block, body = _host_split(text)
    found = _detect(text, body) | detect_meta(meta)
    found |= detect_meta(frontmatter.parse_block(block))
    if _flow_root(block):
        found.add(SHELL)
    return found


def effective(meta: dict, text: str) -> set[str]:
    """Everything a skill declares *or* shows evidence of — the audit view."""
    return declared(meta) | detected(meta, text)


def violations(declared_caps: set[str], detected_caps: set[str],
               denied: set[str], enforce_detected: bool) -> list[str]:
    """Policy violations for a skill's capabilities against a deny list.

    A declared capability on the deny list always violates. A merely *detected*
    one violates only when ``enforce_detected`` is set — the strict, false-
    positive-accepting mode — and is worded so the message says the tell was
    inferred, not authored.
    """
    out = ["declares the %r capability, denied by policy" % cap
           for cap in sorted(denied & declared_caps)]
    if enforce_detected:
        out += ["looks like it uses %r (detected), denied by policy" % cap
                for cap in sorted((denied & detected_caps) - declared_caps)]
    return out
