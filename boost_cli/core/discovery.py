# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Pure logic behind `boost index` and `boost discover`, kept out of the
command layer so it's covered by the unit suite and targeted by the mutation
gate.

Two failure modes an audit found in `commands/discovery.cmd_index`:
zero GitHub results silently wiping a working ``discovery.json``, and a
`gh` rate-limit failure surfacing as raw multi-line stderr instead of a
boost-native hint. The same hint now words a failed `discover`.

The rest shapes a page of GitHub code-search hits into what `discover` shows,
on the CLI and over MCP alike (:func:`shape`): code search answers per *file*,
matches ``filename:SKILL.md`` loosely, and knows nothing of the taps here, so
the page is filtered to real ``SKILL.md`` files, cleared of tapped repos,
collapsed to one row per repository and only then cut to the caller's limit.
The MCP tool used to skip all of that, and listed one repo twice, a repo's
blurb instead of its matched skill, and fewer rows than it was asked for.
"""
from __future__ import annotations

from collections.abc import Callable

from . import output

_RATE_LIMIT_MARKERS = ("rate limit", "gh auth login")
_RATE_LIMIT_HINT = ("GitHub rate limit hit — wait a minute or authenticate: "
                     "`gh auth login` / GH_TOKEN")


def gh_failure_hint(raw: str) -> str:
    """A one-line, boost-native hint for a failed ``gh api`` call.

    `gh` reports rate limiting and auth failures as multi-line prose plus a
    JSON blob — passed straight through as a :class:`BoostError` hint it
    reads as noise with no boost-native next step. Detected here by the
    markers `gh` itself uses (a rate-limit message, an HTTP 403, or its own
    ``gh auth login`` suggestion) and replaced with one line naming the fix.
    Anything else falls back to the tool's own last few lines, which is at
    least specific to what broke.
    """
    lowered = raw.lower()
    if any(marker in lowered for marker in _RATE_LIMIT_MARKERS) or "403" in raw:
        return _RATE_LIMIT_HINT
    tail = "\n".join(raw.strip().splitlines()[-3:])
    return tail or "check `gh auth status`"


def should_write_index(item_count: int, index_exists: bool) -> bool:
    """Whether a `boost index` run should write its ``discovery.json``.

    A zero-result run (an over-narrow query, a `gh` hiccup that still
    returns 200 with an empty page) still exits 0, so nothing else signals
    the loss if it overwrites a working index with an empty one. Write only
    when there's something to write, or when nothing was there before —
    a first run still leaves a valid (if empty) file behind rather than
    none at all.
    """
    return item_count > 0 or not index_exists


# How many matched paths one MCP row names before it says "(+N more)". A
# registry dump can own a dozen hits on one page; its row stays one line.
MAX_PATHS_PER_ROW = 5

_SKILL_FILE = "SKILL.md"


def is_skill_file(path: str) -> bool:
    """Whether a code-search hit's ``path`` names a real ``SKILL.md``.

    GitHub's ``filename:SKILL.md`` qualifier matches loosely: it returned
    ``flutter-skill.md`` and ``x/ros2-skill.md``, which no tap would index.
    The test is the last path component, exactly and case-sensitively, which
    is the file ``catalog.scan_dir`` indexes as a skill.
    """
    return path.rpartition("/")[2] == _SKILL_FILE


def _depth(pair: tuple[str, str]) -> int:
    return pair[0].count("/")


def group_by_repo(hits: list[dict]) -> list[dict]:
    """Collapse per-file hits into one row per repository, in first-hit order.

    Each row is ``{repo, description, paths, url, files}``: ``paths`` holds
    every matched path, shallowest first (``skills/x`` is the one a registry
    means; the per-agent mirrors below it are the same skill again) with ties
    in hit order, ``url`` is the shallowest path's, ``files`` counts the hits,
    and ``description`` is the first non-empty one any hit carried.
    """
    rows: dict[str, dict] = {}
    for h in hits:
        row = rows.get(h["repo"])
        if row is None:
            row = rows[h["repo"]] = {"repo": h["repo"], "description": "",
                                     "found": []}
        if not row["description"]:
            row["description"] = h.get("description") or ""
        # str(): a local index row is whatever `catalog --import` supplied.
        row["found"].append((str(h.get("path") or ""), h.get("url") or ""))
    shaped = []
    for row in rows.values():
        found = sorted(row.pop("found"), key=_depth)
        shaped.append(row | {"paths": [p for p, _ in found],
                             "url": found[0][1], "files": len(found)})
    return shaped


def shape(hits: list[dict], is_tapped: Callable[[str], bool],
          limit: int) -> tuple[list[dict], int, int]:
    """A page of code-search hits as `discover` shows it.

    Returns ``(rows, tapped_repos, non_skill_files)``. The order is the
    point: hits whose basename is not ``SKILL.md`` go first (counted), then
    hits from tapped repos (counted once per repo, and only for repos that
    had a real ``SKILL.md`` hit), then :func:`group_by_repo`, and the cut to
    ``limit`` comes last — so ``limit`` counts repositories the caller can
    tap, not files, and never rows that a later filter would have removed.
    """
    fresh: list[dict] = []
    tapped: set[str] = set()
    non_skill = 0
    for h in hits:
        if not is_skill_file(h["path"]):
            non_skill += 1
        elif is_tapped(h["repo"]):
            tapped.add(h["repo"])
        else:
            fresh.append(h)
    return group_by_repo(fresh)[:limit], len(tapped), non_skill


def _one_line(text: object) -> str:
    """:func:`output.plain`, then U+2028/U+2029 folded to a space as well.

    ``plain`` folds only tab and newline, but ``str.splitlines`` — and an
    agent reading the reply — also breaks a line at the Unicode LINE and
    PARAGRAPH SEPARATORs, which ``plain`` lets through.
    """
    return output.plain(text).replace("\u2028", " ").replace("\u2029", " ")


def mcp_row(row: dict) -> str:
    """One :func:`group_by_repo` row as one line of an MCP reply.

    ``<repo> — <files> matching SKILL.md: <p1>, <p2> (+K more) — <desc>``,
    naming at most :data:`MAX_PATHS_PER_ROW` paths. Every field is GitHub
    text from a repository nobody here has reviewed, so each goes through
    :func:`_one_line`: a line break in a description would otherwise start
    a line that reads as another row. Built from segments joined by `` — ``
    so a further segment can be appended without reparsing the line.
    """
    paths = [_one_line(p) for p in row["paths"]]
    listed = ", ".join(paths[:MAX_PATHS_PER_ROW])
    extra = len(paths) - MAX_PATHS_PER_ROW
    if extra > 0:
        listed += " (+%d more)" % extra
    segments = [_one_line(row["repo"]),
                "%d matching SKILL.md: %s" % (row["files"], listed)]
    description = _one_line(row.get("description") or "").strip()
    if description:
        segments.append(description)
    return " — ".join(segments)
