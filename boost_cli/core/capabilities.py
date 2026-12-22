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
code spans, and ``KFr`` (a ```` ```! ```` block,
:func:`_runs_command_block`). Neither has any notion of a fenced code
block, so a command inside one runs, and boost counts it. ``efs`` cuts the
frontmatter at the first ``---`` anywhere (:func:`hostview.host_cut`), and
``Bun.YAML.parse`` reads it. See :data:`_INLINE_COMMAND` and
:func:`detect_meta` for where boost reads more than that, and why.

The vocabulary is intentionally tiny and coarse. Three buckets a user actually
reasons about ("I don't want anything on this machine touching the network")
beat a sprawling taxonomy nobody configures.
"""
from __future__ import annotations

import re

from . import frontmatter, hostview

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
        r"\bwrite_text\b", r"\brmdir\b",
    ],
}
_COMPILED = {cap: [re.compile(p, re.IGNORECASE) for p in pats]
             for cap, pats in _TELLS.items()}

# One more FILESYSTEM tell, a file opened to write: what the regex
# \bopen\([^)]*['"][wa] matches, case-insensitive. Run as that one regex it
# scanned to the next `)` from every `open(` and backtracked, which is
# quadratic in a run of them: 17 s on a 200 KB SKILL.md
# (:func:`_opens_for_writing` reads it in one pass).
_OPEN = re.compile(r"\bopen\(", re.IGNORECASE)
_WRITE_MODE = re.compile(r"['\"][wa]", re.IGNORECASE)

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
# later line start follows a line break, which `\s` already matches. A fence
# does not stop it, as it does not stop Claude Code.
_INLINE_COMMAND = re.compile(r"(?:^|(?<=[\s\ufeff(:]))!(?=`[^`]+`)")

# JS's `\s`, exactly: the two languages disagree on U+FEFF (JS only) and on
# \x1c-\x1f and \x85 (Python only), and Claude Code's regexes are JS.
_JS_SPACE = (r"[\t\n\v\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f"
             r"\u205f\u3000\ufeff]")

# The opener of Claude Code's command block with the JS whitespace its `\s*`
# skips after it, and what closes the block (:func:`_runs_command_block`).
_BLOCK_OPEN = re.compile("```!%s*" % _JS_SPACE)
_BLOCK_CLOSE = "```"

# Gemini CLI's shell injection, !{cmd} (`SHELL_INJECTION_TRIGGER`), which
# boost writes into a workflow's Gemini command (:mod:`workflows`). Read off
# Gemini CLI 0.61.0's bundle, chunk-55E6VPR2.js: `extractInjections` finds
# each "!{" with a plain indexOf, so with no token start and no notion of a
# fence, and closes it on the "}" that balances its "{", with no escape;
# `ShellProcessor` runs every one whose text JS's ``trim`` does not leave
# blank, at each invocation. See :func:`_runs_gemini_command`.
_GEMINI_TRIGGER = "!{"
_BRACE = re.compile("[{}]")
# A character JS's ``trim`` keeps: anything but what JS's `\s` matches.
_JS_NOT_SPACE = re.compile("[^" + _JS_SPACE[1:])

#: The item kind boost renders to a Gemini command, whose prompt Gemini
#: reads for :data:`_GEMINI_TRIGGER` (``catalog.KIND_WORKFLOW``).
WORKFLOW = "workflow"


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


def detect(text: str, *, kind: str = "skill") -> set[str]:
    """Capabilities a heuristic scan finds evidence of in ``text``.

    Advisory: a match means "this looks like it uses X", not "it is allowed to".
    Used for audit/info and, only under the opt-in strict flag, for enforcement.
    ``kind`` is the item's kind: a :data:`WORKFLOW` is also read for the
    command Gemini runs (:func:`_runs_gemini_command`), since boost writes
    it into a Gemini command, and a skill or a rule never reaches Gemini as
    one.
    """
    found: set[str] = set()
    for cap, patterns in _COMPILED.items():
        if any(p.search(text) for p in patterns):
            found.add(cap)
    if _opens_for_writing(text):
        found.add(FILESYSTEM)
    if _runs_commands(text) or (kind == WORKFLOW
                                and _runs_gemini_command(text)):
        found.add(SHELL)
    return found


def _opens_for_writing(text: str) -> bool:
    r"""Whether ``text`` holds what \bopen\([^)]*['"][wa] matches.

    That regex's match runs from an `open(` to before the next `)`, so only
    the first `open(` of each run between two `)` needs reading: any later
    one sees less of the same run. Each run is read once, which keeps this
    linear where the regex retried from every `open(` in it. Both searches
    run over ``text`` itself, by position, so `\b` still sees the character
    before an `open(` and case folds as it did.
    """
    at = 0
    while True:
        opened = _OPEN.search(text, at)
        if opened is None:
            return False
        close = text.find(")", opened.end())
        end = len(text) if close < 0 else close
        if _WRITE_MODE.search(text, opened.end(), end):
            return True
        if close < 0:
            return False
        at = close + 1


def _runs_gemini_command(text: str) -> bool:
    """Whether ``text`` holds a Gemini !{cmd} that runs a command.

    That is a "!{" whose "{" a "}" after it balances, with something
    between the two that JS's ``trim`` keeps (:data:`_GEMINI_TRIGGER`).
    Every brace is paired in one pass, the way Gemini's count pairs them,
    so a run of unclosed openers costs no more than its length.

    Gemini reads more narrowly in one way, and boost does not follow it:
    an unclosed "!{" makes it refuse the whole command, so it runs none of
    them. Gemini also reads only the body, where ``text`` is the whole
    file, and an unclosed "!{" in the frontmatter would then hide a command
    below it. Each "!{" is judged on its own, which only reads more.
    """
    if _GEMINI_TRIGGER not in text:
        return False
    opened: list[int] = []
    for brace in _BRACE.finditer(text):
        at = brace.start()
        if brace.group() == "{":
            opened.append(at)
        elif opened:
            start = opened.pop()
            if (text[start - 1:start] == "!"
                    and _JS_NOT_SPACE.search(text, start + 1, at)):
                return True
    return False


def _runs_commands(text: str) -> bool:
    """Whether ``text`` holds a command Claude Code runs when it loads it:
    an inline !`cmd` or a ```` ```! ```` block."""
    return bool(_INLINE_COMMAND.search(text)) or _runs_command_block(text)


def _runs_command_block(text: str) -> bool:
    r"""Whether ``text`` holds a Claude Code ```` ```! ```` block that runs.

    Claude Code 2.1.337 finds these with ``KFr``,
    /```!\s*\n?([\s\S]*?)\n?```/g, over the whole text, and runs a block
    whose text JS's ``trim`` does not leave blank. Read here as that regex
    reads it, left to right and never overlapping: past the opener's run of
    JS whitespace, the block holds everything up to the next ```` ``` ````,
    which closes it, so it runs when anything sits between the two. An
    unclosed block runs nothing. Not ported whole: in Python's ``re`` that
    regex is quadratic in a run of spaces with no closer.
    """
    opener = _BLOCK_OPEN.search(text)
    while opener:
        end = text.find(_BLOCK_CLOSE, opener.end())
        if end < 0:
            return False
        if end > opener.end():
            return True
        opener = _BLOCK_OPEN.search(text, end + len(_BLOCK_CLOSE))
    return False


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

# Where str.splitlines breaks a line and Bun's YAML does not: Bun breaks at
# \n and \r alone, so next to one of these a key moves for boost's reader
# only (out of a comment, into a block scalar, to another indent), and a
# value starts on a line of its own.
_PY_ONLY_BREAK = re.compile("[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")

# What a block must hold to hand YAML a `hooks` or `shell` key, however it
# is spelled: the name itself (plain, quoted, after an anchor or a tag, in a
# flow mapping, merged in from one), or a double-quoted key's escape.
_MAY_NAME_A_RUNS_KEY = re.compile(r"hooks|shell|<<|\\")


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


def detected(meta: dict, text: str, *, kind: str = "skill") -> set[str]:
    """What a skill shows evidence of, in its text or its frontmatter.

    ``meta`` is boost's reading of the frontmatter, and ``text`` the file
    as written: every caller passes the whole file, never a body boost
    split off, so it is cut once, where Claude Code cuts it
    (:func:`hostview.host_cut`). The two readers can end the block in
    different places, and either counting is enough: the block Claude Code
    reads is read too, and so is the body it keeps. That body can start
    mid-line, right after a ``---`` in a value, and a ``!`` opening it
    opens the text Claude Code scans for commands. With no cut there, the
    whole file is the body, which :func:`detect` already reads. ``kind``
    is the item's kind, as :func:`detect` takes it.
    """
    found = detect(text, kind=kind) | detect_meta(meta)
    cut = hostview.host_cut(text)
    if cut is None:
        return found
    block, body = cut
    if _runs_commands(body):
        found.add(SHELL)
    # Bun.YAML.parse skips one U+FEFF that opens the stream, so a block
    # opening with one still opens with its first key: `hooks`, not
    # "\ufeffhooks", which names nothing.
    block = block.removeprefix("\ufeff")
    found |= detect_meta(frontmatter.parse_block(block))
    if _flow_root(block) or _lines_apart(block):
        found.add(SHELL)
    return found


def _lines_apart(block: str) -> bool:
    """Whether boost's reader and Bun's split ``block`` into different lines
    and it might name a key that runs something.

    The reader breaks at every :data:`_PY_ONLY_BREAK` and Bun at none, so
    the two can read different keys at different depths, and no reading of
    the reader's own shows which ones Bun has. Such a block counts if it
    holds anything :data:`_MAY_NAME_A_RUNS_KEY` matches. None of the 52,023
    rows on the 471-tap eval corpus has one of these characters in its
    frontmatter.
    """
    return bool(_PY_ONLY_BREAK.search(block)
                and _MAY_NAME_A_RUNS_KEY.search(block))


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
