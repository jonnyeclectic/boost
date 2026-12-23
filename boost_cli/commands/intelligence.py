# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Intelligence commands: distill, simulate, infer, absorb, evolve,
context, focus, impact.

Every command works without AI via honest heuristics (a single warning
notes the fallback); when the AI bridge is available the results get
qualitatively better. Session state lives in ~/.boost/state/.
"""
from __future__ import annotations

import contextlib
import difflib
import fnmatch
import json
import os
import re
import shlex
import sys
import tempfile
import textwrap
from collections import Counter
from pathlib import Path

from .. import cliparse
from ..core import (
    ai,
    catalog,
    frontmatter,
    gitutil,
    imperative,
    integrity,
    journal,
    jsonstate,
    lockfile,
    paths,
    registry,
    repeatkey,
    store,
    util,
)
from ..core import (
    chat as chat_engine,
)
from ..core import output as out
from ..errors import BoostError
from ._common import _s


def _warn_unwritable(res, stream=None) -> None:
    """``pkg._warn_unwritable``, imported on first use.

    ``pkg`` costs ~100 ms to import, and only the relinking paths need it.
    """
    from .pkg import _warn_unwritable as warn
    warn(res, stream=stream)


# ---------------------------------------------------------------- helpers

_warned_fallback = False


def _note_fallback() -> None:
    """Warn once per invocation that the AI path is unavailable.

    Routed to stderr: `infer`/`absorb` write generated SKILL.md content to
    stdout when neither `--install` nor `-o` is given, and this note used to
    print as stdout's first line — `boost infer > SKILL.md` wrote a file
    whose body opened with the warning instead of the frontmatter.
    """
    global _warned_fallback
    if not _warned_fallback:
        out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)
        _warned_fallback = True


_tilde = paths.tilde


def _skill_text(name: str) -> tuple[str, str]:
    """A skill's SKILL.md text -> (text, origin). Installed store preferred.

    A rule/workflow is declined by kind — the callers reason about skill
    content, and answering "not installed" (or "vanished from tap") for an
    installed rule would deny what `boost list` shows.
    """
    if (lk := lockfile.get_skill(name)):
        p = store.copy_dir(name, lk) / "SKILL.md"
        if p.exists():
            return p.read_text(encoding="utf-8", errors="replace"), "installed"
    found = lockfile.find_any(name)
    if found is not None and found[0] != "skill":
        raise BoostError("%s is a %s — this command applies to skills"
                        % (name, found[0]),
                        hint="inspect it with `boost info %s`" % name)
    entry = catalog.resolve_one(name)
    if entry.get("kind") not in (None, "skill"):
        raise BoostError("%s is a %s — this command applies to skills"
                        % (name, entry["kind"]),
                        hint="inspect it with `boost info %s`" % name)
    p = store.source_dir_for(entry) / "SKILL.md"
    return p.read_text(encoding="utf-8", errors="replace"), "tap %s" % entry["tap"]


def _bump_patch(v: str) -> str:
    major, minor, patch = util.semver_tuple(v)
    return "%d.%d.%d" % (major, minor, patch + 1)


def _load_state(fname: str, default: dict) -> dict:
    p = paths.state_dir() / fname
    data, err = jsonstate.read_object(p)
    if err:
        # stderr unconditionally: some callers (`context status --json`) read
        # this before deciding whether they're printing JSON to stdout, and a
        # warning has no business inside that payload.
        out.warn("%s — reading as the default; the file is left on disk but "
                 "the next write here replaces it" % err, stream=sys.stderr)
    if data is None:
        return json.loads(json.dumps(default))
    return data


def _save_state(fname: str, data: dict) -> None:
    p = paths.state_dir() / fname
    jsonstate.save(p, json.dumps(data, indent=2) + "\n",
                   corrupt=jsonstate.is_corrupt(p))


def _save_generated_fallback(name: str, text: str, reason: str) -> None:
    # Never over an existing <name>.SKILL.md: that file is the user's, and this
    # runs on the very path where they just declined a replace.
    fallback = util.write_unclaimed(Path.cwd(), name, ".SKILL.md", text)
    out.warn("not installed: %s" % reason)
    out.info("generated skill saved to %s" % _tilde(fallback))


def _install_generated(name: str, text: str, yes: bool = False) -> bool:
    """Write a generated SKILL.md to a tempdir and install it as `name`.

    Returns False when the install did not happen (the generation is saved
    beside the cwd instead), so the caller can exit non-zero.

    The tempdir is the only copy of a just-generated skill, so a refused install
    must not be allowed to propagate out of the ``with`` block and delete it —
    that would discard an LLM generation the user paid for, with nothing on disk
    to recover. On a refusal, save it beside the cwd and say where it went.

    ``install_from_path`` refuses to overwrite a *pinned* name, but silently
    replaces an unpinned one — the common case, since it doubles as the
    ``boost import``/``reinstall`` path. Ask before doing that here, so
    ``distill``/``infer``/``absorb --install`` don't quietly destroy an
    existing install and relabel its lock provenance ``local``.

    ``yes`` mirrors each caller's own ``-y``/``--yes`` flag. out.confirm()
    does not read ``sys.argv``, so the parsed flag is the only way it lands.
    """
    owner = store.existing_skill_owner(name)
    if owner and not (yes or out.confirm(
            "%s is already installed from %s — replace it?" % (name, owner))):
        _save_generated_fallback(
            name, text, "%s is already installed from %s" % (name, owner))
        return False
    with tempfile.TemporaryDirectory(prefix="boost-gen-") as td:
        src = Path(td) / name
        src.mkdir()
        # newline="\n": install_from_path copies this into the canonical
        # store and records util.sha256_dir over it. That hash folds CRLF
        # now, but the copy itself would still carry whichever line endings
        # the generating OS wrote.
        (src / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        try:
            res = store.install_from_path(src, name=name, tap_label="local")
        except BoostError as err:
            _save_generated_fallback(name, text, err.message)
            return False
    # Outside the try: the skill is installed by now, so a failure here must
    # not be reported as "not installed". The tempdir is gone, so the store
    # copy is the only one, and the lock says so.
    store.record_self_sourced(name)
    out.ok("%s %s → %s" % ("replaced" if owner else "installed", name, _tilde(res.dest)))
    if res.linked:
        out.info(out.role("linked into: %s" % ", ".join(res.linked), "muted"))
    _warn_unwritable(res)
    return True


def _write_generated(dest: Path, text: str, yes: bool = False) -> bool:
    """Write a generated file, confirming before overwriting. False = declined.

    ``yes`` — see :func:`_install_generated`.
    """
    util.check_path_length(dest, what="output path")
    if dest.exists() and not (yes or out.confirm("overwrite %s?" % _tilde(dest))):
        out.info("aborted — %s left untouched" % _tilde(dest))
        return False
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise BoostError("cannot write %s: %s" % (dest, exc)) from exc
    out.ok("wrote %s" % _tilde(dest))
    return True


def _current_branch(cwd: Path | None = None) -> str | None:
    """Current git branch of cwd, or None when not in a repo / no git."""
    return gitutil.branch_state(cwd).branch


# ---------------------------------------------------------------- distill

def cmd_distill(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost distill",
        description="Merge multiple skills into one deduplicated skill")
    ap.add_argument("names", type=util.nonempty_str, nargs="+", metavar="NAME",
                    help="two or more skills to merge")
    name_g = ap.add_mutually_exclusive_group()
    name_g.add_argument("--name", type=util.nonempty_str, metavar="NEWNAME",
                        help="name for the merged skill (default: "
                             "<first>-distilled)")
    # Every sibling's -o/--output is a FILE; distill's has always been the
    # skill NAME. Kept, so existing scripts run, but a path is refused rather
    # than slugified into a directory in the cwd nobody asked for.
    name_g.add_argument("-o", "--output", type=util.nonempty_str, dest="name", metavar="NEWNAME",
                        help="older spelling of --name (a name, not a path)")
    ap.add_argument("--install", action="store_true",
                    help="install the merged skill instead of writing a file")
    ap.add_argument("-y", "--yes", action="store_true",
                    help="skip the overwrite/replace confirmation prompt")
    args = ap.parse_args(argv)

    if args.name and ("/" in args.name or os.sep in args.name
                      or args.name.lower().endswith(".md")):
        raise BoostError("distill takes a name for the merged skill, not a "
                         "path: %s" % args.name,
                         hint="pass `--name NEWNAME`; the skill is written to "
                              "./NEWNAME/SKILL.md")
    names = list(dict.fromkeys(args.names))
    if len(names) < 2:
        raise BoostError("distill needs at least two distinct skills",
                        hint="e.g. `boost distill tdd-workflow commit-messages`")
    sources = []
    for name in names:
        text, origin = _skill_text(name)
        meta, body = frontmatter.parse(text)
        sources.append({"name": name, "origin": origin, "text": text,
                        "meta": meta, "body": body})
    # The default comes from the *bare* first name: `fx:tdd-workflow` would
    # otherwise name the output `fx:tdd-workflow-distilled`, which the printed
    # `boost import` hint then rejects as an invalid skill name.
    new = util.resolve_slug(
        args.name or catalog.split_name(names[0])[1] + "-distilled",
        what="output name")

    out.heading("distilling %s → %s" % (", ".join(names), new))
    merged = _distill_ai(new, sources) if ai.available() else None
    if merged is None:
        _note_fallback()
        merged = _distill_merge(new, sources)

    if args.install:
        if not _install_generated(new, merged, yes=args.yes):
            return 1
    else:
        dest = Path.cwd() / new / "SKILL.md"
        if not _write_generated(dest, merged, yes=args.yes):
            return 1
        out.info(out.role(
            "install it with `boost import %s`" % shlex.quote("./" + new),
            "muted"))
    journal.log("distill", new, sources=names)
    return 0


def _distill_ai(new: str, sources: list[dict]) -> str | None:
    blocks = "\n\n".join("### SOURCE SKILL: %s\n\n%s" % (s["name"], s["text"])
                         for s in sources)
    reply = ai.ask_author(
        "Merge the following %d skills into ONE skill file.\n"
        "Requirements:\n"
        "- YAML frontmatter with name: %s, a one-line description, "
        "version: 1.0.0, and the union of the source tags\n"
        "- a deduplicated body: keep every distinct rule exactly once under "
        "clear headings, drop redundant or contradictory duplicates\n\n%s"
        % (len(sources), new, blocks),
        system="You are an expert author of SKILL.md files for AI coding "
               "agents. Reply with ONLY the complete merged SKILL.md content.")
    return ai.authored_skill(reply, new)


_FENCE_RE = re.compile(r"^`{3,}")
_STRUCTURAL_LINES = frozenset({"```", "---", "}", ");"})
_TABLE_RULE_RE = re.compile(r"^-{3,}$|^[\s:|-]*\|[\s:|-]*$")
# A Markdown heading (one to six #s, then whitespace) or any table row.
_OUTLINE_RE = re.compile(r"^#{1,6}\s|^\|")


def _is_structural_line(key: str) -> bool:
    """Lines that must survive a dedupe pass unconditionally.

    A closing fence, a lone brace/paren, an hr, or a table separator row
    repeats verbatim across sources by construction, not by accident —
    deduping them corrupts the merged document's structure. So do headings
    and table rows: two skills that both open with ``## Overview`` or share
    a ``| Excuse | Reality |`` header each need theirs, or the second one's
    text runs on under the previous heading and its table keeps a separator
    row with no header, which Markdown no longer reads as a table.
    """
    return (key in _STRUCTURAL_LINES or bool(_TABLE_RULE_RE.match(key))
            or bool(_OUTLINE_RE.match(key)))


def _distill_merge(new: str, sources: list[dict]) -> str:
    """Mechanical merge: union tags, dedupe exact-duplicate body lines."""
    tags: list[str] = []
    for s in sources:
        for t in frontmatter.tags_of(s["meta"]):
            if t not in tags:
                tags.append(t)
    desc = next((str(s["meta"].get("description") or "").strip()
                 for s in sources if s["meta"].get("description")), "")
    meta: dict = {"name": new,
            "description": (desc or "Merged skill") + " (distilled)",
            "version": "1.0.0"}
    if tags:
        meta["tags"] = tags
    seen: set[str] = set()
    sections = ["# %s\n\nDistilled from: %s."
                % (new, ", ".join(s["name"] for s in sources))]
    for s in sources:
        kept = []
        in_fence = False
        for raw in s["body"].splitlines():
            key = raw.strip()
            if not key:
                kept.append(raw)
                continue
            if _FENCE_RE.match(key):
                in_fence = not in_fence
                kept.append(raw)
                continue
            if in_fence or _is_structural_line(key):
                kept.append(raw)
                continue
            if key in seen:
                continue
            seen.add(key)
            kept.append(raw)
        sections.append("## From %s\n\n%s" % (s["name"], "\n".join(kept).strip()))
    body = re.sub(r"\n{3,}", "\n\n", "\n\n".join(sections))
    return frontmatter.dump(meta) + "\n\n" + body.strip() + "\n"


# ---------------------------------------------------------------- simulate


def cmd_simulate(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost simulate",
        description="Preview how a skill would change Claude's behavior")
    ap.add_argument("name", type=util.nonempty_str, metavar="NAME",
                    help="skill, installed or in a tap")
    ap.add_argument("--task", type=util.nonempty_str, metavar="TEXT",
                    help="task to simulate (default: a typical coding task)")
    args = ap.parse_args(argv)

    _, bare = catalog.split_name(args.name)
    text, origin = _skill_text(args.name)
    task = args.task or "a typical coding task in this repo"
    out.heading("simulating %s  %s" % (out.plain(bare),
                                       out.role("(%s)" % out.plain(origin),
                                                "muted")))

    if ai.available():
        reply = ai.ask(
            "Here is a skill file that changes how an AI coding agent "
            "behaves:\n\n%s\n\nTask: %s\n\nIn at most 6 bullets total, "
            "contrast the agent's behavior WITHOUT this skill vs WITH this "
            "skill on that task. Be concrete and terse." % (text, task))
        if reply:
            for line in reply.splitlines():
                out.info(out.plain(line))
            return 0
    _note_fallback()

    meta, body = frontmatter.parse(text)
    out.kv("task", task)
    rules = imperative.imperative_rules(body)
    out.info("Without it: default behavior — none of the rules below are enforced.")
    out.info(out.c("With %s active, Claude would:" % out.plain(bare), out.BOLD))
    if rules:
        for rule in rules[:8]:
            out.info("  • " + out.plain(rule))
        if len(rules) > 8:
            out.info(out.role("  … and %d more rules" % (len(rules) - 8), "muted"))
    else:
        out.info("  • (no imperative rules found in the skill body)")
    # Sanitised before the clip, so the 100 counts characters that print.
    desc = out.plain(meta.get("description") or "").strip()
    if desc:
        # Clipped to 100 characters, which is a length and not a width: at
        # 80 columns the quoted description ran seven past the pane. Wrapping
        # shows the same clipped text and fits it.
        shown = desc
        if len(desc) > 100:
            # Cut on a word boundary so the tail is not a severed token.
            shown = desc[:100].rsplit(" ", 1)[0] + " …"
        trigger = 'likely triggers when the task involves: "%s"' % shown
        for line in out.wrap(trigger, max(out.term_width() - 2, 20)):
            out.info(out.role(line, "muted"))
    return 0


# ---------------------------------------------------------------- infer

_CONV_RE = re.compile(
    r"^(feat|fix|chore|docs|refactor|test|style|perf|build|ci|revert)"
    r"(\(.+?\))?!?:\s")


def cmd_infer(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost infer",
        description="Generate a SKILL.md from your codebase patterns")
    ap.add_argument("--path", type=util.nonempty_str, default=".", metavar="DIR",
                    help="codebase to analyze (default: current directory)")
    ap.add_argument("--name", type=util.nonempty_str, default="project-conventions", metavar="N",
                    help="skill name (default: project-conventions)")
    ap.add_argument("-o", "--output", "--out", type=util.nonempty_str, dest="output", metavar="FILE",
                    help="write to a file")
    ap.add_argument("--install", action="store_true",
                    help="install the generated skill")
    ap.add_argument("-y", "--yes", action="store_true",
                    help="skip the overwrite/replace confirmation prompt")
    args = ap.parse_args(argv)

    root = paths.expand(args.path).resolve()
    if not root.is_dir():
        raise BoostError("%s is not a directory" % _tilde(root))
    # resolve_slug, not slugify: the shared validator refuses a name with
    # nothing to slug rather than quietly naming the skill "skill", and says
    # so when the slug differs from what was typed.
    name = util.resolve_slug(args.name, what="skill name")
    facts = _probe_repo(root)

    text = _infer_ai(name, root, facts) if ai.available() else None
    if text is None:
        _note_fallback()
        text = _infer_template(name, facts)

    if args.install:
        if not _install_generated(name, text, yes=args.yes):
            return 1
        journal.log("infer", name, path=str(root))
    elif args.output:
        if not _write_generated(paths.expand(args.output), text, yes=args.yes):
            return 1
        journal.log("infer", name, path=str(root))
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def _probe_repo(root: Path) -> dict:
    languages, frameworks = _stack_from_discovery(root) or _local_stack(root)
    facts: dict = {
        "languages": languages,
        "frameworks": frameworks,
        "test_dirs": [d for d in ("tests", "test", "spec", "__tests__")
                      if (root / d).is_dir()],
        "formatters": _formatter_configs(root),
    }
    facts["commit_style"] = _commit_style(root)
    return facts


def _stack_from_discovery(root: Path) -> tuple[list[str], list[str]] | None:
    """Use discovery's shared stack prober when present; normalize its shape."""
    try:
        from ..core.stackprobe import detect_stack
        result = detect_stack(root)
    except Exception:
        return None

    def _names(val) -> list[str]:
        items = []
        for x in (val or []):
            n = x.get("name") if isinstance(x, dict) else x
            if n and str(n) not in items:
                items.append(str(n))
        return items

    if isinstance(result, dict):
        langs = _names(result.get("languages") or result.get("langs"))
        fws = _names(result.get("frameworks") or result.get("stack"))
    elif isinstance(result, (list, tuple, set)):
        langs, fws = _names(result), []
    else:
        return None
    return (langs, fws) if (langs or fws) else None


def _local_stack(root: Path) -> tuple[list[str], list[str]]:
    langs: list[str] = []
    fws: list[str] = []

    def add(lst: list[str], item: str) -> None:
        if item not in lst:
            lst.append(item)

    def read(p: Path) -> str:
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    if (root / "package.json").exists():
        add(langs, "javascript")
        try:
            pkg = json.loads(read(root / "package.json") or "{}")
        except json.JSONDecodeError:
            pkg = {}
        deps: dict = {}
        for key in ("dependencies", "devDependencies"):
            deps.update(pkg.get(key) or {})
        for fw in ("react", "next", "vue", "svelte", "angular", "express"):
            if fw in deps:
                add(fws, fw)
        if "typescript" in deps or (root / "tsconfig.json").exists():
            add(langs, "typescript")
    if any((root / f).exists() for f in
           ("pyproject.toml", "requirements.txt", "setup.py")):
        add(langs, "python")
        blob = read(root / "pyproject.toml") + read(root / "requirements.txt")
        for fw in ("django", "flask", "fastapi", "pytest"):
            if fw in blob.lower():
                add(fws, fw)
    for marker, lang in (("Cargo.toml", "rust"), ("go.mod", "go"),
                         ("Gemfile", "ruby"), ("pom.xml", "java"),
                         ("build.gradle", "java"), ("composer.json", "php")):
        if (root / marker).exists():
            add(langs, lang)
    return langs, fws


def _formatter_configs(root: Path) -> list[str]:
    found: list[str] = []
    if (root / ".editorconfig").exists():
        found.append(".editorconfig")
    try:
        py = (root / "pyproject.toml").read_text(encoding="utf-8",
                                                 errors="replace")
    except OSError:
        py = ""
    if ((root / "ruff.toml").exists() or (root / ".ruff.toml").exists()
            or "[tool.ruff" in py):
        found.append("ruff")
    if "[tool.black" in py:
        found.append("black")
    if any((root / n).exists() for n in
           (".prettierrc", ".prettierrc.json", ".prettierrc.yaml",
            ".prettierrc.yml", ".prettierrc.js", "prettier.config.js")):
        found.append("prettier")
    if any((root / n).exists() for n in
           (".eslintrc", ".eslintrc.json", ".eslintrc.js", "eslint.config.js")):
        found.append("eslint")
    return found


def _commit_style(root: Path) -> tuple[int, int] | None:
    """(conventional, total) over the last 20 commit subjects, or None."""
    if not gitutil.has_git():
        return None
    proc = gitutil.run(["log", "-20", "--pretty=%s"], cwd=root, check=False)
    if proc.returncode != 0:
        return None
    subjects = [s for s in proc.stdout.splitlines() if s.strip()]
    if not subjects:
        return None
    return sum(1 for s in subjects if _CONV_RE.match(s)), len(subjects)


def _commit_rule(style: tuple[int, int]) -> str:
    conv, total = style
    if conv / total >= 0.5:
        return ("Write Conventional Commits (`type(scope): subject`) — "
                "%d of the last %d subjects follow it." % (conv, total))
    return ("Commit subjects are freeform (%d/%d conventional); keep them "
            "short and imperative." % (conv, total))


def _infer_ai(name: str, root: Path, facts: dict) -> str | None:
    listing = ", ".join(sorted(p.name for p in root.iterdir()
                               if not p.name.startswith("."))[:30])
    detected = facts.copy()
    if detected.get("commit_style"):
        detected["commit_style"] = _commit_rule(detected["commit_style"])
    reply = ai.ask_author(
        "Draft a SKILL.md that teaches an AI coding agent THIS repository's "
        "conventions. Detected facts (JSON): %s\nTop-level files: %s\n\n"
        "Requirements: YAML frontmatter with name: %s, description, "
        "version: 1.0.0; a body with concrete, imperative rules grounded in "
        "the detected facts only — do not invent tooling that is not listed."
        % (json.dumps(detected), listing, name),
        system="You are an expert author of SKILL.md files for AI coding "
               "agents. Reply with ONLY the complete SKILL.md content.")
    return ai.authored_skill(reply, name)


def _infer_template(name: str, facts: dict) -> str:
    desc = "Working conventions for this repository"
    if facts["languages"]:
        desc += " (%s)" % ", ".join(facts["languages"][:3])
    meta = {"name": name, "description": desc, "version": "1.0.0",
            "tags": ["conventions", "project"]}
    lines = ["# %s" % name.replace("-", " ").title(), "",
             "How to work in this repository. Generated by `boost infer` from",
             "detected project patterns — review before relying on it.", ""]
    if facts["languages"] or facts["frameworks"]:
        lines += ["## Stack", ""]
        if facts["languages"]:
            lines.append("- Languages: %s" % ", ".join(facts["languages"]))
        if facts["frameworks"]:
            lines.append("- Frameworks: %s" % ", ".join(facts["frameworks"]))
        lines.append("")
    if facts["test_dirs"]:
        lines += ["## Testing", "",
                  "- Tests live in %s — add new tests there and mirror the "
                  "source layout." % ", ".join("`%s/`" % d
                                               for d in facts["test_dirs"]),
                  ""]
    if facts["formatters"]:
        lines += ["## Formatting", "",
                  "- Respect the configured formatters: %s. Run them before "
                  "committing." % ", ".join(facts["formatters"]), ""]
    if facts["commit_style"]:
        lines += ["## Commits", "", "- " + _commit_rule(facts["commit_style"]), ""]
    if len(lines) <= 5:
        lines += ["## Conventions", "",
                  "- No strong conventions detected; edit this file with "
                  "your own rules.", ""]
    return frontmatter.dump(meta) + "\n\n" + "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- absorb

_TRIVIAL = {"yes", "no", "ok", "okay", "continue", "go ahead", "sounds good",
            "thanks", "thank you", "sure", "yep", "do it", "looks good",
            "please continue", "try again"}


def cmd_absorb(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost absorb",
        description="Turn recurring chat-history patterns into a skill")
    ap.add_argument("--history", type=util.nonempty_str, metavar="PATH",
                    help="history .jsonl file or directory of them")
    ap.add_argument("--limit", type=util.positive_int, default=5, metavar="N",
                    help="max patterns to absorb (default: 5)")
    ap.add_argument("--install", action="store_true",
                    help="install the generated skill")
    ap.add_argument("-y", "--yes", action="store_true",
                    help="skip the replace confirmation prompt")
    args = ap.parse_args(argv)

    if args.history:
        src = paths.expand(args.history)
        if not src.exists():
            raise BoostError("no history at %s" % _tilde(src))
        sources = [src]
    else:
        claude = paths.home() / ".claude"
        # history.jsonl first (one row per typed prompt), then the session
        # transcripts under projects/ when it yields nothing — a machine with
        # an unparseable or prompt-free history.jsonl still has transcripts.
        sources = [p for p in (claude / "history.jsonl", claude / "projects")
                   if p.exists()]
        if not sources:
            out.info("no chat history found under ~/.claude — nothing to absorb")
            out.info(out.role("point at a .jsonl file or directory with "
                           "--history PATH", "muted"))
            return 0
    files: list[Path] = []
    patterns: list[tuple[str, int]] = []
    read = 0
    for src in sources:
        files = [src] if src.is_file() else sorted(src.rglob("*.jsonl"))
        read += len(files)
        patterns = _recurring_patterns(files, args.limit)
        if patterns:
            break
    if not read:
        out.info("no .jsonl history files under %s" % _tilde(sources[-1]))
        return 0
    if not patterns:
        out.info("no recurring patterns in %d history file(s) — absorb needs "
                 "the same request 3+ times" % read)
        return 0

    name = "absorbed-patterns"
    # Without --install, stdout carries the generated SKILL.md (`boost absorb
    # > SKILL.md`), so this report must not land ahead of it there.
    report_stream = None if args.install else sys.stderr
    out.heading("recurring patterns from %d history file(s)" % len(files),
                stream=report_stream)
    out.table([(p, "%dx" % n) for p, n in patterns],
              headers=("PATTERN", "SEEN"), stream=report_stream)
    print(file=report_stream)

    text = _absorb_ai(name, patterns) if ai.available() else None
    if text is None:
        _note_fallback()
        text = _absorb_template(name, patterns)
    if args.install:
        if not _install_generated(name, text, yes=args.yes):
            return 1
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    journal.log("absorb", name, patterns=len(patterns), files=len(files))
    return 0


def _recurring_patterns(files: list[Path], limit: int) -> list[tuple[str, int]]:
    """The ``limit`` most repeated sentences, as ``(sentence, times seen)``.

    Repeats are counted on a normalised key, so a change of case or
    punctuation is still the same request. What comes back is the spelling
    typed most often under that key: the key drops the dots, slashes and
    backticks that carry a path's or a flag's meaning, and the sentence is
    what absorb writes as a standing rule.
    """
    counts: Counter = Counter()
    spellings: dict[str, Counter] = {}
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            for text in _user_texts(obj):
                for key, typed in _sentences(text):
                    counts[key] += 1
                    spellings.setdefault(key, Counter())[typed] += 1
    hits = [(s, n) for s, n in counts.items()
            if n >= 3 and repeatkey.long_enough(s) and s not in _TRIVIAL]
    hits.sort(key=lambda x: (-x[1], x[0]))
    return [(spellings[s].most_common(1)[0][0], n) for s, n in hits[:limit]]


_PASTE_PLACEHOLDER = re.compile(
    r"\[(?:Pasted text|Image|\.\.\.Truncated text) #\d+[^\]]*\]")


# What Claude Code writes into a transcript's user turns that the user never
# typed: the wrappers around a slash command and its output, the caveat it
# prepends to them, a system reminder, and the interrupt placeholder. Counted
# as requests, three transcripts made "do not respond to these messages ..."
# the user's most recurring standing instruction.
_HARNESS_MARKUP = re.compile(
    r"<(command-name|command-message|command-args|local-command-stdout"
    r"|local-command-stderr|local-command-caveat|system-reminder)>"
    r".*?</\1>", re.DOTALL)
_INTERRUPTED = re.compile(r"\[Request interrupted by user[^\]]*\]")


def _typed(texts: list[str]) -> list[str]:
    """``texts`` without harness markup, dropping any left empty."""
    kept = (_INTERRUPTED.sub(" ", _HARNESS_MARKUP.sub(" ", t)).strip()
            for t in texts)
    return [t for t in kept if t]


def _user_texts(obj) -> list[str]:
    """Best-effort user-message text from one history event."""
    if not isinstance(obj, dict):
        return []
    node = obj["message"] if isinstance(obj.get("message"), dict) else obj
    if obj.get("isMeta") or node.get("isMeta"):
        return []   # a transcript row Claude Code injected, not a prompt
    role = node.get("role") or node.get("type") or obj.get("type") or obj.get("role")
    if not role and isinstance(obj.get("display"), str):
        # Claude Code's ~/.claude/history.jsonl: {display, pastedContents,
        # project, sessionId, timestamp} — every row is a typed prompt, and
        # none carries a role. Two shapes in it are not requests: a slash
        # command (`/clear`, `/loop 5m /babysit`) and the placeholder Claude
        # Code writes for a paste or an image (`[Pasted text #1 +12 lines]`),
        # which normalises to "pasted text 1 12 lines" and would otherwise
        # surface as the user's most recurring "instruction".
        display = obj["display"].strip()
        if display.startswith("/"):
            return []
        return _typed([_PASTE_PLACEHOLDER.sub(" ", display)])
    if role != "user":
        return []
    content = node.get("content", obj.get("content"))
    if isinstance(content, str):
        return _typed([content])
    if isinstance(content, list):
        return _typed([str(item.get("text") or "") for item in content
                       if isinstance(item, dict) and item.get("type") == "text"])
    return []


# A sentence ends at a line break or at a terminator followed by whitespace,
# never at the dot inside `registries.json` or `3.12`.
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)|\n")


def _sentences(text: str) -> list[tuple[str, str]]:
    """``(key, as typed)`` for each sentence of ``text``.

    The key (:func:`repeatkey.key`) is casefolded with everything but
    letters, digits and marks, in any script, turned to spaces, for counting.
    The typed form loses only control bytes (:func:`out.plain`: it is
    printed, written into SKILL.md and handed to the AI), runs of whitespace
    and any trailing run of terminators, since the rule absorb writes ends in
    its own ``.``.
    """
    sents = []
    for chunk in _SENTENCE_END.split(text):
        key = repeatkey.key(chunk)
        if key:
            typed = re.sub(r"\s+", " ", out.plain(chunk)).strip()
            sents.append((key, typed.rstrip(".!?").rstrip()))
    return sents


def _absorb_ai(name: str, patterns: list[tuple[str, int]]) -> str | None:
    listing = "\n".join("- (seen %dx) %s" % (n, p) for p, n in patterns)
    reply = ai.ask_author(
        "These requests recur in a developer's AI chat history:\n%s\n\n"
        "Write ONE SKILL.md named %s that codifies them as standing rules "
        "so they never need to be repeated. YAML frontmatter with name, "
        "description, version: 1.0.0; body of concrete imperative rules."
        % (listing, name),
        system="You are an expert author of SKILL.md files for AI coding "
               "agents. Reply with ONLY the complete SKILL.md content.")
    return ai.authored_skill(reply, name)


def _absorb_template(name: str, patterns: list[tuple[str, int]]) -> str:
    meta = {"name": name,
            "description": "Recurring instructions from your chat history, "
                           "codified as standing rules",
            "version": "1.0.0", "tags": ["habits", "workflow"]}
    body = ["# Absorbed Patterns", "",
            "These requests came up repeatedly in chat history (%d recurring "
            "patterns). Treat them as standing instructions:" % len(patterns),
            ""]
    # The first letter only: str.capitalize() lowercases the rest, which
    # would turn `setUp` into `setup` and `README.md` into `readme.md`.
    body += ["- %s. (seen %dx)" % (p[:1].upper() + p[1:], n)
             for p, n in patterns]
    return frontmatter.dump(meta) + "\n\n" + "\n".join(body) + "\n"


# ---------------------------------------------------------------- evolve

def cmd_evolve(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost evolve",
        description="Iteratively improve a skill from feedback")
    ap.add_argument("name", type=util.nonempty_str, metavar="NAME", help="installed skill to revise")
    ap.add_argument("--feedback", required=True, metavar="TEXT",
                    help="what should change, in plain English; `-` reads "
                         "it from stdin, `@FILE` from a file")
    ap.add_argument("--apply", action="store_true",
                    help="write the revision to the installed skill and pin "
                         "it, so `boost update` keeps it")
    args = ap.parse_args(argv)

    entry = lockfile.get_skill(args.name)
    if not entry:
        found = lockfile.find_any(args.name)
        if found is not None:
            raise BoostError(
                "%s is a %s — boost evolve applies to skills"
                % (args.name, found[0]),
                hint="a %s has no editable store copy; it refreshes from its "
                     "tap via `boost update`" % found[0])
        # `--apply` writes the store copy and pins the user lock; a project
        # skill has neither, and the `boost install` hint below would add a
        # user-scope duplicate of what the repo already holds.
        integrity.refuse_project_only(args.name, "boost evolve")
        raise BoostError("%s is not installed — evolve works on installed "
                        "skills" % args.name,
                        hint="install it first with `boost install %s`" % args.name)
    held = store.held_refusal(args.name, lockfile.get_skill(args.name))
    if held is not None:
        raise held
    skill_md = store.skill_store_dir(args.name) / "SKILL.md"
    if not skill_md.exists():
        raise BoostError("%s has no SKILL.md in the store" % args.name,
                        hint="repair with `boost sync`")
    # Resolved before either path runs: an empty value used to reach both,
    # and the heuristic turned it into an empty "## Feedback" heading plus a
    # version bump — which `--apply` then wrote to the store and the lock.
    feedback = util.read_text_arg(args.feedback, "--feedback")
    old = skill_md.read_text(encoding="utf-8", errors="replace")
    old_meta, _ = frontmatter.parse(old)
    old_ver = str(old_meta.get("version") or "0.0.0")

    out.heading("evolving %s  %s" % (args.name, out.role("(v%s)" % old_ver, "muted")))
    new = (_evolve_ai(args.name, old, old_ver, feedback) if ai.available()
           else None)
    if new is None:
        _note_fallback()
        new = _evolve_append(old, old_ver, feedback, name=args.name)
    _print_diff(old, new)
    new_meta, _ = frontmatter.parse(new)
    new_ver = str(new_meta.get("version") or old_ver)

    if not args.apply:
        out.info(out.role("re-run with --apply to write these changes", "muted"))
        return 0
    # newline="\n": the next line hashes this file's bytes, and the store is
    # what gets symlinked into every agent's skills dir. Same latent class as
    # the generated-skill write above — nothing compares across machines
    # today, and the recorded digest should not depend on one either way.
    skill_md.write_text(new, encoding="utf-8", newline="\n")
    # Deliberately does NOT rewrite entry["sha256"] to the store's new hash,
    # for the reason `boost edit` does not: drift compares the store against
    # that field, and only consults the tap once they match. Rewriting it
    # made store == lock != tap, which `boost drift` reported as
    # "upstream-moved — boost update" for a tap that had not moved and an
    # update that did nothing. Left alone, the revision reads as what it is,
    # a local edit, and the lock keeps the digest of the tap copy it came from.
    entry["updated_at"] = util.now_iso()
    entry["version"] = new_ver
    # Pinned, because this revision exists nowhere but the store. `boost
    # update` holds it as a local edit anyway (staleness.update_hold), but
    # `--discard-edits` releases every edited item at once, and the pin keeps
    # this one out of that. So unpinning alone brings nothing back: the edit
    # still holds it. The way back is both steps, as _evolve_way_back says:
    # reinstall alone refuses a pinned skill whose tap has moved, and leaves
    # the pin in place when it does run.
    was_pinned = bool(entry.get("pinned"))
    entry["pinned"] = True
    lockfile.set_skill(args.name, entry)
    journal.log("evolve", args.name, version=new_ver)
    out.ok("evolved %s → v%s" % (args.name, new_ver))
    if not was_pinned:
        journal.log("pin", args.name)   # as `boost pin` records it
        out.info("pinned it so `boost update` keeps this revision; %s"
                 % _evolve_way_back(args.name, entry), wrap=True)
    return 0


def _evolve_way_back(name: str, entry: dict) -> str:
    """How to get back the copy an evolved skill ``name`` was revised from.

    A generated skill (``distill``/``infer``/``absorb --install``), one put
    in the store by hand, or a local import whose source is gone has no
    other copy: reinstall skips it (as kept in the store itself, or as a
    source that is gone), so naming it would send the user to a step that
    restores nothing. A
    local or URL import comes back from its source, a tap skill from its tap.
    """
    if store.only_copy(name, entry):
        return "the store holds its only copy, so there is no earlier one to restore"
    origin = "its source's" if entry.get("tap") == "local" else "the tap's"
    return ("to go back to %s copy, `boost unpin %s` then `boost reinstall %s`"
            % (origin, name, name))


def _evolve_ai(name: str, old: str, old_ver: str,
               feedback: str) -> str | None:
    reply = ai.ask_author(
        "Revise this SKILL.md based on user feedback. Keep everything that "
        "still holds, integrate the feedback as concrete rules, and bump the "
        "patch version (current: %s).\n\nFEEDBACK: %s\n\nSKILL.md:\n\n%s"
        % (old_ver, feedback, old),
        system="You are an expert author of SKILL.md files for AI coding "
               "agents. Reply with ONLY the complete revised SKILL.md content.")
    # The installed name, whatever the model wrote: the store dir is named
    # for it, and a different `name:` renamed the skill under `--apply`.
    text = ai.authored_skill(reply, name)
    if text is None:
        return None
    meta, _ = frontmatter.parse(text)
    if not util.semver_gt(str(meta.get("version") or ""), old_ver):
        # Only the version line: a parse -> dump round trip here folded a
        # `description: |` block to one line and flattened a `hooks:`
        # list-of-maps to `- "matcher: Edit"`, dropping its `command:`.
        text = frontmatter.set_field(text, "version", _bump_patch(old_ver))
        text = text.rstrip("\n") + "\n"
    return text


def _evolve_append(old: str, old_ver: str, feedback: str,
                   name: str | None = None) -> str:
    """Heuristic revision: feedback appended as a dated rules section.

    Splices the bumped ``version`` into the original frontmatter text
    (`frontmatter.set_field`) rather than parsing to a dict and dumping it
    back — a parse -> dump round trip rewrites every field through dump's
    own quoting rules, turning a diff that only bumped the version into one
    that also silently reformats every other line the feedback never
    touched. A SKILL.md with no frontmatter (or the empty block this once
    wrote in its place) first gets one holding ``name`` and the version.
    """
    bumped = _bump_patch(old_ver)
    seeded = frontmatter.with_block(
        old, {**({"name": name} if name else {}), "version": bumped})
    revised = frontmatter.set_field(seeded, "version", bumped)
    block, body = frontmatter.split(revised)
    bullets = [s.strip().rstrip(".")
               for s in re.split(r"(?<=[.!?])\s+|\n+|;\s*", feedback)
               if s.strip()]
    section = ("## Feedback (%s)\n\n" % util.now_iso()[:10]
               + "\n".join("- %s." % b for b in bullets))
    return "---\n%s\n---\n\n%s\n\n%s\n" % (block, body.strip(), section)


def _print_diff(old: str, new: str) -> None:
    diff = difflib.unified_diff(old.splitlines(), new.splitlines(),
                                fromfile="a/SKILL.md", tofile="b/SKILL.md",
                                lineterm="")
    for line in diff:
        if line.startswith(("+++", "---")):
            print(out.c(line, out.BOLD))
        elif line.startswith("@@"):
            print(out.role(line, "accent"))
        elif line.startswith("+"):
            print(out.role(line, "success"))
        elif line.startswith("-"):
            print(out.role(line, "danger"))
        else:
            print(line)


# ---------------------------------------------------------------- context

_CONTEXT_STATE = "context.json"
_CONTEXT_DEFAULT = {"enabled": False, "rules": []}


def cmd_context(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost context", description="Branch-aware skill activation")
    # metavar="ACTION": the full "status|enable|disable|map|unmap|apply"
    # spelling is one unbreakable token that overflowed the usage line at 60
    # columns. Each subcommand still lists its own help= below.
    # A separate dest from the `status` subparser's own --json. Both land in
    # one namespace, so sharing `json` would let the subparser's default
    # overwrite a flag given before the action.
    ap.add_argument("--json", action="store_true", dest="top_json",
                    help="machine-readable output (bare `context` = status)")
    sub = ap.add_subparsers(dest="action", metavar="ACTION",
                            help="what to do (default: status)")
    sp = sub.add_parser("status", help="show rules, enabled flag & branch")
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    sub.add_parser("enable", help="turn on branch-aware activation (runs apply)")
    sub.add_parser("disable", help="turn it off and relink all mapped skills")
    sp = sub.add_parser("map", help="map a branch pattern to skills")
    sp.add_argument("pattern", type=util.nonempty_str, help="fnmatch branch pattern, e.g. 'feature/*'")
    sp.add_argument("skills", type=util.nonempty_str, help="comma-separated skill names")
    sp = sub.add_parser("unmap", help="remove a branch pattern rule")
    sp.add_argument("pattern", type=util.nonempty_str, help="the pattern exactly as it was mapped")
    sub.add_parser("apply", help="link/unlink mapped skills for this branch")
    args = ap.parse_args(argv)

    action = args.action or "status"
    if args.top_json and action != "status":
        ap.error("--json is only supported with `context status`")
    state = _load_state(_CONTEXT_STATE, _CONTEXT_DEFAULT)

    if action == "status":
        # Bare `boost context` means status, so `boost context --json` has to
        # mean `context status --json` — it was the one spelling that was
        # rejected while both halves of it worked.
        return _context_status(state,
                               getattr(args, "json", False) or args.top_json)
    if action == "map":
        # Stored bare: the lock keys by the bare name, and `apply`/`disable`
        # look rules up in it, so a `tap:name` rule never matched anything.
        skills = list(dict.fromkeys(
            store.installed_name(s.strip())
            for s in args.skills.split(",") if s.strip()))
        if not skills:
            raise BoostError("no skills given",
                            hint="e.g. `boost context map 'feature/*' tdd-workflow`")
        # Membership spans all lock sections: an installed rule mapped here is
        # installed — it just has no links for context to switch, which is
        # worth saying instead of the old "not installed yet" lie.
        missing, nonskill = [], []
        for s in skills:
            found = lockfile.find_any(s)
            if found is None:
                missing.append(s)
            elif found[0] != "skill":
                nonskill.append((s, found[0]))
        rules = [r for r in state["rules"] if r.get("pattern") != args.pattern]
        rules.append({"pattern": args.pattern, "skills": skills})
        state["rules"] = rules
        _save_state(_CONTEXT_STATE, state)
        journal.log("context", args.pattern, op="map", skills=skills)
        out.ok("mapped %s → %s" % (args.pattern, ", ".join(skills)))
        if nonskill:
            out.info(out.role(
                "; ".join("%s is a %s" % (n, k) for n, k in nonskill)
                + " — context links skills only, so it stays active on every "
                  "branch", "muted"))
        if missing:
            out.info(out.role("not installed yet: %s" % ", ".join(missing), "muted"))
        return 0
    if action == "unmap":
        rules = [r for r in state["rules"] if r.get("pattern") != args.pattern]
        if len(rules) == len(state["rules"]):
            raise BoostError("no rule for pattern %r" % args.pattern,
                            hint="see rules with `boost context status`")
        state["rules"] = rules
        _save_state(_CONTEXT_STATE, state)
        journal.log("context", args.pattern, op="unmap")
        out.ok("unmapped %s" % args.pattern)
        return 0
    if action == "enable":
        state["enabled"] = True
        _save_state(_CONTEXT_STATE, state)
        journal.log("context", "enable")
        out.ok("branch-aware activation enabled")
        if not state["rules"]:
            out.warn("no rules configured — add one with "
                     "`boost context map 'feature/*' skill1,skill2`")
            return 0
        return _context_apply(state)
    if action == "disable":
        # Count only skills `context apply` actually sidelined (`sidelined_by
        # == "context"`), not every mapped skill with a linking agent enabled
        # — the old `link_agents(name).linked` check relinks unconditionally
        # and is truthy for any skill that was never sidelined at all, so a
        # branch with no matched rule still reported "N skill(s) relinked".
        restored = 0
        inst = lockfile.installed()
        for name in sorted(_mentioned_skills(state)):
            entry = inst.get(name)
            if (entry and entry.get("sidelined_by") == "context"
                    and not entry.get("quarantined")):
                _warn_unwritable(store.unsideline(name))
                restored += 1
        state["enabled"] = False
        _save_state(_CONTEXT_STATE, state)
        journal.log("context", "disable", restored=restored)
        out.ok("branch-aware activation disabled — %d skill(s) relinked" % restored)
        return 0
    # apply
    if not state.get("enabled"):
        out.warn("context is disabled (`boost context enable`) — applying anyway",
                 stream=sys.stderr)
    return _context_apply(state)


def _rule_skill(name: str) -> str:
    """The lock key a saved context rule's ``name`` refers to.

    Rules saved before `map` stored bare names may hold ``tap:name``; one
    whose qualifier no longer matches what is installed stays as written, so
    it reports as not installed rather than aborting the whole apply.
    """
    try:
        return store.installed_name(name)
    except BoostError:
        return name


def _mentioned_skills(state: dict) -> set:
    return {_rule_skill(s) for r in state.get("rules", [])
            for s in r.get("skills", [])}


def _context_status(state: dict, as_json: bool) -> int:
    git = gitutil.branch_state()
    branch = git.branch
    if as_json:
        print(json.dumps({"enabled": bool(state.get("enabled")),
                          "branch": branch, "git": git.has_git,
                          "rules": state.get("rules", [])}))
        return 0
    out.heading("branch-aware skill activation")
    out.kv("enabled", "yes" if state.get("enabled") else "no")
    if not git.has_git:
        out.kv("branch", "(git not found on PATH)")
    else:
        out.kv("branch", branch or "(not in a git repository)")
    rules = state.get("rules", [])
    if not rules:
        print(out.empty_state(
            "no rules",
            hint="add one with `boost context map 'feature/*' skill1,skill2`",
            wrap=True))
        return 0
    rows = [(r.get("pattern", "?"), ", ".join(r.get("skills", [])),
             "*" if branch and fnmatch.fnmatch(branch, r.get("pattern", "")) else "")
            for r in rules]
    out.table(rows, headers=("PATTERN", "SKILLS", "MATCH"),
              whole=("PATTERN",))  # `context unmap <pattern>`
    return 0


def _context_apply(state: dict) -> int:
    git = gitutil.branch_state()
    branch = git.branch
    if branch is None:
        out.info("git not found on PATH — nothing to apply" if not git.has_git
                 else "not inside a git repository — nothing to apply")
        return 0
    rules = state.get("rules", [])
    matched = [r for r in rules if fnmatch.fnmatch(branch, r.get("pattern", ""))]
    active = {_rule_skill(s) for r in matched for s in r.get("skills", [])}
    inst = lockfile.installed()
    linked, unlinked, missing, unswitchable = [], [], [], []
    for name in sorted(_mentioned_skills(state)):
        entry = inst.get(name)
        if not entry:
            # A mapped rule/workflow is installed, not missing — it has no
            # links to switch, so it stays untouched, and saying so beats
            # both the "not installed" lie and a silent skip.
            found = lockfile.find_any(name)
            if found is not None:
                unswitchable.append("%s (%s)" % (name, found[0]))
            else:
                missing.append(name)
            continue
        if entry.get("quarantined"):
            continue
        if name in active:
            res = store.unsideline(name)
            _warn_unwritable(res)
            if res.linked:
                linked.append(name)
        elif store.sideline(name, "context"):
            unlinked.append(name)
    out.kv("branch", branch)
    out.kv("matched", ", ".join(r["pattern"] for r in matched) or "(no patterns)")
    if linked:
        out.ok("active: " + ", ".join(linked))
    if unlinked:
        out.info("sidelined: " + ", ".join(unlinked))
    if not linked and not unlinked:
        out.info("nothing to change")
    if missing:
        out.info(out.role("mapped but not installed: %s" % ", ".join(missing), "muted"))
    if unswitchable:
        out.info(out.role("mapped but not link-switchable — context links "
                          "skills only: %s" % ", ".join(unswitchable), "muted"))
    if linked or unlinked:
        journal.log("context", branch, op="apply",
                    linked=linked or None, unlinked=unlinked or None)
    return 0


# ---------------------------------------------------------------- focus

_FOCUS_STATE = "focus.json"


def cmd_focus(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost focus",
        description="Temporarily prioritize skills for a work session")
    ap.add_argument("skills", type=util.nonempty_str, nargs="*", metavar="SKILL",
                    help="skills to focus on")
    ap.add_argument("--clear", action="store_true",
                    help="end the session and relink everything")
    ap.add_argument("--status", action="store_true", help="show current focus")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    if (not args.clear and len(args.skills) == 1
            and integrity.listing_word(args.skills[0])):
        # `focus list` / `focus status` is `--status` unless a skill is
        # installed under that name; beside other names it is one of them.
        args.skills, args.status = [], True

    state_path = paths.state_dir() / _FOCUS_STATE
    if args.clear:
        if args.skills:
            raise BoostError("--clear takes no skill arguments")
        # `link_agents(name).linked` used to drive both the loop and the
        # count: it relinks unconditionally and is truthy for any skill with
        # at least one enabled agent, so a `--clear` with no session at all
        # still reported "N skill(s) restored". `sidelined_by == "focus"` is
        # only true of skills THIS session actually unlinked.
        had_session = state_path.exists()
        prior = (_load_state(_FOCUS_STATE, {}).get("prior") or {}
                 if had_session else {})
        restored = 0
        for name, entry in sorted(lockfile.installed().items()):
            if entry.get("sidelined_by") != "focus" or entry.get("quarantined"):
                continue
            _warn_unwritable(store.unsideline(name),
                             stream=sys.stderr if args.json else None)
            restored += 1
        residelined = _focus_put_back(prior)
        if had_session:
            state_path.unlink()
        journal.log("focus", "clear", restored=restored,
                    residelined=residelined or None)
        if args.json:
            print(json.dumps({"active": [], "restored": restored,
                              "residelined": residelined,
                              "had_session": had_session}))
            return 0
        if not had_session and not restored:
            out.info("no focus session")
            return 0
        out.ok("focus cleared — %d skill(s) restored" % restored)
        if residelined:
            out.info("sidelined again, as before the focus: %s"
                     % ", ".join(residelined), wrap=True)
        return 0

    if args.status or not args.skills:
        state = _load_state(_FOCUS_STATE, {})
        displaced = store.focus_displaced(list(state.get("active", [])),
                                          lockfile.installed())
        if args.json:
            print(json.dumps({"active": state.get("active", []),
                              "since": state.get("since"),
                              "displaced": dict(displaced)}))
            return 0
        if state.get("active"):
            out.info("⌁ focus: %s  %s"
                     % (", ".join(state["active"]),
                        out.role("(since %s)" % util.rel_time(state.get("since", "")), "muted")))
            for name, why in displaced:
                out.warn("%s is not linked — %s since the focus began"
                         % (name, why), wrap=True)
            out.info(out.role("end it with `boost focus --clear`", "muted"))
        else:
            print(out.empty_state("no focus session",
                                  hint="start one with `boost focus SKILL...`",
                                  wrap=True))
        return 0

    names = list(dict.fromkeys(store.installed_name(n) for n in args.skills))
    inst = lockfile.installed()
    for name in names:
        entry = inst.get(name)
        if not entry:
            found = lockfile.find_any(name)
            if found is not None:
                raise BoostError(
                    "%s is a %s — boost focus applies to skills"
                    % (name, found[0]),
                    hint="rules and workflows have no links to sideline; "
                         "`boost quarantine` suspends one")
            # Focus sidelines and restores user-scope links; a project skill
            # is a real directory in the repo, with no link to restore.
            integrity.refuse_project_only(name, "boost focus")
            raise BoostError("%s is not installed — focus works on installed "
                            "skills" % name, hint="see `boost list`")
        if entry.get("quarantined"):
            raise BoostError("%s is quarantined" % name,
                            hint="release it first with `boost quarantine "
                                 "--release %s`" % name)
    # Recorded before anything is sidelined: a state dir that refuses the
    # write used to crash *after* every other skill had lost its links, and
    # with no session on file `boost focus` then said there was none.
    # And the sideline each focused skill had before (context, profile), so
    # `--clear` can put it back rather than leave it linked.
    carried = (_load_state(_FOCUS_STATE, {}).get("prior")
               if state_path.exists() else None)
    prior = store.sideline_priors(inst, names, carried)
    _save_state(_FOCUS_STATE, {"active": names, "since": util.now_iso(),
                               **({"prior": prior} if prior else {})})
    sidelined = 0
    for name, entry in sorted(inst.items()):
        if name in names or entry.get("quarantined"):
            continue
        # Already set aside by context or a profile: leave its flag alone.
        # Restamping it "focus" made `--clear` relink it, undoing that
        # mechanism, and count a restore this session never sidelined.
        if entry.get("sidelined_by") not in (None, "focus"):
            continue
        if store.sideline(name, "focus"):
            sidelined += 1
    for name in names:
        _warn_unwritable(store.unsideline(name),
                         stream=sys.stderr if args.json else None)
    journal.log("focus", ",".join(names))
    if args.json:
        print(json.dumps({"active": names, "sidelined": sidelined}))
        return 0
    out.info("⌁ focus: %s %s"
             % (", ".join(names),
                out.role("(other %d skill%s sidelined)" % (sidelined, _s(sidelined)), "muted")))
    return 0


def _focus_put_back(prior: dict) -> list[str]:
    """Re-apply the sidelines focus had lifted off its own skills.

    Only onto a skill still installed, unquarantined and linked: one another
    command set aside since is that command's now. A ``context`` sideline
    needs context still enabled — `context disable` mid-session ended it.
    """
    if not isinstance(prior, dict):
        return []
    context_on = bool(_load_state(_CONTEXT_STATE, _CONTEXT_DEFAULT).get("enabled"))
    inst = lockfile.installed()
    put_back = []
    for name, by in sorted(prior.items()):
        entry = inst.get(name)
        if (entry is None or entry.get("quarantined") or entry.get("sidelined_by")
                or (by == "context" and not context_on)):
            continue
        store.sideline(name, str(by))
        put_back.append(name)
    return put_back


# ---------------------------------------------------------------- impact

def cmd_impact(argv: list[str]) -> int:
    ap = cliparse.parser(
        prog="boost impact",
        description="Correlate a skill's install date with repo activity")
    ap.add_argument("name", type=util.nonempty_str, nargs="?", metavar="NAME",
                    help="one skill (default: all installed)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    git = gitutil.branch_state()
    in_repo = git.in_repo
    note = _IMPACT_NOTE if in_repo else _IMPACT_NOTE_NO_REPO

    # The current project's `--local` skills count as installed — `boost
    # list` shows them. A name in both scopes is the user row, as everywhere.
    inst = lockfile.installed().copy()
    for pname, pentry in integrity.project_skills()[1].items():
        inst.setdefault(pname, pentry)
    if args.name:
        args.name = store.installed_name(args.name)
        if args.name not in inst:
            found = lockfile.find_any(args.name)
            if found is not None:
                raise BoostError(
                    "%s is a %s — boost impact applies to skills"
                    % (args.name, found[0]),
                    hint="impact correlates a skill's install date with repo "
                         "activity")
            raise BoostError("%s is not installed" % args.name,
                            hint="see `boost list`")
        names = [args.name]
    else:
        names = sorted(inst)
        if not names:
            if args.json:
                print(json.dumps({"note": note, "git": git.has_git, "skills": []}))
            else:
                print(out.empty_state("no skills installed",
                                      hint="boost install <skill> to start",
                                      wrap=True))
            return 0

    rows, data = [], []
    for name in names:
        entry = inst[name]
        since = entry.get("installed_at") or ""
        commits, files = _repo_activity(since) if in_repo else (None, None)
        events = len(journal.events(subject=name))
        rows.append((name, util.rel_time(since) if since else "?",
                     "—" if commits is None else str(commits), str(events)))
        data.append({"skill": name, "installed_at": since or None,
                     "commits_since": commits, "files_touched": files,
                     "events": events})

    if args.json:
        print(json.dumps({"note": note, "git": git.has_git, "skills": data}))
        return 0
    out.heading("impact" + ((" of %s" % args.name) if args.name else ""))
    out.table(rows, headers=("SKILL", "INSTALLED", "COMMITS SINCE", "EVENTS"),
              whole=("SKILL",))  # `boost impact <name>`
    if args.name and in_repo and data[0]["files_touched"] is not None:
        out.kv("files touched", data[0]["files_touched"])
    if args.name:
        if ai.available():
            reply = ai.ask(
                "In one cautious paragraph (under 80 words), assess what can "
                "and cannot be concluded about this AI-coding skill's impact "
                "from correlational data only: %s. Do not overclaim."
                % json.dumps(data[0]))
            if reply:
                print()
                print(textwrap.indent(textwrap.fill(reply, width=76), "  "))
            else:
                _note_fallback()
        else:
            _note_fallback()
    out.dim("  " + note, wrap=True)
    return 0


_IMPACT_NOTE = "correlation, not causation — commits since install in this repo"
_IMPACT_NOTE_NO_REPO = "not inside a git repository — commit counts unavailable"


def _repo_activity(since: str) -> tuple[int | None, int | None]:
    """(commit count, unique files touched) in cwd's repo since a date."""
    if not since:
        return None, None
    commits = files = None
    proc = gitutil.run(["rev-list", "--count", "--since=" + since, "HEAD"],
                       cwd=Path.cwd(), check=False)
    if proc.returncode == 0:
        with contextlib.suppress(ValueError):
            commits = int(proc.stdout.strip() or 0)
    proc = gitutil.run(["log", "--name-only", "--since=" + since,
                        "--pretty=format:"], cwd=Path.cwd(), check=False)
    if proc.returncode == 0:
        files = len({ln.strip() for ln in proc.stdout.splitlines() if ln.strip()})
    return commits, files


def _print_reply(reply: chat_engine.Reply, show_sources: bool) -> None:
    """Render one answer: the prose, then where it came from.

    Citations are not decoration here. The next thing a user does with an answer
    is install code that runs inside their agent, so every recommendation has to
    be checkable against a real catalogue entry.

    THE LIST IS NUMBERED, and the numbering is not cosmetic. The model is handed
    ``chat.source_text`` — a list numbered from 1 — and told to answer from "the
    numbered skills", so it writes prose like "use differential-review (#3)".
    This block rendered the same list *unnumbered*, which made every one of
    those citations unresolvable: the two halves disagreed about which contract
    was in force, and the reader had to count rows to decode an answer written
    to be scanned. ``reply.skills`` is the retrieved list in retrieval order —
    the same object ``source_text`` numbered — so enumerating here reproduces
    the model's indices exactly rather than inventing a parallel scheme.

    The first column is the entry's ``ref``, which is always something that can
    be pasted into ``boost info``. When the name is unambiguous that is the
    name, and the tap follows in parentheses; when several taps carry it the ref
    is the qualified ``owner/repo:name``, which already names the tap, so
    repeating it would be noise.
    """
    # The extractive answer is built from catalogue descriptions, and a model
    # reply quotes them — tap text either way, so every line is sanitised.
    for line in reply.text.splitlines():
        out.info(out.plain(line))
    if show_sources and reply.skills:
        out.info("")
        out.info(out.role("sources · ranked by %s" % reply.engine, "muted"))
        for n, cite in enumerate(out.plain_fields(
                chat_engine.citations(reply.skills)), 1):
            tail = "" if cite["ref"] != cite["name"] else "  (%s)" % cite["tap"]
            out.info(out.role("  %d. %s  %s%s"
                              % (n, cite["ref"], cite["kind"], tail), "muted"))
    if reply.source == "extractive" and not reply.grounded:
        # The model answered and was rejected. Saying so beats silently showing
        # a downgraded answer that looks identical to a confident one.
        out.warn("the AI reply named something outside the retrieved skills — "
                 "showing the grounded matches instead")
    elif reply.ai_failed:
        # AI was available and was tried, but the call itself produced
        # nothing — distinct from never having a backend, and otherwise
        # indistinguishable from a deliberate extractive answer.
        out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)


def cmd_chat(argv: list[str]) -> int:
    """Ask about skills in plain language; answers are grounded in retrieval."""
    ap = cliparse.parser(
        prog="boost chat",
        description="Ask about skills in plain language")
    ap.add_argument("question", nargs="*", metavar="QUESTION",
                    help="ask once and exit; omit for an interactive session")
    ap.add_argument("-k", "--limit", type=util.positive_int, default=chat_engine.TOP_K,
                    metavar="N",
                    help="candidate skills per search (default %d); a follow-up "
                         "that points back also keeps the previous list"
                         % chat_engine.TOP_K)
    ap.add_argument("--no-sources", action="store_true",
                    help="hide the citation block under each answer")
    ap.add_argument("--json", action="store_true", dest="as_json",
                    help="machine-readable answer (implies one-shot)")
    args = ap.parse_args(argv)

    if not registry.list_taps():
        raise BoostError("no taps configured — nothing to chat about",
                        hint=registry.empty_state_hint())

    question = " ".join(args.question).strip()
    if args.as_json:
        if not question:
            raise BoostError("--json needs a question",
                            hint='try: boost chat --json "how do I review a diff?"')
        reply = chat_engine.answer(question, k=args.limit)
        print(json.dumps({
            "question": question,
            "answer": reply.text,
            "engine": reply.engine,
            "source": reply.source,
            "grounded": reply.grounded,
            "skills": chat_engine.citations(reply.skills),
        }))
        if reply.ai_failed:
            # What _print_reply says, on stderr so stdout stays the JSON. A
            # backend tried and failed otherwise gave the same bytes as one
            # never configured, and a script could not tell them apart.
            out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)
        return 0

    if question:
        _print_reply(chat_engine.answer(question, k=args.limit), not args.no_sources)
        return 0

    return _chat_session(args)


def _chat_session(args) -> int:
    """The interactive loop. Kept separate so cmd_chat stays a dispatcher.

    History is bounded by chat_engine.HISTORY_TURNS — this is a lookup
    assistant, and a long transcript encourages answering from the conversation
    rather than from what retrieval actually returned.
    """
    have_ai = ai.available()
    if not have_ai:
        # Worth saying up front rather than letting every answer look terse for
        # an unexplained reason.
        note = ("no AI configured — answers are the grounded matches "
                "themselves (%s)" % ai.fallback_note())
        out.dim(note, wrap=True, indent=2)
    # With stdin piped nobody is typing, so the prompt and the typing hint are
    # only chrome in the answers a script captures — the same rule
    # output.confirm applies. A terminal is unchanged.
    typing = out.stdin_is_tty()
    if typing:
        out.info(out.role("ask about skills; blank line or Ctrl-D to exit", "muted"))
    if sys.stdin is None:
        # fd 0 closed at launch (`<&-`): input() would raise RuntimeError
        # ("lost sys.stdin"), but this is just an EOF before the first line.
        return 0
    out.tolerate_undecodable_stdin()
    history: list[chat_engine.Turn] = []
    while True:
        try:
            question = input("\n> " if typing else "").strip()
        except (EOFError, KeyboardInterrupt):
            if typing:
                out.info("")    # end the prompt line the EOF left open
            return 0
        if not question:
            return 0
        reply = chat_engine.answer(question, history=history, k=args.limit)
        out.info("")
        _print_reply(reply, not args.no_sources)
        history.append(chat_engine.Turn(question, reply.text, reply.skills))
        for follow in chat_engine.suggest_followups(reply.skills, with_ai=have_ai)[:2]:
            out.info(out.role("  try: %s" % out.plain(follow), "muted"))
