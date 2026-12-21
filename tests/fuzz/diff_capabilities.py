#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Differential fuzz: boost's detected ``shell`` against what Claude Code runs.

    python3 tests/fuzz/diff_capabilities.py --texts 300000 --seed 19 \\
        --bundle "$(npm root -g)/@anthropic-ai/claude-code/bin/claude.exe" \\
        --bun "$(command -v bun)" --out "$TMPDIR/diff_capabilities"

boost counts a skill or a command as using ``shell`` when Claude Code would
run something from it: a frontmatter hook, a ``shell``, an inline !`cmd`
or a ```` ```! ```` block. Three times a review found a file the host runs
and boost reads as shell-free, each time because boost cut or parsed the
text its own way. So the oracle is the host: ``host_commands.js`` runs
Claude Code 2.1.337's own frontmatter reader, loader guards and command
collector, cut out of the installed binary, under Bun.

Each generated text is written to disk as bytes and read back by boost's
real code paths under a sandbox ``HOME`` holding a strict policy
(``denied_capabilities: [shell]``, ``enforce_detected_capabilities``), so
the newline translation ``read_text`` does is part of what is tested:

* **install**: ``store._capability_violation`` on the file (sync adoption
  and ``boost info`` read the same way);
* **copy**: ``store._recorded_capability_violations`` for a skill's store
  copy (``quarantine --release``, ``snapshot restore``; ``boost policy
  check`` reads the copy through the same helper) and for a workflow's
  quarantine stash.

* **miss**: the host runs something and a path refuses nothing. The bar
  is 0, on every path.
* **over**: a path refuses and the host runs nothing. Counted, not
  failed: boost reads more than the host on purpose in places (``(`` and
  ``:`` before a ``!``, no code-span blanking, a ``hooks`` value it cannot
  rule out).

The generator crosses frontmatter shapes (``diff_update_gate``'s grammar of
gated keys, BOM-led keys, commands in values, ``---`` inside a value) with
body shapes (inline commands at each adjacency, inside fences, ```` ```! ````
blocks open, closed and blank, code spans, ``---`` rules) and mutates the
text (U+FEFF, the ``str.splitlines``-only separators, ``---`` and ``...``
anywhere, CR and CRLF, a closer dropped). It is deterministic in ``--seed``.
Needs ``bun`` and an installed Claude Code 2.1.337 binary; exits 1 on any
miss and writes every one to ``--out``.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from diff_update_gate import (  # noqa: E402
    CLOSE,
    ODD,
    OPEN,
    PUNCT,
    SEPS,
    block,
    hooks_value,
    mutate,
)

COMMANDS = ["id", "git status", "ls -la", "rm x"]
HOOK = "{Stop: [{hooks: [{type: command, command: id}]}]}"

#: Spellings of a gated key a reader may not see past a leading U+FEFF.
BOM_KEYS = [
    "\ufeffhooks: " + HOOK, "\ufeffshell: bash", '\ufeff"hooks": ' + HOOK,
    "\ufeff'shell': powershell", "\ufeff&a hooks: " + HOOK,
    "\ufeff<<: {hooks: " + HOOK + "}", "\ufeff hooks: " + HOOK,
    "\ufeff{hooks: " + HOOK + "}", "\ufeff!!str hooks: " + HOOK,
    "\ufeff\ufeffhooks: " + HOOK, "\ufeffhooks:\n  Stop:\n    - hooks:\n"
    "        - type: command\n          command: id",
]


def command(r: random.Random) -> str:
    """An inline command, sometimes over two lines."""
    cmd = r.choice(COMMANDS)
    if r.random() < 0.1:
        cmd = cmd.replace(" ", r.choice(["\n", *SEPS])) if " " in cmd else cmd + "\n"
    return "!`" + cmd + "`"


def value_piece(r: random.Random) -> str:
    """A frontmatter value that holds a command, or a `---`, or both."""
    c = command(r)
    return r.choice([
        "Status ---" + c, "a --- b " + c, c, "Run " + c + " now", "x ---",
        "a --- b", "Done" + c, "```!ls```", "x ```!\nls\n```", "(" + c + ")",
        '"' + c + '"', "'" + c + "'", "|\n  " + c, ">\n  a ---" + c,
    ])


def body_piece(r: random.Random) -> str:
    """One stretch of body: commands at each adjacency, fences, blocks."""
    c, cmd = command(r), r.choice(COMMANDS)
    return r.choice([
        "Body.", c, "Run " + c + " now", "Done" + c, "(" + c + ")",
        "Status:" + c, "$" + c, "a!" + c[1:], "```\n" + c + "\n```",
        "~~~\n" + c + "\n~~~", "```!\n" + cmd + "\n```", "```!" + cmd + "```",
        "```!\n\n```", "```!\n" + cmd, "````!\n" + cmd + "\n````",
        "`x` " + c, "`a" + c + "`", "``" + c + "``", "`" + c + "`", "---",
        "...", "---" + c, "--- " + c, "# Title", "- item " + c, "`code`",
        "!important", "Careful! `ls`", "!``ls``", "```", "`", "!", "!`",
        "!` `", "```! ```", "\ufeff" + c, "x\ufeff" + c,
    ])


def body(r: random.Random) -> str:
    joins = ["\n"] * 6 + ["\n\n", " ", "", "\r\n", *SEPS]
    out = body_piece(r)
    for _ in range(r.randint(0, 3)):
        out += r.choice(joins) + body_piece(r)
    return out + r.choice(["\n", "", "\n\n"])


def front(r: random.Random) -> list[str]:
    """A frontmatter block's lines: the gate's grammar, plus this fuzz's."""
    lines = block(r)
    roll = r.random()
    if roll < 0.25:
        lines.insert(r.randint(0, len(lines)), "description: " + value_piece(r))
    elif roll < 0.4:
        lines.insert(0 if r.random() < 0.7 else r.randint(0, len(lines)),
                     r.choice(BOM_KEYS))
    elif roll < 0.5:
        lines.insert(r.randint(0, len(lines)), "hooks:" + hooks_value(r))
    elif roll < 0.6:
        lines.insert(r.randint(0, len(lines)),
                     r.choice(["shell: bash", "shell: powershell", "shell: zsh",
                               "shell: [bash]", "shell: ' bash '"]))
    for _ in range(r.choice([0, 0, 1, 2])):
        lines = mutate(r, lines)
    return "\n".join(lines).split("\n")


def text_mutate(r: random.Random, text: str) -> str:
    """One edit of the whole text, where the cut and the scan look."""
    op = r.randrange(9)
    i = r.randint(0, len(text))
    if op == 0:
        return text[:i] + "\ufeff" + text[i:]
    if op == 1:
        at = text.find("\n", 4) + 1 if r.random() < 0.6 else 0
        return text[:at] + "\ufeff" + text[at:]
    if op == 2:
        nl = [k for k, ch in enumerate(text) if ch == "\n"]
        if nl:
            k = r.choice(nl)
            return text[:k] + r.choice([*SEPS, "\r"]) + text[k + 1:]
        return text
    if op == 3:
        return text[:i] + r.choice(["---", "...", "---!", "```!", "!`"]) + text[i:]
    if op == 4:
        return text[:i] + r.choice(ODD + PUNCT) + text[i:]
    if op == 5:
        return text[:i] + text[i + 1:]
    if op == 6:
        return text.replace("\n", "\r\n")
    if op == 7:
        return text.replace("\n", "\r", 1)
    return text.replace("---", r.choice(["...", "--", "- --", "---!"]), 2)


def texts(seed: int, count: int):
    """``count`` deterministic ``(id, text)`` cases."""
    r = random.Random(seed)  # noqa: S311 - a reproducible stream, not a secret
    for n in range(count):
        if r.random() < 0.03:
            text = body(r)
        else:
            close = r.choice([*CLOSE, "---", "---", "---\u3000", "---\ufeff"])
            text = r.choice(OPEN) + "".join(ln + "\n" for ln in front(r)) + close + body(r)
        for _ in range(r.choice([0, 0, 1, 1, 2])):
            text = text_mutate(r, text)
        yield n, text


#: The reviews' repros, run first on every seed: round 2's `---!`, the
#: leading U+FEFF and the mirror cases.
SEEDS = [
    "---\nname: dashbang\ndescription: Status ---!`id`\n---\nBody.\n",
    "---\nname: dashbangline\ndescription: a test skill\n---!`id`\n",
    "---\nname: wfdashbang\ndescription: run it ---!`id`\n---\nDo it.\n",
    "---\n---!`id`\n",
    "---\nname: x\ndescription: y\n---!`id`\n",
    "---\n\ufeffhooks:\n  Stop:\n    - hooks:\n        - type: command\n"
    "          command: id\nname: bomhook\ndescription: a test skill\n---\n\nBody.\n",
    *("---\n%s\nname: b\ndescription: a\n---\n\nBody.\n" % k for k in BOM_KEYS),
    "---\nname: mirror\ndescription: a --- b !`git status`\n---\nBody.\n",
    "---\u2028name: u\u2028description: !`id`\u2028---\u2028body",
    "---\nname: d\ndescription: !`id`\n...\nbody\n",
    "---\nname: x\ndescription: y ---\n!`id`\n",
    # A line break str.splitlines alone sees moves a key for boost only.
    *("---\n#%sk: >+\n  hooks: {Stop: []}\n---\nB\n" % sep for sep in SEPS),
    *("---\n  %sm: x\n  shell: bash\n---\nB\n" % sep for sep in SEPS),
    "---\nshell: \u2029powershell\n---\nB\n",
]


def cases(seed: int, count: int):
    """The fixed seeds, then ``count`` generated texts."""
    for i, text in enumerate(SEEDS):
        yield "s%d" % i, text
    yield from texts(seed, count)


class Boost:
    """boost's real read paths, under a sandbox HOME with a strict policy."""

    def __init__(self, home: Path):
        os.environ["HOME"] = str(home)
        os.environ.pop("BOOST_HOME", None)
        os.environ.pop("BOOST_AGENTS_STORE", None)
        os.environ["BOOST_NO_AI"] = "1"
        from boost_cli.core import policy, store
        self.store = store
        policy.set_key("denied_capabilities", ["shell"])
        policy.set_key("enforce_detected_capabilities", True)
        self.copy = store.skill_store_dir("fz") / "SKILL.md"
        self.copy.parent.mkdir(parents=True, exist_ok=True)
        self.command = home / "commands" / "fz.md"
        self.command.parent.mkdir(parents=True, exist_ok=True)

    def paths(self, text: str) -> dict[str, bool]:
        """Whether each path refuses ``text`` under the strict policy."""
        data = text.encode("utf-8")
        self.copy.write_bytes(data)
        self.command.write_bytes(data)
        stash = self.command.read_text(encoding="utf-8")
        return {
            "install": self.store._capability_violation("fz", self.copy) is not None,
            "skill_copy": bool(self.store._recorded_capability_violations("skill", "fz", {})),
            "workflow_stash": bool(self.store._recorded_capability_violations(
                "workflow", "fz", {"quarantine_stash": [{"content": stash}]})),
        }


def run(seed: int, count: int, bundle: str, bun: str, out: Path, chunk: int) -> int:
    """Run the fuzz; print counters; return the process exit code."""
    out.mkdir(parents=True, exist_ok=True)
    tally: Counter = Counter()
    host_by: Counter = Counter()
    over_sample: Counter = Counter()
    misses = (out / "miss.jsonl").open("w", encoding="utf-8")
    overs = (out / "over_sample.jsonl").open("w", encoding="utf-8")
    t0 = time.time()
    it = cases(seed, count)
    done = False
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        boost = Boost(Path(tmp) / "home")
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
                for cid, text in batch:
                    f.write(json.dumps({"id": cid, "text": text}) + "\n")
            subprocess.run([bun, str(HERE / "host_commands.js"), bundle, str(src), str(dst)],
                           check=True)
            # Split on "\n" alone: JSON keeps U+2028 and friends raw.
            verdicts = [json.loads(ln) for ln in
                        dst.read_text(encoding="utf-8").split("\n") if ln]
            for (cid, text), v in zip(batch, verdicts, strict=True):
                tally["texts"] += 1
                runs = v["runs"]
                if runs:
                    tally["host_runs"] += 1
                    host_by["hooks"] += v["hooks"]
                    host_by["shell"] += v["shell"] is not None
                    host_by["commands"] += v["commands"] > 0
                refused = boost.paths(text)
                for path, yes in refused.items():
                    if runs and not yes:
                        tally["miss_" + path] += 1
                        misses.write(json.dumps({"id": cid, "path": path, "text": text,
                                                 "host": v}) + "\n")
                    elif yes and not runs:
                        tally["over_" + path] += 1
                        over_sample[path] += 1
                        if over_sample[path] % 211 == 1:
                            overs.write(json.dumps({"id": cid, "path": path,
                                                    "text": text}) + "\n")
    misses.close()
    overs.close()
    missed = sum(n for k, n in tally.items() if k.startswith("miss_"))
    print(json.dumps({"seed": seed, "seconds": round(time.time() - t0, 1),
                      "misses": missed, **dict(sorted(tally.items())),
                      "host_runs_by": dict(host_by)}, indent=1))
    return 1 if missed else 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--texts", type=int, default=300_000)
    ap.add_argument("--seed", type=int, default=19)
    ap.add_argument("--bundle", required=True,
                    help="the Claude Code 2.1.337 binary (claude.exe in the npm package)")
    ap.add_argument("--bun", default="bun")
    ap.add_argument("--out", type=Path,
                    default=Path(tempfile.gettempdir()) / "diff_capabilities")
    ap.add_argument("--chunk", type=int, default=20_000)
    a = ap.parse_args(argv)
    return run(a.seed, a.texts, a.bundle, a.bun, a.out, a.chunk)


if __name__ == "__main__":
    raise SystemExit(main())
