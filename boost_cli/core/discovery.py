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

Every `gh api` code search runs through :func:`run_gh`, which gives up on a
network that says nothing (:data:`GH_SEARCH_TIMEOUT`) rather than on one that
is slow (:data:`GH_CALL_TIMEOUT`).
"""
from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence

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

#: How long boost waits, in seconds, for a first sign that a `gh api` code
#: search is being answered — the network path gh takes answering a
#: connection (:func:`network_answers`), or a byte from gh — before it stops
#: waiting and says GitHub did not answer. A bound on *silence*, not on the
#: call: behind a proxy that accepts the connection and never answers, gh sat
#: out its own 60 s deadline under boost's 120 s one and then printed its Go
#: error. It must stay under :data:`GH_OWN_DEADLINE`, or gh's fires first.
GH_SEARCH_TIMEOUT = 20

#: The bound on the whole call, in seconds, once it has shown a sign of life:
#: 120, as it always was, so a GitHub that answers slowly is still waited for.
GH_CALL_TIMEOUT = 120

#: How often :func:`run_gh` looks at the call while it waits.
_POLL = 0.05

#: The port Go dials for a proxy URL that names none, by scheme — gh's rule.
_PROXY_PORT = {"http": 80, "https": 443, "socks5": 1080, "socks5h": 1080}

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


def gh_api_host(env: Mapping[str, str]) -> tuple[str, int]:
    """``(host, port)`` that `gh api` sends a request to.

    ``api.github.com`` unless ``GH_HOST`` names another host (GitHub
    Enterprise), as ``host`` or ``host:port``. A default host gh keeps in its
    own config, with ``GH_HOST`` unset, is not read: the probe then asks
    about github.com's path, which is the same network in all but an
    Enterprise-only one.
    """
    host = (env.get("GH_HOST") or "").strip().lower()
    if host in ("", "github.com"):
        return ("api.github.com", 443)
    split = urllib.parse.urlsplit("//" + host)
    return (split.hostname or host, split.port or 443)


def _proxy_for(host: str, env: Mapping[str, str]) -> str | None:
    """The proxy gh's HTTPS request to ``host`` goes through, else None.

    Go's rules, which gh follows: ``HTTPS_PROXY`` before ``https_proxy``, no
    scheme meaning ``http://``, and ``NO_PROXY``/``no_proxy`` exempting a
    host (matched as urllib matches it).
    """
    url = env.get("HTTPS_PROXY") or env.get("https_proxy")
    if not url:
        return None
    exempt = env.get("NO_PROXY") or env.get("no_proxy")
    # Undocumented but long-standing stdlib (typeshed omits it): the same
    # name-and-subdomains, '*' and port-stripping match Go makes.
    bypass = urllib.request.proxy_bypass_environment  # type: ignore[attr-defined]
    if exempt and bypass(host, {"no": exempt}):
        return None
    return url if "://" in url else "http://" + url


def network_answers(seconds: float,
                    env: Mapping[str, str] | None = None) -> bool:
    """Whether the network path `gh api` takes says anything within
    ``seconds``: False only for silence.

    Through an HTTP proxy, it asks for a tunnel to gh's host and waits for
    any byte back — a refusal, a ``407``, or a hang-up all count; through a
    SOCKS5 proxy it sends the greeting and waits the same way. Direct, or
    through a proxy it cannot speak to first (``https://``), a completed TCP
    connection is what it can see. A connection refused, a failed lookup or
    a reset is an answer too: gh will put it in words. So the one result that
    stops a search early is the one the original stall was — a connection
    accepted, or never completed, and then nothing. Nothing is sent beyond
    the tunnel request or greeting, and no credentials at all.
    """
    env = os.environ if env is None else env
    host, port = gh_api_host(env)
    proxy = _proxy_for(host, env)
    deadline = time.monotonic() + seconds
    hello = None
    if proxy is not None:
        url = urllib.parse.urlsplit(proxy)
        scheme = url.scheme.lower()
        if scheme == "http":
            hello = (b"CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n"
                     % (host.encode(), port, host.encode(), port))
        elif scheme in ("socks5", "socks5h"):
            hello = b"\x05\x01\x00"
        try:
            host = url.hostname or ""
            port = url.port or _PROXY_PORT.get(scheme, 80)
        except ValueError:
            return True
    try:
        with socket.create_connection((host, port), timeout=seconds) as sock:
            if hello is not None:
                sock.settimeout(max(deadline - time.monotonic(), 0.001))
                sock.sendall(hello)
                sock.recv(1)
    except TimeoutError:
        return False
    except OSError:
        return True
    return True


def _text(raw: bytes) -> str:
    """``raw`` as text mode reads it: UTF-8 with replacement, universal
    newlines."""
    return raw.decode("utf-8", "replace").replace("\r\n", "\n").replace(
        "\r", "\n")


def _drain(stream, sink: list[bytes], heard: threading.Event) -> None:
    """Read ``stream`` to its end into ``sink``, setting ``heard`` on a byte."""
    for chunk in iter(lambda: stream.read1(65536), b""):
        sink.append(chunk)
        heard.set()


def run_gh(argv: list[str], timeout: float | None = None,
           total: float | None = None,
           probe: Callable[[float], bool] | None = None,
           ) -> subprocess.CompletedProcess[str]:
    """Run a `gh api` call, bounded on silence, as ``subprocess.run`` would.

    ``timeout`` (default :data:`GH_SEARCH_TIMEOUT`) is how long it may go
    without a sign of life: ``probe(timeout)`` returning True (default
    :func:`network_answers`), or a byte on gh's stdout or stderr. gh's own
    output cannot be the only sign — it prints nothing until the body
    arrives, and holds back the first few kilobytes of that. Once either is
    seen, ``total`` (default :data:`GH_CALL_TIMEOUT`) bounds the whole call,
    as the old single bound did. Either bound raises
    ``subprocess.TimeoutExpired`` carrying the bound that ran out, with gh
    killed and reaped. A probe that fails is no sign of silence. Output is
    decoded as UTF-8 with replacement, whatever the locale, and line
    endings read as ``subprocess.run(text=True)`` reads them.
    """
    timeout = GH_SEARCH_TIMEOUT if timeout is None else timeout
    total = GH_CALL_TIMEOUT if total is None else total
    probe = network_answers if probe is None else probe
    heard = threading.Event()

    def ask() -> None:
        try:
            alive = probe(timeout)
        except Exception:
            alive = True  # a broken probe is no evidence of silence
        if alive:
            heard.set()

    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out: list[bytes] = []
    err: list[bytes] = []
    readers = [threading.Thread(target=_drain, args=(pipe, sink, heard),
                                daemon=True)
               for pipe, sink in ((proc.stdout, out), (proc.stderr, err))]
    for t in (*readers, threading.Thread(target=ask, daemon=True)):
        t.start()
    started = time.monotonic()
    try:
        while True:
            waited = time.monotonic() - started
            bound = total if heard.is_set() else timeout
            if waited >= bound:
                raise subprocess.TimeoutExpired(argv, bound)
            try:
                proc.wait(timeout=min(_POLL, bound - waited))
            except subprocess.TimeoutExpired:
                continue
            break
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    finally:
        for t, pipe in zip(readers, (proc.stdout, proc.stderr), strict=True):
            t.join(5)
            if pipe is not None and not t.is_alive():
                pipe.close()
    return subprocess.CompletedProcess(
        argv, proc.returncode,
        _text(b"".join(out)), _text(b"".join(err)))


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
