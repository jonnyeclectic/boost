# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Installed-skill safety & integrity commands — audit, verify, attest, quarantine.

Lifted out of ``quality.py`` (which had grown to fifteen commands): these four
all answer "is what I have installed still what it claims to be?" — a content
safety scan, a lock-file integrity check, the install attestation record, and
quarantine. Tap-side provenance (``trust``) and the health/diagnostics commands
stay in ``quality.py``.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from contextlib import ExitStack, suppress
from itertools import chain
from pathlib import Path
from typing import Any, NamedTuple, cast

from .. import __version__, cliparse
from ..core import (
    catalog,
    frontmatter,
    gitutil,
    injectscan,
    installplan,
    installscan,
    integrity,
    journal,
    lockfile,
    paths,
    policy,
    provenance,
    registry,
    sarif,
    sbom,
    scopes,
    staleness,
    store,
    trustaudit,
    util,
)
from ..core import output as out
from ..core import rules as rules_mod
from ..errors import BoostError
from ._common import (
    _iter_installed_all,
    _not_installed_hint,
    _require_lock_integrity,
    _s,
    _shadowed_kinds,
)

# --- audit: dangerous-content patterns ------------------------------------

# The prompt-injection / remote-exec / exfiltration signals come from
# core.injectscan, the same rule set install warns with, so the two commands
# cannot give different verdicts on the same bytes (`_audit_text`). Its rule
# ids keep the labels audit has always printed where one existed.
_INJECT_LABEL = {
    "curl-pipe-shell": "remote-exec",
    "base64-pipe-shell": "obfuscated-exec",
    "ignore-previous": "prompt-injection",
    "exfiltrate-secret": "exfiltration",
}
_INJECT_SEV = {"high": "HIGH", "medium": "MED", "low": "LOW"}
# Audit keeps its own, narrower `destructive` check below: injectscan's
# rm-rf-root also matches an ordinary cleanup of a real absolute path, which
# audit deliberately does not fail on.
_INJECT_SKIP = frozenset({"rm-rf-root"})

# What audit checks beyond injectscan.
_AUDIT_PATTERNS = [
    # A trailing `/` (`rm -rf ~/`) or glob (`rm -rf /*`) is still "delete
    # everything" and must not slip past the boundary check the way a real
    # path (`rm -rf /home/user`) should. The optional `(?:/\*?|\*)?` group
    # absorbs exactly one extra `/`, `/*` or `*` right after the root token
    # before the same word-boundary lookahead applies.
    (re.compile(r"rm\s+-(?:rf|fr)\s+(?:/|~)(?:/\*?|\*)?(?=[\s'\";`)]|$)",
               re.MULTILINE),
     "HIGH", "destructive"),
    (re.compile(r"\bsudo\s"), "LOW", "privilege-escalation"),
]
_CRED_POST = re.compile(r"(?i)(?:curl\b[^\n]*\s(?:-d|--data)\b|POST\s+[^\n]*https?://)")
_CRED_HINT = re.compile(r"(?i)secret|token|api[-_]?key|password|credential")
_SEV_ROLE = {"HIGH": "danger", "MED": "warn", "LOW": "muted"}
_SEV_RANK = {"HIGH": 0, "MED": 1, "LOW": 2}


def _audit_text(text: str) -> list[tuple[str, str, int, str]]:
    """``(severity, label, line, snippet)`` for every audit finding in text.

    One finding per (line, label): where audit's own pattern and an
    injectscan rule name the same thing on the same line, the worse severity
    is kept. Ordered by line, then label. ``snippet`` is the whole line,
    trimmed: a baseline fingerprints all of it, and the table prints the
    first ``installscan.SNIPPET_CHARS``.
    """
    hits: dict[tuple[int, str], tuple[str, str]] = {}

    def keep(severity, label, line_no, snippet):
        prev = hits.get((line_no, label))
        if prev is None or _SEV_RANK[severity] < _SEV_RANK[prev[0]]:
            hits[(line_no, label)] = (severity, snippet)

    for pat, severity, label in _AUDIT_PATTERNS:
        for m in pat.finditer(text):
            start = text.rfind("\n", 0, m.start()) + 1
            stop = text.find("\n", m.start())
            keep(severity, label, text.count("\n", 0, m.start()) + 1,
                 text[start:stop if stop != -1 else len(text)].strip())
    for i, line in enumerate(text.splitlines(), 1):
        if _CRED_POST.search(line) and _CRED_HINT.search(line):
            keep("MED", "credential-exfil", i, line.strip())
    found = [f for f in injectscan.scan_text(text)
             if f.rule_id not in _INJECT_SKIP]
    for f, line in zip(found, installscan.whole_lines(text, found),
                       strict=True):
        keep(_INJECT_SEV[f.severity],
             _INJECT_LABEL.get(f.rule_id, f.rule_id), f.line, line)
    return [(sev, label, line_no, snip)
            for (line_no, label), (sev, snip) in sorted(hits.items())]


def _hits(text: str, part: str = "") -> list[installscan.Hit]:
    """:func:`_audit_text` over one file, as ``installscan.Hit`` rows."""
    return [installscan.Hit(severity, label, part, line_no, snippet)
            for severity, label, line_no, snippet in _audit_text(text)]


def _read_parts(files: list[tuple[str, Path]],
                strict: bool = False) -> list[tuple[str, str]]:
    """``(relative path, text)`` for each file. An unreadable file is skipped,
    or, with ``strict``, refused: a file someone asked to have scanned and
    that could not be read must not count as clean."""
    parts = []
    for rel, f in files:
        try:
            parts.append((rel, f.read_text(encoding="utf-8", errors="replace")))
        except OSError as e:
            if strict:
                raise BoostError("cannot read %s: %s"
                                 % (paths.tilde(f), e.strerror or e)) from e
    return parts


def _parts_copy(parts: list[tuple[str, str]], located: str) -> installscan.Copy:
    """Files read from one directory, scanned, as one copy named ``located``,
    which is also where it is (``root``)."""
    return installscan.Copy(
        installscan.files_digest(parts), "", located,
        [h for rel, text in parts for h in _hits(text, rel)], located)


def _skill_where(sdir: Path, base: Path | None) -> str:
    """A skill directory as a copy names it: relative to the repo for a
    project copy (``.cursor/skills/<x>/``), else under ``~``."""
    where = sdir
    if base is not None:
        with suppress(ValueError):
            where = sdir.relative_to(base)
    return "%s/" % paths.tilde(where)


def _skill_copy(sdir: Path, base: Path | None) -> installscan.Copy:
    """One skill directory, scanned: SKILL.md plus every scanned file under
    it. A project copy is named from the repo (``.cursor/skills/<x>/``)."""
    parts = _read_parts(installscan.skill_files(sdir))
    return _parts_copy(parts, _skill_where(sdir, base))


def _materialized_copy(kind: str, name: str, m: dict,
                       expected: str | None) -> installscan.Copy | None:
    """One materialization of a rule or workflow, scanned, or None when it
    cannot be read. A CLAUDE.md-style file is scanned for this item's block.
    ``expected`` is what boost writes for this row from the installed source
    (``store.installed_row_texts``)."""
    path = Path(m.get("path", ""))
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    offset = 0
    if m.get("mode") == rules_mod.MODE_CLAUDE:
        offset = rules_mod.block_line_offset(text, name)
        text = rules_mod.read_block(text, name) or ""
    return installscan.Copy(
        installscan.materialized_digest(text, expected),
        "%s %s" % (kind, path.name), "%s %s" % (kind, paths.tilde(path)),
        _hits(text), paths.tilde(path), offset)


class _AuditScan(NamedTuple):
    """What one audit read: findings by item, and how many of each kind."""
    findings: dict
    skills: int          # skill directories scanned
    materialized: int    # single files: materialized rules/workflows, sources
    missing_store: list[str]
    missing_project: list[str]


def _scan_installed(pol: dict, located: bool = False) -> _AuditScan:
    """Every installed item, both scopes, every copy an agent loads.

    ``located`` gives each finding its ``at`` and ``line``
    (``installscan.merge_located``), for SARIF and the baseline; a finding
    that is not in a file's text is placed at its item's main file, and
    carries the ``item`` it is about, since that file can be shared, and so
    does every finding in a rule or workflow."""
    # Both scopes: a skill installed `--local` is loaded by the agent from
    # the repo's copy, so that copy is what gets scanned.
    installed = integrity.installed_skills()
    findings: dict = {}
    missing_store: list[str] = []
    missing_project: list[str] = []   # project rows with no copy in the repo

    def add(name, kind, severity, label, where, snippet, at):
        f = {"severity": severity, "label": label, "file": where,
             "snippet": snippet}
        if located:
            f.update(at=at, line=0, item=installscan.policy_item(kind, name))
        findings.setdefault(name, []).append(f)

    merge = installscan.merge_located if located else installscan.merge_copies
    min_score = int(pol.get("min_quality_score") or 0)
    for row in installed:
        # A project row is its own install, so its findings are its own —
        # labelled, since the same name may also be installed at user scope.
        name = row.name + (" (project)" if row.is_project else "")
        sdir = row.dir
        at = ("" if sdir is None
              else _skill_where(sdir, row.base) + installscan.SKILL_MD)
        if policy.is_blocked(row.name, row.entry.get("tap"),
                             pol.get("blocked_skills")):
            add(name, "skill", "HIGH", "policy-blocked", "policy.json",
                "skill is on the policy blocklist", at)
        if sdir is None:
            # Nothing to scan is not the same fact as "scanned and clean" —
            # an installed skill whose store directory vanished is exactly
            # what `verify` reports as STATUS_MISSING, and silently counting
            # it here as a clean pass would hide that from `audit` output.
            (missing_project if row.is_project else missing_store).append(name)
            continue
        if min_score > 0:
            score, _n = util.score_skill(sdir)
            if score < min_score:
                add(name, "skill", "MED", "quality-below-policy", "SKILL.md",
                    "score %d < policy minimum %d" % (score, min_score), at)
        # Every copy an agent loads: a project skill is a real directory per
        # agent, and a payload in `.cursor/skills/<x>` is what Cursor runs
        # however clean the first copy is.
        dirs = (integrity.project_skill_dirs(row.entry, row.base)
                if row.is_project else [sdir])
        for f in merge([_skill_copy(d, row.base) for d in dirs]):
            findings.setdefault(name, []).append(f)

    # Rules and workflows get the same content scan, over what is actually
    # materialized — the CLAUDE.md block or rendered command file is the text
    # the agent loads. Every materialization, the workflow's skill copy too:
    # each agent loads its own, and one edited copy is what that agent runs.
    # A copy holding what boost writes for it from the installed source
    # stands with the first (merge_copies); any other text, an edit or a
    # version an update did not write over, is scanned as itself.
    # Quarantined items have no active artifacts.
    mat_scanned = 0
    for kind, section in (("rule", lockfile.installed_rules()),
                          ("workflow", lockfile.installed_workflows())):
        for name, entry in sorted(section.items()):
            if entry.get("quarantined"):
                continue
            mat_scanned += 1
            if policy.is_blocked(name, entry.get("tap"),
                                 pol.get("blocked_skills")):
                first = next((m["path"] for m in entry.get(
                    "materializations") or [] if m.get("path")), "")
                add(name, kind, "HIGH", "policy-blocked", "policy.json",
                    "%s is on the policy blocklist" % kind,
                    paths.tilde(first) if first else "")
            expected = store.installed_row_texts(kind, name, entry)
            copies = [c for m in entry.get("materializations") or []
                      if (c := _materialized_copy(
                          kind, name, m, expected.get(m.get("path", ""))))
                      is not None]
            for f in merge(copies):
                if located:   # its file can be every rule's: CLAUDE.md
                    f["item"] = installscan.policy_item(kind, name)
                findings.setdefault(name, []).append(f)

    missing_n = len(missing_store) + len(missing_project)
    return _AuditScan(findings, len(installed) - missing_n, mat_scanned,
                      missing_store, missing_project)


def _repo_where(p: Path, base: Path | None) -> str:
    """A local path as a finding names it: relative to the repo when it is
    inside it, so a baseline holds in any checkout, else under ``~``."""
    full = p.resolve()
    if base is not None:
        with suppress(ValueError):
            rel = full.relative_to(base.resolve()).as_posix()
            return "" if rel == "." else rel
    return paths.tilde(full)


def _local_copy(target: str, local: Path,
                base: Path | None) -> tuple[installscan.Copy, Path | None]:
    """A local file or directory TARGET, read and scanned, and the skill
    directory it is (None for a single file). ``base`` is the repo.

    A directory is read as a path import would land it (``within`` None:
    the user's own links are followed wherever they lead), so a linked
    ``scripts/`` is read through the link."""
    root, files = installscan.target_files(local)
    if not root.exists():
        raise BoostError("no such file or directory: %s" % target,
                         hint="pass a skill directory, a file, or a catalog "
                              "name (`tap:name` picks the tap)")
    with ExitStack() as stack:
        if root.is_dir():
            files = installscan.skill_files(
                stack.enter_context(store.landed_view(root, None)))
        if not files:
            # Nothing read is not "scanned and clean".
            raise BoostError(
                "nothing to scan in %s: no SKILL.md and no %s file"
                % (target, "/".join(sorted(installscan.SCAN_SUFFIXES))),
                hint="pass the skill directory, or name the file itself")
        parts = _read_parts(files, strict=True)
    # One file's hits carry its name as their part, so that copy's root is
    # the directory it is in.
    where = _repo_where(root if root.is_dir() else root.parent, base)
    copy = _parts_copy(parts, where + "/" if where else "")
    return copy, root if root.is_dir() else None


def _catalog_copy(entry: dict) -> tuple[installscan.Copy, Path | None]:
    """A catalog entry's source in its tap, scanned, and its skill directory
    (None for a rule or workflow, which is one file).

    A skill comes through ``store.source_dir_for``: a tap clone holds Markdown
    only, and the scripts beside SKILL.md are on disk once that has widened
    the checkout. It is read as the install lands it (``store.landed_view``,
    bounded as the install is), so a directory linked in from the tap is
    read and a link out of it is not. A rule or workflow is its raw source
    file, the text install scans."""
    kind = entry.get("kind") or catalog.KIND_SKILL
    if kind == catalog.KIND_SKILL:
        sdir = store.source_dir_for(entry)
        with store.landed_view(sdir, store.source_bound(entry)) as view:
            parts = _read_parts(installscan.skill_files(view), strict=True)
        return _parts_copy(parts, "%s/" % paths.tilde(sdir)), sdir
    src = store.source_file_for(entry)
    text = _read_parts([("", src)], strict=True)[0][1]
    return installscan.Copy(
        installscan.files_digest([("", text)]), "%s %s" % (kind, src.name),
        "%s %s" % (kind, paths.tilde(src)), _hits(text),
        paths.tilde(src)), None


def _refuse_two_meanings(target: str) -> None:
    """Refuse a bare TARGET that is a path here and a catalog item too.

    Picking either would scan one thing and print a verdict the user may read
    as the other's: `docs` in a repo with a `docs/` directory."""
    matches = catalog.find(installplan.normalize_spec(target))
    if not matches:
        return
    raise BoostError(
        "%s names both a path here and a catalog item" % target,
        hint="`boost audit ./%s` scans the path; `boost audit %s:%s` scans "
             "the catalog item" % (target, matches[0]["tap"],
                                   matches[0]["name"]))


def _scan_targets(targets: list[str], path: str | None, pol: dict,
                  located: bool = False) -> _AuditScan:
    """Each TARGET, scanned where it is: nothing is installed or written.

    A catalog item gets the checks an installed row gets: the blocklist,
    which names catalog items, and the content scan. A skill directory, from
    the catalog or local, is also held to the policy's minimum score.
    """
    findings: dict = {}
    skills = materialized = 0
    min_score = int(pol.get("min_quality_score") or 0)
    base = scopes.resolve_base(scopes.SCOPE_PROJECT)
    merge = installscan.merge_located if located else installscan.merge_copies
    for target in dict.fromkeys(targets):
        found = findings.setdefault(target, [])
        policy_found: list[dict] = []
        local = installscan.local_target(target)
        if local is not None and not installscan.spelled_as_path(target):
            _refuse_two_meanings(target)
        if local is not None:
            copy, sdir = _local_copy(target, local, base)
        else:
            entry = catalog.resolve_one(installplan.normalize_spec(target),
                                        path=path)
            kind = entry.get("kind") or catalog.KIND_SKILL
            if policy.is_blocked(entry["name"], entry.get("tap"),
                                 pol.get("blocked_skills")):
                policy_found.append({
                    "severity": "HIGH", "label": "policy-blocked",
                    "file": "policy.json",
                    "snippet": "%s is on the policy blocklist" % kind})
            copy, sdir = _catalog_copy(entry)
        if sdir is None:
            materialized += 1
        else:
            skills += 1
            if min_score > 0 and (sdir / installscan.SKILL_MD).is_file():
                score, _n = util.score_skill(sdir)
                if score < min_score:
                    policy_found.append({
                        "severity": "MED", "label": "quality-below-policy",
                        "file": "SKILL.md",
                        "snippet": "score %d < policy minimum %d"
                                   % (score, min_score)})
        if located:
            # Placed at the item's main file: its SKILL.md, or the one file.
            at = copy.root
            if sdir is not None and (sdir / installscan.SKILL_MD).is_file():
                at += installscan.SKILL_MD
            for f in policy_found:
                f.update(at=at, line=0)
        found.extend(policy_found)
        found.extend(merge([copy]))
    return _AuditScan({k: v for k, v in findings.items() if v},
                      skills, materialized, [], [])


def cmd_audit(argv):
    ap = cliparse.parser(
        prog="boost audit",
        description="Check installed skills against a safety blocklist "
                     "(scans SKILL.md plus %s files under each skill; "
                     "materialized rules/workflows are scanned whole), "
                     "or check a TARGET before it is installed"
                     % "/".join(sorted(installscan.SCAN_SUFFIXES)))
    ap.add_argument("targets", nargs="*", metavar="TARGET",
                    type=util.nonempty_str,
                    help="scan this instead of what is installed, and "
                         "install nothing: a catalog item (NAME, or "
                         "TAP:NAME to pick the tap) or a local skill "
                         "directory or file")
    ap.add_argument("--path", type=util.nonempty_str, metavar="P",
                    default=None,
                    help="pick which copy of a TARGET name to scan when one "
                         "registry ships it more than once; may be a "
                         "trailing path segment")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--skills", action="store_true",
                    help="trust/staleness report for installed skills instead "
                         "of the content scan")
    ap.add_argument("--sarif", type=util.nonempty_str, metavar="FILE",
                    help="also write the findings to FILE as SARIF 2.1.0, "
                         "for code scanning")
    gate = ap.add_mutually_exclusive_group()
    gate.add_argument("--baseline", type=util.nonempty_str, metavar="FILE",
                      help="fail only on high/medium findings FILE does not "
                           "hold (write it with --update-baseline)")
    gate.add_argument("--update-baseline", type=util.nonempty_str,
                      metavar="FILE",
                      help="write every current finding to FILE as accepted, "
                           "and exit 0")
    args = ap.parse_args(argv)
    if args.skills and args.targets:
        ap.error("--skills reports on the installed set; it takes no TARGET")
    if args.skills and (args.sarif or args.baseline or args.update_baseline):
        ap.error("--skills reports trust and staleness; it writes no SARIF "
                 "and takes no baseline")
    if args.path and not args.targets:
        ap.error("--path picks a copy of a TARGET name; pass one")

    if not args.targets:
        # Both paths walk the lock; over a broken one they scanned nothing
        # and reported a clean audit. A TARGET is read from its tap or disk.
        _require_lock_integrity()
    if args.skills:
        return _trust_audit(args.json)

    # Read before anything is scanned, so a missing baseline fails at once
    # rather than after a tap is cloned.
    accepted = (installscan.load_baseline(Path(args.baseline).expanduser(),
                                          _rewrite_command(args))
                if args.baseline else None)
    located = bool(args.sarif or args.baseline or args.update_baseline)
    pol = policy.load()
    scan = (_scan_targets(args.targets, args.path, pol, located)
            if args.targets else _scan_installed(pol, located))
    findings = scan.findings
    missing_store, missing_project = scan.missing_store, scan.missing_project

    # Deterministic, worst-first order: the scan above appends findings in
    # pattern order (whichever regex happens to match first), so a HIGH could
    # print after a LOW purely by pattern-list position. `--skills` already
    # sorts via trustaudit.sort_findings, but that keys on `detail`, which
    # these content findings do not have (KeyError) — sort on this shape here.
    for fs in findings.values():
        fs.sort(key=lambda f: (_SEV_RANK[f["severity"]], f["file"], f["label"]))

    counts = {"HIGH": 0, "MED": 0, "LOW": 0}
    for fs in findings.values():
        for f in fs:
            counts[f["severity"]] += 1

    rc = 1 if counts["HIGH"] or counts["MED"] else 0
    new: dict | None = None
    if located:
        installscan.stamp_fingerprints(findings)
        if accepted is not None:
            new = installscan.unaccepted(findings, accepted)
            rc = 1 if new else 0
        _write_ci_files(args, findings)
        if args.update_baseline:
            rc = 0

    scanned = scan.skills + scan.materialized
    if args.json:
        doc = {"skills_scanned": scan.skills,
               "materialized_scanned": scan.materialized,
               "missing_store": sorted(missing_store),
               "missing_project": sorted(missing_project),
               "findings": _printed(findings) if located else findings,
               "counts": counts}
        if new is not None:
            doc["new_findings"] = _printed(new)
        print(json.dumps(doc))
        return rc

    out.heading("safety audit — %d item%s" % (scanned, _s(scanned)))
    if missing_store:
        out.warn("%d skill%s missing their store directory — nothing to scan: %s"
                 % (len(missing_store), _s(len(missing_store)),
                    ", ".join(sorted(missing_store))))
    if missing_project:
        # Not the store: a project skill's copy is in the repo, and the
        # remedy is `boost sync` from inside it (store.project_sync_plan).
        out.warn("%d project skill%s missing their copy in the repo — nothing "
                 "to scan: %s" % (len(missing_project), _s(len(missing_project)),
                                  ", ".join(sorted(missing_project))),
                 wrap=True)
    if not findings:
        out.ok("no safety findings across %d item%s" % (scanned, _s(scanned)))
        _report_ci_files(args, findings, new)
        return rc
    unaccepted_ids = {id(f) for fs in (new or {}).values() for f in fs}
    for name in sorted(findings):
        print("  " + out.c(name, out.BOLD))
        for f in findings[name]:
            print("    %s %s  %s  %s%s"
                  % (out.role(f["severity"].ljust(4), _SEV_ROLE[f["severity"]]),
                     f["label"], out.role(f["file"], "muted"), f["snippet"],
                     "  " + out.role("(not in the baseline)", "danger")
                     if id(f) in unaccepted_ids else ""))
    out.info("%d high · %d medium · %d low across %d item%s"
             % (counts["HIGH"], counts["MED"], counts["LOW"],
                scanned, _s(scanned)))
    _report_ci_files(args, findings, new)
    return rc


def _rewrite_command(args) -> str:
    """The one command that rewrites this run's ``--baseline FILE``: the same
    TARGETs and ``--path``, with ``--update-baseline`` in its place, quoted
    for this platform's shell (``util.shell_join``)."""
    argv = ["boost", "audit", *args.targets]
    if args.path:
        argv += ["--path", args.path]
    return util.shell_join([*argv, "--update-baseline", args.baseline])


def _printed(findings: dict) -> dict:
    """Findings as audit prints them, without the location and fingerprint
    the CI flags add, so ``--json`` keeps its shape."""
    return {name: [{k: f[k] for k in installscan.FINDING_KEYS} for f in fs]
            for name, fs in findings.items()}


def _write_user_output(path: str, text: str) -> None:
    """Write a file the user named, as a file they own (mode from umask)."""
    try:
        util.write_user_file(Path(path).expanduser(), text)
    except OSError as e:
        raise BoostError("cannot write %s: %s" % (path, e.strerror or e)) from e


def _write_ci_files(args, findings: dict) -> None:
    """``--sarif`` and ``--update-baseline``, written from stamped findings."""
    if args.sarif:
        _write_user_output(args.sarif, sarif.dumps(
            sarif.render(findings, __version__)))
    if args.update_baseline:
        _write_user_output(args.update_baseline,
                           installscan.baseline_text(findings))


def _report_ci_files(args, findings: dict, new: dict | None) -> None:
    """One line per CI flag, after the table: what was written, and how the
    findings stand against a baseline."""
    if args.sarif:
        n = sum(len(fs) for fs in findings.values())
        out.ok("wrote %d SARIF result%s to %s" % (n, _s(n), args.sarif))
    if args.update_baseline:
        n = len({f["fingerprint"] for fs in findings.values() for f in fs})
        out.ok("wrote %d finding%s to the baseline %s"
               % (n, _s(n), args.update_baseline))
    if new is not None:
        n = sum(len(fs) for fs in new.values())
        if n:
            out.warn("%d high/medium finding%s not in the baseline %s"
                     % (n, _s(n), args.baseline))
        else:
            out.ok("every high/medium finding is in the baseline %s"
                   % args.baseline)


# --- audit --skills: trust & staleness across the whole installed set ------
#
# The signals already existed, one per command: `trust` reports tap signing,
# `outdated` reports drift vs the tap, `deps` shows the conflicts: graph. This
# gathers all three over the installed set and hands the decision to
# core/trustaudit.py, which is where every branch of it is unit-tested.

_TRUST_ROLE = {trustaudit.HIGH: "danger", trustaudit.MED: "warn",
               trustaudit.LOW: "muted"}


def _tap_age_days(tap):
    """Days since a tap clone's last commit, or ``None`` when unknowable."""
    try:
        proc = gitutil.run(["-C", str(tap.path), "log", "-1", "--format=%ct"],
                           check=False)
    except BoostError:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        committed = int(proc.stdout.strip())
    except ValueError:
        return None
    return max(0, int((time.time() - committed) // 86400))


def _tap_signals(tap_name, cache):
    """``(provenance status, age in days, HEAD commit, pinned)`` for a tap,
    memoized.

    A tap boost cannot read — unknown name, never cloned — yields
    ``(None, None, "", False)``, which ``trustaudit`` renders as "signature
    cannot be checked" rather than silently passing.
    """
    if tap_name not in cache:
        try:
            tap = registry.get(tap_name)
        except BoostError:
            cache[tap_name] = (None, None, "", False)
        else:
            cache[tap_name] = ((provenance.verify_dir(tap.path).status,
                                _tap_age_days(tap), gitutil.head_commit(tap.path),
                                bool(tap.pin))
                               if tap.is_cloned else (None, None, "", False))
    return cache[tap_name]


def _upstream_reason(row, tap_name, head):
    """``staleness.upstream_reason`` for one installed skill row, or ``None``.

    Same signal-gathering order as ``cmd_outdated`` so the two commands can
    never disagree about whether a skill is behind its tap — including which
    copy's exec bits stand for the install: the repo's for a project row.
    """
    name, lk = row.name, row.entry
    # Skills only, as in cmd_outdated: a same-named workflow is not this
    # skill's upstream.
    matches = [e for e in catalog.find_installed(name, lk)
               if e["tap"] == tap_name and e.get("kind", "skill") == "skill"]
    if not matches:
        return None
    entry, _warning = catalog.select_lock_source(matches, lk)
    entry = cast(dict, entry)                 # matches is non-empty above
    latest = str(entry.get("version") or "0.0.0")
    installed_v = str(lk.get("version") or "0.0.0")
    src_sha, exec_changed = None, False
    if not util.semver_gt(latest, installed_v) and head and head != lk.get("commit"):
        try:
            src_sha = store.skill_source_sha(entry)
        except BoostError:
            return None  # source checkout is gone; `verify` owns that finding
        exec_changed = store.source_exec_changed(
            entry, lk, row.dir if row.is_project
            else store.skill_store_dir(name))
    return staleness.upstream_reason(installed_v, latest, lk.get("commit", ""),
                                     head, lk.get("sha256", ""), src_sha,
                                     exec_changed)


def _row_key(row) -> str:
    """How `audit` names an installed skill row: a project row is labelled,
    since the same name may also be installed at user scope."""
    return row.name + (" (project)" if row.is_project else "")


def _installed_conflicts(rows):
    """A ``conflicts_of`` callable over row keys, reading each row's own copy.

    Reads the installed copy (the store, or the repo's for a project row)
    rather than the catalog on purpose: the audit is about what is
    *installed*, which can be an older revision than the tap now advertises.
    A ``conflicts:`` entry names a skill, so it answers with the key of every
    row of that name — ``beta`` and ``beta (project)`` — and never with the
    declaring skill's own other scope.
    """
    keys_of: dict[str, list[str]] = {}
    for key, row in rows.items():
        keys_of.setdefault(row.name, []).append(key)

    def conflicts_of(key):
        row = rows[key]
        meta: dict = {}
        # unreadable copy: `verify` owns that finding, not this
        with suppress(OSError, BoostError):
            copy = (row.dir if row.is_project
                    else store.skill_store_dir(row.name))
            if copy is not None:
                meta, _body = frontmatter.parse((copy / "SKILL.md").read_text(
                    encoding="utf-8", errors="replace"))
        return [k for peer in trustaudit.relation_list(meta, "conflicts")
                if peer != row.name for k in keys_of.get(peer, ())]

    return conflicts_of


def _trust_audit(as_json: bool) -> int:
    """`boost audit --skills` — one trust-health answer for the installed set.

    Both scopes, as the content scan walks them: a skill installed `--local`
    is loaded from the repo, and leaving it out let a repo of unsigned
    project skills read "all signed, current and conflict-free".
    """
    installed = {_row_key(r): r for r in integrity.installed_skills()}
    peers: dict = {}
    # Quarantine removes a skill's active links on purpose — pairing it as a
    # conflict source or target would report a finding `boost quarantine`
    # (its own documented remedy) can never clear. Non-quarantined skills are
    # still checked against a quarantined peer's *declared* conflicts via
    # `_installed_conflicts`, so only the pairing set is trimmed here.
    active = [k for k, row in installed.items()
              if not row.entry.get("quarantined")]
    for key, peer in trustaudit.conflict_pairs(active,
                                               _installed_conflicts(installed)):
        peers.setdefault(key, []).append(peer)

    taps: dict = {}
    findings: dict = {}
    for key, row in sorted(installed.items()):
        tap_name = str(row.entry.get("tap") or "local")
        is_local = tap_name == "local"
        status, age, head, pinned = ((None, None, "", False) if is_local
                                     else _tap_signals(tap_name, taps))
        rows = trustaudit.skill_findings(
            is_local=is_local, provenance_status=status, tap_age_days=age,
            upstream_reason=(None if is_local
                             else _upstream_reason(row, tap_name, head)),
            conflicts_with=peers.get(key, ()), tap_pinned=pinned)
        if rows:
            # Which install a finding is about, for a script reading --json:
            # the key says it in prose, this says it as a field.
            findings[key] = [f | {"scope": row.scope} for f in rows]

    counts = trustaudit.count_severities(findings)
    rc = trustaudit.exit_code(counts)
    if as_json:
        # Single-line, matching cmd_audit's content-scan --json: the sibling
        # `boost audit` (no --skills) never pretty-prints its JSON, and a
        # scriptable command's shape should not depend on which half ran.
        print(json.dumps({"skills_scanned": len(installed),
                          "findings": findings, "counts": counts}))
        return rc
    return _render_trust_audit(installed, findings, counts, rc)


def _render_trust_audit(installed, findings, counts, rc: int) -> int:
    """Human rendering for `boost audit --skills`."""
    total = len(installed)
    out.heading("trust audit — %d skill%s" % (total, _s(total)))
    if not total:
        print(out.empty_state("no skills installed",
                              hint="boost install <skill> to start"))
        return rc
    if not findings:
        out.ok("all %d installed skill%s signed, current and conflict-free"
               % (total, _s(total)))
        return rc
    for name in sorted(findings):
        print("  " + out.c(name, out.BOLD))
        for f in findings[name]:
            print("    %s %s  %s"
                  % (out.role(f["severity"].ljust(4), _TRUST_ROLE[f["severity"]]),
                     f["label"], out.role(f["detail"], "muted")))
    print()
    out.verdict(trustaudit.is_healthy(counts),
                "%d high · %d medium · %d low across %d of %d skill%s"
                % (counts[trustaudit.HIGH], counts[trustaudit.MED],
                   counts[trustaudit.LOW], len(findings), total, _s(total)))
    return rc


def _replaced_rows(replaced: list[tuple[str, Path]]) -> list[dict[str, str]]:
    """The ``replaced_links`` value `verify` and `attest --verify` emit."""
    return [{"agent": a, "path": paths.tilde(p)} for a, p in replaced]


def cmd_verify(argv):
    ap = cliparse.parser(
        prog="boost verify",
        description="Validate skill quality & lock-file integrity "
                    "(exits 1 when any item fails)")
    ap.add_argument("names", type=util.nonempty_str, nargs="*", metavar="NAME",
                    help="installed item, user or project scope (default: all)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    # Before trusting anything the lock file says: a missing/corrupt/wrong-
    # schema lock over a populated store must be reported, not read as "no
    # skills installed" — that is the failure this command exists to catch.
    _require_lock_integrity()
    args.names = [store.installed_name(n) for n in args.names]

    # A named item may be installed at user OR project scope. Validate against
    # both up front so `boost verify <vendored-skill>` doesn't wrongly error
    # "not installed", and only hand user-scope names to the iterator. User
    # scope resolves through find_any: an installed rule or workflow is
    # exactly as verifiable as a skill, and "not installed" for one was the
    # roadmap card's headline lie.
    pbase, pskills = integrity.project_skills()
    if args.names:
        unknown = [n for n in args.names
                   if lockfile.find_any(n) is None and n not in pskills]
        if unknown:
            candidates = list(chain.from_iterable(
                lockfile.all_installed().values())) + list(pskills)
            raise BoostError("not installed: %s" % ", ".join(unknown),
                            hint=_not_installed_hint(unknown, candidates))
    user_names = [n for n in (args.names or [])
                  if lockfile.find_any(n) is not None]

    results: list[dict[str, Any]] = []
    duplicates = store.duplicate_rule_blocks()
    unreadable = store.unreadable_context_files()
    for kind, name, entry in _iter_installed_all(
            user_names or (None if not args.names else [])):
        missing_fields = [f for f in ("version", "tap", "sha256", "installed_at")
                          if not entry.get(f)]
        # Digest check lives in core.integrity now (the same call the read
        # commands enforce with), so verify reports exactly what enforcement
        # acts on. An UNLOCKED entry has no digest to compare — surface it as a
        # missing field rather than a false "ok".
        if kind == "skill":
            status = integrity.held_status(name, entry)
            if status == integrity.STATUS_UNLOCKED and "sha256" not in missing_fields:
                missing_fields.append("sha256")
        else:
            status = integrity.materialized_status(name, entry, kind)
            if status == integrity.STATUS_UNLOCKED:
                missing_fields.append("materialization sha256")
        commit_pin = integrity.commit_status(name, entry)
        # An intact copy no agent is shown: the agent's link leads to another
        # skill's store dir, so it loads that skill under this name.
        wrong = store.misdirected_links(name) if kind == "skill" else []
        # An intact copy no agent loads: the agent's entry is a directory,
        # file or link of someone else's standing where boost's link was.
        replaced = store.replaced_links(name, entry) if kind == "skill" else []
        row: dict[str, Any] = {
            "name": name, "kind": kind, "status": status,
            "scope": "user", "missing_fields": missing_fields,
            "commit_pin": commit_pin,
            "passed": (integrity.verification_passed(
                status, missing_fields, commit_pin)
                and not wrong and not replaced)}
        if kind == "skill" and entry.get("submodules"):
            row["submodules"] = list(entry["submodules"])
        if kind == "skill" and entry.get("quarantined"):
            row["quarantined"] = True
        if wrong:
            row["misdirected_links"] = [
                {"agent": a, "target": paths.tilde(t)} for a, t in wrong]
        if replaced:
            row["replaced_links"] = _replaced_rows(replaced)
        if kind == "rule":
            dupes = [(p, n) for r, p, n in duplicates if r == name]
            if dupes:
                row["duplicate_blocks"] = [
                    {"path": paths.tilde(Path(p)), "count": n} for p, n in dupes]
            undecodable = [paths.tilde(Path(p)) for r, p in unreadable
                           if r == name]
            if undecodable:
                row["unreadable"] = undecodable
        # A rule or workflow installed `--local` is recorded here, in the
        # user lock, and graded from wherever verify runs -- its rows are
        # absolute paths. Saying "user" for it is the one claim about the
        # row that is false, and the base is what tells a reader which
        # checkout a failure is in.
        if kind != "skill" and entry.get("scope") == scopes.SCOPE_PROJECT:
            row["scope"] = scopes.SCOPE_PROJECT
            row["base"] = entry.get("base")
        results.append(row)

    # Vendored, project-scoped skills live in the repo's own lock, not the user's
    # — and they are exactly the ones worth verifying, since they arrive by PR
    # and run on every teammate. (pbase/pskills resolved above.)
    for name, entry in sorted(pskills.items()):
        if args.names and name not in args.names:
            continue
        status = integrity.project_status(entry, pbase)
        missing_fields = [f for f in ("version", "tap", "sha256", "installed_at")
                          if not entry.get(f)]
        if status == integrity.STATUS_UNLOCKED and "sha256" not in missing_fields:
            missing_fields.append("sha256")
        results.append({"name": name, "kind": "skill", "status": status,
                        "scope": "project", "missing_fields": missing_fields,
                        "commit_pin": None,
                        "passed": integrity.verification_passed(
                            status, missing_fields, None),
                        **({"submodules": list(entry["submodules"])}
                           if entry.get("submodules") else {})})

    bad = [r for r in results if not r["passed"]]
    if args.json:
        print(json.dumps({"skills": results, "failed": len(bad)}))
        return 1 if bad else 0

    if not results:
        print(out.empty_state("no skills installed",
                              hint="boost install <skill> to start"))
        return 0
    width = max(len(r["name"]) for r in results)
    for r in results:
        bits = []
        if r.get("kind") not in (None, "skill"):
            bits.append(r["kind"])
        if r.get("scope") == "project":
            bits.append("project %s" % paths.tilde(Path(r["base"]))
                        if scopes.names_a_directory(r.get("base"))
                        else "project")
        if r["status"] == integrity.STATUS_STRANDED:
            bits.append("that directory is gone — `boost uninstall %s` drops "
                        "the record" % r["name"])
        # A quarantined skill failing its check still says it is held, as
        # its passing row does in the status column.
        if r.get("quarantined") and r["status"] != integrity.STATUS_QUARANTINED:
            bits.append("quarantined")
        if r["missing_fields"]:
            bits.append("missing lock fields: " + ", ".join(r["missing_fields"]))
        # Installed before rows carried a hash: `boost sync` records it for a
        # file that still holds what boost wrote, and only a reinstall for one
        # edited since. Naming sync alone sent the user round verify -> sync
        # -> verify over an edited file, which sync can never record.
        if "materialization sha256" in r["missing_fields"]:
            bits.append("`boost sync` records it, or `boost reinstall %s` "
                        "if a file was edited" % r["name"])
        # The copy matches its hash, but the hash is of an empty dir: an
        # unqualified "ok" read as a complete skill.
        bits.extend(store.submodule_note(sub) for sub in r.get("submodules", []))
        bits.extend("linked for %s to %s — `boost heal` relinks it"
                    % (m["agent"], m["target"])
                    for m in r.get("misdirected_links", []))
        bits.extend(store.replaced_note(m["agent"], m["path"])
                    for m in r.get("replaced_links", []))
        bits.extend("block appears %d times in %s — `boost heal` keeps the "
                    "first" % (d["count"], d["path"])
                    for d in r.get("duplicate_blocks", []))
        # Not UTF-8: a reinstall refuses the file, so "discard local edits"
        # would send the user to a refusal. The fix is a re-save.
        bits.extend("%s is not UTF-8 — save it as UTF-8" % p
                    for p in r.get("unreadable", []))
        # The next step, not just the verdict: verify was where doctor sent a
        # modified skill, and it stopped at "modified" with rc 1.
        # Not a vendored project skill: its copy is the repo's, not a
        # reinstall's.
        # A duplicated block reads modified too; its remedy is named above.
        if (r["status"] == integrity.STATUS_MODIFIED
                and not r.get("duplicate_blocks")
                and not r.get("unreadable")
                and not (r["kind"] == "skill" and r["scope"] == "project")):
            bits.append("`%s` %s" % integrity.modified_remedy(r["name"],
                                                             r["kind"]))
        if r["commit_pin"] == integrity.STATUS_OK:
            bits.append("commit-pinned")
        elif r["commit_pin"] == integrity.STATUS_MODIFIED:
            bits.append("commit pin DRIFTED")
        note = ("  " + " · ".join(bits)) if bits else ""
        print("  %s  %s%s" % (r["name"].ljust(width),
                              out.role(r["status"],
                                       integrity.verification_role(
                                           r["status"], r["passed"])),
                              out.role(note, "muted")))
    if bad:
        out.warn("%d of %d item%s failed verification"
                 % (len(bad), len(results), _s(len(results))))
        return 1
    out.ok("lock file integrity OK")
    return 0


def _warn_still_linked(name: str, blocked: dict) -> None:
    """Name each agent quarantine could not unlink, and the one step that
    lets the next `boost quarantine NAME` finish."""
    for agent, block in blocked.items():
        out.warn("%s may still load %s: %s — run `%s`, then `boost quarantine "
                 "%s` again" % (agent, name, paths.not_writable(block, block),
                                paths.chmod_command(block), name), wrap=True)


def cmd_quarantine(argv):
    ap = cliparse.parser(
        prog="boost quarantine",
        description="Isolate a problematic skill, rule or workflow without uninstalling")
    ap.add_argument("name", type=util.nonempty_str, nargs="?", metavar="NAME",
                    help="installed skill, rule or workflow to isolate")
    ap.add_argument("--release", type=util.nonempty_str, metavar="NAME",
                    help="re-link a quarantined skill")
    ap.add_argument("--list", action="store_true", dest="list_mode",
                    help="list quarantined skills")
    ap.add_argument("--json", action="store_true", dest="as_json",
                    help="machine-readable output (--list)")
    args = ap.parse_args(argv)
    if (not args.release and not args.list_mode
            and integrity.listing_word(args.name)):
        # `quarantine list` is `--list` (and takes its --json) unless an
        # item is installed under that name. Before the checks below, which
        # would refuse the --json a listing accepts.
        args.name, args.list_mode = None, True

    modes = sum(1 for m in (args.name, args.release, args.list_mode) if m)
    if modes != 1:
        ap.error("specify a skill to quarantine, --release NAME, or --list",
                 hint="e.g. `boost quarantine cowboy-coding`")
    if args.as_json and not args.list_mode:
        # Accepting it and printing prose would hand `| jq` a parse error.
        ap.error("--json is only supported with --list")

    if args.list_mode:
        rows, items = [], []
        for kind, section in lockfile.all_installed().items():
            for name, rec in sorted(section.items()):
                if not rec.get("quarantined"):
                    continue
                evs = journal.events(action="quarantine", subject=name)
                ts = evs[0].get("ts", "") if evs else ""
                since = util.rel_time(ts) if evs else "?"
                rows.append((name, kind, rec.get("version", "?"),
                             rec.get("tap", "?"), since))
                # `since` is a rendered "3 days ago"; `at` is the timestamp it
                # was rendered from, because a consumer wants to compare, not
                # to read English.
                items.append({"name": name, "kind": kind,
                              "version": rec.get("version"),
                              "tap": rec.get("tap"),
                              "since": since, "at": ts or None})
        if args.as_json:
            print(json.dumps({"quarantined": items}, indent=2))
            return 0
        if not rows:
            print(out.empty_state("nothing in quarantine"))
            return 0
        # NAME is what `quarantine --release` takes.
        out.table(rows, headers=("NAME", "KIND", "VERSION", "TAP", "SINCE"),
                  whole=("NAME",))
        return 0

    if args.release:
        name = store.installed_name(args.release)
        found = lockfile.find_any(name)
        if not found:
            integrity.refuse_project_only(name, "boost quarantine")
            raise BoostError("%s is not installed" % name,
                            hint="see what is with `boost list`")
        kind, entry = found
        if not entry.get("quarantined"):
            # The bare name resolves skill-first, but --release means "the
            # quarantined one": a rule shadowed by a same-named skill would
            # otherwise be unreleasable by the exact command every hint names.
            for okind, section in lockfile.all_installed().items():
                other = section.get(name)
                if okind != kind and other is not None and other.get("quarantined"):
                    kind, entry = okind, other
                    break
        if not entry.get("quarantined"):
            out.warn("%s is not quarantined" % name)
            return 0
        store.refuse_release_by_policy(kind, name, entry)
        if kind == "skill":
            res = store.release_skill(name, entry)
            from .pkg import _warn_unwritable
            _warn_unwritable(res)
            journal.log("release", name)
            out.ok("released %s (linked: %s)"
                   % (name, ", ".join(res.linked) or "none"))
        else:
            skipped: list[str] = []
            theirs: list[str] = []
            unlinked: list[str] = []
            restored = store.release_materialized(kind, name, entry,
                                                  skipped=skipped,
                                                  foreign=theirs,
                                                  problems=unlinked)
            out.ok("released %s %s (restored: %s)"
                   % (kind, name, ", ".join(restored) or "none"))
            # Install's words for a link to its skill copy something of the
            # user's holds the place of.
            for line in unlinked:
                out.warn("%s: skill copy not linked: %s" % (name, line),
                         wrap=True)
            for d in skipped:
                out.info("not restored as a skill: %s now holds something "
                         "else — left alone" % paths.tilde(d), wrap=True)
            # Install's words for the same file: the user's own, never
            # replaced, and `boost sync` writes the item once it is moved.
            for f in theirs:
                out.warn("not written: %s exists and is not managed by boost "
                         "— left alone; move it aside, then `boost sync` "
                         "writes it" % paths.tilde(f), wrap=True)
        return 0

    name = store.installed_name(args.name)
    found = lockfile.find_any(name)
    if not found:
        # A project skill is real directories in the repo, not links boost
        # can take away and put back; quarantining it would mean deleting
        # committed files, so say which scope it is in instead.
        integrity.refuse_project_only(name, "boost quarantine")
        raise BoostError("%s is not installed" % name,
                        hint="see what is with `boost list`")
    kind, entry = found
    for other in _shadowed_kinds(name, kind):
        out.warn("a %s named %s is also installed — this quarantines the %s "
                 "only; the %s stays active" % (other, name, kind, other))
    if kind == "skill":
        # The same name installed --local is real directories in the repo,
        # which every agent opened there keeps loading: say so, on the first
        # quarantine and on a re-run alike.
        base, proj = integrity.project_skills()
        if name in proj:
            out.warn("a project copy of %s in %s stays active — boost "
                     "quarantine applies to user-scope skills; `boost "
                     "uninstall %s --local` removes it"
                     % (name, paths.tilde(base), name), wrap=True)
    if entry.get("quarantined"):
        # A quarantined entry whose artifacts are still on disk is an
        # interrupted quarantine (stash persisted, removal did not finish) —
        # finish it rather than reporting the half-armed state as done.
        if kind != "skill" and store.stale_quarantine_artifacts(name, entry):
            store.quarantine_materialized(kind, name, entry)
            out.ok("finished an interrupted quarantine of %s %s"
                   % (kind, name))
            return 0
        if kind == "skill":
            # A link the last run could not remove may be removable now: the
            # `chmod` its warning named, or one done before quarantine said
            # anything about it. Unlinking what is already gone is a no-op.
            removed, blocked = store.quarantine_skill(name, entry)
            if removed:
                out.ok("finished an interrupted quarantine of %s (unlinked: %s)"
                       % (name, ", ".join(removed)))
            elif not blocked:
                out.warn("%s is already quarantined" % name)
            _warn_still_linked(name, blocked)
            return 0
        out.warn("%s is already quarantined" % name)
        return 0
    if kind == "skill":
        _, blocked = store.quarantine_skill(name, entry)
        if blocked:
            out.ok("quarantined %s (store copy held aside, links removed "
                   "except: %s)" % (name, ", ".join(blocked)))
        else:
            out.ok("quarantined %s (store copy held aside, links removed)"
                   % name)
        _warn_still_linked(name, blocked)
    else:
        # A rule/workflow has no store copy to keep — the artifact is stashed
        # on the lock entry and `--release` restores it byte-for-byte.
        store.quarantine_materialized(kind, name, entry)
        out.ok("quarantined %s %s (content stashed, materializations removed)"
               % (kind, name))
    return 0


def _attest_sbom(ap, args) -> int:
    """`boost attest --sbom FORMAT [-o FILE]`: the installed set as an SBOM.

    Every row of both locks, all three kinds — an inventory that quietly
    dropped the rules, or the repo's own `--local` installs, would be the one
    a security team trusted. NAME and `--verify` grade records; the export
    describes them, so the two are refused together rather than one ignored.
    """
    if args.sbom is None:
        ap.error("-o/--output is only supported with --sbom",
                 hint="boost attest --sbom cyclonedx -o %s"
                      % shlex.quote(args.out))
    if args.name is not None or args.verify:
        ap.error("--sbom exports every installed item and takes no NAME or "
                 "--verify", hint="boost attest --sbom %s" % args.sbom)
    # As for the record table: a broken lock would export an empty inventory.
    # The project lock too — `projectlock.read` hands a corrupt one's reader
    # an empty skeleton, and on a CI runner it is the whole inventory.
    _require_lock_integrity()
    integrity.require_readable_locks()
    items = _sbom_items()
    text = sbom.render(args.sbom, items, tool_version=__version__,
                       created=sbom.created_at(os.environ))
    if args.out is None:
        sys.stdout.write(text)
        return 0
    dest = paths.expand(args.out)
    try:
        # The user's file, like --sarif's: umask mode, and through a symlink.
        util.write_user_file(dest, text)
    except OSError as e:
        raise BoostError("cannot write %s: %s" % (paths.tilde(dest),
                                                  e.strerror or e),
                         hint="check the output path exists and is "
                              "writable") from e
    out.ok("wrote %s SBOM of %d item%s → %s"
           % (sbom.LABELS[args.sbom], len(items), _s(len(items)),
              paths.tilde(dest.resolve())))
    return 0


def _sbom_items() -> list[sbom.Item]:
    """Every installed item, from the user lock and this repo's project lock.

    A user-lock rule or workflow installed `--local` records its own scope;
    the project lock holds skills only, all project-scoped.
    """
    rows = [(kind, name, entry,
             scopes.SCOPE_PROJECT if entry.get("scope") == scopes.SCOPE_PROJECT
             else scopes.SCOPE_USER)
            for kind, name, entry in _iter_installed_all()]
    rows += [("skill", name, entry, scopes.SCOPE_PROJECT)
             for name, entry in integrity.project_skills()[1].items()]
    return [sbom.Item(kind, name, scope, entry,
                      None if sbom.is_local(entry) else registry.url_for(entry))
            for kind, name, entry, scope in rows]


def cmd_attest(argv):
    ap = cliparse.parser(
        prog="boost attest",
        description="Display/verify the install record for skills")
    ap.add_argument("name", type=util.nonempty_str, nargs="?", metavar="NAME",
                    help="installed skill, rule or workflow (default: all)")
    ap.add_argument("--verify", action="store_true",
                    help="check sha & journal record for each skill "
                         "(exits 1 on a failure)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--sbom", choices=sbom.FORMATS, metavar="FORMAT",
                    help="export every installed skill, rule and workflow as "
                         "a CycloneDX 1.6 or SPDX 2.3 JSON SBOM "
                         "(cyclonedx|spdx)")
    ap.add_argument("-o", "--output", "--out", type=util.nonempty_str,
                    dest="out", metavar="FILE",
                    help="with --sbom: write to FILE instead of stdout")
    args = ap.parse_args(argv)
    if args.sbom is not None or args.out is not None:
        return _attest_sbom(ap, args)

    # Over a broken lock `--verify` attested zero records and passed.
    _require_lock_integrity()
    # NAME may be installed at user OR project scope, as for `boost verify`:
    # a skill installed `--local` lives in the repo's own lock, which the
    # user-lock iterator never reads, so attest called it "not installed"
    # and `--verify` passed over a tampered repo copy that `verify` fails.
    name = store.installed_name(args.name) if args.name else None
    pbase, pskills = integrity.project_skills()
    in_user = name is not None and lockfile.find_any(name) is not None
    if name is not None and not in_user and name not in pskills:
        candidates = list(chain.from_iterable(
            lockfile.all_installed().values())) + list(pskills)
        raise BoostError("not installed: %s" % name,
                         hint=_not_installed_hint([name], candidates))
    user_filter = None if name is None else [name] if in_user else []
    targets = [(kind, n, e, scopes.SCOPE_USER)
               for kind, n, e in _iter_installed_all(user_filter)]
    targets += [("skill", n, e, scopes.SCOPE_PROJECT)
                for n, e in sorted(pskills.items())
                if name is None or n == name]
    first_install: dict = {}
    for e in journal.events():  # most-recent-first; oldest wins by overwrite
        if e.get("action") in ("install", "import") and e.get("subject"):
            first_install[e["subject"]] = e

    records, failures = [], 0
    for kind, name, entry, scope in targets:
        ev = first_install.get(name)
        rec = {"name": name, "kind": kind, "scope": scope,
               "who": (ev or {}).get("user", "?"),
               "when": entry.get("installed_at", "?"),
               "tap": entry.get("tap", "?"),
               "commit": (entry.get("commit") or "")[:9],
               "sha256": (entry.get("sha256") or "")[:12]}
        if args.verify:
            if scope == scopes.SCOPE_PROJECT:
                # Every copy in the repo against the project lock's digest —
                # the check `boost verify` grades project rows with.
                st = integrity.project_status(entry, pbase)
            elif kind == "skill":
                st = integrity.status(name, entry)
            else:
                # The artifact the agent loads, against the hash recorded when
                # it was written. UNLOCKED (a pre-hash entry) never fails.
                st = integrity.materialized_status(name, entry, kind)
            rec["sha_ok"] = st not in (integrity.STATUS_MODIFIED,
                                       integrity.STATUS_MISSING,
                                       integrity.STATUS_UNREACHABLE,
                                       integrity.STATUS_STRANDED,
                                       integrity.STATUS_OUTDATED)
            rec["journal"] = ev is not None
            # The store copy attests nothing for an agent that loads something
            # else in its place. Asked only once that copy passes, so a store
            # edit is still reported as one.
            replaced = (store.replaced_links(name, entry)
                        if rec["sha_ok"] and kind == "skill"
                        and scope == scopes.SCOPE_USER else [])
            if replaced:
                rec["sha_ok"] = False
                rec["reason"] = "replaced"
                rec["replaced_links"] = _replaced_rows(replaced)
                failures += 1
            elif not rec["sha_ok"]:
                # A missing store dir / materialized artifact is not a content
                # change — conflating the two sends the user hunting for
                # tampering when the remedy is `boost heal`. Unreachable is a
                # third thing again: nothing was tampered with and nothing is
                # missing, because no artifact was ever written. Folding it
                # into "modified" would accuse a user of editing a file whose
                # only act was turning an agent off.
                # Stranded is a fourth: the artifacts went with the repo.
                rec["reason"] = (
                    "stranded" if st == integrity.STATUS_STRANDED
                    else "outdated" if st == integrity.STATUS_OUTDATED
                    else "unreachable" if st == integrity.STATUS_UNREACHABLE
                    else "missing" if st == integrity.STATUS_MISSING
                    else "modified")
                failures += 1
        records.append(rec)

    if args.json:
        print(json.dumps({"skills": records, "failed": failures}))
        return 1 if (args.verify and failures) else 0
    if not records:
        print(out.empty_state("no skills installed",
                              hint="boost install <skill> to start"))
        return 0
    # Kind folds into the name cell only when it is not a skill, so the
    # everyday all-skills table keeps its width and nothing truncates.
    # A project row is labelled so a same-named user skill stays a separate
    # line rather than one OK standing for both copies.
    for r in records:
        r["label"] = ("%s (project)" % r["name"]
                      if r["scope"] == scopes.SCOPE_PROJECT else r["name"])
    out.table([(r["label"] if r["kind"] == "skill"
                else "%s (%s)" % (r["name"], r["kind"]),
                r["who"], util.rel_time(r["when"]),
                r["tap"], r["commit"] or "-", r["sha256"]) for r in records],
              headers=("NAME", "WHO", "WHEN", "TAP", "COMMIT", "SHA"),
              whole=("NAME",))
    if args.verify:
        for r in records:
            if not r["sha_ok"]:
                if r["reason"] == "replaced":
                    # Not the store-content line: the store copy is intact.
                    msg = " · ".join(store.replaced_note(m["agent"], m["path"])
                                     for m in r["replaced_links"])
                elif r["reason"] == "unreachable":
                    # Not `boost sync`: it filters these rows out by design,
                    # so it is a guaranteed no-op. `doctor` is where
                    # `_mat_remedy` words the per-agent remedy correctly.
                    msg = ("reaches no agent boost writes — nothing was "
                           "attested (boost doctor names the agents)")
                elif r["reason"] == "stranded":
                    # Not `boost heal`: it would recreate the deleted repo.
                    msg = ("installed --local into a directory that no "
                           "longer exists (boost uninstall %s)" % r["name"])
                elif r["scope"] == scopes.SCOPE_PROJECT:
                    msg = ("project copy missing (boost sync)"
                           if r["reason"] == "missing"
                           else "project copy no longer matches the "
                                "project lock sha")
                elif r["reason"] == "missing":
                    msg = ("store directory missing (boost heal)"
                           if r["kind"] == "skill"
                           else "materialized file missing")
                else:
                    msg = ("%s content no longer matches the lock sha"
                           % ("store" if r["kind"] == "skill"
                              else "materialized"))
                out.warn("%s: %s" % (r["label"], msg))
            elif not r["journal"]:
                out.warn("%s: no journal record (installed before journaling?)" % r["label"])
            else:
                out.ok("%s attestation OK" % r["label"])
        return 1 if failures else 0
    return 0
