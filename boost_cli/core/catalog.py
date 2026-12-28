# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Skill catalogs: scan tap repos for skill/rule/workflow files -> JSON caches.

A catalog entry (plain dict) has:
  name, description, version, tap, curated,
  kind      -- "skill" | "rule" | "workflow" (defaults to "skill")
  rel_dir   -- item directory relative to the tap repo root
  skill_md  -- path of the defining file relative to the repo root
               (SKILL.md for skills, the .mdc/.cursorrules/.md for others)
  meta      -- full parsed frontmatter

Beyond `SKILL.md` skills, boost also indexes two lighter-weight item kinds
that ship in the same GitHub registries:
  * rules     -- Cursor `.mdc` / `.cursorrules`, Windsurf `.windsurfrules`
                 and GitHub Copilot `*.instructions.md`
  * workflows -- Claude Code slash commands / subagents (Markdown + YAML),
                 recognised by living under a commands/agents/workflows dir
                 or by carrying a subagent-style frontmatter signature, and
                 Copilot's `*.prompt.md` / `*.agent.md` / `*.chatmode.md`.
"""
from __future__ import annotations

import contextlib
import contextvars
import difflib
import glob
import hashlib
import json
import operator
import os
import re
import sys
import threading
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path, PurePath

from ..errors import BoostError
from . import (
    browse,
    builtin,
    config,
    frontmatter,
    gitutil,
    jsonstate,
    output,
    paths,
    registry,
    util,
    workflows,
)

# Bumped whenever a scan starts recording something the previous scan did not,
# so 460 caches on a real machine invalidate on read instead of needing a
# re-tap. `catalogbundle.BUNDLE_FORMAT` and `rag.INDEX_VERSION` self-version for
# the same reason; the tap cache was the one derived artifact that did not, and
# without it there was no way to ship a new entry field at all.
#   1 -- entries carry `content` (see `_content_digest`)
#   2 -- entries carry `category` (see `_entry_category`)
#   3 -- `frontmatter` strips a leading BOM and keeps a nested map as a dict
#        under its parent key instead of hoisting its keys to the top level,
#        so a BOM file's meta/description/digest and a nested `author:` /
#        `metadata:` file's name/version both change on rescan
#   4 -- a non-ASCII name is slugged by `_entry_slug` (accents folded, a
#        name with no ASCII left takes its directory or a hash) instead of
#        every CJK/Cyrillic name collapsing to `skill`
#   5 -- an item file that is a link out of the clone is skipped (see
#        `escapes`), so a cache that indexed one must be rescanned to drop it
#   6 -- an item whose files collide by case with another path in the tap
#        is dropped on a case-insensitive clone (see `drop_case_collisions`)
#   7 -- `frontmatter` folds an indented continuation carrying ": " into
#        the plain scalar above it instead of dropping it and every line
#        after, so a truncated description is restored on rescan
#   8 -- a slash command is named by its file, not its frontmatter `name`,
#        and keeps its namespace dir (`commands/frontend/test.md` is
#        `frontend/test`), as Claude Code and Gemini CLI name it
#   9 -- an entry whose name had to be slugged carries `original_name`, the
#        NFC name the tap wrote, so a rule or workflow named by a non-ASCII
#        file (`rules/naïve.mdc`, `commands/déploy.md`) installs by that name
#  10 -- a description longer than `DESCRIPTION_MAX` is clamped, and a file
#        that is binary (see `is_binary`) is no longer an item
#  11 -- Copilot's files are items: `*.instructions.md` is a rule, and
#        `*.prompt.md`, `*.agent.md` and `*.chatmode.md` are workflows, each
#        named without the second extension while that name is free in its
#        tap (`_keep_short_names_free`); a loose file carrying `color` is a
#        workflow (`WORKFLOW_META_KEYS`), and a loose subagent is named as
#        one rather than as a slash command (`workflows.detect_slot`)
#  12 -- a doc page under a workflow dir is not an item (`_is_doc_page`): an
#        ALL-CAPS stem with no item frontmatter (`QUICKSTART.md`,
#        `src/agents/AGENTS.md`) is dropped, a lowercase `changelog.md` or
#        `security.md` command is an item again, and so is any doc-named file
#        whose frontmatter describes an item (`commands/sc/index.md`)
#  13 -- `frontmatter` reads a quoted value as YAML does: one that goes on
#        past its first line is joined and unquoted, `''` and every
#        double-quoted escape are decoded, so 3,599 descriptions that showed
#        their own quotes, and 366 that showed `''`, read as written
CACHE_FORMAT = 13
# A cache is also stale when the tap's curated category has moved since it was
# written: `category` falls back to that value at scan time, so recategorising
# a registry in `registries.json` reached no machine that had already tapped it
# (127 registries sat in `general` with 16,538 entries stamped from it). The
# cache records the category it was scanned under as `tap_category`, and
# `_cache_record` compares it with today's — no format bump per recategorisation.

KIND_SKILL = "skill"
KIND_RULE = "rule"
KIND_WORKFLOW = "workflow"

# Rule files: Cursor MDC + the legacy single-file rule dotfiles.
RULE_SUFFIXES = {".mdc"}
RULE_FILENAMES = {".cursorrules", ".windsurfrules", ".clinerules"}
# GitHub Copilot's path-scoped instruction files, `x.instructions.md` with an
# `applyTo:` glob: a rule, as an `.mdc` is. Markdown, so the `*.md` in
# `gitutil.SPARSE_PATTERNS` already checks them out. Not
# `.github/copilot-instructions.md`: that is the repo's own always-on context
# file, which is not an item for the reason its CLAUDE.md is not one, and its
# `-instructions` keeps it out of this suffix.
RULE_MD_SUFFIXES = (".instructions.md",)
# Directory names that mark a Markdown file as a command/agent workflow.
WORKFLOW_DIRS = {"commands", "agents", "subagents", "workflows"}
# Frontmatter keys that betray a Claude Code subagent / slash command even
# when the file sits at a repo root rather than under a workflow dir. `color`
# is the subagent label `/agents` writes, and the only one of these that
# msitarzewski/agency-agents' personas carry: 267 of its 284 files have
# name, description and color and no `tools`, and were not items.
WORKFLOW_META_KEYS = {"tools", "model", "argument-hint", "allowed-tools",
                      "color"}
# Every second extension that names a file's kind, stripped from the name it
# is catalogued under: `a11y-audit.prompt.md` is `/a11y-audit` to Copilot, and
# was `a11y-audit.prompt` here. Only while the short name is free in its tap
# (`_keep_short_names_free`).
KIND_SUFFIXES = (*RULE_MD_SUFFIXES, *workflows.SUFFIX_SLOTS)
# Markdown stems that are a repo's own documentation in any spelling
# (`README.md`, `commands/readme.md`), never a workflow item -- see
# `_is_doc_page`, which also takes every ALL-CAPS stem. Not `changelog` or
# `security`: lowercase, each is a command name taps really ship
# (`commands/git/changelog.md`, `.opencode/commands/security.md`) -- over 470
# taps every lowercase `security.md` under a workflow dir and 5 of the 6
# `changelog.md` were commands -- while the pages spelled `CHANGELOG.md` /
# `SECURITY.md` are ALL-CAPS anyway. `index` stays: the same 470 taps hold 8
# docs-site `docs/agents/index.md`-style pages and one command, the
# SuperClaude `commands/sc/index.md`, which its frontmatter keeps.
DOC_STEMS = {"readme", "contributing", "license", "licence",
             "code_of_conduct", "index", "_index", "authors", "notice"}


def is_binary(data: bytes) -> bool:
    """True when ``data`` is not a text file an agent could read.

    A NUL in the first :data:`util.BINARY_SNIFF` bytes -- git's rule, and the
    window ``updatediff`` sniffs. Text that merely is not UTF-8 (a Latin-1
    ``café``) is still somebody's Markdown and stays an item, decoded with
    replacement as ``rag.read_body`` decodes it; random bytes carry a NUL in
    that window all but certainly. Without this, ``commands/x.md`` holding
    random bytes was catalogued, installed into every agent as a workflow and
    served by ``boost_read`` as a page of U+FFFD and raw control bytes.
    """
    return b"\0" in data[:util.BINARY_SNIFF]


def _read(path: Path) -> tuple[dict, str] | None:
    """``path`` parsed, or None when it cannot be read or is not text.

    One gate for all three kinds: a skill, a rule and a workflow are each
    somebody's Markdown, and a binary is none of them.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if is_binary(data):
        return None
    # Universal newlines, as ``read_text`` applied: `rag.read_body` still reads
    # that way, and a CRLF body kept verbatim here would hash to a digest the
    # index's own text never reproduces.
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return frontmatter.parse(text)


def _text(meta: dict, key: str) -> str:
    """A scalar frontmatter field as stripped text (`util.frontmatter_text`)."""
    return util.frontmatter_text(meta, key)


# What `_make_entry` stamps when the file declares no version, so the entry's
# version field is always a sortable string.
UNDECLARED_VERSION = "0.0.0"


def declared_version(entry: dict) -> str:
    """The version the item's own file declares, or ``""`` when it declares none.

    ``entry["version"]`` cannot answer that: an unversioned file is stamped
    ``0.0.0``, which is a fine sort key and a false statement in anything meant
    for auditing — provenance read ``@ 0.0.0`` for a version that exists
    nowhere in the source. The frontmatter (``entry["meta"]``) is the record of
    what was declared. An entry carrying no ``meta`` (synthesised, or an old
    cache) falls back to the field, with the placeholder read as absent.
    """
    meta = entry.get("meta")
    if isinstance(meta, dict):
        return str(entry.get("version") or "") if _text(meta, "version") else ""
    version = str(entry.get("version") or "")
    return "" if version == UNDECLARED_VERSION else version


#: The longest description the catalog keeps, in characters, ellipsis
#: included. A description is one paragraph saying what an item is for; one
#: tap's 1 MB description made every `boost_search`/`boost_info` MCP reply
#: that matched it 1 MB, and a 13,000-line `boost info`. Clamped at scan time
#: so the entry, its search blob, its digest and every sink agree.
DESCRIPTION_MAX = 1024


def clamp_description(desc: str) -> str:
    """``desc`` cut to :data:`DESCRIPTION_MAX`, at a word where one is near.

    The cut lands on the last space in the budget unless that would drop more
    than a quarter of it (one long token), and ends in ``…`` so the reader
    can see the text continues.
    """
    if len(desc) <= DESCRIPTION_MAX:
        return desc
    budget = DESCRIPTION_MAX - 1
    head = desc[:budget]
    space = head.rfind(" ")
    if space >= budget * 3 // 4:
        head = head[:space]
    return head.rstrip() + "…"


def _description(meta: dict, body: str) -> str:
    desc = _text(meta, "description")
    if desc:
        return clamp_description(desc)
    for line in body.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line[:160]
    return ""


def describe(meta: dict, body: str) -> str:
    """The description the scanner indexes for an item with this frontmatter.

    Public so a reader of an installed copy (``installedview``) derives the
    same text a scan does: a SKILL.md with no ``description:`` is described by
    its first prose line, and reading only the frontmatter there reported an
    unchanged install as having no description and an "upstream" one.
    """
    return _description(meta, body)


def _content_digest(name: str, description: str, body: str) -> str:
    """Content identity for an item: what it *is*, independent of where it sits.

    Deliberately not the file bytes and not the body alone. The text hashed here
    is exactly what :func:`rag.read_body` assembles — ``name``, ``description``,
    then the frontmatter-stripped body — because that is the string boost
    already treats as an item's content everywhere it clusters copies, and two
    identity keys that *nearly* agree are worse than one.

    Measured over a real 460-tap install (60,047 entries), against the two
    alternatives that look reasonable:

        name+description+body   41,051 clusters   0 span >1 name   <- this
        body only               40,372 clusters   259 span >1 name
        name+description        37,668 clusters   2 span >1 name

    Body-only merges 259 clusters that span different names — the
    ``admin-interface-rule`` collision #366 fixed, where one registry ships two
    unrelated rules under one name. Metadata-only over-collapses in the other
    direction: 3,383 clusters of items that share a name and description while
    carrying genuinely different prose. Including all three separates both.

    Truncated to 16 hex chars to match the index, which stores one of these per
    document; the full digest doubles the index for collision odds that are
    already negligible at 60k items.
    """
    text = "%s\n%s\n%s" % (name, description, body)
    return hashlib.sha256(text.strip().encode("utf-8", "replace")).hexdigest()[:16]


def content_unique(entries: Iterable[dict]) -> list[dict]:
    """The first entry of each distinct ``content`` digest, in scan order.

    An entry carrying no digest is always kept. Two absences are not a match:
    a cache written before ``CACHE_FORMAT`` stamped the field, or an entry
    synthesised without one, says nothing about what that item *is*, and
    collapsing unknowns into each other silently deletes real items.

    The digest is :func:`_content_digest` — ``name``, ``description`` and the
    frontmatter-stripped body — which is the identity
    :func:`rag.dedupe_by_content` collapses a ranked list on. It is not
    ``scripts/measure_registry.py``'s digest, which hashes the body alone with
    agent dotdir tokens normalised so one skill rendered into ``.claude/``,
    ``.cursor/`` and ``.gemini/`` counts once. That is the right question for
    ``est_items`` and the wrong one here: the gate scores those renders as
    separate competing rows, so a measure that merges them cannot describe the
    corpus it ranks.
    """
    seen: set[str] = set()
    out: list[dict] = []
    for entry in entries:
        digest = entry.get("content")
        if not digest:
            out.append(entry)
            continue
        if digest in seen:
            continue
        seen.add(digest)
        out.append(entry)
    return out


def distinct_content(entries: Iterable[dict]) -> int:
    """How many distinct content identities ``entries`` holds.

    ``len(content_unique(entries))``, and deliberately not
    ``len({e["content"] for e in entries})``: the set comprehension collapses
    every entry with no recorded digest into one ``None``, which is the one
    answer :func:`content_unique` exists to refuse.
    """
    return len(content_unique(entries))


def _entry_category(meta: dict, tap_category: str) -> str:
    """An item's own category, falling back to its tap's curated category.

    Declared beats inherited: an item that names its own frontmatter
    ``category`` (or, failing that, its first ``tags`` entry) is trusted over
    the registry-wide label, because one registry can genuinely mix domains
    (see CLAUDE.md's design-domain note on `awesome-design-skills` vs
    `ai-design-skills`). ``tap_category`` — looked up once per scan from the
    bundled registry catalog, never per item — is everything an un-annotated
    item has, and is itself often empty for a tap outside the bundled registry catalog.
    """
    own = _text(meta, "category")
    if own:
        return own
    tags = meta.get("tags")
    if isinstance(tags, list):
        for tag in tags:
            tag = str(tag or "").strip()
            if tag:
                return tag
    return tap_category


def _entry_slug(name: str, default_name: str) -> str:
    """The catalog name for frontmatter ``name``: safe as a path component,
    and distinct for distinct names.

    ``util.safe_component`` keeps ``[a-z0-9-]`` and nothing else, so every CJK
    or Cyrillic name became the generic ``skill`` — two in one tap read as one
    name shipped twice, and neither was installable by what the tap calls it.
    Accents are folded first (``café`` -> ``cafe``). A name that still loses
    letters takes its directory (``skills/jp`` -> ``jp``) when nothing of it
    survives, and otherwise keeps what survives plus a hash of the original,
    so ``日本語 tools`` and ``한국어 tools`` are not both ``tools``. A name with
    nothing slug-able at all (``🚀``, ``!!!``) is the same no-survivor case:
    two emoji names must not both read as ``skill``. The hash is
    of the name alone, so the slug is stable across scans and machines —
    and of its NFC form, so a name read off an NFD filesystem (macOS) slugs
    to the same hash as the one typed in NFC.
    """
    name = unicodedata.normalize("NFC", name)
    if util.is_safe_component(name):
        return name
    folded = "".join(c for c in unicodedata.normalize("NFKD", name)
                     if not unicodedata.combining(c))
    survived = util._slug_or_none(folded)
    if survived and not any(c.isalnum() and not c.isascii() for c in folded):
        return survived
    digest = hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    if survived:
        return survived + "-" + digest
    if util.is_safe_component(default_name):
        return default_name
    return "skill-" + digest


def _suffixed(filename: str, suffixes: Iterable[str]) -> str | None:
    """The one of ``suffixes`` that ``filename`` ends in, case-blind, with a
    stem in front of it; None otherwise. A file named ``.prompt.md`` is a
    dotfile, not a prompt."""
    low = filename.lower()
    return next((s for s in suffixes
                 if low.endswith(s) and len(low) > len(s)), None)


def item_stem(filename: str, short: bool = True) -> str:
    """``filename`` without its extension, or without its
    :data:`KIND_SUFFIXES` second extension when it carries one
    (``a11y-audit.prompt.md`` -> ``a11y-audit``). ``short=False`` keeps the
    second extension (``a11y-audit.prompt``)."""
    suffix = _suffixed(filename, KIND_SUFFIXES) if short else None
    return filename[:-len(suffix)] if suffix else Path(filename).stem


def command_name(rel: str, meta: dict | None = None,
                 short: bool = True) -> str | None:
    """The catalog name of the slash command at ``rel`` whose frontmatter is
    ``meta``, or None if it is not one (a subagent, :func:`workflows.
    detect_slot`).

    The file name, never the frontmatter ``name``: Claude Code names a command
    after its "File name without extension" and supports a skill's
    frontmatter on it "except ``name``", so a tap's ``commands/review.md``
    carrying ``name: Code Review Helper`` is ``/review`` — and installing it
    as ``code-review-helper`` made the command the tap documents not exist.
    Its namespace dirs are kept (:func:`workflows.command_namespace`), each
    part slugged on its own so the ``/`` survives. ``short`` is
    :func:`item_stem`'s.
    """
    if workflows.detect_slot(rel, meta) != workflows.SLOT_COMMANDS:
        return None
    parts = (*workflows.command_namespace(rel),
             item_stem(Path(rel).name, short))
    return workflows.NAMESPACE_SEP.join(_entry_slug(p, p) for p in parts)


def _typed_command_name(rel: str, short: bool = True) -> str:
    """The unslugged name of the command at ``rel`` (``commands/déploy.md``
    -> ``déploy``) — what a user reading the tap types to install it."""
    parts = (*workflows.command_namespace(rel),
             item_stem(Path(rel).name, short))
    return workflows.NAMESPACE_SEP.join(parts)


def _make_entry(root: Path, defining_file: Path, kind: str, default_name: str,
                tap_name: str, curated: bool, meta: dict, body: str,
                tap_category: str = "", fixed_name: str | None = None,
                typed_name: str | None = None) -> dict:
    name = _text(meta, "name") or default_name
    # Slugify anything that is not already a safe path component, not just names
    # containing a space: this name becomes a rule/workflow filename, so
    # `../../..` has to be neutralized at index time too, not only at the sinks.
    slug = fixed_name or _entry_slug(name, default_name)
    description = _description(meta, body)
    if (isinstance(meta.get("description"), str)
            and len(meta["description"]) > DESCRIPTION_MAX):
        # The cached frontmatter too: `_search_blob` flattens it, so a clamp
        # on the field alone still stored and searched the whole megabyte.
        meta = meta | {"description": description}
    item_dir = defining_file.parent
    entry = {
        "name": slug,
        "description": description,
        "version": _text(meta, "version") or UNDECLARED_VERSION,
        "tap": tap_name,
        "curated": curated,
        "kind": kind,
        "category": _entry_category(meta, tap_category),
        "rel_dir": item_dir.relative_to(root).as_posix() if item_dir != root else ".",
        "skill_md": defining_file.relative_to(root).as_posix(),
        "meta": meta,
        # Free here and nowhere else: the body is already read, parsed and about
        # to be discarded. `rag` used to re-open all 60k files at index time to
        # recompute exactly this (~14 s on a real install) because the entry did
        # not carry it.
        "content": _content_digest(slug, description, body),
        # Lowercased substring-search blob, flattened once at index time so
        # search() never re-walks the frontmatter per query (see _search_blob).
        "search_blob": _search_blob(slug, description, meta),
    }
    # The name the tap wrote, when it had to be slugged, so `find` can alias
    # it. A skill's is also in `meta["name"]`, but a rule or workflow is named
    # by its *file* and has no meta name to fall back on — `rules/naïve.mdc`
    # was catalogued as `naive` and `boost install naïve` found nothing.
    original = unicodedata.normalize("NFC", typed_name or name)
    if original != slug:
        entry["original_name"] = original
    return entry


def _classify_rule(path: Path) -> bool:
    return (path.name in RULE_FILENAMES
            or path.suffix.lower() in RULE_SUFFIXES
            or _suffixed(path.name, RULE_MD_SUFFIXES) is not None)


def _declares_workflow(meta: dict) -> bool:
    """True when ``meta`` is a subagent's or slash command's frontmatter: a
    ``name``, a ``description`` and one of :data:`WORKFLOW_META_KEYS`."""
    return bool(meta.get("name") and meta.get("description")
                and (WORKFLOW_META_KEYS & set(meta)))


def _describes_an_item(meta: dict) -> bool:
    """True when ``meta`` makes a doc-shaped file an item anyway: a
    ``description`` plus a ``name`` or one of :data:`WORKFLOW_META_KEYS`.

    Looser than :func:`_declares_workflow` on purpose. That one decides
    whether a loose file anywhere is a workflow; this one only overrides a
    doc-shaped stem already under a workflow dir, where a real item's
    frontmatter need not use Claude's keys: claude-office-skills/skills's
    ``agents/*/AGENT.md`` carry ``name``, ``description``, ``skills`` and
    ``mcp_tools``, and langchain-ai/deepagents's ``AGENTS.md`` subagents a
    ``description`` and ``tools`` with no ``name``. A docs-site page carries
    a ``description`` and neither (microsoft/hve-core's ``README.md``,
    ``docs/agents/index.md`` with a ``title``), so it stays a page.
    """
    return bool(meta.get("description")
                and (meta.get("name") or (WORKFLOW_META_KEYS & set(meta))))


def _all_caps(stem: str) -> bool:
    """True when ``stem`` has at least two letters and every one of them is
    an ASCII capital: ``QUICKSTART``, ``ORCHESTRATION-README``, ``AGENTS``.

    ASCII on purpose -- a CJK letter is ``isalpha()`` and never upper, and a
    Greek capital would pass ``isupper()`` -- and two letters so a one-letter
    stem says nothing about its author's intent.
    """
    letters = [c for c in stem if c.isalpha()]
    return len(letters) >= 2 and all("A" <= c <= "Z" for c in letters)


def _is_doc_page(stem: str, meta: dict) -> bool:
    """True when a Markdown file whose stem is ``stem`` documents its repo
    rather than being one of its workflows.

    Doc-shaped stem AND no item frontmatter (:func:`_describes_an_item`).
    The stem is doc-shaped when it is in :data:`DOC_STEMS` in any case, or
    written ALL-CAPS, which is how a repo names the pages it means people to
    read: qdhenry/Claude-Command-Suite's
    ``.claude/commands/skills/QUICKSTART.md`` was indexed as the command
    ``skills/QUICKSTART`` and ranked first for "write good git commit
    messages". Over 470 taps (10,687 workflow items) the ALL-CAPS stems
    indexed as workflows were 90: 30 such pages, not one with frontmatter,
    and 60 real items that all carry it -- 48 nowork-studio ``WORKFLOW.md``
    commands, 4 with the whole :func:`_declares_workflow` signature
    (qdhenry's ``agents/TASK-STATUS-PROTOCOL.md`` among them), and 8
    subagents whose keys are not Claude's -- hence the exception, and its second
    half: 9 microsoft/hve-core ``README.md`` files carry a docs-site
    ``description`` and nothing else.
    """
    return ((stem.lower() in DOC_STEMS or _all_caps(stem))
            and not _describes_an_item(meta))


def _classify_workflow(path: Path, meta: dict) -> bool:
    """A Markdown file is a workflow if it names itself one by a Copilot
    suffix (:data:`workflows.SUFFIX_SLOTS`), or is not a doc page
    (:func:`_is_doc_page`) and lives under a commands/agents/workflows
    directory or carries subagent/slash-command frontmatter.

    The suffix is checked first because it is a declaration, as the
    frontmatter is: no :data:`DOC_STEMS` stem ever carries one, and an
    ALL-CAPS ``X.prompt.md`` is still a prompt file Copilot loads."""
    if path.suffix.lower() != ".md" or path.name == "SKILL.md":
        return False
    if workflows.suffix_slot(path.name) is not None:
        return True
    if _is_doc_page(path.stem, meta):
        return False
    parent_parts = {p.lower() for p in path.parent.parts}
    if parent_parts & WORKFLOW_DIRS:
        return True
    return _declares_workflow(meta)


def escapes(root: Path, path: Path) -> bool:
    """True when ``path``, links followed, is not inside ``root``.

    Both sides are resolved: on macOS a tempdir under ``/var/folders`` is
    really ``/private/var/...``, and resolving one side only compares a real
    path against a nominal one. A path ``realpath`` rejects counts as
    escaping — refusing it costs one item, serving it costs a file.
    """
    try:
        return not Path(os.path.realpath(path)).is_relative_to(
            os.path.realpath(root))
    except ValueError:      # an embedded NUL: not a path at all
        return True


def _escaping(root: Path, path: Path, escaped: list[str] | None) -> bool:
    """`escapes` for one scanned file, recording it in ``escaped``.

    ``os.walk`` does not follow directory links, so inside one walk the only
    way out of the clone is the file itself being a link: the cheap
    ``is_symlink`` gates the two ``realpath`` calls.
    """
    if not (path.is_symlink() and escapes(root, path)):
        return False
    if escaped is not None:
        escaped.append(path.relative_to(root).as_posix())
    return True


def scan_dir(root: Path, tap_name: str = "local", curated: bool = False,
             escaped: list[str] | None = None) -> list[dict]:
    """Walk `root` and index every skill/rule/workflow into entry dicts.

    Files inside a SKILL.md dir belong to that skill, never re-indexed;
    output is sorted by (skill_md, name) regardless of walk order.

    An item file that is a link leading out of `root` is skipped, before it
    is opened, and its path relative to `root` appended to ``escaped``. A tap
    is somebody else's repo: a ``SKILL.md -> ../../../.ssh/id_rsa`` put the
    key in the BM25 index, in `boost_search` results and in `boost_read`.
    """
    root = Path(root)
    entries: list[dict] = []
    skill_dirs: set[Path] = set()
    shortened: list[tuple[int, tuple]] = []
    # Looked up once per scan (one JSON read of the bundled registry catalog),
    # not once per item — the whole point of threading it through rather than
    # having `_entry_category` call `config.registry_categories()` itself.
    tap_category = config.registry_categories().get(tap_name, "")
    # One top-down walk instead of two rglob passes: prune ignored dirs in place
    # so we never descend into .git/__pycache__, and test skill-dir membership
    # against a set via each dir's own ancestor chain rather than O(files × dirs).
    # Top-down order guarantees a file's governing SKILL.md dir is seen first, and
    # the final entries.sort() normalizes output order regardless of walk order.
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in util.IGNORED]
        here = Path(dirpath)
        # A directory holding a SKILL.md is a skill: index it and remember the
        # dir so its other files are not re-indexed as loose rules/workflows.
        if "SKILL.md" in filenames:
            # An escaping, unreadable or binary SKILL.md still marks its dir a
            # skill dir, so its sibling .md files are not indexed as loose
            # workflows instead.
            skill_dirs.add(here)
            parsed = (None if _escaping(root, here / "SKILL.md", escaped)
                      else _read(here / "SKILL.md"))
            if parsed is not None:
                meta, body = parsed
                default = here.name if here != root else root.name
                entries.append(_make_entry(root, here / "SKILL.md", KIND_SKILL,
                                           default, tap_name, curated,
                                           meta, body, tap_category))
        # Files inside any skill directory belong to that skill, never re-indexed.
        if here in skill_dirs or any(a in skill_dirs for a in here.parents):
            continue
        for name in filenames:
            path = here / name
            is_rule = _classify_rule(path)
            is_md = path.suffix.lower() == ".md" and path.name != "SKILL.md"
            if not is_rule and not is_md:
                continue
            if _escaping(root, path, escaped):
                continue
            parsed = _read(path)
            if parsed is None:
                continue
            meta, body = parsed
            if is_rule:
                kind = KIND_RULE
            elif _classify_workflow(path, meta):
                kind = KIND_WORKFLOW
            else:
                continue
            item = (path, kind, meta, body)
            entries.append(_loose_entry(root, item, tap_name, curated,
                                        tap_category))
            if _suffixed(path.name, KIND_SUFFIXES) is not None:
                shortened.append((len(entries) - 1, item))

    _keep_short_names_free(entries, shortened, root, tap_name, curated,
                           tap_category)
    entries.sort(key=operator.itemgetter("skill_md", "name"))
    return entries


def _loose_entry(root: Path, item: tuple[Path, str, dict, str], tap_name: str,
                 curated: bool, tap_category: str, short: bool = True) -> dict:
    """The entry for a rule or workflow file, ``item`` being ``(path, kind,
    meta, body)``; ``short`` is :func:`item_stem`'s."""
    path, kind, meta, body = item
    if path.name in RULE_FILENAMES:
        default = path.parent.name if path.parent != root else root.name
    else:
        default = item_stem(path.name, short)
    rel = path.relative_to(root).as_posix()
    fixed = command_name(rel, meta, short) if kind == KIND_WORKFLOW else None
    return _make_entry(root, path, kind, default, tap_name, curated, meta,
                       body, tap_category, fixed_name=fixed,
                       typed_name=(_typed_command_name(rel, short)
                                   if fixed else None))


def _keep_short_names_free(entries: list[dict],
                           shortened: list[tuple[int, tuple]], root: Path,
                           tap_name: str, curated: bool,
                           tap_category: str) -> None:
    """Give a :data:`KIND_SUFFIXES` file its second extension back when its
    short name is not free in the tap.

    ``shortened`` holds ``(index into entries, item)`` for each file that
    carries one. A short name another row of the same scan also holds turns
    a name that resolved into a same-tap ambiguity: canonical/copilot-
    collections ships ``skills/secret-guard/`` and
    ``assets/instructions/common/secret-guard.instructions.md``, and
    ``boost install secret-guard`` installed the skill until the rule was
    indexed as ``secret-guard`` beside it. Such a row is named by its full
    stem, ``secret-guard.instructions``, which is also what it was called
    before the suffix was dropped. A row named by its frontmatter keeps that
    name: the rebuild only differs when the name came from the file.

    The counts are taken once, before any row is renamed, so the outcome
    does not depend on walk order, and two short names that collide only
    with each other (``qa.agent.md`` beside ``qa.chatmode.md``) both go back.
    """
    taken: dict[str, int] = {}
    for entry in entries:
        taken[entry["name"]] = taken.get(entry["name"], 0) + 1
    for at, item in shortened:
        if taken[entries[at]["name"]] > 1:
            entries[at] = _loose_entry(root, item, tap_name, curated,
                                       tap_category, short=False)


#: Taps whose cache could not be saved this process — warned about once.
_UNSAVED: set[str] = set()

#: Taps whose escaping links were reported this process — warned about once.
_ESCAPED: set[str] = set()


def _report_escaped(tap_name: str, escaped: list[str]) -> None:
    """Warn, once per tap per process, about item links out of its clone."""
    if not escaped or tap_name in _ESCAPED:
        return
    _ESCAPED.add(tap_name)
    n = len(escaped)
    output.warn("skipped %d item%s in tap %s that link outside its clone: %s"
                % (n, "" if n == 1 else "s", tap_name, ", ".join(sorted(escaped))),
                stream=sys.stderr, wrap=True)


#: Taps whose case-colliding paths were reported this process — warned once.
_COLLIDED: set[str] = set()


def _fold(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


def drop_case_collisions(entries: list[dict], groups: list[list[str]]
                         ) -> tuple[list[dict], list[str]]:
    """``(kept, colliding paths)``: ``entries`` less every item a
    case-insensitive checkout merged with another.

    ``groups`` is :func:`gitutil.case_collisions`. A tap shipping
    ``skills/Lint`` and ``skills/lint`` checks out as one directory holding
    one SKILL.md and *both* skills' scripts: indexed as it stood it counted
    one item, named the other, and installed a mix of the two that doctor and
    verify called healthy. An item is dropped when its defining file is one
    of the colliding paths, or a colliding path sits inside its directory
    (a skill at the repo root holds them all), or its directory is itself
    one of a group of colliding dirs (``skills/Lint/`` beside
    ``skills/lint/``, which merge with no file colliding), since neither
    spelling can be told from the copy on disk. The second value lists the colliding paths
    that touched a dropped item, for the warning.
    """
    if not groups:
        return entries, []
    folded = {_fold(p): g for g in groups for p in g}
    kept: list[dict] = []
    hit: set[str] = set()
    for e in entries:
        own = _fold(e["skill_md"])
        if (e.get("kind") or KIND_SKILL) == KIND_SKILL:
            inside = "" if e["rel_dir"] == "." else _fold(e["rel_dir"]) + "/"
            # A file key inside the dir, or the dir itself spelled twice; a
            # dir key nested deeper only merges this skill's own subdirs.
            touched = [k for k in folded
                       if (k == inside if k.endswith("/")
                           else k.startswith(inside))]
        else:
            touched = [own] if own in folded else []
        if touched:
            for k in touched:
                hit.update(folded[k])
        else:
            kept.append(e)
    return kept, sorted(hit)


def _report_collided(tap_name: str, dropped: int, paths_: list[str]) -> None:
    """Warn, once per tap per process, about items a case clash dropped."""
    if not dropped or tap_name in _COLLIDED:
        return
    _COLLIDED.add(tap_name)
    output.warn("skipped %d item%s in tap %s whose paths differ only by case, "
                "which this filesystem cannot hold apart: %s"
                % (dropped, "" if dropped == 1 else "s", tap_name,
                   ", ".join(paths_)),
                stream=sys.stderr, wrap=True)


def _case_collisions(repo: Path) -> list[list[str]]:
    """:func:`gitutil.case_collisions`, or none where git cannot answer: the
    scan in hand is still the catalog."""
    try:
        return gitutil.case_collisions(repo)
    except BoostError:
        return []


def _holds(cache_file: Path, payload: str, generated: str) -> bool:
    """True when ``cache_file`` already says what ``payload`` does, but for
    when it was ``generated``.

    The file is re-serialized the way :func:`rebuild_tap` writes, stamped with
    the new ``generated``, and compared as text: a JSON value compares ``1``
    equal to ``True``, and its text does not. A missing, unreadable or corrupt
    file holds nothing, so the scan is written over it as before.
    """
    try:
        old = jsonstate.read_object(cache_file)[0]
    except OSError:
        # A cache dir that is not searchable (0o600) makes `Path.exists`
        # raise rather than answer. Nothing can be compared, so the write is
        # tried, and its failure is the warning the user gets, as before.
        return False
    return old is not None and json.dumps(
        old | {"generated": generated}, indent=1) == payload


def rebuild_tap(tap: registry.Tap) -> list[dict]:
    """Rescan a cloned tap and rewrite its JSON cache file -> entries.

    The file is left alone, bytes and mtime, when the rescan found exactly
    what it already says apart from its ``generated`` stamp (:func:`_holds`).

    Raises BoostError when the tap is not cloned; also drops the
    in-process entry cache so an immediate load sees the rebuild.
    """
    if not tap.is_cloned:
        raise BoostError("tap %s is not cloned" % tap.name,
                        hint="run `boost update %s`" % util.shell_arg(tap.name))
    escaped: list[str] = []
    scanned = scan_dir(tap.path, tap.name, tap.curated, escaped=escaped)
    _report_escaped(tap.name, escaped)
    entries, collided = drop_case_collisions(scanned,
                                             _case_collisions(tap.path))
    _report_collided(tap.name, len(scanned) - len(entries), collided)
    if not tap.owns_cache_file:
        # Its cache path is one of boost's own indexes (a tap configured
        # before `add` refused the name): the scan is the answer, and writing
        # it would replace the BM25 index. See registry.Tap.owns_cache_file.
        return entries
    generated = util.now_iso()
    payload = json.dumps({
        "tap": tap.name,
        "url": tap.url,
        "format": CACHE_FORMAT,
        "generated": generated,
        "commit": gitutil.head_commit(tap.path),
        "tap_category": config.registry_categories().get(tap.name, ""),
        "skills": entries,
    }, indent=1)
    # A rescan that found what the file already says leaves it alone, bytes
    # and mtime: `rag.stale` is stat-only, so a rewrite whose only news is
    # `generated` sent the next search into a full BM25 rebuild. The built-in
    # tap paid that on every no-op `update` and `heal` — no `.git`, so no HEAD,
    # so `cache_is_fresh` can never spare it the rescan. Any other difference
    # (an entry, the commit, the category, the format) is still written.
    if not _holds(tap.cache_file, payload, generated):
        # Replaced, not rewritten in place: a cache file this process cannot
        # write (what one `sudo boost` run leaves behind) turned the next
        # CACHE_FORMAT bump into exit 70 on search, info, update and heal —
        # and `update`, the remedy, crashed the same way. A replace needs the
        # directory writable, so a read-only dir holding a writable file falls
        # back to the in-place write that always worked there. If neither
        # lands (a full disk), the scan in hand is still the answer: a cache
        # is a speed-up, and failing to keep one is never an error (see
        # load_tap). That includes a cache dir it cannot create under a
        # read-only ~/.boost, which exited 70 here before `reindex` reached
        # the error it owes.
        try:
            paths.ensure_dirs()
            util.atomic_write_text(tap.cache_file, payload)
        except OSError:
            try:
                tap.cache_file.write_text(payload, encoding="utf-8")
            except OSError as e:
                # Once per tap per process: a command loads a tap more than
                # once.
                if tap.name not in _UNSAVED:
                    _UNSAVED.add(tap.name)
                    # Name the nearest directory that exists: when the cache
                    # dir itself could not be created, it is its parent that
                    # refuses, which is what rag._unsaved names too.
                    where = paths.nearest_existing(tap.cache_file.parent)
                    output.warn("could not save the catalog cache for %s "
                                "(%s) — this command uses a fresh scan; make "
                                "%s writable"
                                % (tap.name, e.strerror or e,
                                   paths.tilde(where)),
                                stream=sys.stderr, wrap=True)
    # Drop the mtime-keyed cache so a rebuild is visible to an immediately
    # following load even when the filesystem mtime granularity is coarse.
    _ENTRY_CACHE.pop(str(tap.cache_file), None)
    return entries


# Entry-set cache, keyed on each tap cache file's (mtime_ns, size) stamp. The
# BM25 index is mtime-cached the same way (rag._load_raw); without this, every
# search reparses every tap cache. Entries are treated read-only by callers, so
# the cached list is shared by reference (matching the index cache). Keying on
# nanosecond mtime + size catches rewrites a bare second-resolution mtime would
# miss. A record is ``(stamp, skills, is_current, commit, raw_commit,
# raw_format)``: the last two are the file's own ``commit`` and ``format``
# values, uncoerced, for :func:`cache_fields`.
_ENTRY_CACHE: dict[str, tuple[tuple[int, int], list[dict], bool, str,
                              object, object]] = {}


def _cache_record(tap: registry.Tap) -> tuple[list[dict], bool, str] | None:
    """``(skills, is_current, commit)`` for a tap's cache, or ``None`` when
    the file is missing, unreadable or corrupt. ``commit`` is the HEAD the
    cache was scanned at (``""`` when it never recorded one)."""
    if not tap.owns_cache_file:
        return None     # boost's own index, never this tap's catalog
    p = tap.cache_file
    key = str(p)
    try:
        st = p.stat()
    except OSError:
        _ENTRY_CACHE.pop(key, None)
        return None
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _ENTRY_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1], cached[2], cached[3]
    data = jsonstate.read_object(p)[0]
    if data is None:
        _ENTRY_CACHE.pop(key, None)
        return None
    skills = data.get("skills", [])
    # A cache predating `tap_category` reads as "", so it is current only for a
    # tap that has no curated category to have missed.
    current = (data.get("format") == CACHE_FORMAT
               and str(data.get("tap_category") or "")
               == config.registry_categories().get(tap.name, ""))
    raw_commit = data.get("commit")
    commit = raw_commit if isinstance(raw_commit, str) else ""
    _ENTRY_CACHE[key] = (stamp, skills, current, commit,
                         raw_commit, data.get("format"))
    return skills, current, commit


def cache_fields(tap: registry.Tap) -> tuple[object, object] | None:
    """The ``commit`` and ``format`` values a tap's cache holds, as written,
    from the memo alone, or ``None`` when the memo cannot say.

    It answers only while :data:`_ENTRY_CACHE` holds this exact file (the
    same ``(mtime_ns, size)`` stamp :func:`_cache_record` keys on), and never
    reads the file itself: a caller that gets ``None`` reads it as it did
    before. A search that finds the index stale has just loaded every tap
    through :func:`all_entries`, and ``rag`` then parsed each of the 471
    caches whole again for these two values: 0.35-0.45 s of a search that
    took 2.1 s with every tap reused. The values are not coerced, so a caller applies exactly the
    checks it applied to its own parse.
    """
    if not tap.owns_cache_file:
        return None
    p = tap.cache_file
    try:
        st = p.stat()
    except OSError:
        return None
    cached = _ENTRY_CACHE.get(str(p))
    if cached is None or cached[0] != (st.st_mtime_ns, st.st_size):
        return None
    return cached[4], cached[5]


def _cached_tap(tap: registry.Tap) -> tuple[list[dict], bool] | None:
    """``(skills, is_current)`` for a tap's cache, or ``None`` to force a
    rebuild (file missing, unreadable, or corrupt JSON).

    ``is_current`` says whether the cache was written by this scanner, under
    the tap category the bundled registry data names today. It is
    reported rather than acted on here because the right response depends on
    something this function cannot see: whether the clone is still on disk to
    rescan. A stale cache is not *wrong* — it is missing fields its consumers
    have since learned to want, and every one of them degrades cleanly without
    them — so discarding it unconditionally would trade a missing digest for
    missing entries, which is the worse failure.
    """
    rec = _cache_record(tap)
    return None if rec is None else (rec[0], rec[1])


def cache_is_fresh(tap: registry.Tap, head: str | None = None) -> bool:
    """True when a tap's cache needs no rescan: it exists, parses, was written
    at this ``CACHE_FORMAT`` under the tap category the registry data names
    today, stamps the tap's current ★, and was scanned at the clone's current
    HEAD.

    ``update`` and ``heal`` ask this before :func:`rebuild_tap`. Rescanning an
    unchanged tap is not just slow (a full ``scan_dir``; ~20 s across a 63k-item
    install that had nothing to do): the rewrite bumps the cache mtime, and
    ``rag.stale`` is stat-only, so the next search rebuilt the BM25 index too.
    An unresolvable HEAD (``""``) is never fresh — two unknowns are not a match.
    ``head`` lets a caller that already resolved it skip the git subprocess.
    """
    rec = _cache_record(tap)
    if rec is None or not rec[1]:
        return False
    # ``curated`` is config, stamped onto every entry at scan time: a tap whose
    # ★ was set or cleared since (`heal` unstarring one) needs the restamp.
    if any(bool(e.get("curated")) != tap.curated for e in rec[0][:1]):
        return False
    if head is None:
        head = gitutil.head_commit(tap.path) if tap.is_cloned else ""
    return bool(head) and rec[2] == head


def stale_commit(tap: registry.Tap, head: str | None = None
                 ) -> tuple[str, str] | None:
    """``(scanned_at, clone_head)`` when a tap's cache records a commit other
    than the clone's HEAD, else ``None``.

    The one staleness :func:`load_tap` does *not* repair on its own: it
    rescans an old ``CACHE_FORMAT`` but serves a cache scanned at another
    commit as-is (checking HEAD costs a git subprocess per tap, which the
    search path must not pay). So an update interrupted between the reset and
    the cache rewrite, or a hand ``git pull`` in the clone, left every lookup
    answering from the old tree — ``install`` said "no skill named" for a
    skill on disk while ``doctor`` said healthy. ``boost heal`` rescans it.
    Both sides must be known: an unrecorded or unresolvable commit is not
    evidence of a mismatch.

    The cache's header (:func:`_cache_commit`) can clear a tap, never convict
    one: a file whose rows do not parse records no commit, whatever its first
    lines say, so a header naming another commit is confirmed by the full
    read. Doctor asks this of every tap, and parsing 471 whole catalogues
    for one field each was a fifth of the command.
    """
    said = _cache_commit(tap)
    if said == "":
        return None
    if said is not None:
        if head is None:
            head = gitutil.head_commit(tap.path) if tap.is_cloned else ""
        if not head or head == said:
            return None
    rec = _cache_record(tap)
    if rec is None or not rec[2]:
        return None
    if head is None:
        head = gitutil.head_commit(tap.path) if tap.is_cloned else ""
    return (rec[2], head) if head and head != rec[2] else None


#: Where :func:`rebuild_tap`'s payload ends its header and starts its rows.
_ROWS_KEY = b',\n "skills": '

#: How much of a cache :func:`_cache_commit` reads for its header: 306 bytes
#: at most over 471 real caches, so a header this misses is not one
#: :func:`rebuild_tap` wrote.
_HEADER_BYTES = 8192


def _cache_commit(tap: registry.Tap) -> str | None:
    """The commit a tap's cache records, read from its header alone, or
    ``None`` when the header cannot say.

    :func:`_cache_record`'s ``commit`` without parsing the rows:
    :func:`rebuild_tap` writes ``commit`` ahead of ``skills`` (``indent=1``),
    so the first bytes hold it. The memo answers first, exactly. Any other
    shape -- compact, CRLF from the non-atomic fallback write on Windows, a
    header past the first 8 KB, no ``commit`` key ahead of ``skills`` -- is
    ``None``, and :func:`stale_commit` reads the whole file as before. A
    header says nothing about the rows after it; that is the caller's to
    weigh.
    """
    if not tap.owns_cache_file:
        return None
    p = tap.cache_file
    try:
        st = p.stat()
        cached = _ENTRY_CACHE.get(str(p))
        if cached is not None and cached[0] == (st.st_mtime_ns, st.st_size):
            return cached[3]
        with p.open("rb") as f:
            first = f.read(_HEADER_BYTES)
        # Only an object parses with the brace put back. Bytes are cut before
        # decoding: the read may end inside a character, past the header.
        data = json.loads(
            first[:first.index(_ROWS_KEY)].decode("utf-8-sig") + "}")
    except (OSError, ValueError):
        return None
    if "commit" not in data:
        return None
    commit = data["commit"]
    return commit if isinstance(commit, str) else ""


def join_hints(*hints: str | None) -> str | None:
    """The non-empty ``hints`` as one ``; ``-separated line, or ``None``."""
    return "; ".join(h for h in hints if h) or None


#: ``owner/repo``, as :func:`installplan.untapped_repo` reads a qualifier
#: (catalog cannot import installplan; a unit test holds the two to one
#: answer).
_REPO_QUALIFIER = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

#: A URL that points into a repository rather than at it (GitHub's and
#: GitLab's ``/tree/<ref>/…`` and ``/blob/<ref>/…``): `boost tap` clones the
#: string it is given, so echoing one back is a command that fails.
_URL_INTO_REPO = re.compile(r"/(?:tree|blob)/")


def _untapped_qualifier_hint(qualifier: str, bare: str) -> str | None:
    """The tap step for ``owner/repo:name`` when no tap answers to it.

    Only the qualified form, and only a repo-shaped qualifier: that can only
    mean a repository, so the step is to tap it. Readers say so and stop —
    `boost cat` and `boost info` must never clone — while `boost install`
    offers the tap itself (``untapped_repo``).
    """
    if (not bare or not _REPO_QUALIFIER.fullmatch(qualifier)
            or qualifier.split("/")[0] in (".", "..")):
        return None
    # The qualifier needs no quoting: the shape above admits only characters
    # a shell reads literally. The bare name is whatever was typed.
    return ("`boost tap %s` first, then run this again (`boost install %s` "
            "offers to tap it for you)"
            % (qualifier, util.shell_arg("%s:%s" % (qualifier, bare))))


#: A repository URL with ``:item`` after its path, as ``tap:name`` spells it.
#: The path is required, so a port (``https://host:8443/…``) and an scp-style
#: ``git@host:owner/repo`` are not split: their ``:`` is followed by a ``/``.
_URL_THEN_ITEM = re.compile(
    r"((?:[A-Za-z][A-Za-z0-9+.-]*://[^/\s]+|git@[^:\s]+:)/?\S*?/\S+?)"
    r":([^/:\s]+)")


def _url_hint(url: str) -> str:
    """The next step for a repository URL pasted where an item name goes.

    `https://…/repo:skill` taps the URL before the ``:``; tapping the whole
    string would clone a repository named ``repo:skill``.
    """
    split = _URL_THEN_ITEM.fullmatch(url)
    if split:
        url = split.group(1)
    target = ("OWNER/REPO" if _URL_INTO_REPO.search(url)
              else util.shell_arg(url))
    return ("`boost tap %s` if that repository is not tapped yet, then name "
            "an item from it as tap:name" % target)


NO_TAPS_HINT = config.setup_hint("no taps configured — start with")


def search_hint(name: str) -> str:
    """The next step after a failed lookup of ``name``: ``boost search`` it,
    unless nothing is tapped — then search fails too ("no taps configured"),
    so the step is to tap something first — or, with config.json unusable,
    to repair it (:func:`registry.empty_state_hint`)."""
    if not builtin.configured_tap_count():
        return registry.empty_state_hint(NO_TAPS_HINT)
    return "try `boost search %s`" % name


def stale_commit_hint() -> str | None:
    """The remedy line for a failed lookup when some tap's cache predates its
    clone, or ``None`` when none does. Pays one git call per cloned tap, so it
    belongs on a failure path only."""
    stale = [t.name for t in registry.list_taps()
             if t.is_cloned and stale_commit(t) is not None]
    if not stale:
        return None
    return ("the catalog of %s was scanned at an older commit than %s clone "
            "— `boost heal` rescans it" % (", ".join(stale),
                                          "its" if len(stale) == 1 else "their"))


def name_index(entries: list[dict]) -> dict[str, list[dict]]:
    """``{name: [entries…]}`` over ``entries``, in their order.

    For a caller resolving one name per installed item: :func:`find` is a
    linear pass over the whole catalogue, so N installed items cost N x 70k
    comparisons where one pass and N dict lookups do.
    """
    idx: dict[str, list[dict]] = {}
    for e in entries:
        idx.setdefault(e["name"], []).append(e)
    return idx


def load_tap(tap: registry.Tap, rebuild: bool = False) -> list[dict]:
    """Return a tap's entries, from the mtime-keyed cache when fresh.

    `rebuild=True` or a missing/corrupt cache forces a rescan; an
    uncloned tap yields `[]`.

    A cache written by an older scanner is rescanned *when the clone is still
    there to rescan* — that is what backfills a new entry field across every tap
    on a machine (460 of them on a real install) without asking anyone to re-tap.
    When the clone is gone the stale entries are served as they are: consumers
    all degrade cleanly on a missing field, so refusing to answer would cost the
    user their catalogue to buy a digest.
    """
    # Under `no_rescan` the caller writes nothing: whatever the cache holds,
    # stale or not, and nothing at all for a tap with no readable cache.
    frozen = _NO_RESCAN.get()
    if not rebuild or frozen:
        cached = _cached_tap(tap)
        if cached is not None:
            skills, current = cached
            if current or frozen or not tap.is_cloned:
                return skills
            _say_rescanning()
    if tap.is_cloned and not frozen:
        return rebuild_tap(tap)
    return []


#: Set while a read-only caller holds :func:`no_rescan`.
_NO_RESCAN: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "boost_catalog_no_rescan", default=False)


@contextlib.contextmanager
def no_rescan() -> Iterator[None]:
    """Serve every tap catalogue as it is on disk while this is held.

    :func:`load_tap` rescans a missing, corrupt or older-format cache and
    writes it, the right default for a command whose answer depends on the
    catalogue. The MCP ``boost_doctor`` is read-only, and it reached that
    rescan twice: its item census (:func:`kind_counts`) rebuilt a deleted
    cache — so the "has no catalog cache" line it now carries could never
    fire, doctor curing what it had come to report — and the source lookup
    for a project skill whose files are gone (``store.project_source_moved``
    -> :func:`find_installed`) can read every tap on a miss. Held, every
    load serves the cache it finds, stale or not, and an unreadable one as
    empty; ``rebuild=True`` is not honoured either. :func:`cached_entries`
    is the same rule for one caller; this is it for a whole call tree.
    """
    token = _NO_RESCAN.set(True)
    try:
        yield
    finally:
        _NO_RESCAN.reset(token)


#: Whether this process has said it is rescanning stale caches: said once.
_RESCAN_SAID = False

#: The notice. "Each tap once", not "once": a command reads only the taps it
#: needs, so the rescan after an upgrade spreads over the next few commands.
RESCAN_NOTICE = ("rescanning tap catalogues an older boost wrote — each tap "
                 "once, after an upgrade")


def _say_rescanning() -> None:
    """Say, once per process, that caches an older boost wrote are rescanned.

    The commands after an upgrade that bumps ``CACHE_FORMAT`` rescan each
    tap they read, one item file at a time. On a copy of a 471-tap install
    the first ``boost search`` rescanned the 90 taps its dense pool reached
    (47 s) and the second the other 380 before rebuilding the BM25 index
    (190 s), with nothing on screen to say why. On stderr, so ``--json`` and
    the MCP server's stdout stay clean.

    The second of those prints under the "refreshing the search index"
    spinner, which owns the current line on a terminal: the line is blanked
    first, so the notice gets one of its own and the spinner redraws below it.
    """
    global _RESCAN_SAID
    if _RESCAN_SAID:
        return
    _RESCAN_SAID = True
    s = sys.stderr
    if output.color_level(s) > 0 and hasattr(s, "isatty") and s.isatty():
        s.write("\r" + " " * output.term_width(stream=s) + "\r")
    output.info(output.role(RESCAN_NOTICE, "muted", stream=s), stream=s)


def lint_targets(entries: list[dict], tap_root: Path,
                 names: list[str] | None = None,
                 ) -> tuple[list[tuple[str, Path]], list[dict]]:
    """Split tap entries into lintable skills and skipped rule/workflow items.

    `boost lint` scores a SKILL.md directory, so only `skill` entries are
    lintable: rules and workflows are single files with no SKILL.md and
    would every one of them score 0 with a bogus "missing SKILL.md".
    Returns `(targets, skipped)` — `targets` is `(name, item_dir)` per skill
    (an entry with no `kind` counts as a skill, for caches written before
    kinds existed), `skipped` is `{"name", "kind"}` per non-skill entry.
    A non-empty `names` filters both lists, so an explicitly named rule is
    still reported as skipped rather than vanishing — and a name matching
    neither list at all is a typo, so it raises rather than being dropped
    silently into a success line.

    A registry that vendors one skill into a copy per agent (a `content`
    digest shared across several `rel_dir`s) is one skill, not several — the
    house convention everywhere else (`measure_registry`, `resolve_one`) is to
    dedupe mirrors by content, and this used to be the one place reporting the
    opposite: 9 indistinguishable rows for 2 real skills. Only entries that
    *carry* a digest collapse; an absent digest never matches another absent
    digest, so caches from before content-hashing still list every copy.
    Distinct skills that happen to share a `name` still print separately, with
    `rel_dir` folded into the label so the rows are no longer identical text.
    """
    wanted = set(names or ())
    if wanted:
        unknown = sorted(wanted - {e["name"] for e in entries})
        if unknown:
            raise BoostError(
                "no such name%s in this tap: %s"
                % ("" if len(unknown) == 1 else "s", ", ".join(unknown)),
                hint="run without NAMEs to lint everything in the tap")
    kept: list[dict] = []
    skipped: list[dict] = []
    for entry in entries:
        if wanted and entry["name"] not in wanted:
            continue
        kind = entry.get("kind", KIND_SKILL)
        if kind != KIND_SKILL:
            skipped.append({"name": entry["name"], "kind": kind})
            continue
        kept.append(entry)
    # One rule, one implementation: mirrors of one skill lint once, and an
    # entry with no digest is never absorbed into another.
    skills = content_unique(kept)

    name_counts: dict[str, int] = {}
    for entry in skills:
        name_counts[entry["name"]] = name_counts.get(entry["name"], 0) + 1

    targets: list[tuple[str, Path]] = []
    for entry in skills:
        rel_dir = entry.get("rel_dir", ".")
        label = ("%s (%s)" % (entry["name"], rel_dir)
                 if name_counts[entry["name"]] > 1 else entry["name"])
        targets.append((label, Path(tap_root) / rel_dir))
    return targets, skipped


def is_path_target(name: str) -> bool:
    """True when `name` should be linted as a path on disk, not a resolved
    skill name — it looks like a path, or a path by that name is really there.

    `boost lint ./my-skill` used to reach only `_iter_installed`, which knows
    installed names and nothing else, so an author had to install a skill
    before they could lint it. A bare word with no separator that happens not
    to exist on disk still falls through to the installed-name lookup, so
    this never shadows an ordinary skill name.
    """
    return "/" in name or "\\" in name or Path(name).exists()


def resolve_path_target(name: str) -> Path:
    """`name` (a skill directory, or a path to its SKILL.md) -> the directory
    `util.score_skill` should read. Raises BoostError if nothing is there."""
    p = Path(name).expanduser()
    if p.is_file():
        p = p.parent
    if not p.is_dir():
        raise BoostError("no such directory: %s" % name,
                         hint="pass a skill directory, or the path to its SKILL.md")
    return p


#: How far :func:`skill_globs` looks: skill dirs at most this many levels
#: below the root (`plugins/<p>/.claude/skills/<s>` is five), and at most this
#: many directories visited in all. Past the budget it gives no answer rather
#: than a short count, so `boost lint ~` stays quick and never undercounts.
GLOB_DEPTH = 5
GLOB_BUDGET = 5000


def skill_globs(root: Path) -> tuple[int, list[str]]:
    """How many skill dirs sit below `root`, and shell globs naming their SKILL.md.

    For `boost lint DIR` on a directory that is not a skill itself — usually
    a registry root — so the note under its "missing SKILL.md" can say what
    would lint the skills under it: `DIR/skills/*/SKILL.md`. The globs end in
    `SKILL.md` because a `skills/*` would also hand lint a README or an empty
    dir, each another "missing SKILL.md" row.

    One glob per depth, with `*` where the dirs at that depth differ
    (`plugins/*/skills/*/SKILL.md`). A component starting with "." is never
    a `*`, which neither a shell nor :mod:`glob` matches against it, so
    `.claude/...` and `.cursor/...` get a glob each. :func:`glob_hint`
    spells each one. ``(0, [])`` when there are none, or when the walk runs
    past :data:`GLOB_BUDGET`.
    """
    root = Path(root)
    groups: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
    for visited, (dirpath, dirnames, filenames) in enumerate(os.walk(root), 1):
        if visited > GLOB_BUDGET:
            return 0, []
        rel = Path(dirpath).relative_to(root).parts
        if rel and "SKILL.md" in filenames:
            key = tuple(c if c.startswith(".") else "" for c in rel)
            groups.setdefault(key, []).append(rel)
        dirnames[:] = ([] if len(rel) >= GLOB_DEPTH
                       else [d for d in dirnames if d not in util.IGNORED])
    globs = [glob_hint(root, rels) for rels in groups.values()]
    return sum(len(rels) for rels in groups.values()), sorted(globs)


def glob_hint(root: PurePath, rels: list[tuple[str, ...]]) -> str:
    """One `boost lint` argument naming the SKILL.md of each dir in `rels`.

    `rels` are paths below `root`, all the same depth; a component they share
    is spelled out and one where they differ is a `*`. The parts are joined
    with `/` on every platform, so a Windows root does not end up
    `C:\\reg\\skills/*/SKILL.md`.

    A POSIX shell expands the `*`, so there each literal part is quoted for
    the shell and the `*` is left bare. cmd.exe and PowerShell expand
    nothing, so on Windows boost does (:func:`expand_path_globs`): the
    literal parts are glob-escaped and the whole pattern is quoted as one
    token, which does not depend on how a shell joins a quoted part to an
    unquoted one. Either way, expanding it gives back exactly the dirs in
    `rels`.
    """
    win = sys.platform == "win32"
    literal = glob.escape if win else util.shell_arg
    parts = [literal(root.as_posix())]
    for i, first in enumerate(rels[0]):
        same = all(r[i] == first for r in rels)
        parts.append(literal(first) if same else "*")
    pattern = "/".join([*parts, "SKILL.md"])
    return util.shell_arg(pattern) if win else pattern


def expand_path_globs(names: Iterable[str]) -> list[str]:
    """`boost lint` path arguments with any unexpanded glob expanded, in order.

    A name that exists is kept as it is, even with a `[` in it. One that does
    not is expanded with :mod:`glob` (after `~`), sorted; one that matches
    nothing is kept too, so it fails as "no such directory" as before. This
    is what makes the :func:`glob_hint` that `boost lint DIR` prints work
    where no shell expanded it: on Windows, or quoted.
    """
    expanded: list[str] = []
    for name in names:
        path = os.path.expanduser(name)
        hits = [] if Path(path).exists() else sorted(glob.glob(path))
        expanded += hits or [name]
    return expanded


#: The last :func:`all_entries` answer and the per-tap lists it was built
#: from. Holding the parts (not their ids) keeps a freed list's id from being
#: reused by a different one and mistaken for it.
_ALL_ENTRIES: tuple[tuple[list[dict], ...], list[dict]] | None = None


def _same_part(a: list[dict], b: list[dict]) -> bool:
    """Whether two per-tap entry lists are known to hold the same rows.

    Identity, which is what :data:`_ENTRY_CACHE` hands back while a tap's
    cache file is unchanged. Two empty lists also count: :func:`load_tap`
    returns a fresh ``[]`` for an uncloned tap with no cache, and without this
    one such tap on a machine would mean the memo never hit.
    """
    return a is b or (not a and not b)


def all_entries() -> list[dict]:
    """Return the entries of every configured tap, concatenated.

    Every call re-validates each tap's cache (one ``stat`` per tap, through
    :func:`load_tap`), but when every tap hands back the list it handed back
    last time, the concatenation from last time is returned — the *same*
    list object. Callers treat it read-only, as they already treat the
    per-tap lists :data:`_ENTRY_CACHE` shares, and that identity is what lets
    :func:`find` keep a name index for it rather than scan the whole catalogue
    once per name: ``boost outdated`` over 308 installed skills spent 1.2 s of
    1.4 s in those scans.
    """
    global _ALL_ENTRIES
    parts = tuple(load_tap(tap) for tap in registry.list_taps())
    memo = _ALL_ENTRIES
    if (memo is not None and len(memo[0]) == len(parts)
            and all(map(_same_part, memo[0], parts))):
        return memo[1]
    out: list[dict] = []
    for part in parts:
        out.extend(part)
    _ALL_ENTRIES = (parts, out)
    return out


def tap_entries(keep: Callable[[str], bool]) -> list[dict] | None:
    """:func:`all_entries` for the configured taps whose name ``keep`` accepts.

    Only those taps' caches are read, in config order. A caller that already
    knows which taps can answer — a ``tap:`` qualifier, a dense hit's tap —
    should not parse every catalogue on the machine to keep one tap's rows:
    on a 471-tap install that parse is ~0.2 s, and one tap's is ~1 ms.

    ``None`` when no configured tap is accepted, so a caller can tell "no
    such tap" from "a tap with nothing in it".

    A tap it does not select is not loaded, so its stale cache is not
    rescanned either: a :data:`CACHE_FORMAT` bump reaches such a tap only
    when something reads it, as with ``rag``'s survivors-only path. Don't
    rely on a qualified lookup to backfill the rest.
    """
    selected = [t for t in registry.list_taps() if keep(t.name)]
    if not selected:
        return None
    out: list[dict] = []
    for tap in selected:
        out.extend(load_tap(tap))
    return out


def cached_entries(keep: Callable[[str], bool] | None = None) -> list[dict]:
    """:func:`all_entries`, but never writing — whatever the caches hold.

    ``keep``, when given, reads only the configured taps whose name it accepts,
    in config order: the :func:`tap_entries` narrowing, for a caller that must
    not write either. ``None`` reads every tap.

    :func:`load_tap` *rescans* a missing or stale cache and writes it, which is
    the right default for a command whose answer depends on the catalogue. It
    is the wrong default for a read-only check bolted onto another command:
    ``boost doctor`` reports a missing cache as an issue and ``boost heal``
    rebuilds it, so a doctor that quietly rebuilt it first turned heal's
    "rebuilt catalog cache" into "nothing to heal" — doctor curing the thing it
    had just diagnosed.

    A tap with no cache contributes nothing rather than being scanned. Callers
    of this get a possibly-incomplete corpus by construction, so it suits a
    check that only ever *adds* an advisory line and must stay silent when it
    cannot see enough to be sure.
    """
    out: list[dict] = []
    for tap in registry.list_taps():
        if keep is not None and not keep(tap.name):
            continue
        cached = _cached_tap(tap)
        if cached is not None:
            out.extend(cached[0])
    return out


def kind_counts() -> dict[str, int]:
    """Per-kind entry counts across every configured tap.

    The same reads :func:`all_entries` does, one tap's cache at a time, without
    the concatenation. A caller that only wants the size of the corpus should
    not have to materialise it: the MCP ``boost_doctor`` handler took
    ``len(all_entries())``, which builds a 71,655-element list on a real
    install to produce one integer.

    An entry with no ``kind`` counts as a skill, the way it renders everywhere
    else. An unrecognised kind gets its own key rather than being dropped, so
    ``sum(kind_counts().values())`` equals ``len(all_entries())`` for any cache
    — including one written before a kind existed.
    """
    counts: dict[str, int] = {KIND_SKILL: 0, KIND_RULE: 0, KIND_WORKFLOW: 0}
    for tap in registry.list_taps():
        for entry in load_tap(tap):
            kind = entry.get("kind") or KIND_SKILL
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def split_name(name: str) -> tuple[str | None, str]:
    """Split a possibly tap-qualified name into ``(tap, bare_name)``.

    ``'owner/repo:skill'`` -> ``('owner/repo', 'skill')``; an unqualified name
    -> ``(None, name)``. The single place the ``tap:skill`` grammar is spelled
    out, so a caller that must look the name up somewhere keyed by the *bare*
    name — the lock file, the canonical store — splits it exactly the way
    :func:`find` does. ``None`` rather than ``""`` for the unqualified case, so
    a caller can tell "no qualifier given" from the degenerate ``":skill"``.
    """
    if ":" in name:
        tap, bare = name.rsplit(":", 1)
        return tap, bare
    return None, name


def _tap_tiers(qualifier: str) -> list[Callable[[str], bool]]:
    """The tests a ``tap:`` qualifier is matched by, best first.

    The same tiers as :func:`registry.get`: exact ``owner/repo``, the
    filesystem ``safe_name``, the bare repo tail, case-folded, then with or
    without ``.git``. Before the case-folded tier, `boost update Beta` acted on tap ``beta`` while `boost install
    Beta:x` answered "no tap named 'Beta'", so one spelling worked for every
    tap command and failed for every item command.
    """
    folded = registry.name_key(qualifier)
    repo = registry.repo_key(qualifier)
    return [lambda t: t == qualifier,
            lambda t: t.replace("/", "__") == qualifier,
            lambda t: t.split("/")[-1] == qualifier,
            lambda t: registry.name_key(t) == folded,
            lambda t: registry.repo_key(t) == repo]


def tap_matches(tap_name: str, qualifier: str) -> bool:
    """True when ``qualifier`` selects the single tap ``tap_name``.

    The one-candidate form of :func:`find`'s tap filter. Not a substitute for
    find's tiering, which picks the *best* tap among several; here there is
    only one to accept or reject, so any tier accepts it.
    """
    return bool(tap_name) and any(t(tap_name) for t in _tap_tiers(qualifier))


def selects_any(qualifiers: Iterable[str]) -> Callable[[str], bool]:
    """A test on a configured tap's name: does any of ``qualifiers`` select it.

    :func:`tap_matches` against each, any tier, with the tiers built once
    rather than per tap: it is asked of every configured tap (471 on a real
    install) to decide which catalogues an installed-item lookup reads. Any
    tier rather than the best, because :func:`find` keeps a row when its tap
    passes *some* tier of the qualifier, so every tap that can contribute
    passes this and the rest are read for nothing.
    """
    tiers = [tier for q in set(qualifiers) for tier in _tap_tiers(q)]
    return lambda tap_name: any(tier(tap_name) for tier in tiers)


def owner_matches(tap_name: str, owner: str) -> bool:
    """True when ``tap_name`` is an ``owner/repo`` tap owned by ``owner``.

    Case-folded, as GitHub treats owners. A local tap (no ``/``) has no owner,
    so it never matches.
    """
    head, sep, _tail = tap_name.partition("/")
    return bool(sep and owner) and head.casefold() == owner.casefold()


def source_filter(tap: str | None = None, owner: str | None = None
                  ) -> Callable[[str], bool] | None:
    """A test on a tap name for ``--tap``/``--owner``, or None if neither.

    Both must hold when both are given. One predicate for the catalogue rows
    and the skills.sh sources, so the two blocks of one search agree.
    """
    if not tap and not owner:
        return None

    def keep(name: str) -> bool:
        return ((not tap or tap_matches(name, tap))
                and (not owner or owner_matches(name, owner)))
    return keep


def source_scope(tap: str | None = None, owner: str | None = None,
                 ) -> list[dict] | None:
    """Every row of the taps ``--tap``/``--owner`` select, or None if neither.

    The corpus a narrowed search ranks, for the CLI and MCP alike. Ranking the
    whole catalogue and filtering the page afterwards loses rows twice over:
    a tap's copy of a file mirrored in a better-sourced tap is folded into that
    copy by the dedupe and then dropped by the filter, and the dense pool
    holds only the share of the tap that sat in the store's nearest rows.
    ``[]`` when the taps selected hold nothing.
    """
    keep = source_filter(tap, owner)
    if keep is None:
        return None
    return tap_entries(keep) or []


def unmatched_source(tap: str | None, owner: str | None,
                     names: Iterable[str]) -> str | None:
    """Why ``--tap``/``--owner`` selects none of ``names``, or None if it does.

    Without this a typo answered "no matches", a claim about a catalogue that
    was never searched.
    """
    names = list(names)
    if tap and not any(tap_matches(n, tap) for n in names):
        return "no tap named %r is configured" % tap
    if owner and not any(owner_matches(n, owner) for n in names):
        return "no configured tap is owned by %r" % owner
    return None


def for_tap(entry: dict | None, qualifier: str | None) -> dict | None:
    """``entry`` unless a ``tap:`` qualifier was given that it does not satisfy.

    A qualifier has to be honored against the *installed* record, not only the
    catalog: with one skill installed from tap A and asked about via
    ``tap-b:skill``, tap A's lock entry is the wrong answer, and reporting it
    would describe another tap's install as this one's.
    """
    if entry and qualifier and not tap_matches(
            str(entry.get("tap") or ""), qualifier):
        return None
    return entry


def for_lock(matches: list, lock: dict | None) -> dict | None:
    """The catalogue row to describe next to ``lock``: the installed tap's.

    ``matches[0]`` is whichever tap sorted first, so with a homonym in another
    tap the lock's version sat next to that other tap's description, latest
    and upstream — and "(up to date)" compared two different skills. When the
    lock names its tap, only that tap's row is the answer; none is better than
    another skill's facts. A lock with no tap (older format) keeps the old
    first-match behaviour, having nothing to narrow by.
    """
    lock_tap = str((lock or {}).get("tap") or "")
    if lock_tap:
        matches = [m for m in matches
                   if tap_matches(str(m.get("tap") or ""), lock_tap)]
    return matches[0] if matches else None


def events_for_tap(events: list, qualifier: str | None,
                   lock: dict | None) -> list:
    """``events`` that belong to a tap-qualified `stats` lookup.

    The journal keys on the bare name, so `stats fix:x` counted installs made
    from tap ``other``. With a qualifier, an event that records its tap counts
    only when that tap matches; one that records none (uninstall rows) counts
    only when the qualifier selects the installed tap (``lock`` is already
    narrowed to the qualifier by `store.resolve_lock_entry`).
    """
    if not qualifier:
        return events
    return [e for e in events
            if (tap_matches(str(e["tap"]), qualifier) if e.get("tap")
                else lock is not None)]


#: Name indexes for the last few corpora :func:`find` searched, keyed by the
#: corpus's id and holding the corpus itself (so the id cannot be reused) and
#: its length at build time (so an append is noticed). More than one slot
#: because ``install`` interleaves lookups in the shared catalogue with
#: lookups in :func:`cached_entries`, and rebuilding an index costs about ten
#: linear scans — a single slot would thrash into a regression.
_NAME_INDEX: dict[int, tuple[list[dict], int, dict[str, list[dict]]]] = {}
_NAME_INDEX_SLOTS = 4
#: ``boost serve`` resolves names from a ``ThreadingHTTPServer``; unlocked,
#: two threads evicting the same oldest slot raise ``KeyError`` out of a GET.
_NAME_INDEX_LOCK = threading.Lock()


def _name_index(pool: list[dict]) -> dict[str, list[dict]]:
    """``{name: [entries]}`` over ``pool``, each bucket in ``pool`` order.

    Built once per corpus and reused, so resolving k names costs one pass
    over the catalogue rather than k. A corpus mutated in place without
    changing length is not noticed; no caller does that, because every
    corpus here is one :func:`all_entries` or :func:`cached_entries` answer.
    """
    key = id(pool)
    with _NAME_INDEX_LOCK:
        hit = _NAME_INDEX.get(key)
        if hit is not None and hit[0] is pool and hit[1] == len(pool):
            return hit[2]
        index = _build_name_index(pool)
        _NAME_INDEX.pop(key, None)
        while len(_NAME_INDEX) >= _NAME_INDEX_SLOTS:
            del _NAME_INDEX[next(iter(_NAME_INDEX))]
        _NAME_INDEX[key] = (pool, len(pool), index)
        return index


def _build_name_index(pool: list[dict]) -> dict[str, list[dict]]:
    """:func:`_name_index` without the memo, for a corpus built per call.

    A qualified :func:`find` reads a fresh list of its taps' rows each time,
    so memoising it would only evict the whole-catalogue index from one of
    the few slots — and rebuilding that costs ~0.1 s, where this costs ~3 ms
    on the largest real tap.
    """
    index: dict[str, list[dict]] = {}
    for e in pool:
        index.setdefault(e["name"], []).append(e)
        # The name the tap wrote, when the catalog had to slug it
        # (`日本語` -> `jp`), so `boost install 日本語` finds what the tap
        # calls it. Only an unsafe original is indexed, and no slug is
        # ever unsafe, so an alias can never shadow another entry's name.
        # Keys are NFC, and `find` looks up in NFC, so a name typed in
        # NFD (pasted from a macOS filename) meets the same bucket.
        meta = e.get("meta")
        aliases = {unicodedata.normalize("NFC", a) for a in (
            _text(e, "original_name"),
            _text(meta, "name") if isinstance(meta, dict) else "") if a}
        for original in sorted(aliases):
            if original != e["name"] \
                    and not util.is_safe_component(original):
                index.setdefault(original, []).append(e)
    return index


def find(name: str, tap: str | None = None,
         entries: list[dict] | None = None) -> list[dict]:
    """Exact-name lookup. Supports 'owner/repo:skill' qualified form.

    ``entries`` searches a corpus the caller already has instead of reading
    every tap again: a caller resolving many names in a row (one per installed
    item) would otherwise pay a full :func:`all_entries` per name.

    A tap qualifier reads only the taps it can select (:func:`tap_entries`)
    instead of every catalogue. That is the same answer: :func:`_in_tap`
    keeps a row only when its tap passes one of the tiers, and a tap passing
    none contributes nothing. A qualifier that selects no configured tap
    reads everything, exactly as before.
    """
    qualifier, bare = split_name(name)
    if qualifier is not None:
        tap, name = qualifier, bare
    key = unicodedata.normalize("NFC", name)
    narrowed = (tap_entries(lambda t: tap_matches(t, tap))
                if tap and entries is None else None)
    if narrowed is not None:
        matches = list(_build_name_index(narrowed).get(key, ()))
    else:
        pool = all_entries() if entries is None else entries
        matches = list(_name_index(pool).get(key, ()))
    hits = _in_tap(matches, tap)
    # On no *hits*, not no matches: `boost/builtin:boost-first` with another
    # tap that ships a `boost-first` matched that tap's row, the qualifier
    # then filtered it out, and the fallback had already been skipped.
    if not hits and entries is None and _ships_builtin(name, tap):
        # One of the two items boost ships itself, on a machine whose
        # builtin tap was never registered, or was registered by a wheel
        # that predates the item. Registration used to happen only when the
        # user said yes to `boost mcp register`'s offer, so the decline
        # line's own advice -- `boost install boost-first` -- failed with
        # "no skill named", and on a Cursor- or Windsurf-only machine, where
        # no MCP host settles and no offer is ever made, nothing could
        # install it at all.
        #
        # Answered from the wheel, and nothing is written. This used to run
        # `builtin.ensure_tap()` and a rescan, which write config.json and
        # ~/.boost/repos/boost__builtin, from a lookup that `boost info`,
        # `boost cat`, `boost_read` and `boost_info` all make -- the last
        # two described as changing nothing. The install that needs the
        # tap on disk registers it (`store.install`), and the read paths
        # open the wheel's copy until then (`builtin.wheel_source`).
        hits = _in_tap([e for e in builtin.shipped_entries()
                        if e["name"] == name], tap)
    return hits


def finder(entries: list[dict]) -> Callable[[str, str | None], list[dict]]:
    """``find(name, tap, entries)``, as a function over one index built now.

    For a caller resolving many names in a corpus it read for itself — a
    narrowed one, a few taps' rows. The index is built here and not
    memoised: :func:`find` memoises by the corpus's identity in a few shared
    slots (:data:`_NAME_INDEX`), and a fresh list per call would push the
    whole-catalogue index out of them in a long-lived process (the MCP
    server's ``boost_doctor``, ``boost serve``), costing the next
    unqualified find a ~0.1 s rebuild. Like ``find`` with ``entries``, a miss
    is a miss: the builtin-wheel fallback is a whole-corpus answer.
    """
    index = _build_name_index(entries)

    def lookup(name: str, tap: str | None) -> list[dict]:
        qualifier, bare = split_name(name)
        if qualifier is not None:
            tap, name = qualifier, bare
        return _in_tap(list(index.get(unicodedata.normalize("NFC", name), ())),
                       tap)

    return lookup


def find_installed(name: str, lock: dict | None) -> list[dict]:
    """:func:`find` for an installed item, reading only its lock's tap.

    The caller has ``lock`` — the item's lock row, user or project — and
    keeps only the rows from the tap it records: by equality (`reinstall`,
    `audit`, :func:`installed_row`) or by :func:`tap_matches`
    (:func:`for_lock`). An unqualified ``find(name)`` parses every catalogue
    on the machine first (471 on a real install, ~0.3 s) to have them thrown
    away. So when ``name`` is bare and the lock records a tap, only the
    configured taps that tap can select (:func:`selects_any`) are read, and
    their rows for ``name`` are returned in config order. Either filter keeps
    exactly what it kept from the full find, in the same order: every row
    it can keep is in those taps (a cached row carries the tap that scanned
    it), and a full find with any hit never reaches the builtin fallback.

    Anything else is the full ``find(name)``, which is what the caller
    filtered before: no lock or no recorded tap (nothing to narrow by), a
    qualified name (``find`` narrows by the qualifier itself), and a miss in
    the lock's taps — none configured, a dead tap with nothing cached, a name
    the tap dropped, an unregistered ``boost/builtin`` whose items only the
    wheel fallback answers. A miss is diagnosed exactly as it was.

    Like any narrowed read (:func:`tap_entries`), another tap's stale cache
    is not rescanned as a side effect, so no rescan notice comes of it.
    """
    lock_tap = (lock or {}).get("tap")
    if lock_tap and split_name(name)[0] is None:
        pool = tap_entries(selects_any([str(lock_tap)]))
        hits = finder(pool)(name, None) if pool else []
        if hits:
            return hits
    return find(name)


def _in_tap(matches: list[dict], tap: str | None) -> list[dict]:
    """``matches`` narrowed to the tap ``tap`` names; all of them for None.

    Same tiering as registry.get: a qualified owner/repo beats a bare repo
    tail, so `angular/skills:x` never picks up `microsoft/skills:x`. Without
    this the two resolvers disagreed — `boost untap skills` errored on the
    ambiguity while `boost bundle apply` with `skills:brainstorming` silently
    took matches[0] from whichever tap sorted first.
    """
    if not tap:
        return matches
    for tier in _tap_tiers(tap):
        hits = [e for e in matches if tier(e["tap"])]
        if hits:
            return hits
    return []


def _ships_builtin(name: str, qualifier: str | None) -> bool:
    """Whether ``name`` is an item boost's own tap ships, under a qualifier
    that would select that tap (or none)."""
    return builtin.ships(name) and (
        qualifier is None or tap_matches(builtin.BUILTIN_TAP, qualifier))


def addressable_name(name: str) -> str:
    """The catalog name a typed *bare* ``name`` is known by everywhere.

    A frontmatter name that is not a safe path component is slugged at scan
    time (``c++-helper`` -> ``c--helper``, see :func:`_entry_slug`), and
    :func:`find` keeps the original as an alias so ``boost install
    c++-helper`` finds it. The lock, the store and every installed-item
    command are keyed by the slug, so ``info``/``uninstall c++-helper``
    answered "invalid skill name" and "not installed" about the item that
    had just been installed under that very spelling. This is the one rule
    every command applies to what was typed: an alias that names one slug
    becomes that slug, with a note on stderr so the swap is never silent.

    Only the catalog alias is followed — never a fresh slug of the input,
    which would turn ``uninstall c+helper`` into a removal of an unrelated
    ``c-helper``. A safe name costs no catalog read, and a miss or an alias
    naming several slugs comes back unchanged for the caller's own error.
    """
    if util.is_safe_component(name):
        return name
    slugs = {e["name"] for e in find(name)}
    if len(slugs) != 1:
        return name
    slug = slugs.pop()
    note_catalogued_as(slug, name)
    return slug


def addressable_qualified(name: str) -> str:
    """``name``, possibly ``owner/repo:name``, mapped to the catalog name its
    installed copy is locked under, with any tap qualifier kept.

    For the commands that take the qualified form whole: `boost cat`,
    boost_info and boost_read. A tap's ``c++-helper`` is locked and stored as
    ``c--helper``; the unmapped spelling missed the lock, so the MCP tools
    said "installed: no" about it and `boost cat` served the tap's file in
    place of the installed copy.

    Narrower than :func:`addressable_name`, in two ways:

    - The alias is looked up *with* its qualifier, so ``a:日本語`` maps to
      tap a's slug even when another tap's ``日本語`` slugs differently.
    - It maps only when the slug names nothing else. ``name: Code Review``
      is catalogued as ``code-review``; when another tap ships a real
      ``code-review``, the slug would read that item's lock row and file,
      so the alias is kept and resolves to the one item it names.

    A name whose path parts are all safe is returned before any catalog
    read: it needs no slug, and `boost cat frontend/test` serves a
    workflow from the lock without reading every tap.
    """
    qualifier, bare = split_name(name)
    if all(util.is_safe_component(p)
           for p in bare.split(workflows.NAMESPACE_SEP)):
        return name
    hits = find(name)
    slugs = {e["name"] for e in hits}
    if len(slugs) != 1:
        return name
    slug = slugs.pop()
    target = slug if qualifier is None else "%s:%s" % (qualifier, slug)
    own = {(e.get("tap"), e.get("skill_md")) for e in hits}
    if any((e.get("tap"), e.get("skill_md")) not in own for e in find(target)):
        return name
    note_catalogued_as(slug, bare)
    return target


def note_catalogued_as(slug: str, typed: str) -> None:
    """Say on stderr that ``typed`` is known as ``slug``, when they differ.

    stderr because every caller may be speaking ``--json`` on stdout; the
    same wording as :func:`util.resolve_slug`'s note."""
    if slug != typed:
        output.info("using name %r (from %r)" % (slug, typed), stream=sys.stderr)


def select_lock_source(matches: list[dict], lk: dict) -> tuple[dict | None, str | None]:
    """Pick the catalog entry a lock's recorded source refers to.

    A registry can vendor the same name into more than one directory (three
    ``brainstorming`` copies in one tap is a real case), so ``matches[0]`` — by
    scan order, not by what got installed — silently swaps in whichever copy
    sorts first. The lock records exactly which one was installed: a skill's
    ``source_dir`` against ``rel_dir``, a rule/workflow's ``source_file``
    against ``skill_md``. Returns ``(entry, warning)``: the matching entry when
    found, else ``matches[0]`` with a warning naming the fallback. Falls back
    silently (no warning) only when the lock recorded no source at all — an
    old lock predating this field, or one boost never wrote (``local`` skills
    skip catalog resolution entirely and never reach this).
    """
    if not matches:
        return None, None
    # Rules/workflows record `source_file` (a single defining file) and never
    # `source_dir`; skills record `source_dir` and never `source_file` — so
    # which key is present says which kind of lock entry this is, without
    # depending on a `kind` field skill entries don't always carry.
    if lk.get("source_file"):
        key, field = "source_file", "skill_md"
    else:
        key, field = "source_dir", "rel_dir"
    wanted = lk.get(key)
    if not wanted:
        return matches[0], None
    for entry in matches:
        if entry.get(field) == wanted:
            return entry, None
    fallback = matches[0]
    return fallback, ("%s no longer at its installed source (%s) — using %s"
                      % (fallback.get("name", "?"), wanted, fallback.get(field, "?")))


def renamed_row(lk: dict, kind: str, entries: Iterable[dict]) -> dict | None:
    """The row of ``lk``'s tap and ``kind`` that catalogues the file an
    installed rule or workflow came from, or None.

    For a lock entry whose name no row carries any more. The lock records
    the file (``source_file``) beside the name, and a scanner change can
    rename a row whose file did not move: `CACHE_FORMAT` 11 named
    `agents/qa.agent.md` `qa` instead of `qa.agent`, and a subagent outside
    `agents/` by its frontmatter `name` instead of its file. ``entries`` is
    the catalogue to look in. None when the lock recorded no file.
    """
    src = lk.get("source_file")
    if not src:
        return None
    return next((e for e in entries
                 if e.get("tap") == lk.get("tap")
                 and (e.get("kind") or "skill") == kind
                 and e.get("skill_md") == src), None)


def rename_successor(lk: dict, kind: str, name: str, entries: Iterable[dict],
                     root: Path, installed: Path | None = None,
                     shas: dict[str, str | None] | None = None
                     ) -> dict | None:
    """The row of ``lk``'s tap that ships what was installed as ``name``
    (a ``kind``) under another name or kind, or None.

    For `boost update --prune`, which must not remove an item its tap moved
    rather than dropped. :func:`renamed_row` only finds a row at the file the
    lock recorded; an upstream `git mv` leaves nothing there. Three
    witnesses, first match wins:

    - the same name as another kind (a rule that became a skill);
    - a rule or workflow file under ``root`` (the tap's clone) whose text
      hashes to the lock's ``sha256``, the recipe install records, so a
      file moved upstream matches byte for byte. Skill files are not read
      for it: a tap's thousands of SKILL.md would be hashed for one rule;
    - a row whose ``content`` digest is the ``installed`` SKILL.md's
      description and body under that row's own name. A skill renamed
      upstream moves its directory and changes its frontmatter `name`, so
      no file of it hashes the same; what it says still does.

    ``entries`` is the catalogue; only rows of ``lk``'s tap count. A missing
    ``sha256`` or ``content`` matches nothing: two absences are not a match.
    ``shas`` memoises each file's digest across calls, keyed by path.
    """
    bare = split_name(name)[1]
    rows = [e for e in entries
            if e.get("tap") == lk.get("tap")
            and not (e.get("name") == bare
                     and (e.get("kind") or KIND_SKILL) == kind)]
    moved = next((e for e in rows if e.get("name") == bare), None)
    if moved is not None:
        return moved
    want = lk.get("sha256") if lk.get("source_file") else None
    memo: dict[str, str | None] = {} if shas is None else shas
    files = [e for e in rows if (e.get("kind") or KIND_SKILL) != KIND_SKILL]
    for e in files if want else []:
        path = str(root / str(e.get("skill_md") or ""))
        if path not in memo:
            memo[path] = _text_sha(Path(path))
        if memo[path] == want:
            return e
    parsed = _read(installed) if installed is not None else None
    if parsed is None:
        return None
    meta, body = parsed
    desc = _description(meta, body)
    return next((e for e in rows if e.get("content")
                 and e["content"] == _content_digest(str(e.get("name")),
                                                     desc, body)), None)


def _text_sha(path: Path) -> str | None:
    """sha256 of ``path``'s text as install records a rule or workflow's
    source (``read_text``, so CRLF is folded), or None if unreadable."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def lock_source_present(lk: dict, root: Path) -> bool:
    """Whether the file lock row ``lk`` was installed from is still under
    ``root``, its tap's clone.

    A second witness before `boost update --prune` calls an item removed:
    the catalogue has no row for its name, but a SKILL.md whose frontmatter
    renamed it, or a file the scanner now skips, is still there to read. A
    rule or workflow names its file (``source_file``); a skill names its
    directory (``source_dir``, ``.`` for the root), whose SKILL.md is the
    file. False for a row that recorded neither: there is nothing to look
    for, and the catalogue's answer stands alone.
    """
    if lk.get("source_file"):
        return (root / str(lk["source_file"])).is_file()
    if lk.get("source_dir"):
        return (root / str(lk["source_dir"]) / "SKILL.md").is_file()
    return False


def installed_row(matches: list[dict], kind: str, lk: dict) -> dict | None:
    """The catalog row an installed item came from, or None.

    Same tap, same kind, then the recorded source (:func:`select_lock_source`).
    One tap can ship one name as a skill *and* a workflow, and a row picked
    by tap alone described whichever of the two sorted first, so `boost info`
    on an installed workflow printed its skill namesake's description.
    """
    same = [e for e in matches
            if e.get("tap") == lk.get("tap")
            and (e.get("kind") or "skill") == kind]
    return select_lock_source(same, lk)[0]


def upstream_path(entry: dict) -> str:
    """The path inside its tap that *is* this item, for a lock or catalog entry.

    A skill is a directory: SKILL.md plus the scripts and assets beside it.
    A rule or a workflow is a single file, and the directory holding it is
    shared: one real ``rules/ci-cd`` holds eleven rules, and one ``agents/``
    holds 138 workflows. Using ``rel_dir`` for those made ``git log -- <dir>``
    show every sibling's commits as this item's history. It also made
    ``boost home`` link the folder instead of the file.

    Both entry shapes are accepted, with the key pairing
    :func:`select_lock_source` uses. A lock records ``source_file`` for a
    rule or workflow and ``source_dir`` for a skill. A catalog entry records
    ``skill_md`` (the defining file) and ``rel_dir`` for every kind.
    """
    if entry.get("source_file"):
        return str(entry["source_file"])
    if entry.get("kind", "skill") != "skill" and entry.get("skill_md"):
        return str(entry["skill_md"])
    return str(entry.get("source_dir") or entry.get("rel_dir") or ".")


def _identity(entry: dict) -> str:
    """What a user could actually use to tell two candidates apart.

    Deliberately the *displayed* metadata — name, description, version and
    frontmatter — not the file bytes, which a catalog entry does not carry.
    That is the honest test for "this prompt is unanswerable": if two rows
    render identically everywhere boost shows them, asking the user to choose
    between them cannot succeed.
    """
    return json.dumps([entry.get("name", ""), entry.get("description", "") or "",
                       str(entry.get("version", "")), entry.get("meta") or {}],
                      sort_keys=True, default=str)


def _canonical(matches: list[dict]) -> dict:
    """The shallowest copy, ties broken lexicographically.

    Registries vendor their own skills into plugin bundles, so the top-level
    `skills/x` is the original and `plugins/pack/skills/x` is the copy. Sorting
    makes the pick deterministic: resolving on dict order would install a
    different directory from one run to the next.
    """
    return min(matches, key=_shallow_first)


def _shallow_first(entry: dict) -> tuple[int, str]:
    """:func:`_canonical`'s order: fewest path segments, then by name."""
    rel = str(entry.get("rel_dir", ""))
    return rel.count("/"), rel


def _by_path(matches: list[dict], path: str) -> list[dict]:
    """Narrow candidates to those whose ``rel_dir`` is (or ends with) ``path``.

    Suffix rather than equality because the paths this disambiguates are the
    ones a registry vendored deep — `plugins/pack-claude/skills/dbg` — and the
    user is copying out of an error message. Matching on a trailing segment
    lets `--path skills/dbg` work without pasting the whole prefix. It stays a
    *segment* match: `s/dbg` must not be satisfied by `.../not-s/dbg`.
    """
    want = path.strip("/")
    exact = [e for e in matches
             if str(e.get("rel_dir", "")).strip("/") == want]
    if exact:
        # An exact rel_dir beats a suffix hit, or naming the canonical
        # `skills/x` would stay "ambiguous" against the mirror
        # `.openclaw/skills/x` that also ends with it — leaving the shape this
        # flag exists for unresolvable by the very path the error printed.
        return exact
    return [e for e in matches
            if str(e.get("rel_dir", "")).strip("/").endswith("/" + want)]


def _suggestions(scored, limit: int = 3) -> list[str]:
    """Distinct, typeable labels for a "closest matches" hint.

    Bare names alone could render the same word several times — a registry that
    mirrors one skill into a directory per agent scores every copy — which
    offers the user three of nothing. Collapse by name, and qualify with the tap
    only when one name genuinely spans more than one registry, since that is the
    case where the bare name would not resolve either.

    ``limit`` is applied *after* collapsing, and that ordering is the point.
    De-duplicating a pre-sliced top-3 shrinks the hint to one suggestion in
    exactly the mirrored-registry case this function exists for; taking the
    first ``limit`` distinct labels instead keeps three real alternatives on
    screen. Callers pass the whole scored list.
    """
    taps_for: dict[str, set] = {}
    for e, _ in scored:
        taps_for.setdefault(e["name"], set()).add(e.get("tap", ""))
    labels: list[str] = []
    for e, _ in scored:
        nm = e["name"]
        label = ("%s:%s" % (e.get("tap", "?"), nm)
                 if len(taps_for[nm]) > 1 else nm)
        if label not in labels:
            labels.append(label)
            if len(labels) >= limit:
                break
    return labels


def _fuzzy_suggestions(query: str, entries: list[dict], limit: int = 3,
                       cutoff: float = 0.6) -> list[str]:
    """Edit-distance fallback for a miss ``search`` scored nothing for.

    ``search`` needs a shared token or substring, so a one-character typo like
    'brainstormng' for 'brainstorming' shares no aligned substring with it and
    scores zero — the near-miss gets no hint while unrelated nonsense that
    happens to share a token gets three. ``difflib`` grades whole-string
    similarity instead, so it catches exactly the case token/substring scoring
    misses. Names only, not the tap-qualifying dance ``_suggestions`` does for
    scored hits: a query this close to nothing never produced a match to
    qualify in the first place.

    At ``cutoff`` :data:`TYPO_CUTOFF` it is also the first tier, through
    :func:`_typo_suggestions`; the default stays difflib's own 0.6 here.
    """
    names = sorted({e["name"] for e in entries})
    return difflib.get_close_matches(query, names, n=limit, cutoff=cutoff)


#: How close a missed name must be to a real one for difflib to answer before
#: ``search`` does: two substituted letters in a ten-letter name score 0.8.
TYPO_CUTOFF = 0.8


def _typo_suggestions(query: str, entries: list[dict], limit: int = 3
                      ) -> list[str]:
    """Names difflib rates within :data:`TYPO_CUTOFF` of ``query``, as labels.

    This runs *before* ``search``, not only when it scores nothing. In a
    real-sized catalogue some name always shares a token with the query, so the
    old fallback never ran: over 52,023 entries `boost info pr-reveiw`
    suggested "0-preflight, 000-project-conventions,
    agent-platform-prompt-management", because they share "pr" and ties sort
    alphabetically. Of six one-typo names tried, four never surfaced the
    intended name. At this cutoff difflib ranks the intended name first for all
    six, and finds nothing for `definitely-not-a-skill-xyz`, which still
    reaches ``search`` as before.

    Labelled by :func:`_suggestions`, so a name that more than one tap ships is
    tap-qualified, as it is for a scored hit: the bare name would not resolve
    either. Closest name first; between copies of one name,
    :func:`rag.source_rank` (the user's own ★ first), so the tap offered is the
    one the ambiguity error below would also name.

    A query that real names *contain* is a word, not a typo: `oauth` is one
    edit from `auth` (0.89), and leading with `auth, auth0` hid every
    `oauth-*` skill ``search`` ranks for it. So when some name contains the
    query, only the close names that contain it too are kept; a truncation
    such as `pr-revie` still leads with `pr-review`, and a word with no such
    close name falls through to ``search``.
    """
    from . import rag
    close = _fuzzy_suggestions(query, entries, limit, cutoff=TYPO_CUTOFF)
    q = query.lower()
    if any(q in e["name"].lower() for e in entries):
        close = [n for n in close if q in n.lower()]
    rank = {n: i for i, n in enumerate(close)}
    hits = sorted((e for e in entries if e["name"] in rank),
                  key=lambda e: (rank[e["name"]], rag.source_rank(e)))
    return _suggestions([(e, 0.0) for e in hits], limit)


def distinct_candidates(matches: list[dict]) -> list[dict]:
    """The candidates :func:`resolve_one` would still have to choose between.

    The same two collapses ``resolve_one`` makes, without raising or picking:
    inside one tap, rows that render identically are a vendored copy
    (:func:`_identity`); across taps, rows that agree on a non-empty content
    digest are a mirror (:func:`_same_thing`). What is left is genuine
    ambiguity, and more than one of it means an unqualified ``boost install
    <name>`` exits 1.

    A caller that only wants to know whether a name is *installable by name*
    needs exactly that count. Asking ``resolve_one`` instead would mean
    catching an exception per name, and counting ``find()`` rows instead
    over-reports every mirrored skill in the catalogue.
    """
    if len(matches) <= 1:
        return matches.copy()
    # `.get`, like `_identity`: this is an advisory read behind `install`
    # and `doctor`, and a synthesised entry missing `tap` must not raise
    # KeyError out of a hint.
    taps = list(dict.fromkeys(e.get("tap") for e in matches))
    if len(taps) == 1:
        if len({_identity(e) for e in matches}) == 1:
            return [_canonical(matches)]
        return matches.copy()
    best = _same_thing(matches)
    return [best] if best is not None else matches.copy()


def same_tap_paths(hits: list[dict], pool: Iterable[dict]) -> list[str | None]:
    """Each hit's ``rel_dir`` when its tap ships its name as more than one
    distinct item, else None — the ``--path`` (or MCP ``path``) that picks it.

    Two genuinely different copies under one (name, tap) resolve to
    :class:`SameTapAmbiguity`, so a search that shows one must also say which
    path reaches it, or the next command cannot be typed. Copies that render
    identically collapse to one (:func:`distinct_candidates`) and need no
    path. ``pool`` is the corpus to count copies in; one pass over it, grouped
    on the hits' own keys, rather than a :func:`find` per hit.
    """
    groups: dict[tuple, list[dict]] = {
        (e.get("name"), e.get("tap")): [] for e in hits}
    for e in pool:
        rows = groups.get((e.get("name"), e.get("tap")))
        if rows is not None:
            rows.append(e)
    dup = {k for k, rows in groups.items()
           if len(distinct_candidates(rows)) > 1}
    return [(str(e.get("rel_dir") or "") or None)
            if (e.get("name"), e.get("tap")) in dup else None for e in hits]


def same_tap_path(entry: dict) -> str | None:
    """:func:`same_tap_paths` for one row, counted in its own tap's cache.

    For a caller holding one row — `boost search`'s next-step line — where
    reading every tap's cache (as MCP's ten-hit reply does) would cost more
    than the search. Cache only, never a rescan, like :func:`cached_entries`:
    it decides a hint, and a tap whose cache is missing names no path.
    """
    try:
        tap = registry.get(str(entry.get("tap") or ""))
    except BoostError:
        return None
    cached = _cached_tap(tap)
    return same_tap_paths([entry], cached[0] if cached else [])[0]


class SameTapAmbiguity(BoostError):
    """One tap ships a name more than once, as genuinely different items.

    A subclass so a caller whose grammar is not the CLI's can re-word the
    hint: ``--path`` is a flag, and the MCP tools take a ``path`` argument
    instead. ``paths`` are the candidates' ``rel_dir`` values, sorted.
    """

    def __init__(self, message: str, hint: str, *, bare: str,
                 paths: list[str], qualified: str | None = None):
        super().__init__(message, hint=hint)
        self.bare = bare
        #: ``tap:bare`` — the name a retry must pass, since the bare name can
        #: resolve to (or collide with) another tap's copy.
        self.qualified = qualified or bare
        self.paths = paths


class CrossTapAmbiguity(BoostError):
    """Several taps ship a name as different items.

    A subclass for the same reason as :class:`SameTapAmbiguity`: when the
    example needs ``path`` its hint is a CLI command, and the MCP tools take
    a ``path`` argument instead. ``qualified`` is the example's ``tap:name``,
    ``path`` the ``--path`` it needs, or None when the name alone resolves.
    """

    def __init__(self, message: str, hint: str, *, qualified: str,
                 path: str | None = None):
        super().__init__(message, hint=hint)
        self.qualified = qualified
        self.path = path


def _settles(spec: str, path: str | None) -> bool:
    """Whether ``resolve_one(spec, path)`` would return one item.

    The same collapses :func:`resolve_one` makes, through
    :func:`distinct_candidates`, without raising: a hint asks it of the
    example it is about to print.
    """
    rows = find(spec)
    if path:
        rows = _by_path(rows, path)
    return len(distinct_candidates(rows)) == 1


def _cross_tap_example(matches: list[dict], bare: str,
                       path: str | None) -> tuple[str, str | None]:
    """The tap (and the ``--path`` it needs) a cross-tap hint's example names.

    The example is something the user runs, so it must resolve. Taps are
    tried in :func:`rag.source_rank` order — the user's own ★ first, which is
    the tap the example named before — and a tap that ships the name as more
    than one item keeps its place with the ``--path`` that picks one: its
    copies in :func:`_canonical` order, the first that settles it. Its
    qualified name alone answered "matches N different …", the second dead
    end in a row, for 47 of 105 such names over the 20-tap eval corpus. Only a
    tap no path can settle (two different items under one ``rel_dir``) gives
    way to the next. ``path`` is the one the user already passed: the plain
    example is tried under it, since they will keep it.

    Nothing settles: the most trusted tap, as before, rather than no example.
    """
    from . import rag
    # `sorted` is stable, so a tie keeps the first tap listed — the tap
    # `min(matches, key=rag.source_rank)` named.
    ranked = sorted(dict.fromkeys(e["tap"] for e in matches),
                    key=lambda t: min(rag.source_rank(e) for e in matches
                                      if e["tap"] == t))
    for tap in ranked:
        spec = "%s:%s" % (tap, bare)
        if _settles(spec, path):
            return tap, None
        rows = sorted((e for e in matches if e["tap"] == tap),
                      key=_shallow_first)
        for rel in dict.fromkeys(str(e.get("rel_dir") or "") for e in rows):
            if rel and _settles(spec, rel):
                return tap, rel
    return ranked[0], None


def same_tap_ambiguity(matches: list[dict], bare: str) -> SameTapAmbiguity:
    """The error for one tap shipping ``bare`` as the different ``matches``.

    Builds it and nothing else: whether the rows are different enough to
    refuse is :func:`distinct_candidates`'s call, made by the caller first.
    One wording for `boost install` (:func:`resolve_one` raises it) and a
    Boostfile line (`bundle install` warns with it), so both name the same
    candidates the same way. ``matches`` all come from one tap.
    """
    tap = str(matches[0].get("tap", "?"))
    # Genuinely different skills sharing a name inside one registry: boost
    # cannot pick, and telling the user to "qualify by tap" is advice that
    # reproduces this very error. Name the paths instead.
    paths = ", ".join(sorted(str(e.get("rel_dir", "?")) for e in matches))
    # `--path` disambiguates for `install` and the four readers — `cat`,
    # `info`, `preview`, `deps` — and for nothing else (`recommend`/`infer`
    # take a `--path` that is a project directory, not this). Other callers of
    # resolve_one — adapt, run, log, home, explain, … — have no such flag, so
    # the hint names only commands that take it: `cat --path` to read a copy
    # before choosing (the step search's next-step line points at), and
    # `install --path`, which works whichever command hit this error, since
    # callers resolve an *installed* copy through the lock file before ever
    # reaching the catalog (see e.g. `_resolve_skill_md`, `_resolve_skill`) —
    # installing one clears the ambiguity for every command that would
    # otherwise hit it again.
    kinds = {str(e.get("kind") or "skill") for e in matches}
    if len(kinds) == 1:
        noun = "%ss" % kinds.pop()
    else:
        # A skill, a command and a rule are not "3 workflows": name each
        # match's own kind.
        noun = "items"
        paths = ", ".join(sorted(
            "%s (%s)" % (e.get("rel_dir", "?"), e.get("kind") or "skill")
            for e in matches))
    # Qualified, always: the bare name with `--path` resolves across every
    # tap, so when another registry ships it too the suggested command failed
    # with the cross-tap error — naming the wrong tap — or, for identical
    # copies, quietly installed the other registry's.
    spec = util.shell_arg("%s:%s" % (tap, bare))
    return SameTapAmbiguity(
        "%r matches %d different %s in %s: %s"
        % (bare, len(matches), noun, tap, paths),
        hint="that registry ships one name twice — read one with "
             "`boost cat %s --path <one of the above>`, or install "
             "one with `boost install %s --path <one of the above>` "
             "and retry; raise it with the tap" % (spec, spec),
        bare=bare, qualified="%s:%s" % (tap, bare),
        paths=sorted(str(e.get("rel_dir", "?")) for e in matches))


def resolve_one(name: str, path: str | None = None) -> dict:
    """Find exactly one entry or raise with a helpful hint.

    ``path`` answers the one-tap ambiguity below. It deliberately cannot
    resolve a *cross-tap* collision: two taps are two supply chains, and a
    path is not provenance.
    """
    matches = find(name)
    if path and matches:
        # Filter even when the name is already unique: a `--path` that matches
        # nothing is a typo, and silently ignoring it installs something the
        # user believes they just ruled out. Narrowing never merges two taps,
        # so the cross-tap refusal below still fires on what survives.
        narrowed = _by_path(matches, path)
        if not narrowed:
            raise BoostError(
                "no copy of %r whose path ends with %r" % (name, path),
                hint="pass a trailing segment of one of: %s" % ", ".join(
                    sorted(str(e.get("rel_dir", "?")) for e in matches)))
        matches = narrowed
    if not matches:
        if registry.is_url(name):
            # Split as `tap:skill`, `https://…` is tap "https", and "no tap
            # named 'https'" names nothing the user typed.
            raise BoostError("%r is a URL, not an item name" % name,
                             hint=_url_hint(name))
        qualifier, bare = split_name(name)
        # Only when the last segment alone is a name there: `frontend/test`
        # is how a namespaced command is spelled (`command_name`), so a typo
        # in one is a miss, not the path grammar misread.
        if qualifier is not None and "/" in bare and find(
                bare.rsplit("/", 1)[-1], tap=qualifier):
            # `tap:skill` selects a *registry*, so a path-shaped tail is the
            # grammar being misread rather than a missing skill — and the
            # fuzzy hint below cannot say so. Name the confusion and hand back
            # the command that works.
            #
            # The qualifier is carried into the suggestion rather than dropped.
            # It is the half the user got right, and without it the suggested
            # command means something different: a leaf name that exists in two
            # taps resolves elsewhere or raises cross-tap ambiguity, so the
            # "fix" would fail for the user who most needed the tap.
            raise BoostError(
                "no skill named %r — after ':' boost expects a skill name, "
                "not a path" % bare,
                hint="`tap:skill` picks the registry; to pick a copy inside "
                     "one, use --path: `boost install %s --path %s`"
                     % (util.shell_arg("%s:%s" % (qualifier,
                                                  bare.rsplit("/", 1)[-1])),
                        util.shell_arg(bare)))
        # A qualified miss searches the BARE name, restricted to the taps the
        # qualifier actually selects — never the whole `tap:skill` string.
        # Scoring the full string lets the tap's own tokens dominate (a typo'd
        # `neolabhq/context-engineering-kit:brainstorm` scored on "context"
        # and "engineering", never "brainstorm", which that tap ships) and,
        # when the qualifier itself is wrong, misreports a missing *skill*
        # instead of naming the tap that does not exist.
        query, search_entries = name, None
        where = "in any tap"
        if qualifier is not None:
            known = [t.name for t in registry.list_taps()
                     if tap_matches(t.name, qualifier)]
            if not known:
                shipped_by = sorted({e["tap"] for e in all_entries()
                                     if e["name"] == bare})
                raise BoostError(
                    "no tap named %r" % qualifier,
                    hint=join_hints(
                        ("%r is shipped by: %s" % (bare, ", ".join(shipped_by))
                         if shipped_by else None),
                        _untapped_qualifier_hint(qualifier, bare)))
            query = bare
            search_entries = [e for e in all_entries() if e["tap"] in known]
            where = "in tap %s" % ", ".join(known)
        candidates = (search_entries if search_entries is not None
                      else all_entries())
        # A near-miss of a real name first: search scoring cannot tell a typo
        # from a token the query merely shares (see _typo_suggestions).
        typo = _typo_suggestions(query, candidates)
        # The whole scored list, not a pre-sliced top 3 — see _suggestions:
        # slicing first collapses to one suggestion exactly when a registry
        # mirrors a skill per agent, which is the case it exists to handle.
        scored = [] if typo else search(query, entries=search_entries)
        hint = None
        if typo:
            hint = "closest matches: " + ", ".join(typo)
        elif scored:
            hint = "closest matches: " + ", ".join(_suggestions(scored))
        else:
            fuzzy = _fuzzy_suggestions(query, candidates)
            if fuzzy:
                hint = "closest matches: " + ", ".join(fuzzy)
            elif not builtin.configured_tap_count():
                # Not `registry.list_taps()`: boost's own tap ships with the
                # wheel and is appended on a machine the user has tapped
                # nothing on, which silenced this hint exactly where a new
                # user needs it. A config.json boost cannot use reads as no
                # taps too, and its remedy is not `boost quickstart`.
                hint = registry.empty_state_hint(NO_TAPS_HINT)
            else:
                hint = "try `boost search %s`" % util.shell_arg(query)
        raise BoostError("no skill named %r %s" % (query, where),
                         hint=join_hints(hint, stale_commit_hint()))
    if len(matches) > 1:
        # `name` may already be tap-qualified; hints must re-qualify the BARE
        # name or they emit `t:t:x`, which can never resolve.
        bare = name.rsplit(":", 1)[-1]
        # Order-preserving, so the first tap named stays the one the hint
        # suggests. Sorting here would silently change the existing message.
        taps = list(dict.fromkeys(e["tap"] for e in matches))
        if len(taps) == 1:
            # One tap holding the same name several times. If the rows are
            # indistinguishable it is a vendored copy and there is nothing to
            # choose between them, so choose.
            if len({_identity(e) for e in matches}) == 1:
                return _canonical(matches)
            raise same_tap_ambiguity(matches, bare)
        # Several taps, one thing. Registries mirror each other constantly, so
        # the common cross-tap collision is N byte-identical copies of one
        # skill — and the within-tap branch above already decided that
        # indistinguishable candidates are boost's problem to resolve, not the
        # user's. Applying the same judgement here removes a dead end (a
        # mirrored skill could not be installed unqualified at all) without
        # touching the genuine-ambiguity error, which still fires whenever the
        # copies actually differ.
        best = _same_thing(matches)
        if best is not None:
            return best
        # The example is the copy the user will type, so make it the one
        # boost would pick between identical bodies: `rag.source_rank`, the
        # user's own ★ first, and one that resolves when typed. The list
        # keeps its order; only the example moves.
        tap, rel = _cross_tap_example(matches, bare, path)
        spec = "%s:%s" % (tap, bare)
        if rel is None:
            hint = "qualify it, e.g. `%s`" % spec
        else:
            # A command, not a name: `--path` is a flag of `install` and the
            # four readers only, so naming a bare `tap:name --path …` would
            # be an argparse error after any other command. Installing it
            # settles the name for every command, as the same-tap hint says.
            hint = ("qualify it and name the copy, e.g. `boost install %s "
                    "--path %s` — %s ships the name more than once, and "
                    "`boost cat` reads it with the same arguments"
                    % (util.shell_arg(spec), util.shell_arg(rel), tap))
        raise CrossTapAmbiguity(
            "%r exists in multiple taps: %s" % (name, ", ".join(taps)),
            hint=hint, qualified=spec, path=rel)
    return matches[0]


def _resolve_kind(name: str, kind: str | None) -> dict:
    """:func:`resolve_one`, narrowed to ``kind`` when one copy of it remains.

    A record that carries one kind only (a profile or snapshot keeps skills)
    is not ambiguous because the tap also ships a workflow of that name — and
    without the narrowing a ``find()[0]`` restore brought back the workflow.
    """
    if kind is not None:
        found = find(name)
        same = [e for e in found if (e.get("kind") or KIND_SKILL) == kind]
        if len(same) == 1:
            return same[0]
        if found and not same:
            # Only another kind answers to the name: restoring it would put a
            # workflow where the record kept a skill.
            raise BoostError(
                "%s is no longer shipped as a %s"
                % (split_name(name)[1], kind),
                hint="what answers to it now: %s" % ", ".join(sorted(
                    "%s (%s)" % (e.get("tap"), e.get("kind") or KIND_SKILL)
                    for e in found)))
    return resolve_one(name)


def resolve_recorded(name: str, tap: str | None = None,
                     kind: str | None = None) -> dict | None:
    """The entry to reinstall for a name some record kept, or None if absent.

    For ``cohort apply``, ``profile use`` and ``snapshot rollback``. None
    only when no tap ships the name at all; every other way to fail raises
    :class:`BoostError` naming why, so the caller can skip the item and say
    so. Both refusals replace a ``find()[0]`` that installed whichever tap
    sorted first:

    * without ``tap``, the name resolves like ``install`` resolves it
      (:func:`resolve_one`), so an ambiguous name is refused, not guessed;
    * with ``tap`` — the tap the record says it came from — only that tap's
      copy is the answer. A recorded tap that is gone used to bring back
      another tap's item and blame "its tap has moved".

    ``kind`` is the one kind the record carries, when it carries one: a
    single copy of that kind is the answer even beside a namesake of another.
    """
    bare = split_name(name)[1]
    shipped = find(bare)
    if not shipped:
        return None
    if not tap:
        return _resolve_kind(name, kind)
    others = ", ".join(sorted({str(e.get("tap") or "") for e in shipped}))
    if not any(tap_matches(t.name, tap) for t in registry.list_taps()):
        if tap == "local":
            raise BoostError(
                "%s was installed from a local path, not a tap" % bare,
                hint="it is shipped by: %s — install one by name to switch"
                     % others)
        raise BoostError(
            "%s was recorded from tap %s, which is no longer tapped"
            % (bare, tap),
            hint="`boost tap` it again, or install it from: %s" % others)
    if not find("%s:%s" % (tap, bare)):
        raise BoostError("%s is no longer in tap %s" % (bare, tap),
                         hint="it is shipped by: %s" % others)
    return _resolve_kind("%s:%s" % (tap, bare), kind)


def _same_thing(matches: list[dict]) -> dict | None:
    """The copy to install when every candidate is the same content, else None.

    Returns None unless *every* candidate carries a digest and they all agree.
    A missing digest is an unknown, never a match: assuming two unknowns equal
    would silently install one skill when the user asked about another, which is
    strictly worse than the error it would be replacing.

    Ranked by :func:`rag.source_rank` — the user's own ``curated`` flag first,
    the shipped registry confidence second — which exists for exactly this
    decision and is what `dedupe_by_content` already uses to choose between
    identical bodies in search results. Ties break on ``(tap, rel_dir)`` so the
    pick cannot vary between runs.
    """
    digests = {e.get("content") for e in matches}
    if len(digests) != 1 or not next(iter(digests)):
        return None
    # Local import: `rag` imports this module, so the edge only exists at call
    # time. Same shape as `store.install`'s deferred `gitutil` import.
    from . import rag
    return min(matches, key=lambda e: (rag.source_rank(e),
                                       str(e.get("tap", "")),
                                       str(e.get("rel_dir", ""))))


def one_content(matches: list[dict]) -> bool:
    """Whether ``matches`` are one item by content identity.

    One kind, and one non-empty ``content`` digest on every row — name,
    description and body alike, so a mirror whose copies differ only in
    frontmatter (a ``color:`` one bundle adds) counts as one. A missing
    digest is an unknown and never a match (:func:`_same_thing`); a skill
    and a workflow saying the same thing still install as two kinds.
    """
    kinds = {e.get("kind") or KIND_SKILL for e in matches}
    return len(kinds) == 1 and _same_thing(matches) is not None


def must_choose(matches: list[dict]) -> bool:
    """Whether one tap's ``matches`` for a name are different items.

    A caller with no way to name a copy — a Boostfile line — refuses these
    rather than install ``matches[0]``. Copies of one item are rows that render
    alike (:func:`distinct_candidates`, install's own collapse) or rows of one
    content digest (:func:`one_content`), and either way rows of one kind: a
    skill and an agent whose frontmatter matches render alike, but install as
    two kinds into two places, so rendered metadata alone took the agent for a
    mirror of the skill and a line dumped from the skill installed the agent.
    """
    kinds = {e.get("kind") or KIND_SKILL for e in matches}
    return ((len(kinds) > 1 or len(distinct_candidates(matches)) > 1)
            and not one_content(matches))


def _meta_text(meta) -> str:
    """Lowercased, space-joined flatten of a frontmatter dict for substring
    search. Cheaper than ``json.dumps(meta).lower()`` — which built and threw
    away a JSON string on every entry of every query just to substring-match —
    while matching the same words (tags, keys, scalar values)."""
    parts: list[str] = []

    def walk(v) -> None:
        if isinstance(v, dict):
            for k, val in v.items():
                parts.append(str(k))
                walk(val)
        elif isinstance(v, (list, tuple)):
            for val in v:
                walk(val)
        elif v is not None:
            parts.append(str(v))

    walk(meta or {})
    return " ".join(parts).lower()


def _search_blob(name: str, description: str, meta) -> str:
    """The full lowercased substring-search text for an entry: its name,
    description and flattened frontmatter. Built once at index time and cached
    on the entry as ``search_blob`` so search() never rebuilds it per query."""
    # `or ""` is load-bearing despite the `str` annotation: search() calls this
    # with e.get("description", ""), which yields None when the key holds None.
    return " ".join([name.lower(), (description or "").lower(), _meta_text(meta)])  # noqa: FURB143


def entry_text(entry: dict) -> str:
    """The searchable text of one entry — the cached blob, or rebuilt.

    One definition of "everything we know about this entry as text", so a
    caller asking a question *about* an entry reads the same string
    :func:`search` ranks on.
    """
    blob = entry.get("search_blob")
    if blob is None:
        blob = _search_blob(entry["name"], entry.get("description", ""),
                            entry.get("meta", {}))
    return blob


#: Suffixes a language/framework keyword may grow when it appears in prose:
#: `next` should reach `nextjs`, `go` should reach `golang`. Deliberately
#: one-way and additive — a keyword may match a LONGER token, never a shorter
#: one, which is why `java` still cannot reach `javascript` (that would need
#: `java` + `script`, and `script` is not on this list).
_KEYWORD_SUFFIXES = ("js", "lang")

_WORDS = re.compile(r"[a-z0-9]+")


def mentions_keyword(text: str, keyword: str) -> bool:
    """True when ``text`` mentions ``keyword`` as a WORD, not as a substring.

    :func:`search` scores substrings, which is right for a free-text search box
    — someone typing `docker` wants `dockerfile` back. It is wrong for
    ``boost recommend``, which prints ``because: <keyword>`` and thereby makes
    a causal claim about why a skill suits a project.

    The stack vocabulary is short words that live inside longer unrelated ones,
    so the false claims were the common case rather than the edge: ``ci`` was
    found inside "recipes", "delicious", "facilitation" and "discipline";
    ``rust`` inside "trust", of which boost ships a whole command; ``java``
    inside "javascript", so a JavaScript project was recommended Java skills;
    and ``go`` inside "algorithms", "django" and "goals".
    """
    want = _WORDS.findall(keyword.strip().lower())
    if not want:
        return False
    have = set(_WORDS.findall(text.lower()))
    # A multi-word keyword needs all of its words. None of the built-in stack
    # keywords carry a space, but callers pass user-shaped strings.
    if len(want) > 1:
        return all(w in have for w in want)
    w = want[0]
    return w in have or any(w + suf in have for suf in _KEYWORD_SUFFIXES)


def curated_entries(entries: list[dict]) -> list[dict]:
    """Curated entries, deduped by name (first occurrence wins).

    A registry that mirrors one skill into several locales or language
    variants (``python-patterns`` shipped ``es``/``ja``/``tr``/``zh`` copies
    from one tap) is one skill to a human reading a recommendation list, not
    N — the same reasoning the keyword-matched path already applies via
    ``agg.setdefault`` in ``cmd_recommend``. Order is preserved so a caller
    slicing to a limit gets a stable, deterministic result.
    """
    seen: set[str] = set()
    out: list[dict] = []
    for e in entries:
        if e.get("curated") and e["name"] not in seen:
            seen.add(e["name"])
            out.append(e)
    return out


def public_entry(entry: dict) -> dict:
    """An entry with ``search_blob`` dropped — index fuel, not display data.

    ``search_blob`` is precomputed once at scan time (above) and can be over a
    third of an entry's serialized size; every ``--json`` surface that echoes
    raw catalog entries (search, recommend, the web UI's ``serve.public_row``)
    must strip it the same way, or a script consuming the payload pays for
    text it never asked to see.
    """
    return {k: v for k, v in entry.items() if k != "search_blob"}


def search(query: str, entries: list[dict] | None = None):
    """Rank entries against a query -> [(entry, score)] best-first."""
    entries = all_entries() if entries is None else entries
    q = query.lower().strip()
    tokens = [t for t in re.split(r"[\s,/_-]+", q) if t]
    scored = []
    for e in entries:
        name = e["name"].lower()
        desc = (e["description"] or "").lower()
        # Precomputed at index time; falls back for older caches / entries
        # constructed without a blob (e.g. tests passing raw dicts).
        blob = entry_text(e)
        score = 0
        if q == name:
            score += 100
        elif name.startswith(q):
            score += 80
        elif q in name:
            score += 60
        if q and q in desc:
            score += 30
        score += sum(12 for t in tokens if t in name)
        score += sum(6 for t in tokens if t in desc)
        score += sum(2 for t in tokens if t in blob)
        if score > 0:
            if e.get("curated"):
                score += 3  # tiebreak only — never lifts a non-match into results
            scored.append((e, score))
    scored.sort(key=lambda x: (-x[1], x[0]["name"]))
    return scored


def matches_category(entry: dict, category: str, categories=None) -> bool:
    """True when `entry` is filed under `category`, case-insensitively.

    The same test `boost browse --category` applies (`browse.in_category`), so
    every `--category` flag accepts what `boost browse --categories` lists:
    an entry with no category at all is filed as `browse.UNCATEGORIZED`, and
    `categories` (tap -> category, from the bundled registry catalogue) is the
    fallback for an entry whose cache predates a stamped `category`. Comparing
    the raw string instead made `--category uncategorized` match nothing in
    `search` and `recommend` while `browse` listed those very rows.

    An empty `category` always matches — the no-filter case — so callers can
    apply this unconditionally instead of branching on "was --category given".
    """
    return browse.in_category(entry, category, categories)


def filter_by_category(entries: list[dict], category: str,
                       categories=None) -> list[dict]:
    """`entries` narrowed to those matching `category` (see `matches_category`)."""
    return [e for e in entries if matches_category(e, category, categories)]
