# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""What an install just wrote, scanned once and rendered for any front end.

boost installs Markdown that an agent then executes, so every install is scanned
for prompt-injection patterns (:mod:`.injectscan`) and embedded credentials
(:mod:`.secretscan`). That wiring used to live entirely in the command layer,
which meant it ran only on the path that remembered to call it: ``boost
install`` warned, and the MCP ``boost_install`` tool installed the same content
in silence — the one path with **no human reading a terminal**, driven by an
agent that had just been told to go find and install skills on its own.

Putting the scan here makes it a property of installing rather than a property
of the CLI, so a new front end gets it by calling one function instead of by
remembering a two-step ritual.

Advisory, never blocking: this reports, the caller decides. Nothing here writes
to a terminal — the CLI renders these through ``output.warn`` and the MCP server
folds them into its reply text.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
from contextlib import suppress
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from ..errors import BoostError
from . import injectscan, secretscan

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids a runtime cycle
    from .store import InstallResult

SKILL_MD = "SKILL.md"

#: What gets read under a skill directory besides SKILL.md: everything worth
#: reading for a shell-out, a fetched script, or a prompt-injection string. Not
#: "every UTF-8 file" — a vendored data file or lockfile would just be noise —
#: but wide enough that a NOTES.md, a references/*.md or a hidden .js helper is
#: not invisible. Shared by install and `boost audit`, so the two can never
#: disagree about which bytes were looked at.
SCAN_SUFFIXES = frozenset({".sh", ".py", ".md", ".js", ".ts", ".rb", ".ps1"})

_RANK = {"high": 0, "medium": 1, "low": 2}

# How many individual findings each scanner quotes. The headline always carries
# the true total, so this caps noise without hiding scale.
MAX_DETAIL = 3

INJECTION = "injection"
# S105 is a false positive on the next line: this is the *name of a scanner*,
# used as a dict-style key, not a credential.
SECRET = "secret"  # noqa: S105

# (name, module, headline template). The templates are the exact strings the CLI
# has always printed — tests assert on them, and more importantly users have
# learned to recognise them, so both front ends say the same thing.
_SCANNERS = (
    (INJECTION, injectscan,
     "%s: %d suspicious pattern%s in %s (%s) — review before use"),
    (SECRET, secretscan,
     "%s: %d possible secret%s in %s (%s) — do not commit"),
)


class Report(NamedTuple):
    """One scanner's verdict on one install. Only produced when it found
    something — an empty report is expressed by not returning one."""
    scanner: str        # INJECTION or SECRET
    severity: str       # worst severity present
    # Named `total`, not `count`: a NamedTuple field called `count` would shadow
    # `tuple.count` and change the type of an inherited method.
    total: int          # all findings, not just the ones quoted in `details`
    headline: str
    details: list[str]  # up to MAX_DETAIL "SKILL.md:L12 [high] desc" lines


class Located(NamedTuple):
    """A scanner finding plus the file it was found in.

    The last five fields are the scanners' own ``Finding`` fields in the same
    order, so ``Located(path, *finding)`` builds one and ``worst_severity``
    reads it unchanged. ``path`` is relative to the skill directory (POSIX
    separators), or ``""`` for a rule/workflow, which is one file.
    """
    path: str
    rule_id: str
    severity: str
    line: int
    snippet: str
    description: str


def skill_files(sdir: Path) -> list[tuple[str, Path]]:
    """``(relative posix path, path)`` for every file a scan reads under a
    skill directory: SKILL.md first, then each SCAN_SUFFIXES file sorted by
    its path components as strings, so the order is the same on every
    platform (a Windows path sorts without case, which put ``sub/notes.md``
    before ``sub/SKILL.md`` there and nowhere else). Empty when ``sdir`` is
    not a directory.

    Only the top-level SKILL.md is special, and only in being listed first:
    one further down (``docs/SKILL.md``, or each skill of a ``skills/`` dir
    audited as a path) is Markdown the copy carries like any other, so it is
    read. When that nested file is also a catalog item of its own, its
    findings are reported under both: installing the parent lands it, and
    folding it into one of the two would hide it from an audit of the other.

    Each file is read once, under the first of its names in that order: a
    link inside the skill (``CLAUDE.md -> AGENTS.md``) is the file it leads
    to, which every finding in it was counted under twice. A directory
    link is not walked, its target being read where it is. Two links to
    one file outside the skill are two files here only after a copy has
    landed them as two, and then each is read.
    """
    if not sdir.is_dir():
        return []
    top = sdir / SKILL_MD
    files = [top] if top.is_file() else []
    files += [p for p in sorted(sdir.rglob("*"), key=lambda p: p.parts)
              if p.is_file() and p.suffix in SCAN_SUFFIXES and p != top]
    seen: set[str] = set()
    listed = []
    for p in files:
        real = os.path.realpath(p)
        if real not in seen:
            seen.add(real)
            listed.append((p.relative_to(sdir).as_posix(), p))
    return listed


#: How a TARGET spelled as a relative path starts (``.hidden`` is a name).
# A leading slash or backslash is rooted on every platform: Windows does not
# call `/abs/x` absolute (it has no drive), and no catalog name starts with one.
_PATH_SPELLINGS = ("./", "../", ".\\", "..\\", "~", "/", "\\")


def spelled_as_path(target: str) -> bool:
    """True when a TARGET can only mean a path: absolute, rooted, or starting
    ``./``, ``../`` or ``~``. ``docs`` or ``frontend/test`` may be a path
    here and a catalog item too, which the caller has to settle."""
    return Path(target).is_absolute() or target.startswith(_PATH_SPELLINGS)


def local_target(target: str) -> Path | None:
    """The file or directory a ``boost audit`` TARGET names on disk, or None
    when it names a catalog item.

    A target that exists on disk is that path, and so is one spelled as a
    path (absolute, or starting ``./``, ``../`` or ``~``) whether or not
    anything is there, so a mistyped path is reported as a missing path rather
    than as a missing skill. Everything else is for the catalog: ``name``,
    ``tap:name``, ``owner/repo:name`` and a namespaced workflow such as
    ``frontend/test``. That is narrower than ``catalog.is_path_target``,
    which calls anything with a ``/`` a path.
    """
    p = Path(target)
    with suppress(RuntimeError):   # `~nobody/x`: no such user to expand
        p = p.expanduser()
    if p.exists() or spelled_as_path(target):
        return p
    return None


def target_files(p: Path) -> tuple[Path, list[tuple[str, Path]]]:
    """``(root, files)`` an audit of the local path ``p`` reads.

    A directory is read as a skill (:func:`skill_files`), and so is the
    directory of a ``SKILL.md`` named directly, since its scripts are part of
    what an agent runs. Any other file is read alone, whatever its suffix: it
    was named, so it is not a vendored data file. ``files`` is empty when
    nothing is there to read.
    """
    if p.is_file() and p.name == SKILL_MD:
        p = p.parent
    if p.is_file():
        return p, [(p.name, p)]
    return p, skill_files(p)


def content_label(res: InstallResult, paths=()) -> str:
    """What was scanned, for the headline. Rules and workflows ship a single
    file, so they are named by kind. A skill is named by the one file its
    findings are in (SKILL.md when there are none), or by a count of files."""
    if res.kind != "skill":
        return "%s content" % res.kind
    distinct = sorted(set(paths))
    if len(distinct) > 1:
        return "%d files" % len(distinct)
    return distinct[0] if distinct else SKILL_MD


def findings_for(res: InstallResult, scanner) -> list[Located]:
    """`scanner`'s findings for the content boost just installed, worst-first.

    Skills scan SKILL.md plus every SCAN_SUFFIXES file under the skill dir —
    a ``curl | sh`` in scripts/ or an injection in references/ is installed
    content the agent can be told to run or read. Rules and workflows scan the
    raw source (``res.scan_text``) — the exact Markdown that landed, not a
    non-existent SKILL.md under the dest file.
    """
    if res.scan_text is not None:
        return [Located("", *f) for f in scanner.scan_text(res.scan_text)]
    found: list[tuple[int, Located]] = []
    for order, (rel, path) in enumerate(skill_files(res.dest)):
        found.extend((order, Located(rel, *f)) for f in scanner.scan_file(path))
    # Worst-first ACROSS files, before any caller caps the list: a HIGH in
    # scripts/ must not hide behind three lows in SKILL.md.
    found.sort(key=lambda t: (_RANK.get(t[1].severity, 3), t[0], t[1].line,
                              t[1].rule_id))
    return [loc for _order, loc in found]


def detail_line(f: Located) -> str:
    """``scripts/setup.sh:L2 [high] description`` — or ``L2 [high] …`` for a
    rule/workflow, which has no path within it to name."""
    where = "%s:L%d" % (f.path, f.line) if f.path else "L%d" % f.line
    return "%s [%s] %s" % (where, f.severity, f.description)


def scan(res: InstallResult, *only: str) -> list[Report]:
    """Reports for `res`, worst-first within each scanner, empty when clean.

    `only` restricts to named scanners (``INJECTION`` / ``SECRET``); with no
    argument both run. The filter exists so the CLI can keep warning about
    injection and secrets as two separate steps without scanning twice.
    """
    reports = []
    for name, scanner, template in _SCANNERS:
        if only and name not in only:
            continue
        found = findings_for(res, scanner)
        if not found:
            continue
        worst = scanner.worst_severity(found)
        reports.append(Report(
            scanner=name,
            severity=worst,
            total=len(found),
            headline=template % (res.name, len(found),
                                 "" if len(found) == 1 else "s",
                                 content_label(res, [f.path for f in found]),
                                 worst),
            details=[detail_line(f) for f in found[:MAX_DETAIL]],
        ))
    return reports


def as_lines(reports: list[Report]) -> list[str]:
    """Flatten reports into plain indented text, for a surface with no colour
    and no terminal — the MCP reply, a log line, a file."""
    lines: list[str] = []
    for rep in reports:
        lines.append(rep.headline)
        lines.extend("  " + d for d in rep.details)
    return lines


# --- `boost audit`: one item, every copy an agent loads --------------------
#
# A project skill is a real directory per agent; a rule or workflow is written
# once per agent (a CLAUDE.md/GEMINI.md block, a Cursor or Windsurf file, a
# rendered command, a workflow's skill copy). Audit read the first copy and
# stopped, so a payload added to any other one passed while `verify` called the
# item modified. Every copy is scanned now; the merge below is what keeps a
# clean install's report exactly what one copy printed.

#: The digest of a materialized copy holding exactly what boost writes for its
#: row from the installed source (``store.installed_row_texts``). A rule's
#: CLAUDE.md block and its Cursor file are different text from one source, as
#: is a Gemini TOML command, so comparing their own hashes would call a clean
#: install two texts; collapsing the renderings of one source is what lets the
#: first stand for all of them. Only that source: a copy an update did not
#: write still matches its own row's old hash, and is scanned as itself.
AS_INSTALLED = "as-installed"


class Hit(NamedTuple):
    """One audit finding in one copy of an installed item.

    ``snippet`` is its whole line, trimmed (from where it opens, for an HTML
    comment): what tells two findings apart. The table and SARIF print its
    first :data:`SNIPPET_CHARS` characters."""
    severity: str
    label: str
    part: str       # file within the copy (a skill's SKILL.md), "" for one file
    line: int
    snippet: str


class Copy(NamedTuple):
    """One copy of an installed item, and what the audit found in it.

    ``digest`` is equal for copies holding the same content. ``plain`` names
    the copy's file when every copy agrees (``""`` for a skill directory,
    ``"rule CLAUDE.md"``); ``located`` names which copy it is, for when they
    do not (``".cursor/skills/x/"``, ``"rule ~/.gemini/GEMINI.md"``).
    ``root`` is where the copy is, as a path a hit's ``part`` is appended to:
    relative to the repo for a project copy (``".cursor/skills/x/"``), else
    under ``~`` (``"~/.agents/skills/x/"``, ``"~/.claude/CLAUDE.md"``).
    ``offset`` is how many lines of that file precede the scanned text: a
    CLAUDE.md block is scanned alone and its hits count from the block.
    """
    digest: str
    plain: str
    located: str
    hits: Sequence[Hit]
    root: str = ""
    offset: int = 0


#: The keys of one finding as `boost audit` prints and dumps it.
#: :func:`merge_located` adds ``at``, ``line`` and ``text`` to them, and
#: :func:`stamp_fingerprints` adds ``fingerprint``; none of those four is
#: printed.
FINDING_KEYS = ("severity", "label", "file", "snippet")

#: How much of a finding's line `boost audit` prints, in its table and in a
#: SARIF message. Display only: the whole line (``text``) is what a baseline
#: fingerprints, so a different command past this column is a new finding.
SNIPPET_CHARS = 90


def whole_lines(text: str,
                findings: Sequence[injectscan.Finding]) -> list[str]:
    """Each injectscan finding in ``text`` with its snippet run on to the end
    of its line.

    injectscan quotes 200 characters, and a baseline must tell apart two lines
    that differ after that. A line rule numbers lines as ``splitlines`` does
    and quotes its line trimmed; the HTML-comment rule counts newlines and
    quotes from where the comment opens. Either way the snippet starts what
    is returned. A snippet that is not on its line, which neither rule
    produces, is returned as it is. A leading BOM, which injectscan drops,
    is before the snippet on line 1, so it is never part of what is returned.
    """
    layouts = (text.splitlines(), text.split("\n"))
    out = []
    for f in findings:
        lines = layouts[f.rule_id == injectscan.HTML_COMMENT_DIRECTIVE.id]
        line = lines[f.line - 1] if 0 < f.line <= len(lines) else ""
        at = line.find(f.snippet)
        out.append(line[at:].rstrip() if at >= 0 else f.snippet)
    return out


def files_digest(parts: Sequence[tuple[str, str]]) -> str:
    """A sha256 over ``(relative path, text)`` pairs, in order, unambiguous."""
    blob = json.dumps([list(p) for p in parts])
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def materialized_digest(text: str, expected: str | None) -> str:
    """A materialized copy's digest: :data:`AS_INSTALLED` when ``text`` is
    ``expected``, what boost writes for its row from the installed source,
    else the text's own sha256. ``expected`` is None when that source is gone:
    nothing then vouches for a copy, so each is read as its own text."""
    if expected is not None and text == expected:
        return AS_INSTALLED
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def merge_copies(copies: Sequence[Copy]) -> list[dict]:
    """One item's audit findings over every copy an agent loads.

    A copy whose digest was already seen is skipped, so identical copies are
    one scan. When the rest all report the same findings — by severity, label,
    file part and whole line, not line number — the first copy's are returned
    as one copy's always were. When they differ, each finding is reported once, at
    the first copy that has it, and every file is named by its copy.
    """
    return [{k: f[k] for k in FINDING_KEYS} for f in merge_located(copies)]


def merge_located(copies: Sequence[Copy]) -> list[dict]:
    """:func:`merge_copies`, each finding also carrying where it is: ``at``,
    the path of its file (the copy's ``root`` plus the hit's part), ``line``,
    its line in that file, and ``text``, its whole line. ``file`` is display
    text and names no item (``SKILL.md:3`` is every skill's), and ``snippet``
    is cut for display, so a finding is located and fingerprinted from these.
    """
    distinct: list[Copy] = []
    seen: set[str] = set()
    for c in copies:
        if c.digest not in seen:
            seen.add(c.digest)
            distinct.append(c)
    keysets = [{_hit_key(h) for h in c.hits} for c in distinct]
    agree = all(k == keysets[0] for k in keysets)
    found: list[dict] = []
    reported: set[tuple[str, str, str, str]] = set()
    for c in distinct:   # copies that agree add nothing after the first
        found.extend({"severity": h.severity, "label": h.label,
                      "file": "%s%s:%d" % (c.plain if agree else c.located,
                                           h.part, h.line),
                      "snippet": h.snippet[:SNIPPET_CHARS],
                      "at": c.root + h.part, "line": h.line + c.offset,
                      "text": h.snippet}
                     for h in c.hits if _hit_key(h) not in reported)
        reported |= {_hit_key(h) for h in c.hits}
    return found


def _hit_key(h: Hit) -> tuple[str, str, str, str]:
    return (h.part, h.severity, h.label, h.snippet)


# --- `boost audit --baseline`: findings a team has accepted -----------------
#
# `boost audit` exits 1 on any HIGH or MED, and about one catalogue skill in
# twenty draws a HIGH, so a repo running it in CI was red for good or had it
# switched off. A baseline holds the fingerprints of accepted findings and the
# audit then fails only on one it does not hold. A fingerprint is the label,
# the file and the whole line with its whitespace normalised: not the line
# number, so a moved line is the same finding; not the 90 characters audit
# prints, so a different command past that column is a new one; and a path
# that is relative to the repo or to ``~``, so the same finding hashes the
# same on another machine. A finding in an installed rule or workflow also
# carries its item (:func:`policy_item`): every rule's block is in
# ~/.claude/CLAUDE.md, and keyed by that file alone, accepting one rule's
# `curl | sh` accepted the same line in every rule installed after it. A
# policy finding is about the item, not a place in a file, so it is
# fingerprinted by the item and no file: keyed by the file, accepting one
# blocked rule accepted every rule blocked after it.

#: The baseline format `boost audit --update-baseline` writes. Version 2
#: fingerprints a finding's whole line and its rule or workflow; a version 1
#: file holds fingerprints of neither, so it is refused, not read.
BASELINE_VERSION = 2

#: The command that writes a baseline, as a hint names it.
UPDATE_COMMAND = "boost audit --update-baseline FILE"
_UPDATE_HINT = "write one with `%s`" % UPDATE_COMMAND


def normalise_snippet(snippet: str) -> str:
    """``snippet`` with every run of whitespace one space, and no edges."""
    return " ".join(snippet.split())


def fingerprint(label: str, file: str, snippet: str, item: str = "") -> str:
    """The sha256 that identifies one audit finding in a baseline."""
    blob = json.dumps([label, item, file, normalise_snippet(snippet)])
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def policy_item(kind: str, name: str) -> str:
    """The ``item`` a finding on an installed rule or workflow, or a policy
    finding on any installed item, carries: its kind and name, which name it
    on any machine and whichever agent holds it."""
    return "%s:%s" % (kind, name)


def _identity(name: str, f: dict) -> tuple[str, str]:
    """``(item, file)`` a finding is fingerprinted by. ``item`` is the one it
    carries (a rule's or workflow's, whose file several items share), else
    ``""``. ``file`` is where it is; ``""`` for a finding with an item and no
    line, which is about the item rather than a place in its file; and, for
    one with nothing on disk, its item's name, so two items' findings never
    share a fingerprint."""
    item = f.get("item", "")
    if item and not f["line"]:
        return item, ""
    return item, f["at"] or name


def stamp_fingerprints(findings: dict[str, list[dict]]) -> None:
    """Give each located finding (:func:`merge_located`) its ``fingerprint``."""
    for name, fs in findings.items():
        for f in fs:
            item, file = _identity(name, f)
            f["fingerprint"] = fingerprint(f["label"], file, _text(f), item)


def _text(f: dict) -> str:
    """What a finding says: its whole line (``text``), or, for one that is
    not a line in a file (a policy finding), its snippet."""
    return f.get("text", f["snippet"])


def baseline_text(findings: dict[str, list[dict]]) -> str:
    """The baseline file for stamped ``findings``: each finding once, sorted
    by item, file, label and fingerprint so a rewrite diffs cleanly. A row
    holds what its fingerprint is taken over, the whole line it accepts
    included, so a reviewer sees all of it."""
    rows = {}
    for name, fs in findings.items():
        for f in fs:
            item, file = _identity(name, f)
            rows[f["fingerprint"]] = {"fingerprint": f["fingerprint"],
                                      "severity": f["severity"],
                                      "label": f["label"], "item": item,
                                      "file": file, "snippet": _text(f)}
    ordered = sorted(rows.values(),
                     key=itemgetter("item", "file", "label", "fingerprint"))
    return json.dumps({"version": BASELINE_VERSION, "findings": ordered},
                      indent=2) + "\n"


def _is_fingerprint(v: object) -> bool:
    return (isinstance(v, str) and len(v) == 64
            and all(c in "0123456789abcdef" for c in v))


def _older(version: object) -> bool:
    """True for a baseline version an earlier boost wrote."""
    return type(version) is int and 0 < version < BASELINE_VERSION


def load_baseline(path: Path, rewrite: str = UPDATE_COMMAND) -> frozenset[str]:
    """The accepted fingerprints in the baseline at ``path``.

    Fails closed: a file that is missing, unreadable or not a baseline raises
    rather than accepting nothing, which would fail a CI run for the wrong
    reason, or everything, which would pass it. A baseline an earlier boost
    wrote matches none of today's fingerprints, so it raises once, naming
    ``rewrite``, the command that writes it again, rather than reporting
    every finding as new."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise BoostError("cannot read the baseline %s: %s"
                         % (path, e.strerror or e), hint=_UPDATE_HINT) from e
    bad = BoostError("%s is not a boost audit baseline" % path,
                     hint=_UPDATE_HINT)
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise bad from e
    if isinstance(doc, dict) and _older(doc.get("version")):
        raise BoostError(
            "%s is a version %d baseline, and this boost reads version %d: "
            "fingerprints now cover a finding's whole line and its rule or "
            "workflow" % (path, doc["version"], BASELINE_VERSION),
            hint="rewrite it, then review what it accepts: `%s`" % rewrite,
            wrap=True)
    rows = doc.get("findings") if isinstance(doc, dict) else None
    if (not isinstance(doc, dict) or doc.get("version") != BASELINE_VERSION
            or not isinstance(rows, list)
            or not all(isinstance(r, dict) and _is_fingerprint(
                r.get("fingerprint")) for r in rows)):
        raise bad
    return frozenset(r["fingerprint"] for r in rows)


def unaccepted(findings: dict[str, list[dict]],
               accepted: frozenset[str]) -> dict[str, list[dict]]:
    """The stamped HIGH and MED findings ``accepted`` does not hold, by item.

    These are what fail an audit run with ``--baseline``; a LOW never does,
    as it never fails one without."""
    out: dict[str, list[dict]] = {}
    for name, fs in findings.items():
        new = [f for f in fs if f["severity"] in ("HIGH", "MED")
               and f["fingerprint"] not in accepted]
        if new:
            out[name] = new
    return out
