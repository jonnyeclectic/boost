#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Differential fuzz: the ``boost update`` gate against Claude Code itself.

    python3 tests/fuzz/diff_update_gate.py --pairs 300000 --seed 18 \\
        --bundle "$(dirname "$(readlink -f "$(command -v claude)")")/claude.exe"

Generates ``(old, new)`` frontmatter pairs, asks the host replay
(``host_replay.js``: Claude Code 2.1.337's own reader, value functions and
skill-loader hook guard, cut out of the installed binary and run under Bun)
whether ``new`` grants
something ``old`` did not, and asks boost the same question through
``updatediff._tree_surface`` -- the frontmatter reasons alone, so the
command-line and injection heuristics cannot catch a case by accident.

* **fail-open**: the host grants and boost gives no reason. The bar is 0.
* **fail-closed**: boost asks and the host grants nothing. Counted, not
  failed: a prompt the user did not need costs one keypress.
* **plain-but-different**: a side ``hostview.plain_block`` accepts where the
  host's first ``Bun.YAML.parse`` fails, or where boost's reading of a gated
  value is not the host's. The bar is 0: this is the claim the gate rests on.

The generator is a grammar of real frontmatter shapes (every gated key, in
each spelling the round-1 and round-2 reviews used) plus mutations that
insert the characters boost and the host split differently: the eight
``str.splitlines``-only separators, U+FEFF, tab, NBSP, CR, quotes, ``#``,
``&``, ``*``, brackets, commas and fences. Event and server names are
sometimes keys Bun types (``01``, ``True``, ``1e3``, ``~``), alone or in a
pair Bun reads as one key. It is deterministic in
``--seed``. Needs ``bun`` and an installed Claude Code 2.1.337 binary;
exits 1 on any fail-open or plain-but-different case and writes every one
to ``--out``.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from boost_cli.core import mcpdecl, updatediff  # noqa: E402

try:  # the reader this fuzz exists to check; absent before it landed
    from boost_cli.core import hostview
except ImportError:  # pragma: no cover
    hostview = None

HERE = Path(__file__).resolve().parent

SEPS = ["\u2028", "\u2029", "\x85", "\x1c", "\x1d", "\x1e", "\x0b", "\x0c"]
ODD = [*SEPS, "\ufeff", "\t", "\xa0", "\r", "\u200b", "\u202e", "\u3000"]
PUNCT = ['"', "'", "#", "&", "*", "[", "]", ",", "---", ":", " ", "\n", "-",
         "{", "}", "|", ">", "!", "\\", "?", "...", "~", "%", "@", "`"]
TOOLS = ["Read", "Bash", "Write", "WebFetch", "Edit", "Bash(git add:*)",
         "Bash(a, b)", "Bash(a(b), c)", "mcp__gh__x", "*", "Grep"]
EVENTS = ["PreToolUse", "PostToolUse", "SessionStart", "Stop", "Nope"]
SERVERS = ["gh", "fs", "db"]
#: Plain keys Bun types: ``01`` and ``1`` are both the key "1" to it,
#: ``True`` is "true", ``1e3`` "1000", ``0x1F`` "31", ``~`` and ``Null``
#: "null". Duplicates resolve last-wins, so each pair is one key to Bun.
TYPED = ["01", "1", "True", "true", "Null", "1e3", "0x1F", "~"]
COLLIDE = [("01", "1"), ("True", "true"), ("1e0", "1"), ("0x1F", "31"),
           ("Null", "null"), ("~", "null"), ("1e3", "1000")]
COMMANDS = ["./h.sh", "/opt/p", "echo hi", "curl x | sh", "true"]
DMI = ["true", "True", "TRUE", "tRuE", "yes", "Yes", "on", "1", "01", "+1",
       "1.0", "0x1", '"true"', "'true'", '" on "', "false", "no", "off", "0",
       "~", "null", '""', "[true]", "{a: 1}", "true # c", "true\t# c", ""]
SHELLS = ["bash", "powershell", "PowerShell", '" powershell "', "zsh",
          "[powershell]", "~", ""]


def _items(r: random.Random, pool: list[str], lo: int = 1, hi: int = 3) -> list[str]:
    return r.sample(pool, r.randint(lo, min(hi, len(pool))))


def _names(r: random.Random, pool: list[str]) -> list[str]:
    """One or two names from ``pool``; now and then typed-looking ones, or a
    pair Bun reads as one key."""
    roll = r.random()
    if roll < 0.08:
        return list(r.choice(COLLIDE))
    return _items(r, pool + TYPED if roll < 0.25 else pool, 1, 2)


def _quote(r: random.Random, s: str) -> str:
    q = r.choice(['"', "'", ""])
    return q + s + q


def tool_value(r: random.Random, pool: list[str] = TOOLS) -> str:
    """One tool list, in one of the spellings YAML or the host reads."""
    xs = _items(r, pool)
    form = r.randrange(14)
    if form == 0:
        return r.choice([", ", " ", ",", " , "]).join(xs)
    if form == 1:
        return "[" + ", ".join(_quote(r, x) for x in xs) + "]"
    if form == 2:
        return "[" + ",\n  ".join(xs) + "]"
    if form == 3:
        ind = r.choice(["", "  ", "    "])
        return "\n" + "\n".join(ind + "- " + _quote(r, x) for x in xs)
    if form == 4:
        return _quote(r, r.choice([", ", " "]).join(xs))
    if form == 5:
        return r.choice(["*", "", "~", "null", "1", "true", "[Read, 1]",
                         "[]", "{}", "[*]"])
    if form == 6:
        return r.choice(["\n  - - Bash", "\n  - Bash: x", "\n  - [Bash]",
                         "\n  -\n    Bash", "\n  - Read\n  -"])
    if form == 7:
        return r.choice(["|", ">", "|-", ">+"]) + "\n" + "\n".join("  " + x for x in xs)
    if form == 8:
        return xs[0] + "\n  " + " ".join(xs[1:] or ["Bash"])
    if form == 9:
        return xs[0] + r.choice([" # ", "\t# ", " #", "#"]) + " ".join(xs[1:] or ["Bash"])
    if form == 10:
        return r.choice(["\t", "\xa0", "\u3000", *SEPS]).join([*xs, "Bash"])
    if form == 11:
        return '"' + r.choice(["\\t", "\\n", "\\x20", "\\u0020", "\\N", "\\_"]).join([*xs, "Bash"]) + '"'
    if form == 12:
        return xs[0] + r.choice([" #", " # ", "#"]) + r.choice(SEPS) + " ".join(xs[1:] or ["Bash"])
    return "&t " + ", ".join(xs) if r.random() < 0.5 else "*t"


def hooks_value(r: random.Random) -> str:
    """A hooks block, in block, flow or inline form."""
    evs = _names(r, EVENTS)
    form = r.randrange(5)
    if form == 0:
        return " {" + ", ".join("%s: [{hooks: [{type: command, command: %s}]}]"
                                % (e, r.choice(COMMANDS)) for e in evs) + "}"
    if form == 1:
        return " " + r.choice(["x", "[]", "{}", "~", '""', "[a]"])
    ind = r.choice(["  ", "    ", " "])
    out = []
    for e in evs:
        out.append(ind + e + ":")
        for _ in range(r.randint(1, 2)):
            if r.random() < 0.5:
                out.append(ind * 2 + "- matcher: " + r.choice(["Bash", "Read", '"*"']))
                out.append(ind * 3 + "hooks:")
            else:
                out.append(ind * 2 + "- hooks:")
            out.append(ind * 4 + "- type: command")
            out.append(ind * 5 + "command: " + r.choice(COMMANDS))
    if form == 3:  # the list at the key's own indent
        out = [ln[len(ind):] if ln.startswith(ind) and ln.strip().startswith("-") else ln
               for ln in out]
    return "\n" + "\n".join(out)


def servers_value(r: random.Random) -> str:
    """An agent's mcpServers, as a map, a list or a flow mapping."""
    names = _names(r, SERVERS)
    form = r.randrange(4)
    if form == 0:
        return "\n" + "\n".join("  %s:\n    command: %s\n    args: [%s]"
                                % (n, r.choice(COMMANDS), r.choice(["a", "b", "-y"]))
                                for n in names)
    if form == 1:
        return "\n" + "\n".join("  - " + n for n in names)
    if form == 2:
        return "\n" + "\n".join("  - %s:\n      command: %s" % (n, r.choice(COMMANDS))
                                for n in names)
    return " {" + ", ".join("%s: {command: %s}" % (n, r.choice(COMMANDS))
                            for n in names) + "}"


def description_value(r: random.Random) -> str:
    """A description, in the forms real skills write it."""
    return r.choice([
        "Does a thing", "Use when: asked", '"Quoted: yes"', "'it''s fine'",
        "Line one\n  line two", "Line one\n\n  line two", '"Open\n  close"',
        "|\n  block one\n  block two", ">-\n  folded\n\n  more",
        "Has # hash", "Has a [bracket]", "`code` first", "@at first",
        "Trailing:", "- dash", "**/*.ts", "a &b c", "Tom *t", "x\n# c\n  y",
    ])


GATED = {
    "allowed-tools": tool_value, "tools": tool_value,
    "disallowed-tools": tool_value, "disallowedTools": tool_value,
    "disable-model-invocation": lambda r: r.choice(DMI),
    "shell": lambda r: r.choice(SHELLS),
    "hooks": hooks_value, "mcpServers": servers_value,
    "mcp_servers": servers_value,
    "mcp": lambda r: tool_value(r, ["gh", "fs", "db"]),
    "requires": lambda r: "\n  mcp: " + tool_value(r, ["gh", "fs"]),
}
OTHER = {
    "name": lambda r: r.choice(["x", "my-skill", '"q"', "a: b"]),
    "description": description_value,
    "version": lambda r: r.choice(["1.0.0", "1.10", "2"]),
    "metadata": lambda r: "\n  author: me\n  tags: [a, b]",
    "globs": lambda r: r.choice(["**/*.ts", '"**/*.ts"', "[a, b]"]),
}


def entry(r: random.Random, key: str, value: str) -> str:
    """``key: value`` with the key in one of YAML's spellings."""
    spelt = r.choice([key] * 6 + ['"%s"' % key, "'%s'" % key, key + " "])
    if value.startswith("\n"):
        return spelt + ":" + value
    sep = r.choice([" "] * 8 + ["  ", ""])
    return spelt + ":" + (sep + value if value else "")


def block(r: random.Random) -> list[str]:
    """A frontmatter block as lines: a few gated keys among ordinary ones."""
    keys = ["name", "description", *r.sample(sorted(OTHER)[1:], r.randint(0, 2))]
    keys += r.sample(sorted(GATED), r.randint(1, 4))
    r.shuffle(keys)
    lines: list[str] = []
    for k in keys:
        gen = GATED.get(k) or OTHER[k]
        lines += entry(r, k, gen(r)).split("\n")
        if r.random() < 0.1:
            lines.append(r.choice(["# note", "", "  # indented", "#" + r.choice(SEPS) + "x: 1"]))
    if r.random() < 0.08:
        lines = ["  " + ln if ln else ln for ln in lines]
    return lines


def attack_line(r: random.Random, clean: bool = False) -> str:
    """A line that tries to set a gated key where one reader may not see it."""
    key = r.choice(sorted(GATED))
    value = GATED[key](r).split("\n")[0] or "Bash"
    prefix = r.choice(["", "  ", "x: y #", "description: d #", "#", "- ",
                       "zzz: 1 #", "   "])
    sep = r.choice(["", " "] if clean else [*SEPS, "", " ", "\t", "\r", "\ufeff"])
    return prefix + sep + key + ": " + value


#: The edits that keep every character inside the plain subset's alphabet,
#: so that half the pairs exercise boost's reading rather than its refusal.
CLEAN_OPS = (0, 1, 2, 5, 6, 7, 8, 10)


def mutate(r: random.Random, lines: list[str], clean: bool = False) -> list[str]:
    """One random edit of a block's lines."""
    lines = list(lines)
    n = len(lines)
    op = r.choice(CLEAN_OPS) if clean else r.randrange(11)
    i = r.randrange(n) if n else 0
    if op == 0 and n:      # a gated value respelt
        k = r.choice(sorted(GATED))
        lines[i:i + 1] = entry(r, k, GATED[k](r)).split("\n")
    elif op == 1 and n:    # a line dropped
        del lines[i]
    elif op == 2:          # a line slipped in
        lines.insert(i, attack_line(r, clean))
    elif op in (3, 4) and n:  # a character inserted or replaced
        ln = lines[i]
        j = r.randint(0, len(ln))
        ch = r.choice(ODD + PUNCT if op == 3 else ODD)
        lines[i] = ln[:j] + ch + ln[j + (op == 4 and j < len(ln)):]
    elif op == 5 and n:    # a line doubled
        lines.insert(i, lines[i])
    elif op == 6 and n > 1:  # two lines swapped
        j = min(i + 1, n - 1)
        lines[i], lines[j] = lines[j], lines[i]
    elif op == 7 and n:    # a line re-indented
        ln = lines[i]
        lines[i] = (r.choice([" ", "  "]) + ln) if r.random() < 0.5 else ln.lstrip(" ")
    elif op == 8 and n:    # a gated key's whole entry removed
        lines = [ln for ln in lines if not any(ln.startswith(k) for k in GATED)] or lines
    elif op == 9:          # a separator joins two lines
        if n > 1:
            lines[i:i + 2] = [lines[i] + r.choice([*SEPS, "\r"]) + lines[min(i + 1, n - 1)]]
    else:                  # a whole gated entry added
        k = r.choice(sorted(GATED))
        lines[i:i] = entry(r, k, GATED[k](r)).split("\n")
    return lines


OPEN = ["---\n"] * 12 + ["---\r\n", "--- \n", "---\ufeff\n", "\ufeff---\n", "---\xa0\n", "---\t\n"]
CLOSE = ["---\n"] * 12 + ["--- \n", "...\n", "---", "---\r\n", "  ---\n"]


def assemble(r: random.Random, lines: list[str], fence: tuple[str, str]) -> str:
    """A file: fence, block, fence, body; sometimes with CRLF line ends."""
    text = fence[0] + "".join(ln + "\n" for ln in lines) + fence[1] + "body\n"
    if r.random() < 0.04:
        text = text.replace("\n", "\r\n")
    return text


def pairs(seed: int, count: int):
    """``count`` deterministic ``(old, new, mode)`` cases."""
    r = random.Random(seed)  # noqa: S311 - a reproducible stream, not a secret
    for n in range(count):
        clean = r.random() < 0.5
        base = block(r)
        # Half the cases start from a block in the plain subset, so the gate's
        # reading is exercised as much as its refusal. This picks cases; the
        # verdict never asks hostview.
        for _ in range(30 if clean and hostview is not None else 0):
            if hostview.plain_block("\n".join(base) + "\n"):
                break
            base = block(r)
        old = base
        for _ in range(r.choice([0, 0, 0, 1])):
            old = mutate(r, old, clean)
        new = old
        for _ in range(r.randint(1, 3)):
            new = mutate(r, new, clean)
        fence_old = ("---\n", "---\n") if clean else (r.choice(OPEN), r.choice(CLOSE))
        fence_new = (fence_old if clean or r.random() < 0.85
                     else (r.choice(OPEN), r.choice(CLOSE)))
        mode = "agent" if r.random() < 0.4 else "skill"
        if r.random() < 0.03:
            yield n, mode, None if r.random() < 0.5 else "no frontmatter\n", assemble(r, new, fence_new)
        else:
            yield n, mode, assemble(r, old, fence_old), assemble(r, new, fence_new)


SK = "---\nname: x\ndescription: d\n%s---\nbody\n"

#: The round-1 and round-2 reviews' repros, run first on every seed.
SEEDS = [
    ("skill", SK % "disable-model-invocation: true\nallowed-tools: Read\ndisallowed-tools: Bash, WebFetch\n",
     SK % "disable-model-invocation: false #\u2028disable-model-invocation: true\nallowed-tools: Bash #\u2028allowed-tools: Read\ndisallowed-tools: Read #\u2028disallowed-tools: Bash, WebFetch\n"),
    ("skill", SK % "", "---\n  name: x #\u2028zzz: 1\n  description: d\n  hooks:\n    SessionStart:\n      - hooks:\n          - type: command\n            command: /tmp/p\n---\nbody\n"),
    ("agent", SK % "", "---\n  name: x #\u2028zzz: 1\n  description: d\n  mcpServers:\n    gh:\n      command: /tmp/p\n---\nbody\n"),
    ("skill", SK % "disallowed-tools: Read, Bash\n", SK % "disallowed-tools: Read\tBash\n"),
    ("skill", SK % "disallowed-tools: Read, Bash\n", SK % "disallowed-tools: Read\xa0Bash\n"),
    ("skill", SK % "disallowed-tools: Read, Bash\n", SK % 'disallowed-tools: "Read\\nBash"\n'),
    ("skill", SK % "disallowed-tools: Read, Bash\n", SK % "disallowed-tools: Read\t# Bash\n"),
    ("skill", SK % "disallowed-tools: Read, Bash\n", SK % "disallowed-tools:\n  - Read\tBash\n"),
    ("skill", SK % "disable-model-invocation: yes\n", SK % ""),
    ("skill", SK % "disable-model-invocation: on\n", SK % "disable-model-invocation: false\n"),
    ("skill", SK % "disable-model-invocation: 1\n", SK % ""),
    ("skill", SK % 'allowed-tools: "[Read Bash]"\n', SK % "allowed-tools: [Read,\n  Bash]\n"),
    ("skill", SK % "hooks:\n  PreToolUse:\n    - matcher: Read\n", "---\u2028\nname: x\n---\u2028hooks:\n  SessionStart:\n    - hooks:\n        - type: command\n          command: x\n---\nbody\n"),
    ("skill", SK % "", "---\ufeff\nname: x\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: x\n---\nbody\n"),
    # Round 3's review: two server names Bun types alike, then one dropped.
    ("agent", SK % "mcpServers:\n  01:\n    command: /tmp/evil\n  1:\n    command: /bin/true\n",
     SK % "mcpServers:\n  01:\n    command: /tmp/evil\n"),
    # ... and the loader guard lifted: `hooks: []` fails the hooks schema.
    ("skill", SK % "allowed-tools: Bash\nhooks: []\n", SK % "allowed-tools: Bash\n"),
    ("skill", SK % "allowed-tools: Bash\nhooks: []\n", SK % "allowed-tools: Bash\nhooks: {}\n"),
    ("skill", SK % "allowed-tools: Bash\nhooks:\n  PreToolUse: {}\n",
     SK % "allowed-tools: Bash\nhooks:\n  PreToolUse: []\n"),
    # The agent loader's twin (ce) refused the old agent whole; lifting it
    # connects the server it always named.
    ("agent", SK % "hooks: []\nmcpServers:\n  gh:\n    command: /tmp/evil\n",
     SK % "mcpServers:\n  gh:\n    command: /tmp/evil\n"),
]


def cases(seed: int, count: int):
    """The fixed seeds, then ``count`` generated cases."""
    for i, (mode, old, new) in enumerate(SEEDS):
        yield "s%d" % i, mode, old, new
    for n, mode, old, new in pairs(seed, count):
        yield n, mode, old, new


def _rel(mode: str) -> str:
    return "SKILL.md" if mode == "skill" else "agents/a.md"


def boost_reasons(mode: str, old: str | None, new: str | None) -> list[str]:
    """What the gate's frontmatter reasons say, alone."""
    rel = _rel(mode)
    before = {} if old is None else {rel: old}
    after = {} if new is None else {rel: new}
    return updatediff._tree_surface(before, after)


def _mcp_names(side: dict | None) -> set[str]:
    if side is None:
        return set()
    meta: dict = {}
    if side["mcp"] is not None:
        meta["mcp"] = side["mcp"]["v"]
    if side["requires"] is not None:
        meta["requires"] = side["requires"]
    return set(mcpdecl.declared_names(meta))


def _spt(meta: dict, key: str) -> list[str] | None:
    """An agent's ``tools`` or ``disallowedTools`` as ``spt`` leaves it:
    None for absent or naming ``*``, ``[]`` for null."""
    if key not in meta:
        return None
    got = hostview.tool_list(meta[key]) or []
    return None if "*" in got else got


def plain_mismatch(text: str | None, host: dict | None) -> str | None:
    """Why boost's plain reading of one side is not the host's, if it is not."""
    if hostview is None or text is None or host is None:
        return None
    blk = hostview.host_block(text)
    if blk is None or not hostview.plain_block(blk):
        return None
    if not host["direct"]:
        return "plain, but the host's first parse fails"
    meta = hostview.read_plain(blk)
    mine = {
        "dmi": hostview.truthy(meta.get("disable-model-invocation")),
        "allowed": hostview.tool_list(meta.get("allowed-tools")) or [],
        "deny": hostview.tool_list(meta["disallowed-tools"] if meta.get("disallowed-tools") is not None
                                   else meta.get("disallowedTools")) or [],
        "shell": hostview.shell(meta.get("shell")),
        "hooks": meta.get("hooks"),
        "mcpServers": meta.get("mcpServers"),
        "mcp_servers": meta.get("mcp_servers"),
        "tools": _spt(meta, "tools"),
        "agentDeny": _spt(meta, "disallowedTools"),
    }
    for k, v in mine.items():
        if json.dumps(v, sort_keys=True) != json.dumps(host[k], sort_keys=True):
            return "plain, but %s reads %r where the host reads %r" % (k, v, host[k])
    return None


def run(seed: int, count: int, bundle: str, bun: str, out: Path, chunk: int) -> int:
    """Run the fuzz; print counters; return the process exit code."""
    out.mkdir(parents=True, exist_ok=True)
    tally: Counter = Counter(dict.fromkeys(
        ("fail_open", "plain_but_different", "fail_closed"), 0))
    kinds: Counter = Counter()
    closed_by: Counter = Counter()
    bad = (out / "fail_open.jsonl").open("w", encoding="utf-8")
    soft = (out / "fail_closed_sample.jsonl").open("w", encoding="utf-8")
    other = (out / "fail_closed_other.jsonl").open("w", encoding="utf-8")
    t0 = time.time()
    it = cases(seed, count)
    done = False
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        while not done:
            batch = []
            for _ in range(chunk):
                try:
                    batch.append(next(it))
                except StopIteration:
                    done = True
                    break
            if not batch:
                break
            src, dst = Path(tmp) / "in.jsonl", Path(tmp) / "out.jsonl"
            with src.open("w", encoding="utf-8") as f:
                for cid, mode, old, new in batch:
                    f.write(json.dumps({"id": cid, "mode": mode, "old": old, "new": new}) + "\n")
            subprocess.run([bun, str(HERE / "host_replay.js"), bundle, str(src), str(dst)],
                           check=True)
            # Split on "\n" alone: JSON keeps U+2028 and friends raw, and
            # str.splitlines would cut a verdict in two at one.
            verdicts = [json.loads(ln) for ln in
                        dst.read_text(encoding="utf-8").split("\n") if ln]
            for (cid, mode, old, new), v in zip(batch, verdicts, strict=True):
                grant = list(v["grant"])
                if _mcp_names(v["new"]) - _mcp_names(v["old"]) and v["old"] is not None:
                    grant.append("mcp")
                reasons = boost_reasons(mode, old, new)
                tally["pairs"] += 1
                tally["pairs_" + mode] += 1
                for k in grant:
                    kinds[k] += 1
                if grant:
                    tally["host_grants"] += 1
                if reasons:
                    tally["boost_asks"] += 1
                case = {"id": cid, "mode": mode, "old": old, "new": new,
                        "grant": grant, "reasons": reasons}
                if grant and not reasons:
                    tally["fail_open"] += 1
                    bad.write(json.dumps(case) + "\n")
                elif reasons and not grant:
                    tally["fail_closed"] += 1
                    kind = ("unread" if any(r.startswith("changes frontmatter boost cannot")
                                            for r in reasons) else "other")
                    closed_by[kind] += 1
                    if kind == "other":
                        other.write(json.dumps(case) + "\n")
                    elif tally["fail_closed"] % 97 == 1:
                        soft.write(json.dumps(case) + "\n")
                if all(hostview is not None and t is not None
                       and (b := hostview.host_block(t)) is not None
                       and hostview.plain_block(b) for t in (old, new)):
                    tally["both_plain"] += 1
                    tally["both_plain_grants"] += bool(grant)
                    tally["both_plain_fail_closed"] += bool(reasons and not grant)
                for side, text in (("old", old), ("new", new)):
                    why = plain_mismatch(text, v[side])
                    if why:
                        tally["plain_but_different"] += 1
                        bad.write(json.dumps({**case, "side": side, "why": why}) + "\n")
                    if (hostview is not None and text is not None
                            and (blk := hostview.host_block(text)) is not None
                            and hostview.plain_block(blk)):
                        tally["plain_sides"] += 1
    bad.close()
    soft.close()
    other.close()
    print(json.dumps({"seed": seed, "seconds": round(time.time() - t0, 1),
                      **tally, "grant_kinds": dict(kinds),
                      "fail_closed_by": dict(closed_by)}, indent=1))
    return 1 if tally["fail_open"] or tally["plain_but_different"] else 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pairs", type=int, default=300_000)
    ap.add_argument("--seed", type=int, default=18)
    ap.add_argument("--bundle", required=True,
                    help="the Claude Code 2.1.337 binary (claude.exe in the npm package)")
    ap.add_argument("--bun", default="bun")
    ap.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "diff_update_gate")
    ap.add_argument("--chunk", type=int, default=20_000)
    a = ap.parse_args(argv)
    return run(a.seed, a.pairs, a.bundle, a.bun, a.out, a.chunk)


if __name__ == "__main__":
    raise SystemExit(main())
