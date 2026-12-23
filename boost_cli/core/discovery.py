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

A row can also carry the text that matched (:func:`clean_fragment`): GitHub's
own excerpt of the file, which judged a hit about as well as its frontmatter
did in the probe, at no extra call. It is unreviewed third-party text headed
for an agent's context, so it is capped, flattened, scanned, and withheld on
any finding; and the reply says what it is (:data:`FRAGMENT_LABEL`).
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

from . import injectscan, output
from .util import shell_join

_RATE_LIMIT_HINT = ("GitHub rate limit hit — wait a minute or authenticate: "
                     "`gh auth login` / GH_TOKEN")
# Matched lowercased: gh's own suggestions when it has no usable login.
_AUTH_MARKERS = ("gh auth login", "gh_token")
_AUTH_HINT = ("GitHub code search needs authentication — run `gh auth login` "
              "or set GH_TOKEN")
#: `gh`'s exit status when a command needs a login it does not have.
GH_EXIT_AUTH = 4

#: gh's own HTTP deadline, in seconds: what fired, as Go's "context deadline
#: exceeded", after a minute of silence behind a proxy that accepts the
#: connection and never answers (measured 60.4 s, gh 2.108.0).
GH_OWN_DEADLINE = 60

#: How long boost waits for one `gh api` code-search call, in seconds, before
#: it stops waiting and says GitHub did not answer. It was 120 s — longer than
#: gh's own deadline, so it never fired and the user sat through gh's minute
#: and then read gh's Go error. It must stay under :data:`GH_OWN_DEADLINE`.
#: A healthy search answers well inside it: GitHub caps how long a search
#: query may run and returns ``incomplete_results`` rather than keep going.
#: The cost, when it is wrong: a search that takes between this and 60 s,
#: which used to succeed, now fails (or `discover` falls back to the local
#: index).
GH_SEARCH_TIMEOUT = 20

# "20s", not "20 s": a hint is word-wrapped, and a space let the number and
# its unit land on two lines.
_NO_ANSWER_HINT = "GitHub did not answer within %gs — check the network or proxy"


def gh_timeout_hint(seconds: float,
                    local_terms: Sequence[str] | None = None) -> str:
    """The one line for a code search that ran out of :data:`GH_SEARCH_TIMEOUT`.

    In place of what the expired call would otherwise say — Python's
    ``Command '['gh', 'api', …]' timed out after 120 seconds`` or gh's own
    ``Get "https://api.github.com/…": context deadline exceeded``, neither of
    which names a cause or a next step.

    ``local_terms`` adds the `boost discover --local` command for those terms,
    for a caller with a local index that has an answer: it answers at once,
    where a retry waits out the bound again. Not otherwise — with no index,
    `--local` says "not built yet" and `boost index` needs the same network,
    and the MCP tool has no such flag.
    """
    hint = _NO_ANSWER_HINT % seconds
    if local_terms is not None:
        hint += ("; `boost discover --local %s` answers from the local index "
                 "without the wait" % shell_join(list(local_terms)))
    return hint


def gh_failure_hint(raw: str, returncode: int | None = None) -> str:
    """A one-line, boost-native hint for a failed ``gh api`` call.

    `gh` reports rate limiting and auth failures as multi-line prose plus a
    JSON blob — passed straight through as a :class:`BoostError` hint it
    reads as noise with no boost-native next step. Detected here by the
    markers `gh` itself uses and replaced with one line naming the fix: a
    rate-limit message first, then a missing login (its ``gh auth login`` or
    ``GH_TOKEN`` suggestion, or exit status 4), then a bare HTTP 403. A
    missing login used to read as "rate limit hit — wait a minute", and no
    amount of waiting logs anyone in. Anything else falls back to the tool's
    own last few lines, which is at least specific to what broke.
    """
    lowered = raw.lower()
    if "rate limit" in lowered:
        return _RATE_LIMIT_HINT
    if (returncode == GH_EXIT_AUTH
            or any(marker in lowered for marker in _AUTH_MARKERS)):
        return _AUTH_HINT
    if "403" in raw:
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

    Each row is ``{repo, description, paths, url, files, fragment,
    withheld}``: ``paths`` holds every matched path, shallowest first
    (``skills/x`` is the one a registry means; the per-agent mirrors below it
    are the same skill again) with ties in hit order, ``url`` is the
    shallowest path's, ``files`` counts the hits, and ``description`` is the
    first non-empty one any hit carried.

    ``fragment`` is the first hit's :func:`clean_fragment` that survives, in
    hit order (GitHub's best match first, not the shallowest path), or None.
    ``withheld`` is True only when every fragment that had text was withheld
    for a scan finding: an empty or missing fragment is not withheld, and one
    clean fragment anywhere in the repo is shown instead.
    """
    rows: dict[str, dict] = {}
    for h in hits:
        row = rows.get(h["repo"])
        if row is None:
            row = rows[h["repo"]] = {"repo": h["repo"], "description": "",
                                     "found": [], "fragment": None,
                                     "withheld": False}
        if not row["description"]:
            row["description"] = h.get("description") or ""
        if row["fragment"] is None:
            # str(), as for the path below.
            shown, flagged = _fragment(str(h.get("fragment") or ""))
            if flagged:
                row["withheld"] = True
            elif shown:
                row["fragment"], row["withheld"] = shown, False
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


# The longest matched-text fragment a row shows. GitHub's run 20-2,300
# characters (median ~150-370 over five live pages); a row is one line.
FRAGMENT_CHARS = 160

#: The line that ends an MCP row block showing any fragment. The scan is weak
#: against text aimed at a tool rather than at the model, so this label, not
#: the scan, is the main defence: it says what the quoted text is.
FRAGMENT_LABEL = "(fragments are text from untapped repositories, unreviewed)"


def _fragment(text: str) -> tuple[str, bool]:
    """``(shown, flagged)`` for one code-search ``text_matches`` fragment.

    ``shown`` has every whitespace run folded to one space (newlines and
    U+2028/U+2029, and a lone ``\\r``, VT, FF, FS-US or NEL too, which
    :func:`output.plain` would delete and so glue two words together), then
    :func:`output.plain` (controls out), then a second fold (no double space
    where a control was), then a cut to :data:`FRAGMENT_CHARS` ending "…".
    ``flagged`` is whether :func:`injectscan.scan_text` reports anything
    in any of three forms, because each sees what the others cannot: the raw
    text (``plain`` deletes the bidi overrides a rule looks for), the folded
    text before the cut (``scan_text`` reads line by line, and folding joins
    a phrase split across lines), and ``shown`` itself (a cut can make a
    phrase the whole text does not hold).
    """
    folded = " ".join(output.plain(" ".join(text.split())).split())
    shown = folded
    if len(shown) > FRAGMENT_CHARS:
        shown = shown[:FRAGMENT_CHARS - 1].rstrip() + "…"
    flagged = any(injectscan.scan_text(t) for t in (text, folded, shown))
    return shown, flagged


def clean_fragment(text: str) -> str | None:
    """One matched-text fragment as a row may show it, or None.

    None when there is nothing left to show, or when the scan reports any
    finding: the fragment is withheld, never redacted, since a fragment with
    a hole cut in it is still the attacker's text. See :func:`_fragment`.
    """
    shown, flagged = _fragment(text)
    return shown if shown and not flagged else None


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
    naming at most :data:`MAX_PATHS_PER_ROW` paths, then ``— "<fragment>"``
    when the row shows one, or ``— fragment withheld (scan finding)`` when
    the scan withheld every fragment it had. Every field is GitHub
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
    if row.get("fragment"):
        # Inner double quotes become single ones, so the fragment cannot
        # close its own quote and go on in what reads as boost's voice.
        segments.append('"%s"' % _one_line(row["fragment"]).replace('"', "'"))
    elif row.get("withheld"):
        segments.append("fragment withheld (scan finding)")
    return " — ".join(segments)


def mcp_rows(rows: list[dict]) -> str:
    """The row block of an MCP reply: one :func:`mcp_row` per line.

    Ends with :data:`FRAGMENT_LABEL` when any row shows a fragment, and only
    then: a block whose fragments were all withheld quotes no third-party
    text, so it has nothing to label.
    """
    lines = [mcp_row(r) for r in rows]
    if any(r.get("fragment") for r in rows):
        lines.append(FRAGMENT_LABEL)
    return "\n".join(lines)
