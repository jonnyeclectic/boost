# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Tap registries: GitHub repos (or local paths) full of SKILL.md files."""
from __future__ import annotations

import difflib
import functools
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from itertools import starmap
from pathlib import Path
from typing import NamedTuple

from ..errors import BoostError
from . import (
    config,
    gitutil,
    jsonstate,
    lockfile,
    output,
    paths,
    policy,
    projectlock,
    provenance,
    scopes,
    util,
)


@dataclass
class Tap:
    """One configured tap: name, source URL, and derived on-disk paths."""
    name: str          # "anthropics/skills" or a short alias
    url: str           # https URL or local path
    curated: bool = False
    #: A 40-character commit this tap is held at, or "" for "track the default
    #: branch". A pin is durable *because it is recorded here*: `tap --at`
    #: checked a commit out and nothing remembered, so the next `boost update`
    #: moved the clone to HEAD — silently invalidating any prebuilt vectors
    #: imported for that commit, which is the whole reason the pin exists.
    pin: str = ""
    #: When this tap was added (``util.now_iso``), or "" for a config row
    #: written before it was recorded. A lock row with no ``tap_url`` that
    #: predates it was installed from an earlier tap of the same name
    #: (:func:`source_changed`).
    added_at: str = ""

    @property
    def safe_name(self) -> str:
        """Filesystem-safe name: `/` replaced with `__`."""
        return self.name.replace("/", "__")

    @property
    def path(self) -> Path:
        """Local clone directory under `~/.boost/repos/`."""
        return paths.repos_dir() / self.safe_name

    @property
    def cache_file(self) -> Path:
        """Catalog JSON path under `~/.boost/cache/`."""
        return paths.cache_dir() / (self.safe_name + ".json")

    @property
    def owns_cache_file(self) -> bool:
        """False when :attr:`cache_file` is one of boost's own indexes.

        A local tap is named after its directory, so a directory called
        ``rag_index`` mapped onto ``cache/rag_index.json`` — the BM25 index.
        :func:`add` now refuses such a name; this guards a config written
        before it did, so the catalog never overwrites, or `untap` deletes,
        a file that is not the tap's.
        """
        return not reserved_cache_name(self.name)

    @property
    def is_wheel(self) -> bool:
        """True for a tap that ships inside the wheel (no git clone)."""
        return self.url.startswith(WHEEL_SCHEME)

    @property
    def is_cloned(self) -> bool:
        """True if the tap's clone directory exists on disk."""
        return self.path.is_dir()

    @property
    def is_broken_clone(self) -> bool:
        """True if the clone dir exists but is not a git repository.

        `is_cloned` stays `path.is_dir()` — two dozen callers read it as "is
        there a tree to scan", and the wheel tap is a legitimate tree with no
        `.git`. But a git-backed tap whose `.git` is gone (a backup or sync
        tool that skips it, a hand `rm`) answered True there, so doctor said
        healthy, heal said nothing to heal, and every `boost update` failed
        with "not a git repository" without ever re-cloning it.
        """
        return (self.is_cloned and not self.is_wheel
                and not gitutil.is_repo(self.path))


def reserved_cache_name(name: str) -> bool:
    """True when tap ``name``'s catalog cache would be one of boost's own
    files in ``cache/`` (:data:`paths.INTERNAL_CACHE_FILES`).

    Case-folded: on a case-insensitive filesystem ``RAG_INDEX.json`` *is*
    ``rag_index.json``.
    """
    leaf = (Tap(name=name, url="").safe_name + ".json").lower()
    return leaf in paths.INTERNAL_CACHE_FILES


def _reserved(name: str) -> BoostError:
    return BoostError(
        "tap name %s is reserved: its catalog would overwrite boost's own "
        "cache/%s.json" % (name, Tap(name=name, url="").safe_name),
        hint="rename the directory and tap it again")


# One path component, in BYTES. ext4, APFS and NTFS all stop at 255, and
# `Tap.safe_name` maps "/" to "__" — so the whole tap name becomes exactly one
# component under `~/.boost/repos` and this is its ceiling. A GitHub owner/repo
# maxes out at 140 (39 + 1 + 100), so nothing real comes near it.
MAX_NAME_BYTES = 255


def _looks_like_a_directory(p: Path) -> bool:
    """True if `p` is an existing directory, False if the OS will not say.

    `Path.exists()` is not total. pathlib swallows ENOENT, ENOTDIR, EBADF and
    ELOOP — ENAMETOOLONG is *not* in that set, so a long enough component makes
    `os.stat` raise straight out of `parse_spec` as a bare OSError, which is not
    a BoostError and so is never framed by the CLI's error handling. A path the
    OS refuses to look at is not a directory we can tap; that is a "no", not a
    crash.
    """
    try:
        return p.is_dir()
    except OSError:
        return False


def parse_spec(spec: str):
    """Resolve a tap spec -> (name, url).

    Accepts: owner/repo | full git URL | existing local path. An empty spec,
    or one that strips down to nothing, raises :class:`BoostError` rather
    than resolving to the current directory.
    """
    spec = spec.strip().rstrip("/")
    # An empty spec is Path(""), which is the current directory: `boost tap
    # "$REPO"` with REPO unset tapped whatever repo the script ran in, rc 0.
    # The CLI refuses "" at parse time; this covers every other caller
    # (add_many, a Boostfile line), and the whitespace-only and bare-"/"
    # spellings that strip down to nothing here.
    if not spec:
        raise BoostError(
            "tap spec is empty",
            hint="use owner/repo, a git URL, or a local directory")
    # Reject control characters HERE, at the parse boundary, rather than letting
    # them travel. A NUL cannot appear in a GitHub owner/repo, a git URL or a
    # usable directory name, so nothing legitimate is turned away — but accepted,
    # it reaches a filesystem call and dies as `ValueError: lstat: embedded null
    # character in path` from inside posixpath, naming neither the tap nor the
    # command, and as a ValueError rather than a BoostError the CLI's error
    # handling never gets to frame it. fuzz.yml found this and failed three
    # scheduled runs out of three before anyone looked (2026-07-25/08-01/08-08).
    # \x1b matters for a second reason: an escape sequence in a name is echoed
    # by every surface that prints a tap list.
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in spec):
        raise BoostError(
            "tap spec contains a control character: %r" % spec,
            hint="use owner/repo, a git URL, or a local directory")
    # paths.expand(), not Path.expanduser(): expanduser() consults the OS's
    # own home-dir lookup (USERPROFILE on Windows), which ignores the $HOME
    # override the whole test suite (and BOOST_HOME sandboxing) relies on.
    p = paths.expand(spec)
    # `file://<dir>` of a directory on this machine is that directory: cloned
    # as a URL it kept the spec as its `url`, so `boost tap <dir>` then
    # `boost tap file://<dir>` was two taps of one repo under one name.
    local = _file_url_path(spec)
    if local is not None and _looks_like_a_directory(local):
        p = local
    if _looks_like_a_directory(p):
        if not gitutil.is_repo_root(p):
            top = gitutil.enclosing_toplevel(p)
            if top is not None:
                # A subdirectory of a work tree: `git init` there would nest
                # a repo inside the user's, which then fails as "no commits".
                raise BoostError(
                    "%s is inside the git repository at %s; boost taps a "
                    "whole repository" % (p, top),
                    hint="`boost tap %s`, or `boost import %s` to copy just "
                         "this directory in without a tap"
                         % (util.shell_arg(str(top)), util.shell_arg(spec)))
            # The dir exists, so git's own "repository '...' does not exist"
            # (which is what `clone_shallow` would raise next) is a false
            # statement about the very thing this branch just confirmed.
            raise BoostError(
                "%s is not a git repository" % p,
                hint="`git init` it, or `boost import %s` to copy it in "
                     "without a tap" % util.shell_arg(spec))
        # Whitespace folded to `-`: a tap name is one token in `tap:skill` and
        # in a Boostfile line, so `boost tap "my tap"` named it `my tap` and
        # `bundle dump` wrote a `tap my tap …` line that its own `bundle
        # install` read as a tap called `my`.
        # A bare repo's directory conventionally ends in `.git`, which the
        # URL branch below already drops from a name — `fx.git` and
        # `file://…/fx.git` and `https://…/fx.git` are all tap `fx`.
        dirname = p.resolve().name
        return _checked(_WHITESPACE.sub("-", dirname.removesuffix(".git")
                                        or dirname),
                        str(p.resolve()), spec)
    # A spec shaped like a path (starts with ./, ../, ~, or a root separator,
    # or is absolute) that is not an actual directory must not fall through to
    # the owner/repo branch below — that branch prepends
    # "https://github.com/" to *anything* containing a "/", so a typo'd local
    # path was silently cloned as a bogus GitHub URL.
    #
    # `p.is_absolute()` catches a Windows `C:\...` spec, but it is NOT a
    # superset of the literal "/" prefix it replaced: on Windows a leading
    # slash is rooted-but-relative (it has no drive), so
    # `PureWindowsPath("/no/such/dir").is_absolute()` is False and
    # `boost tap /no/such/dir` was still cloning
    # `https://github.com//no/such/dir`. Both tests are needed, and this is
    # what the Windows CI leg caught that three POSIX legs could not.
    if spec.startswith(("./", "../", "~", "/", "\\")) or p.is_absolute():
        raise BoostError("no such directory: %s" % p,
                        hint="boost tap needs an existing local git repository")
    # Any `scheme://` is a URL, not only the four this used to list: a
    # `file://` or `git://` spec fell through to the owner/repo branch below
    # and was cloned as `https://github.com/file:///…`. Which transports are
    # safe is `gitutil.clone_shallow`'s call (it refuses `ext::` and kin), not
    # a reason to rewrite the spec here.
    if _SCHEME.match(spec) or spec.startswith("git@"):
        tail = spec.split(":")[-1] if spec.startswith("git@") \
            else spec.split("://", 1)[1]
        segs = [x for x in tail.split("/") if x]
        if segs:
            # The suffix only: `.replace(".git", "")` named
            # `foo/my.github.io` as `foo/myhub.io`.
            segs[-1] = segs[-1].removesuffix(".git")
        return _checked("/".join(segs[-2:]), spec, spec)
    # `owner/repo.git` is `owner/repo`, as in the URL branch above: kept in the
    # name, it tapped one repository twice. `owner/.git` names no repository.
    short = spec.removesuffix(".git")
    if "/" in short and " " not in short and not short.endswith("/"):
        return _checked(short, "https://github.com/%s" % short, spec)
    raise BoostError("cannot parse tap spec %r" % spec,
                    hint="use owner/repo, a git URL, or a local directory")


_WHITESPACE = re.compile(r"\s+")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def is_url(spec: str) -> bool:
    """True when ``spec`` is a git URL (``scheme://…`` or ``git@host:…``).

    The test :func:`parse_spec` applies before it reads a spec as a URL, for
    a caller that must recognise one pasted where an item name belongs.
    """
    return spec.startswith("git@") or bool(_SCHEME.match(spec))


def local_path(spec: str) -> Path:
    """The local path a `boost import` spec names.

    A `file://` URL of this machine is its path, as :func:`parse_spec` reads
    it for `boost tap`: `boost import file:///x` said "no such directory"
    for a directory the same spelling taps. Anything else is the spec
    expanded (``~``, ``$HOME``); a `file://` URL of another host stays as
    typed, and is no directory here.
    """
    local = _file_url_path(spec)
    return local if local is not None else paths.expand(spec)


def _file_url_path(spec: str) -> Path | None:
    """The local path a `file://` spec names, or None if it names none.

    Only an empty or `localhost` host is this machine; `file://otherhost/…`
    stays a URL for git to judge.
    """
    try:
        u = urllib.parse.urlparse(spec)
    except ValueError:      # "Invalid IPv6 URL": an unbalanced `[` in the host
        return None
    if u.scheme.lower() != "file" or u.netloc.lower() not in ("", "localhost"):
        return None
    return Path(urllib.request.url2pathname(u.path))


def _checked(name: str, url: str, spec: str) -> tuple[str, str]:
    """The derived pair, or a BoostError if the name cannot be a directory.

    The rule is on the *name*, never on the spec: a deep local path with a short
    basename is a perfectly good tap, and its own length says nothing about the
    component we are about to create. Caught here rather than at clone time,
    where it surfaces as git's own ENAMETOOLONG on a path the user never typed.
    """
    if len(name.encode("utf-8")) > MAX_NAME_BYTES:
        raise BoostError(
            "tap name is too long (%d bytes, limit %d): %r"
            % (len(name.encode("utf-8")), MAX_NAME_BYTES, spec[:80]),
            hint="the name becomes one directory under ~/.boost/repos, and "
                 "no filesystem accepts a longer component")
    return (name, url)


def tap_summary(tapped: list[tuple[str, int]]) -> str:
    """"3 registries · 512 items" — what a tap run actually added.

    A count, not a list: the per-tap `✓ tapped X (N items)` lines above it
    already name every registry, and repeating them would make the summary
    longer than the thing it summarises. Pure so it can be asserted on
    directly; the surface decides where to frame it.
    """
    taps = len(tapped)
    items = sum(n for _name, n in tapped)
    # Both spellings written out rather than interpolated onto a stem:
    # codespell reads that stem as a misspelling of "register", and an
    # exception in the lint config costs more than one extra word here.
    return "%d %s · %d %s" % (taps, "registry" if taps == 1 else "registries",
                              items, "item" if items == 1 else "items")


def list_taps() -> list[Tap]:
    """Every ``taps`` row in config.json — boost's OWN tap included.

    The literal clone list, which is the right question for cloning, caching,
    commits and provenance. It is the wrong one for "has this user set boost
    up yet": ``boost/builtin`` is appended by :func:`builtin.ensure_tap` on a
    machine the user has tapped nothing on, so this returns 1 there and every
    setup message keyed on it goes silent. Ask
    :func:`builtin.configured_tap_count` for that.

    Malformed config or entries read as no taps, never raise.
    """
    # `or []`, not just the get() default: config.get returns the default only
    # when the key is ABSENT, so a config.json carrying `"taps": null` (or any
    # non-list scalar) would otherwise reach the comprehension and raise
    # TypeError. A malformed config should read as "no taps", never crash every
    # command that lists them.
    # `peek`, not `get`: read in place, never copied, because no Tap below
    # holds a piece of a row. The merged view keeps a row only when its
    # `name` and `url` are strings (config.tap_row_issue), and the other
    # three fields are made a bool and two strings here.
    taps = config.peek("taps", []) or []
    if not isinstance(taps, list):
        return []
    return [Tap(name=t["name"], url=t.get("url", ""),
                curated=bool(t.get("curated")), pin=str(t.get("pin") or ""),
                added_at=str(t.get("added_at") or ""))
            for t in taps if isinstance(t, dict) and t.get("name")]


class NoSuchTap(BoostError):
    """:func:`get` matched no tap at all — not an ambiguous name, which is a
    tap question with its own answer. `boost update NAME` catches this one to
    ask whether NAME is an installed item instead."""


def get(name: str) -> Tap:
    """Look up a tap by name, safe_name, or bare repo name.

    Tiered so a qualified name always beats a short one: exact ``owner/repo``
    first, then ``safe_name``, the bare repo tail, the name in another case,
    and last the name with or without ``.git``. Within a tier a name that matches more than one tap is an error rather than a guess — with
    ``angular/skills`` and ``microsoft/skills`` both tapped, ``boost untap
    skills`` used to act on whichever came first in config.json, which for a
    destructive command is the wrong answer half the time.

    Raises BoostError (with a did-you-mean hint) if none match.
    """
    taps = list_taps()
    # The folded tiers come last, so an exact spelling always wins: they are
    # what lets `boost untap Obra/Superpowers` find `obra/superpowers`, whose
    # clone is the same directory on a case-insensitive filesystem anyway.
    for key, want in ((lambda t: t.name, name),
                      (lambda t: t.safe_name, name),
                      (lambda t: t.name.split("/")[-1], name),
                      (lambda t: name_key(t.name), name_key(name)),
                      (lambda t: repo_key(t.name), repo_key(name))):
        hits = [t for t in taps if key(t) == want]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise BoostError(
                "%r is ambiguous — it matches %d taps: %s"
                % (name, len(hits), ", ".join(sorted(t.name for t in hits))),
                hint="use the full owner/repo name")
    close = difflib.get_close_matches(name, [t.name for t in taps], n=1)
    raise NoSuchTap("no such tap: %s" % name,
                    hint=("did you mean %s?" % close[0]) if close
                    else "list taps with `boost taps`")


def named(name: str) -> Tap | None:
    """The configured tap whose *whole* name is ``name``, else None.

    Narrower than :func:`get` on purpose: only the full name and, failing
    that, its case-folded spelling count — never the bare repo tail or
    ``safe_name``. The caller is `boost install`, where a NAME that is not a
    tap must stay a skill name; `install superpowers` meaning "every skill
    obra ships" because a repo happens to be called that would be a surprise
    no prompt should have to catch. It resolves on its own rather than
    handing off to :func:`get`, whose tail tier comes before the case-folded
    one: with a local tap ``Skills`` and ``acme/skills`` both configured,
    ``get("skills")`` answers ``acme/skills``. Two taps that differ only by
    case and match neither exactly are an error, as they are for ``get``.
    """
    taps = list_taps()
    hits = ([t for t in taps if t.name == name]
            or [t for t in taps if name_key(t.name) == name_key(name)])
    if len(hits) > 1:
        raise BoostError(
            "%r is ambiguous — it matches %d taps: %s"
            % (name, len(hits), ", ".join(sorted(t.name for t in hits))),
            hint="use the full owner/repo name")
    return hits[0] if hits else None


def url_for(entry: dict) -> str | None:
    """The repository an installed or catalogued item comes from, or None.

    In order: the ``tap_url`` a lock row recorded at install (what was
    actually installed, even after an untap — :func:`source_changed` trusts
    it the same way), then the configured tap's URL (a catalog row, or a lock
    row written before the field, unless the name was tapped again since),
    then a URL import's ``source_url``. A path import has none: its
    ``source_dir`` is a directory, not a source.
    Only an exact tap name is looked up — the entry's ``tap`` is already the
    configured spelling, and :func:`get`'s looser tiers could answer with
    another tap's URL.
    """
    recorded = str(entry.get("tap_url") or "")
    if recorded:
        return recorded
    tap = str(entry.get("tap") or "")
    if tap == "local" and "source_url" in entry:
        # An import, whatever is configured: `local` is also a legal tap name
        # (`boost tap ~/c/local`), and that tap's path is not this row's source.
        return str(entry.get("source_url") or "") or None
    for t in list_taps():
        # A row written before `tap_url` existed, under a name tapped again
        # since, came from the earlier repository — `boost outdated` calls
        # that "source changed", so its URL must not be the new one's.
        if tap and t.name == tap and t.url and not retapped_since(entry, t):
            return t.url
    return str(entry.get("source_url") or "") or None


def same_source(a: str, b: str) -> bool:
    """True when two tap URLs name the same repository.

    A tap's name is only the last two parts of its URL, so the name alone
    cannot answer "is this already tapped?": `~/a/fixture-tap` and
    `~/b/fixture-tap` are both `fixture-tap`, and a GitHub and a GitLab
    `owner/repo` are both `owner/repo`. Spellings of one remote still match —
    `owner/repo`, `…/repo.git`, `git@host:owner/repo` — so re-tapping a repo
    by another of its names stays the harmless no-op it was. Local paths
    compare exactly (`parse_spec` has already resolved them); a remote's host
    compares case-blind, and its path only on github.com, the one forge boost
    can say that of. Two local spellings of one directory — `~/x` and `~/X`
    on APFS or NTFS, where `resolve()` keeps the case it was given — match
    by asking the filesystem, not by comparing the strings.
    """
    if _source_key(a) == _source_key(b):
        return True
    return _is_local(a) and _is_local(b) and _same_file(a, b)


def source_changed(lk: dict, tap: Tap) -> bool:
    """True when ``tap`` no longer names the repository ``lk`` came from.

    A tap is addressed by its name, and a name is only the tail of a URL:
    untap `~/a/reg` and tap `~/b/reg`, and the lock rows installed from the
    first now resolve to the second. Comparing versions across that seam
    called an unrelated skill of the same name an upgrade, and `boost update`
    applied it. The lock's ``tap_url`` (written at install) is the source.

    A row without one predates the field. While its tap stays configured
    :func:`store.backfill_tap_urls` records the URL from config; once it was
    untapped and the name tapped again, nothing says which repository it came
    from, so a tap added after the row was last written (``added_at``) is a
    change unless the clone still sits at the commit the row recorded. A
    legacy row under a tap row that predates ``added_at`` cannot be told
    apart and keeps the old behaviour.
    """
    recorded = str(lk.get("tap_url") or "")
    if recorded:
        return not same_source(recorded, tap.url)
    return retapped_since(lk, tap)


def retapped_since(lk: dict, tap: Tap) -> bool:
    """Whether ``tap`` was added after lock row ``lk`` was last written.

    Strictly after, so a tap and an install in the same second are one
    source. A clone still at the row's ``commit`` is the same repository.
    """
    written = max(str(lk.get("installed_at") or ""),
                  str(lk.get("updated_at") or ""))
    if not (tap.added_at and written and written < tap.added_at):
        return False
    commit = str(lk.get("commit") or "")
    return not (commit and gitutil.head_commit(tap.path) == commit)


def behind_install(tap: Tap, commit: str) -> bool:
    """Whether ``tap``'s clone cannot show it holds ``commit``, the one an
    item was installed from, so the item may be missing from the checkout
    rather than from upstream.

    `boost update --prune` reads an absence from the clone as a removal,
    which holds only while the clone sits at or past the install. A tap
    pinned behind it (`tap --at`, or `update --shards` moving it back to an
    older manifest commit) lacks every item added since, and the prune said
    "no longer in tap" of items upstream still shipped.

    A row with no ``commit`` (older than the field) is never behind: holding
    those would end prune for every early install. A shallow clone is asked
    only when pinned. The depth-1 fetch every GitHub tap takes cuts the
    history `merge-base` walks, so its "no" there is the cut; unpinned, the
    tap was just moved to upstream's own HEAD, which is the answer prune
    wants. Pinned and shallow, a "no" holds, including over a pin moved past
    a real removal: holding is the side that removes nothing.
    """
    if not commit:
        return False
    if not tap.pin and gitutil.is_shallow(tap.path):
        return False
    return not gitutil.is_ancestor(tap.path, commit)


def _is_local(url: str) -> bool:
    return not (url.startswith("git@") or _SCHEME.match(url))


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        # A clone source that has since moved or vanished is not evidence
        # that two spellings are one directory.
        return False


def _host_and_path(url: str) -> tuple[str, str] | None:
    """``(host, path)`` of a ``git@host:path`` or ``scheme://[user@]host/path``
    URL, or None for a local path.

    The host is lowercased and keeps any ``:port``; the path keeps its case
    and loses a trailing slash and one ``.git`` suffix.
    """
    if url.startswith("git@"):
        url = url[len("git@"):].replace(":", "/", 1)
    elif _SCHEME.match(url):
        url = url.split("://", 1)[1]
        # Userinfo sits before the host; an `@` after the first `/` is path.
        url = url.split("@", 1)[-1] if "@" in url.split("/", 1)[0] else url
    else:
        return None
    host, _, path = url.partition("/")
    return host.lower(), path.rstrip("/").removesuffix(".git")


def _source_key(url: str) -> str:
    parts = _host_and_path(url)
    if parts is None:
        return url
    host, path = parts
    # A host is case-blind everywhere, a path only where the forge says so:
    # a self-hosted `Team/Repo` and a `file:///srv/A` are not their
    # lowercase twins.
    if host.split(":", 1)[0] == "github.com":
        path = path.lower()
    return host + "/" + path


def web_url(url: str) -> str | None:
    """The web page of the repository a tap ``url`` names, or None.

    An http(s) URL is its own page, less the ``.git`` of a github.com clone
    URL (``https://github.com/o/r.git``). A github.com repository reached
    over SSH (``git@github.com:o/r.git``, ``ssh://git@github.com/o/r.git``)
    has its page at ``https://github.com/o/r``, its case kept. Anything else
    has no page boost can name: a local path, and SSH to any other host — an
    ssh-config alias or a self-hosted forge, whose web address is not
    derivable from its SSH one.
    """
    parts = _host_and_path(url)
    path = None if parts is None or parts[0].split(":", 1)[0] != "github.com" \
        else parts[1].strip("/")
    if url.startswith(("http://", "https://")):
        page = url.rstrip("/")
        return page if path is None else page.removesuffix(".git")
    if path is None or not url.startswith(("git@", "ssh://")):
        return None
    return "https://github.com/" + path if path.count("/") == 1 else None


def tapped_source_keys() -> set[str]:
    """:func:`_source_key` of every configured tap's URL.

    What "already tapped" means to a caller holding a GitHub ``owner/repo``
    (see :func:`untapped_repos`): the URL, not the tap's name, because a
    local tap named ``skills`` is not ``anthropics/skills``.
    """
    return {_source_key(t.url) for t in list_taps() if t.url}


def untapped_repos(rows: list[dict]) -> tuple[list[dict], int]:
    """``rows`` (each carrying a GitHub ``repo``) minus repos already tapped.

    `boost discover` and the MCP `boost_discover_github` tool both promise
    repositories nobody here has tapped, and both listed tapped ones: the
    discovery index is a snapshot from before the tap, and the live search
    never asked. Matched through :func:`_source_key`, so `Anthropics/Skills`
    from GitHub and a tap of `https://github.com/anthropics/skills.git` are
    one repository. Returns ``(kept, dropped_repo_count)``.
    """
    tapped = tapped_source_keys()
    kept: list[dict] = []
    dropped: set[str] = set()
    for row in rows:
        key = _source_key("https://github.com/%s" % row.get("repo", ""))
        if key in tapped:
            dropped.add(key)
        else:
            kept.append(row)
    return kept, len(dropped)


def renames() -> dict[str, str]:
    """:func:`_source_key` of each name a catalogue row had -> the row's own.

    From the rows' ``formerly``. GitHub answers a renamed repository at its old
    name too, so a machine that tapped a row before it moved holds that
    repository under a name the row no longer carries, and `tap --catalog`,
    which dedupes by name, cloned it a second time under the new one.
    """
    keys: dict[str, str] = {}
    for row in config.load_registry_catalog():
        for old in row.get("formerly") or ():
            keys[_source_key("https://github.com/%s" % old)] = \
                _source_key(str(row.get("url") or ""))
    return keys


def renamed_twin(url: str, taps: list[Tap],
                 moved: dict[str, str]) -> Tap | None:
    """The tap in ``taps`` that is ``url``'s repository under its other name.

    Either way round — the old name tapped and the new one asked for, or the
    reverse. Matched on URLs, so a local or GitLab tap that merely carries a
    former name is not the catalogued repository. ``moved`` is :func:`renames`.

    A repository that is neither a former name nor a renamed row has no twin,
    so it returns before the scan: `plan_specs` asks once per spec, and
    keying every tap for each of 587 rows over 460 taps cost 270 ms, against
    8 ms with this return.
    """
    key = _source_key(url)
    if key not in moved and key not in moved.values():
        return None
    want = moved.get(key, key)
    return next((t for t in taps if _source_key(t.url) != key
                 and moved.get(_source_key(t.url), _source_key(t.url)) == want),
                None)


def name_key(name: str) -> str:
    """The form of a tap name that decides whether two taps are one.

    Case-folded, because a tap's clone and cache live at paths built from its
    name: on APFS and NTFS `repos/foo` and `repos/FOO` are one directory, so
    two config rows `foo` and `FOO` share one clone, and untapping either
    deletes the other's. Folding everywhere — not only where the filesystem
    happens to — keeps a config written on Linux valid on a Mac.
    """
    return name.casefold()


def repo_key(name: str) -> str:
    """:func:`name_key` of ``name`` without a trailing ``.git``.

    `boost tap acme/kit.git` taps `acme/kit`, and a config written before that
    may list the tap as `acme/kit.git`, so a qualifier in either spelling
    names either tap.
    """
    return name_key(name.removesuffix(".git"))


def dir_key(name: str) -> str:
    """The form of a tap name that decides whether two taps share a clone.

    :func:`name_key` of :attr:`Tap.safe_name`, because that is the directory:
    a local repo called `acme__kit` and the tap `acme/kit` are two names and
    one `repos/acme__kit`, and one cache file. Compared by name alone, tapping
    the second replaced the first one's clone and nothing repaired it.
    """
    return name_key(Tap(name=name, url="").safe_name)


class _Held:
    """Which configured tap already answers for a name and its source.

    Indexed once, because :func:`plan_specs` asks for each of 587 catalogue
    rows over 460 taps.
    """

    def __init__(self, taps: list[Tap]) -> None:
        self._dirs: dict[str, list[Tap]] = {}
        self._sources: dict[str, Tap] = {}
        for t in taps:
            self._dirs.setdefault(dir_key(t.name), []).append(t)
            if t.url:
                self._sources.setdefault(_source_key(t.url), t)

    def find(self, name: str, url: str) -> Tap | None:
        """The tap at ``name``'s directory from ``url``, else the tap of
        ``url`` under any name, else whatever tap has the directory.

        In that order, so a repository already tapped is a repeat however the
        config spells it: a config written before :func:`dir_key` can list
        two taps on one directory, and one written before `owner/repo.git`
        lost its suffix lists the repository under that name. Only the last
        is a collision, which the caller tells by :func:`same_source`.
        """
        here = self._dirs.get(dir_key(name), [])
        return (next((t for t in here if same_source(t.url, url)), None)
                or self._sources.get(_source_key(url))
                or next(iter(here), None))


def already_tapped(name: str, held: str, renamed: bool = False) -> str:
    """"x already tapped", naming the configured spelling when ``name``'s differs.

    `boost tap leonxlnx/x` over a configured `Leonxlnx/x` is the same tap, and
    saying so in the spelling the user typed hid which row holds it. A tap held
    under the repository's other name (:func:`renamed_twin`) says why two
    different names are one tap.
    """
    if renamed:
        return "%s already tapped as %s (one repository, renamed upstream)" % (
            name, held)
    if name == held:
        return "%s already tapped" % name
    return "%s already tapped as %s" % (name, held)


def _taken(name: str, url: str, existing: str,
           asked: str = "") -> BoostError:
    """The error for tap ``name`` holding what ``url``, asked for as ``asked``,
    would need: its name, or only its clone directory (:func:`dir_key`)."""
    where = existing or "a config.json row with no url"
    return BoostError(
        "tap name %s is already used by %s" % (name, where)
        if name_key(asked or name) == name_key(name) else
        "tap %s needs the same clone directory as tap %s (%s)"
        % (asked, name, where),
        # Both halves backticked: the hint folds to the pane, and only a
        # backtick span is atomic — a quoted path with a space split at it.
        hint="`boost untap %s`, then `boost tap %s` to tap it in its place"
             % (util.shell_arg(name), util.shell_arg(url)))


def _inside_repos(url: str) -> Path | None:
    """The entry of ``repos/`` that the local source ``url`` lies in, or None.

    Asked of the filesystem, so a symlinked ``$HOME`` or a path typed in
    another case still finds it.
    """
    if not _is_local(url):
        return None
    root = str(paths.repos_dir())
    src = Path(url)
    return next((d for d in (src, *src.parents)
                 if _same_file(str(d.parent), root)), None)


def _own_clone(clone: Path, taps: list[Tap]) -> BoostError:
    """The refusal to tap a directory boost keeps its own clones in.

    Its clone would replace the directory it is cloned from; the way back to a
    clone is its tap, or its origin when no tap lists it.
    """
    tap = _own_clone_of(clone, taps)
    if tap is not None:
        return BoostError(
            "%s is boost's own clone of tap %s, not a source to tap"
            % (paths.tilde(clone), tap.name),
            hint="run `boost update %s` to refresh it"
                 % util.shell_arg(tap.name), wrap=True)
    hint = readd_hint(clone, gitutil.remote_url(clone))
    if hint.startswith("`boost tap "):
        hint = "run %s to re-add it" % hint
    elif hint.startswith("`"):
        hint = "run %s" % hint
    return BoostError(
        "%s is a clone boost made, which no configured tap lists, not a "
        "source to tap" % paths.tilde(clone), hint=hint, wrap=True)


def is_tapped(name: str) -> bool:
    """True if `name` is a currently configured tap's exact ``Tap.name``.

    Exact match only, unlike ``get()``'s shorthand/ambiguity tiering: a lock
    entry's ``tap`` field always records the full ``owner/repo`` name a skill
    was installed from, so callers checking "is this entry's tap still
    tapped?" want a plain membership test, not a fuzzy lookup that could
    raise on an unrelated ambiguous shorthand.
    """
    return any(t.name == name for t in list_taps())


def unfinished_clones() -> list[Path]:
    """Dirs under `repos/` that no tap lists and whose HEAD does not resolve.

    What a clone killed part-way leaves behind (a timeout, a ^C, a crash):
    `repos/<name>/.git` and nothing recorded. `boost doctor` called that
    machine healthy, because it only ever looked at the taps config lists.
    A listed tap is judged by the tap checks instead, and an unlisted dir
    with a real HEAD is someone's clone, not debris. Empty without git,
    which is what answers whether a HEAD resolves.
    """
    root = paths.repos_dir()
    if not root.is_dir() or not gitutil.has_git():
        return []
    listed = _clone_paths()
    return sorted(d for d in root.iterdir()
                  if d.is_dir() and not _is_listed(d, listed)
                  and not gitutil.head_commit(d))


def _clone_paths() -> set[Path]:
    """Every configured tap's :attr:`Tap.path`, as config spells it."""
    return {t.path for t in list_taps()}


def _is_listed(d: Path, listed: set[Path]) -> bool:
    """True if the `repos/` entry `d` is one of the `listed` clone dirs.

    The spelling is the fast path; the filesystem is asked only about an entry
    it misses. `iterdir` spells a name as it sits on disk and config as the
    user typed it, and on APFS `repos/leonxlnx__x` *is* tap `Leonxlnx/x`'s
    clone — doctor called that live clone unlisted and advised deleting it.
    Never folded: on ext4 the same pair is an orphan beside a missing clone,
    and folding case would hide both.
    """
    return d in listed or _shared(d, list(listed))


#: The staging dir a re-clone fills beside the tap (see `_reclone`). Not a
#: tap of its own, so a killed run's leftover is never offered `boost tap`.
RECLONE_SUFFIX = ".boost-reclone"


def unlisted_clones() -> list[tuple[Path, str]]:
    """Real clones under `repos/` that no configured tap lists, with origin URL.

    The complement of :func:`unfinished_clones`: a dir whose HEAD resolves is
    someone's clone, left serving nothing once config.json lost its row. With
    the file corrupt every clone is one, and doctor counted them without
    naming any; after the user re-added the one they remembered, it called
    the machine healthy over the rest. Empty without git.
    """
    root = paths.repos_dir()
    if not root.is_dir() or not gitutil.has_git():
        return []
    listed = _clone_paths()
    return [(d, gitutil.remote_url(d)) for d in sorted(root.iterdir())
            if d.is_dir() and not _is_listed(d, listed)
            and not d.name.endswith(RECLONE_SUFFIX) and gitutil.head_commit(d)]


def _own_clone_of(clone: Path, taps: list[Tap]) -> Tap | None:
    """The configured tap whose clone ``clone`` is, under another name."""
    return next((t for t in taps if _shared(clone, [t.path])), None)


def _leftover_of(clone: Path, url: str, taps: list[Tap]) -> Tap | None:
    """The configured tap ``clone`` is a leftover of: its dir in another case.

    The case-sensitive half of :func:`_is_listed`: on ext4 `repos/o__r` beside
    a configured `O/R` is not that tap's clone, and `boost tap <its url>`
    answers "already tapped" and changes nothing. Matched on the dir name
    (:attr:`Tap.safe_name`), not on a name rebuilt from it — `__` maps back
    to `/` for `o__r` and not for a tap called `my__tap` — and only when the
    clone's origin ``url`` is that tap's source or unknown: a clone of another
    repository is not restored by `boost update`, so it keeps its own hint.
    """
    key = name_key(clone.name)
    return next((t for t in taps if name_key(t.safe_name) == key
                 and (not url or same_source(t.url, url))), None)


def readd_hint(clone: Path, url: str) -> str:
    """The quoted command that re-adds the unlisted ``clone``, or words for one.

    :func:`retap_hint` with the clone's dir name mapped back to a tap name, so
    a clone with no origin still gets an honest sentence rather than a
    command that fails. A clone that is a configured tap's, or a leftover of
    one (:func:`_leftover_of`: its dir in another case, from that tap's
    source), gets `boost update` for that tap instead: re-tapping is a no-op.
    """
    taps = list_taps()
    tap = _own_clone_of(clone, taps) or _leftover_of(clone, url, taps)
    if tap is not None:
        return "`boost update %s`" % util.shell_arg(tap.name)
    return _retap(clone, url)


def _retap(clone: Path, url: str) -> str:
    """:func:`retap_hint` for a clone dir, quoted when it is a command."""
    hint = retap_hint(clone.name.replace("__", "/"), url)
    return "`%s`" % hint if hint.startswith("boost tap ") else hint


def unlisted_clone_line(clone: Path, url: str) -> str:
    """The one line doctor and heal print for a :func:`unlisted_clones` row.

    Never "delete the directory" for one that is a configured tap's own clone
    under another name: that deletes the tap.
    """
    taps = list_taps()
    own = _own_clone_of(clone, taps)
    if own is not None:
        return ("%s is tap %s's own clone under another name, so boost "
                "already reads it — leave it in place"
                % (paths.tilde(clone), own.name))
    left = _leftover_of(clone, url, taps)
    if left is not None:
        return ("%s is a leftover of tap %s, whose clone is %s, so boost reads "
                "nothing from it — run `boost update %s`, then delete the "
                "directory" % (paths.tilde(clone), left.name,
                               paths.tilde(left.path),
                               util.shell_arg(left.name)))
    return ("%s is a tap clone no configured tap lists, so boost reads "
            "nothing from it — re-add it with %s, or delete the directory"
            % (paths.tilde(clone), _retap(clone, url)))


def config_problem(cfg_err: str) -> str:
    """Doctor's sentence for a config.json :func:`config.check` refused.

    ``cfg_err`` is that answer. A corrupt file names each clone still on disk
    with the command that re-adds it; an unreadable one names the permission
    instead, because every config write refuses over it, `boost tap`
    included. One sentence for doctor and for every "no taps configured"
    surface: `update`, `taps`, `search` and `install` sent the user to
    `boost quickstart`, whose write moves the file aside and leaves a tap
    list holding only what it added, while doctor named the clones.
    """
    if isinstance(cfg_err, jsonstate.Unreadable):
        return ("%s — boost is running on defaults, so no taps or settings "
                "are read; %s. boost will not write config.json until it can "
                "read it" % (cfg_err, jsonstate.read_remedy(cfg_err,
                                                             paths.tilde)))
    clones = unlisted_clones()
    if clones:
        one = len(clones) == 1
        unread = "the %d tap clone%s on disk %s not listed" % (
            len(clones), "" if one else "s", "is" if one else "are")
        re_add = "re-add %s with %s" % ("it" if one else "them", ", ".join(
            starmap(readd_hint, clones)))
    else:
        unread, re_add = "no taps or settings are read", "re-add your taps"
    return ("%s — boost is running on defaults, so %s. Repair the file, or "
            "%s; the next write moves the bad file to config.json.corrupt"
            % (cfg_err, unread, re_add))


def empty_state_hint(fallback: str | None = None) -> str:
    """The hint for a command that found no tap configured.

    :func:`config_problem` while config.json cannot be used, since its taps
    are the ones not configured; otherwise ``fallback``, or
    :func:`config.setup_hint`. The file is checked first, so a healthy empty
    state runs no git.
    """
    cfg_err = config.check()
    if cfg_err is not None:
        return config_problem(cfg_err)
    return config.setup_hint() if fallback is None else fallback


def stale_caches(files: Collection[Path]) -> list[Path]:
    """The catalog caches among ``files`` that no configured tap owns.

    Owned by its stem, or — asked of the filesystem, not the spelling — by
    being the same file as a configured tap's :attr:`Tap.cache_file`: on APFS
    `cache/leonxlnx__x.json` is tap `Leonxlnx/x`'s catalog, and `boost clean`
    deleted it as stale. ``_shared`` skips a cache file that was never written.
    """
    taps = list_taps()
    stems = {t.safe_name for t in taps}
    caches = [t.cache_file for t in taps]
    return [f for f in files if f.stem not in stems and not _shared(f, caches)]


def broken_clone_line(name: str) -> str:
    """The one line doctor and heal print for a `Tap.is_broken_clone` tap.

    Shared so the two cannot prescribe different fixes. Not `boost untap`,
    which is what `update`'s own failure line used to suggest: the source is
    fine, only the local clone is damaged, and `update` re-clones it.
    """
    return ("tap %s is not a git repository (its .git is missing) — run "
            "`boost update %s` to re-clone it" % (name, util.shell_arg(name)))


def retap_hint(name: str, url: str = "") -> str:
    """What to run to re-tap `name` once it is no longer configured.

    The *name* is not a spec in general: a local tap is named after its
    directory's basename (`boost tap fix` does not parse), and a tap from any
    host other than GitHub is named `owner/repo`, which `parse_spec` resolves
    to GitHub — a different repository. So the recorded `url` (the lock's
    `tap_url`) is used when there is one. Without it — a lock entry written
    before the field existed — only an owner/repo-shaped name is offered as a
    command, and anything else gets words rather than a command that fails.
    """
    if url and not url.startswith(WHEEL_SCHEME):
        return "boost tap %s" % util.shell_arg(url)
    if url.startswith(WHEEL_SCHEME) or "/" not in name or " " in name:
        return "re-tap %s from its original source (its URL was not recorded)" % name
    return "boost tap %s" % util.shell_arg(name)


def _resolves(tap: str) -> bool:
    """Whether a lock row's ``tap`` still names a configured tap.

    :func:`get`, the lookup drift and health read the source
    through, so this says "no longer tapped" of exactly the rows `boost
    health` counts as ``source-missing`` for that reason.
    """
    try:
        get(tap)
    except BoostError:
        return False
    return True


def untapped_sources(rows: Iterable[tuple[str, str, dict]],
                     tapped: Callable[[str], bool] = _resolves
                     ) -> list[tuple[str, str, list[str]]]:
    """``(tap, tap_url, labels)`` for each tap that installed items came from
    and that is no longer tapped, sorted by tap.

    ``rows`` are ``(kind, name, entry)`` over the user lock (every kind, as
    `boost health`'s drift row walks them). Such an item keeps working, but
    nothing updates it: health counts it ``source-missing`` and says "needs
    attention (run boost doctor)", and doctor had no check for it, so it
    answered "healthy". A local import (``tap`` local or absent) has no tap
    to lose, and a quarantined row is quarantine's, as health reads it.
    Nor is boost's own tap counted: its rows record a ``builtin:`` URL no
    `boost tap` takes, and `boost health` stops at "no such tap" there
    rather than sending anyone to doctor.
    ``tap_url`` is the first one a row recorded, for
    :func:`retap_hint`; ``tapped`` is asked once per tap.
    """
    # Imported here: `builtin` imports this module.
    from . import builtin
    answers: dict[str, bool] = {}
    found: dict[str, tuple[str, list[str]]] = {}
    for kind, name, entry in rows:
        tap = str(entry.get("tap") or "")
        if (tap in ("", "local") or builtin.is_builtin(tap)
                or entry.get("quarantined")):
            continue
        if tap not in answers:
            answers[tap] = tapped(tap)
        if answers[tap]:
            continue
        url, labels = found.get(tap, ("", []))
        labels.append(name if kind == "skill" else "%s (%s)" % (name, kind))
        found[tap] = (url or str(entry.get("tap_url") or ""), labels)
    return [(tap, url, sorted(labels))
            for tap, (url, labels) in sorted(found.items())]


def untapped_line(tap: str, url: str, labels: list[str]) -> str:
    """`boost doctor`'s note for one :func:`untapped_sources` row.

    The remedy is drift's for the same state (:func:`retap_hint`),
    so the two commands name one fix.
    """
    n = len(labels)
    one = n == 1
    hint = retap_hint(tap, url)
    fix = ("`%s` restores %s source" % (hint, "its" if one else "their")
           if hint.startswith("boost tap ") else hint)
    return ("%d item%s installed from %s, which is no longer tapped — %s "
            "working but nothing updates %s; %s: %s"
            % (n, "" if one else "s", tap, "it keeps" if one else "they keep",
               "it" if one else "them", fix, ", ".join(labels)))


def untapped_home(name: str, entry: dict, kind: str, rel: str) -> str:
    """Where `boost home` sends installed ``name`` once its tap is untapped.

    The lock row recorded the tap's URL at install (``tap_url``, which
    :func:`url_for` already trusts after an untap), so the page or path is
    built from it exactly as a tapped one is: a web URL's page (``tree`` for
    a skill's directory, ``blob`` for a rule's or workflow's file), or the
    local tap directory joined with ``rel`` while it still exists. `home`
    printed the bare ``rel`` instead -- ``skills/solo`` -- with exit 0, a
    path relative to nothing. When nothing recorded leads anywhere, this
    raises in `boost log`'s words, with the re-tap that would.
    """
    tap = str(entry.get("tap") or "")
    url = str(entry.get("tap_url") or "")
    gone = "%s comes from tap %s, which is no longer tapped" % (name, tap)
    retap = retap_hint(tap, url)
    again = ("re-tap it with `%s`" % retap if retap.startswith("boost tap ")
             else retap)
    if not url or url.startswith(WHEEL_SCHEME):
        raise BoostError(gone + ("" if rel == "." else
                                 " (it was %s there)" % rel), hint=again)
    page = web_url(url)
    if page is not None:
        view = "tree" if kind == "skill" else "blob"
        return page if rel == "." else "%s/%s/HEAD/%s" % (page, view, rel)
    if is_url(url):
        raise BoostError(gone + ", and %s has no web page boost can name"
                         % url, hint=again)
    where = Path(url) if rel == "." else Path(url) / rel
    if where.exists():
        return str(where)
    raise BoostError(gone + ", and %s no longer exists" % paths.tilde(where),
                     hint="re-tap the registry from where it is now (`boost "
                          "tap <path>`), or see `boost info %s`" % name)

def add(spec: str, curated: bool = False, at: str | None = None) -> Tap:
    """Parse `spec`, shallow-clone it, and record the tap in config.

    ``at`` pins the clone to one commit. It exists for published vector shards:
    a shard is only importable while the tap sits at the commit it was built
    from (see ``core.shards``), so "tap this registry as the shard expects it"
    has to be one operation — tapping HEAD and then moving would re-scan the
    catalog for a tree the vectors do not describe.

    Raises BoostError if a tap with that name is already configured.
    """
    name, url = parse_spec(spec)
    if reserved_cache_name(name):
        raise _reserved(name)
    # Before the clone: the config write at the end would refuse anyway, and
    # leave the clone behind as a tap no config lists.
    config.refuse_unreadable()
    taps = list_taps()
    own = _inside_repos(url)
    if own is not None:
        raise _own_clone(own, taps)
    held = _Held(taps).find(name, url)
    if held is not None:
        if not same_source(held.url, url):
            raise _taken(held.name, url, held.url, asked=name)
        raise _already_configured(held.name, spec, at)
    twin = renamed_twin(url, taps, renames())
    if twin is not None:
        raise _already_configured(twin.name, spec, at, asked=name)
    # Validated here, before the clone, not only inside `checkout_commit`:
    # that check runs after `clone_shallow` below, so a malformed --at used to
    # cost one full clone (~1.6s) before reporting a typo.
    if at and not gitutil._is_sha(at):
        raise BoostError("%r is not a full commit SHA" % at,
                         hint="pin with the 40-character hash a manifest names")
    tap = Tap(name=name, url=url, curated=curated)
    paths.require_dirs()
    with _staged(tap.path, "retry `boost tap %s`"
                 % util.shell_arg(spec)) as staging:
        gitutil.clone_shallow(url, staging)
        if at:
            # A pin that cannot be honoured must not leave a tap silently on
            # HEAD: the caller asked for one tree and would get another, and
            # every shard keyed to the pin would then be refused for a commit
            # mismatch whose cause is three steps back.
            gitutil.checkout_commit(staging, at)
        problems, result = policy.tap_signing_verdict(staging)
        if problems:
            raise _signing_refused(name, problems, result=result, tapped=False)
    row = _row(name, url, curated, by_user=curated)
    if at:
        row["pin"] = at

    config.mutate(lambda cfg: _append_rows(cfg, [row]))
    start_refresh_clock()
    tap.pin = at or ""
    return tap


#: The phrase every provenance refusal carries, so `boost update` can tell a
#: refused tap (a security answer, worth a non-zero exit) from a dead one.
POLICY_REFUSAL = "failed provenance policy"


def _signing_hint(name: str, result: provenance.Result | None,
                  kept: str = "", tapped: bool = True) -> str:
    """What repairs a provenance refusal of tap ``name``.

    An unreadable policy.json refuses every tap; trusting a key or relaxing
    signing would not repair it, so say what would. Otherwise the repair
    follows the status ``result`` carries, because `boost trust add` answers
    only an unknown signer:

    * UNSIGNED — no signature for any key to verify. Ask for one, drop the
      tap, or accept unsigned taps; ``boost untap`` only while ``tapped``
      (a refused first tap recorded nothing to remove).
    * INVALID — the alarm this check exists for (a trusted key's signature
      that fails, or a malformed one), so no suggestion to switch it off:
      where the clone was left (``kept``) and who to tell.
    * UNTRUSTED, or anything else — trust the signer's key, or relax.
    """
    if policy.unreadable_violation("tap"):
        return ("repair policy.json first — `boost policy` names each "
                "unreadable value")
    status = result.status if result is not None else None
    if status == provenance.UNSIGNED:
        untap = ("remove it with `boost untap %s`, " % util.shell_arg(name)
                 if tapped else "")
        return ("this tap publishes no signature, so no key you trust can "
                "verify it — ask its publisher to sign it, %sor accept "
                "unsigned taps with `boost policy set require_signed_taps "
                "false`" % untap)
    if status == provenance.INVALID:
        where = ("the clone stays on %s" % kept[:7] if kept
                 else "nothing was kept")
        return ("this commit's signature fails to verify, so it may have "
                "been tampered with — %s; tell the tap's publisher" % where)
    return ("add its key with `boost trust add <name> <key>`, "
            "or relax `boost policy set require_signed_taps false`")


def _signing_refused(name: str, problems: list[str], kept: str = "", *,
                     result: provenance.Result | None = None,
                     tapped: bool = True) -> BoostError:
    """The error for a tap whose tree fails ``require_signed_taps``.

    ``kept`` is the commit the clone stays on when the refused tree was a
    move rather than a first clone — said, because "refused" alone leaves the
    reader to wonder whether the tap is now broken. ``result`` and ``tapped``
    choose the hint (:func:`_signing_hint`).
    """
    msg = "tap %s %s: %s" % (name, POLICY_REFUSAL, "; ".join(problems))
    if kept:
        msg += " — kept at %s" % kept[:7]
    return BoostError(msg, hint=_signing_hint(name, result, kept=kept,
                                              tapped=tapped))


def require_signed_clone(name: str, clone: Path) -> None:
    """Raise :func:`_signing_refused` when the working tree at ``clone``
    fails ``require_signed_taps``; a no-op when the policy is off.

    For a caller that downloads a tap afresh outside this module, so a fresh
    download is gated the way `boost tap` gates the first one.
    """
    problems, result = policy.tap_signing_verdict(clone)
    if problems:
        raise _signing_refused(name, problems, result=result)


def _signing_guard(tap: Tap):
    """A ``verify`` callback for :func:`gitutil.pull`/``checkout_commit``.

    Called with the fetched commit before the clone moves onto it, so a new
    upstream commit that drops the signature (or swaps the signer) is refused
    with the clone still on the tree that passed — `boost tap` checked the
    first tree only, and every update after it was taken on trust.
    """
    def verify(commit: str) -> None:
        problems, result = policy.tap_signing_verdict(tap.path,
                                                      commit=commit)
        if problems:
            raise _signing_refused(tap.name, problems,
                                   kept=gitutil.head_commit(tap.path),
                                   result=result)
    return verify


def _append_rows(cfg: dict, rows: list[dict]) -> bool:
    """Append tap ``rows`` to a fresh config; False when none was new.

    Runs inside :func:`config.mutate`. The duplicate check in :func:`add`
    happens before the clone, outside any lock, so two processes tapping
    one name both pass it — re-checking here keeps the second from adding
    the same tap twice.

    Only a row the reader uses holds a name (:func:`config.tap_row_issue`).
    A malformed row of the same name — ``"url": 123`` — is one boost already
    warned it skips, so the new row takes its place: counting it as taken
    printed "tapped" over a config that still listed no usable tap.
    """
    taps = cfg.setdefault("taps", [])
    have = {dir_key(t["name"]) for t in taps
            if config.tap_row_issue(t) is None}
    added = False
    for row in rows:
        key = dir_key(row["name"])
        if key in have:
            continue
        stale = [i for i, t in enumerate(taps)
                 if isinstance(t, dict) and isinstance(t.get("name"), str)
                 and dir_key(t["name"]) == key]
        if stale:
            taps[stale[0]] = row
            for i in reversed(stale[1:]):
                del taps[i]
        else:
            taps.append(row)
        have.add(key)
        added = True
    return added


#: In every message :func:`pin_missing` builds, so `cmd_update` can tell a tap
#: whose pin is gone upstream from a dead tap in a sweep's failures -- the
#: same substring contract as :data:`POLICY_REFUSAL`. `boost untap` is the
#: wrong advice for it: the repository is alive, only the commit is gone.
PIN_MISSING = "which is no longer on"


def pin_missing_remedy(name: str) -> str:
    """The two ways out of a pin whose commit upstream no longer has."""
    return ("`boost update --force %s` re-clones its default branch and drops "
            "the pin, or re-tap it with `--at <sha>` to pin a commit that "
            "exists there" % util.shell_arg(name))


def pin_missing(tap: Tap, pin: str, url: str = "") -> BoostError:
    """The error for a tap pinned at a commit its remote no longer serves.

    git says "not our ref <sha>", and the sweep then advised `boost untap`
    -- discarding a live tap -- while `boost doctor` sent the user back to
    the `boost update` that had just failed. `--force`, which works, was
    never named.
    """
    return BoostError(
        "tap %s is pinned at %s, %s %s (history rewritten upstream?)"
        % (tap.name, pin[:7], PIN_MISSING, url or tap.url),
        hint=pin_missing_remedy(tap.name), wrap=True)


def _already_configured(name: str, spec: str, at: str | None,
                        asked: str = "") -> BoostError:
    """The error for re-tapping a configured tap, with a hint that works.

    With ``at`` the user wants another commit, and `boost update` cannot give
    them one: it skips a pinned tap, and ``--force`` moves to branch HEAD and
    drops the pin. Only a fresh tap at that commit lands there. ``asked`` is
    the name requested when ``name`` holds it under the repository's other
    name (:func:`renamed_twin`).
    """
    what = (already_tapped(asked, name, renamed=True) if asked
            else "tap %s is already configured" % name)
    if at:
        return BoostError(
            what,
            hint="`boost untap %s`, then `boost tap %s --at %s` to move it "
                 "to that commit" % (util.shell_arg(name), util.shell_arg(spec),
                                     util.shell_arg(at)))
    return BoostError(what, hint="`boost update %s` to refresh it"
                      % util.shell_arg(name))


#: Marks a ★ the user asked for (`--curated`, the defaults), as opposed to one
#: copied from the catalogue's column. :func:`overstarred` never takes one back.
CURATED_BY_USER = "user"


def _row(name: str, url: str, curated: bool, by_user: bool) -> dict:
    row: dict = {"name": name, "url": url, "curated": curated,
                 "added_at": util.now_iso()}
    if curated and by_user:
        row["curated_by"] = CURATED_BY_USER
    return row


def overstarred() -> list[str]:
    """Taps starred in config that the bundled catalogue does not curate.

    Every catalogue row once shipped ``curated: true`` and `tap --catalog`
    stamped the whole batch, so a machine that tapped the catalogue holds
    ~460 starred rows where the catalogue now stars ~40. Only that direction
    is drift: an unstarred tap stays unstarred, because a plain `boost tap` is
    opt-in. A tap the catalogue does not list is the user's own and is never
    named, nor is a row whose star the user asked for (``curated_by``). A row
    written before that marker existed cannot say who starred it, so an
    explicit `--curated` on a catalogue repo from back then reads as drift.
    A tap held under a row's former name is that row: every renamed row is
    unstarred, and a miss read as "not catalogued", hiding the stale ★.
    """
    wanted = {name: bool(row.get("curated"))
              for name, row in config.registry_rows_by_name().items()}
    rows = config.get("taps", []) or []
    if not isinstance(rows, list):
        return []
    return [str(t["name"]) for t in rows
            if isinstance(t, dict) and t.get("curated")
            and t.get("curated_by") != CURATED_BY_USER
            and wanted.get(str(t.get("name"))) is False]


def unstar(names: list[str]) -> list[str]:
    """Clear the ★ on ``names`` in one config write; return those cleared.

    Config only. Each tap's cache still carries the old flag on every entry
    (stamped at scan time), so the caller rebuilds those caches.
    """
    todo = set(names)
    if not todo:
        return []
    done: list[str] = []

    def clear(cfg: dict) -> bool:
        for t in cfg.get("taps") or []:
            if (isinstance(t, dict) and t.get("name") in todo
                    and t.get("curated")):
                t["curated"] = False
                done.append(str(t["name"]))
        return bool(done)
    config.mutate(clear)
    return done


#: Default concurrency for :func:`add_many`. Tapping is network-latency bound,
#: not bandwidth or CPU bound: a clone of a catalog registry measures ~1.6 s
#: whether one runs or twelve do, so the wall time of `boost tap --catalog` was
#: 463 x 1.6 s ~= 13 minutes of mostly waiting. Measured on the real catalog,
#: 40 registries went from 58 s serial to 6.4 s at 12 workers with the per-repo
#: median unchanged (1.55 s -> 1.46 s), which is what says the concurrency is
#: not being paid for somewhere else.
DEFAULT_TAP_JOBS = 8

#: Politeness ceiling. Nothing in the measurements argues for more, and this is
#: someone else's server: past this the risk of being throttled outweighs a
#: wall-time gain that is already asymptotic.
MAX_TAP_JOBS = 16


def tap_jobs(requested: int | None = None) -> int:
    """How many clones to run at once, clamped to something defensible."""
    if requested is None:
        env = os.environ.get("BOOST_TAP_JOBS")
        requested = int(env) if env and env.isdigit() else DEFAULT_TAP_JOBS
    return max(1, min(int(requested), MAX_TAP_JOBS))


def _clear_path(path) -> None:
    """Remove whatever is at ``path``, as a tap failure rather than a crash.

    ``util.remove_path`` raises ``OSError`` like the calls it wraps, and the
    three places here that clear a path before cloning are all reached from
    code that handles ``BoostError`` and nothing else: :func:`update`'s
    per-tap loop records a ``BoostError`` as that tap's failure and carries
    on, and :func:`_clone_one` promises "Never raises" to a
    ``ThreadPoolExecutor``. An ``OSError`` out of either — an unwritable
    ``repos/`` is enough — turns one tap's problem into the whole sweep's,
    or into a crashed worker and a 70 from a pool of twelve clones.
    """
    try:
        util.remove_path(path)
    except OSError as exc:
        raise BoostError(
            "could not clear %s" % paths.tilde(Path(path)),
            hint="something is in the way and cannot be removed; delete it "
                 "by hand, then retry") from exc


def _aside(path: Path) -> Path:
    """Where :func:`_swap_in` parks the directory it replaces.

    It ends in :data:`RECLONE_SUFFIX` so that one a killed run leaves is no
    more offered `boost tap` than a staging dir is.
    """
    return path.with_name(path.name + ".old" + RECLONE_SUFFIX)


def _swap_in(staging: Path, path: Path, retry: str) -> None:
    """Move the finished clone ``staging`` to ``path``, replacing what is there.

    The old directory is renamed aside, not deleted, until the new one is in
    place: a rename that fails or is interrupted puts it back, so nothing
    between here and the last rename can cost it. ``retry`` is the hint.
    """
    aside = _aside(path)
    _clear_path(aside)
    try:
        # lexists: a dangling link is in the way too, and is moved as a link.
        if os.path.lexists(path):  # noqa: FURB141
            os.replace(path, aside)
        os.replace(staging, path)
    except BaseException as exc:
        if os.path.lexists(aside) and not os.path.lexists(path):  # noqa: FURB141
            with suppress(OSError):
                os.replace(aside, path)
        if isinstance(exc, OSError):
            raise BoostError("could not move the new clone into %s"
                             % paths.tilde(path), hint=retry) from exc
        raise
    gitutil.forget_sparse(path)
    # The tap landed; a leftover that will not delete is cleared by the next
    # swap and is no reason to call this one failed.
    with suppress(OSError):
        util.remove_path(aside)


@contextmanager
def _staged(path: Path, retry: str) -> Iterator[Path]:
    """The staging sibling to clone into for a tap at ``path``.

    Leaving the block swaps it in (:func:`_swap_in`); an exception discards it
    and leaves ``path`` as it was. A first tap used to clear ``path`` and then
    clone, so a remote that had gone cost an unlisted clone that was the only
    copy left of it. Raises ``BoostError`` for any filesystem failure.

    A run killed inside the swap leaves the old directory set aside and nothing
    at ``path``. It is put back first, so this run failing too cannot strand
    it under a name no command lists.
    """
    aside = _aside(path)
    if os.path.lexists(aside) and not os.path.lexists(path):  # noqa: FURB141
        with suppress(OSError):
            os.replace(aside, path)
    staging = path.with_name(path.name + RECLONE_SUFFIX)
    _clear_path(staging)
    try:
        yield staging
        _swap_in(staging, path, retry)
    except BaseException:
        # Best-effort: the caller's real error is the one worth reporting.
        with suppress(OSError):
            util.remove_path(staging)
        raise


def _reclone(tap: Tap, pin: str | None, *,
             patterns: tuple[str, ...] | None = None,
             prepare: Callable[[Path], None] | None = None) -> None:
    """Clone ``tap`` afresh (checked out at ``pin`` if given), replacing
    whatever is at ``tap.path`` **only once the new clone is complete**.

    The clone lands in a staging sibling first. Clearing the old path and
    then cloning into it lost a broken clone's tree whenever the re-clone
    failed — offline, an auth error, a remote moved or deleted — and that tree
    was still scannable and installable from; doctor and heal both point at
    `boost update <name>`, so their own remedy destroyed it. A failed clone or
    an unhonourable pin now leaves ``tap.path`` exactly as it was. (A pin that
    cannot be checked out still never lands as a tree on HEAD with a stale pin
    beside it: the staging copy is discarded with it.)

    ``patterns`` is the new clone's cone, `gitutil.SPARSE_PATTERNS` when not
    given: `boost compact --reclone` passes the old clone's own. ``prepare``
    is called with the staged clone, already verified, before it replaces
    anything: what it cannot fetch fails the re-clone like the clone itself.
    """
    staging = tap.path.with_name(tap.path.name + RECLONE_SUFFIX)
    _clear_path(staging)
    try:
        if patterns is None:
            gitutil.clone_shallow(tap.url, staging)
        else:
            gitutil.clone_shallow(tap.url, staging, patterns=patterns)
        if pin:
            try:
                gitutil.checkout_commit(staging, pin)
            except gitutil.CommitNotUpstream as err:
                raise pin_missing(tap, pin, err.url) from err
        # Checked on the staging tree, before it replaces anything: a
        # re-clone is a fresh download, so it gets the same provenance gate
        # `boost tap` applies — or a tap whose clone went missing would come
        # back from an upstream that dropped its signature.
        problems, result = policy.tap_signing_verdict(staging)
        if problems:
            raise _signing_refused(
                tap.name, problems,
                kept=gitutil.head_commit(tap.path) if tap.is_cloned else "",
                result=result)
        if prepare is not None:
            try:
                prepare(staging)
            except BoostError as err:
                # Names the clone it was given; the user knows the tap's.
                raise BoostError(
                    err.message.replace(staging.name, tap.path.name),
                    hint=err.hint and err.hint.replace(staging.name,
                                                       tap.path.name),
                    wrap=err.wrap) from err
    except BoostError:
        with suppress(OSError):
            util.remove_path(staging)
        raise
    # `is_cloned` is `path.is_dir()`, which a *dangling* symlink answers
    # False to, so a dangling link reaches here too and is cleared like any
    # other leftover before the finished clone moves into place.
    _clear_path(tap.path)
    try:
        os.replace(staging, tap.path)
    except OSError as exc:
        raise BoostError(
            "could not move the new clone into %s" % paths.tilde(tap.path),
            hint="retry `boost update %s`" % util.shell_arg(tap.name)) from exc
    gitutil.forget_sparse(tap.path)


def ensure_cloned(tap: Tap) -> bool:
    """Clone a registered tap that has no clone, **at its pin**. True if it
    cloned.

    The path every consumer of a tap's files takes when the clone is missing
    (`store.source_dir_for`, so `drift`, `info`, `install`). It used to be a
    bare `clone_shallow`, which landed on HEAD while config.json kept the pin:
    a read-only `boost drift` moved the tap, `update` then answered "pinned at
    <pin> (skipped)" for a clone that was not, and `heal` rescanned the catalog
    to match the wrong tree. Routed through :func:`_reclone`, the same staged,
    sparse, pinned clone `update` uses for a missing clone.
    """
    if tap.is_cloned:
        return False
    _reclone(tap, tap.pin or None)
    return True


def off_pin(tap: Tap, head: str | None = None) -> str | None:
    """The clone's HEAD when ``tap`` is pinned and its clone is not at the
    pin, else ``None``.

    ``None`` too when the answer is unknowable (no git, no clone, an
    unresolvable HEAD): an unread HEAD is not evidence of a move.
    ``head`` is the clone's HEAD from a caller that already read it (doctor
    shares one read with :func:`catalog.stale_commit`); ``None`` reads it.
    """
    if not tap.pin or not tap.is_cloned or not gitutil.has_git():
        return None
    if head is None:
        head = gitutil.head_commit(tap.path)
    return head if head and head.lower() != tap.pin.lower() else None


def already_pinned(spec: str, at: str) -> Tap | None:
    """The configured tap ``spec`` names when it already sits at ``at``.

    What makes `boost tap X --at SHA` safe to run twice: :func:`add` refuses a
    configured tap, and its hint (untap, re-tap) re-clones only to land on the
    same commit. Both halves must hold. The pin recorded in config, because an
    unpinned tap whose HEAD happens to be ``at`` has no pin and the next
    `boost update` would move it; and the clone's HEAD, because a clone moved
    off its pin is not there. Case-folded, as :func:`off_pin` compares. Asked
    of :func:`plan_specs`, so a spec the run would refuse, or another
    repository under the same name, is never already pinned. Nor is a name
    two config rows hold (a hand edit, two machines' configs merged): that
    is left to :func:`add` to refuse as already configured, where
    :func:`get` would call the full name the user gave ambiguous.
    """
    [row] = plan_specs([spec])
    if not row.get("skipped"):
        return None
    held = [t for t in list_taps() if t.name == row["tapped_as"]]
    if len(held) != 1:
        return None
    tap = held[0]
    want = at.lower()
    if tap.pin.lower() != want:
        return None
    return tap if gitutil.head_commit(tap.path).lower() == want else None


def _clone_one(spec: str, curated: bool, at: str | None) -> dict:
    """Clone one tap without touching config. Never raises.

    Config is deliberately left alone: `config.load()` -> mutate -> `save()` is
    read-modify-write on a single JSON file, so running it from N threads loses
    taps at random. :func:`add_many` writes once, on one thread, after every
    clone has finished.
    """
    try:
        name, url = parse_spec(spec)
    except BoostError as exc:
        return {"spec": spec, "name": spec, "ok": False, "error": exc.message}
    tap = Tap(name=name, url=url, curated=curated)
    try:
        # Staged, exactly as `add` does it: a clone that failed its pin or its
        # policy check is not a tap, and never reaches the tap's directory.
        with _staged(tap.path, "retry `boost tap %s`"
                     % util.shell_arg(spec)) as staging:
            gitutil.clone_shallow(url, staging)
            if at:
                gitutil.checkout_commit(staging, at)
            problems = policy.check_tap_signing(staging)
            if problems:
                raise BoostError("failed provenance policy: %s"
                                 % "; ".join(problems))
    except BoostError as exc:
        return {"spec": spec, "name": name, "ok": False, "error": exc.message}
    return {"spec": spec, "name": name, "url": url, "ok": True, "tap": tap}


def plan_specs(specs: list[str]) -> list[dict]:
    """How :func:`add_many` will treat each spec, in order, touching nothing.

    One dict per spec: ``todo`` True for one it will clone (with ``name`` and
    ``url``), else the result row it reports without cloning — ``skipped``
    for a registry already tapped or repeated in the batch, ``ok`` False with
    an ``error`` for one it refuses, plus ``held_by`` when a configured tap of
    another repository has its place. `boost tap --dry-run` reads the same
    plan, so its preview cannot list as "would tap" a registry the real run
    skips. A registry held under its other name (:func:`renamed_twin`) is
    skipped too, with ``renamed`` set.
    """
    taps = list_taps()
    existing = _Held(taps)
    moved = renames()
    batch: dict[str, tuple[str, str]] = {}
    results: list[dict] = []
    for spec in specs:
        try:
            name, url = parse_spec(spec)
        except BoostError as exc:
            results.append({"spec": spec, "name": spec, "ok": False,
                            "error": exc.message})
            continue
        if reserved_cache_name(name):
            results.append({"spec": spec, "name": name, "ok": False,
                            "error": _reserved(name).message})
            continue
        own = _inside_repos(url)
        if own is not None:
            results.append({"spec": spec, "name": name, "ok": False,
                            "error": _own_clone(own, taps).message})
            continue
        # A different repository under a taken name is a failure, not a skip:
        # "already tapped" with nothing tapped is the answer that hid it.
        key = dir_key(name)
        held = existing.find(name, url)
        if held is not None and not same_source(held.url, url):
            results.append({"spec": spec, "name": name, "ok": False,
                            "held_by": held.name,
                            "error": _taken(held.name, url, held.url,
                                            asked=name).message})
            continue
        twin = None if held is not None else renamed_twin(url, taps, moved)
        hit = held or twin
        if hit is not None:
            results.append({"spec": spec, "name": name, "ok": False,
                            "skipped": True, "error": "already tapped",
                            "tapped_as": hit.name,
                            **({"renamed": True} if twin else {})})
            continue
        # Two specs of this one run claiming a name is not "already used by":
        # nothing holds the name yet, and `boost untap` would not help.
        if key in batch and not same_source(batch[key][1], url):
            first, first_url = batch[key]
            results.append({
                "spec": spec, "name": name, "ok": False,
                "error": "two specs in this batch both name %s: %s and %s"
                         % (name, first_url, url)
                         if name_key(first) == name_key(name) else
                         "tap %s needs the same clone directory as %s (%s), "
                         "also in this batch" % (name, first, first_url)})
            continue
        if key in batch:
            results.append({"spec": spec, "name": name, "ok": False,
                            "skipped": True, "error": "already tapped"})
            continue
        # Guard against the same registry appearing twice in one selection:
        # two threads cloning into one directory is a corrupt clone, not a race
        # anyone would enjoy debugging.
        batch[key] = (name, url)
        results.append({"spec": spec, "name": name, "url": url, "todo": True})
    return results


def add_many(specs: list[str], curated: bool = False,
             pins: dict[str, str] | None = None, jobs: int | None = None,
             on_done=None,
             curated_names: Collection[str] = ()) -> list[dict]:
    """Clone many taps at once and register them in a single config write.

    Returns one result dict per spec, in the order given, each with ``ok`` and
    either ``tap`` or ``error``. One registry's failure never costs another its
    clone — a catalog tap of 463 repos that aborted on the first 404 would be
    worse than useless.

    `pins` maps a tap name to the commit to check out, for published vector
    shards (see ``core.shards``).

    `curated` stars every tap in the batch; `curated_names` stars only the
    named ones. A catalogue tap needs the second: one flag for the whole batch
    is how all 463 registries of `tap --catalog` came out curated, which made
    the ★ mark everything and so mean nothing.
    """
    if not specs:
        return []
    config.refuse_unreadable()      # before any clone, as in `add`
    paths.require_dirs()
    pins = pins or {}
    results: list[dict] = []
    todo: list[str] = []
    for row in plan_specs(specs):
        if row.pop("todo", False):
            todo.append(row["spec"])
        else:
            results.append(row)

    def work(spec: str) -> dict:
        name, _url = parse_spec(spec)
        return _clone_one(spec, curated or name in curated_names,
                          pins.get(name))

    with ThreadPoolExecutor(max_workers=tap_jobs(jobs)) as pool:
        for res in pool.map(work, todo):
            results.append(res)
            if on_done is not None:
                on_done(res)

    # One read-modify-write, after every clone: N threads doing this each would
    # lose taps, and 463 sequential rewrites of the same file is its own cost.
    fresh = [r for r in results if r.get("ok")]
    if fresh:
        new_rows = []
        for r in fresh:
            row = _row(r["name"], r["url"], r["tap"].curated,
                       by_user=curated)
            pin = pins.get(r["name"])
            if pin:
                row["pin"] = pin
                r["tap"].pin = pin
            new_rows.append(row)

        config.mutate(lambda cfg: _append_rows(cfg, new_rows))
        start_refresh_clock()
    # First occurrence, not last: a dict comprehension over `specs` keeps the
    # LAST index for a repeated spec, which pushed the duplicate — and so its
    # whole position — to the end and reordered everything in between.
    order: dict[str, int] = {}
    for i, spec in enumerate(specs):
        order.setdefault(spec, i)
    # Ties are the repeats themselves; report the clone before the "already
    # tapped" note about it.
    results.sort(key=lambda r: (order.get(r["spec"], len(order)),
                                bool(r.get("skipped"))))
    return results


#: How long a tap set may go unrefreshed before `boost search` mentions it.
#: Two weeks rather than days: registries move slowly, and a hint that fires
#: every other search is one users learn to read past.
STALE_TAPS_DAYS = 14


def mark_refreshed() -> None:
    """Stamp "the taps were refreshed just now"; never fails a refresh."""
    with suppress(OSError):
        paths.ensure_dirs()
        paths.tap_refresh_marker().write_text("", encoding="utf-8")


def start_refresh_clock() -> None:
    """Stamp the refresh marker at a first clone, if nothing has yet.

    `boost update` was the marker's only writer, so a machine that tapped
    (`tap --defaults`, `quickstart`) and never updated had no marker at all —
    and the stale-tap hint on `search`, the one line that says a catalogue
    has drifted (boost deliberately never refreshes in the background), could
    never fire for exactly those users. Two real installs, one with 458 taps,
    had no marker. A fresh clone *is* a refresh, so the first one starts the
    clock. An existing marker is left alone: adding one tap does not refresh
    the taps already here.
    """
    # ponytail: an install that predates this starts its clock at its next
    # tap rather than at its oldest clone; derive it from clone mtimes if
    # that gap ever matters.
    if not paths.tap_refresh_marker().exists():
        mark_refreshed()


def refresh_age_days() -> float | None:
    """Days since the last tap refresh, or None when nothing has recorded one.

    None is not zero and not infinity: on a machine that has never run
    `boost update` there is nothing to report, and inventing an age would make
    every fresh install nag about staleness on its first search.
    """
    marker = paths.tap_refresh_marker()
    try:
        age = time.time() - marker.stat().st_mtime
    except OSError:
        return None
    return max(0.0, age / 86400.0)


def last_refresh_at() -> str | None:
    """ISO8601 UTC timestamp of the last tap refresh, or None when never.

    Same marker :func:`refresh_age_days` reads, in the shape ``util.rel_time``
    expects. A caller reporting "last tap sync" wants this rather than a git
    log timestamp: a tap's newest commit is the *upstream's* clock and does
    not move when the local clone is refreshed, which is what made `boost
    health` claim a sync minutes old was "4w ago" — it was reading when
    someone else last pushed, not when `boost update` last ran here.
    """
    marker = paths.tap_refresh_marker()
    try:
        mtime = marker.stat().st_mtime
    except OSError:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))


def pin(name: str, commit: str) -> Tap:
    """Record `commit` as the tap's pin, so `update` leaves it alone."""
    tap = get(name)

    def put(cfg: dict) -> None:
        for row in cfg.get("taps", []) or []:
            if isinstance(row, dict) and row.get("name") == tap.name:
                row["pin"] = commit
    config.mutate(put)
    tap.pin = commit
    return tap


def unpin(name: str) -> Tap:
    """Drop a tap's pin so it tracks its default branch again."""
    tap = get(name)

    def drop(cfg: dict) -> None:
        for row in cfg.get("taps", []) or []:
            if isinstance(row, dict) and row.get("name") == tap.name:
                row.pop("pin", None)
    config.mutate(drop)
    tap.pin = ""
    return tap


def retarget(name: str, commit: str) -> Tap:
    """Move an existing tap's clone to `commit` and pin it there.

    The operation a published-vector refresh needs and no other entry point
    offers. :func:`add` refuses a registry that is already tapped — deliberately
    — so its ``at=`` pin only ever serves a first tap; :func:`update` moves a tap
    to its branch HEAD and ``--force`` moves it and drops the pin. None of the
    three can land on the commit a manifest names, and the chance that HEAD
    happens to be that commit falls with every push upstream, which is why a
    week-old install could see its vectors go stale with no way to act on it
    but re-embedding locally.

    Checkout first, pin second, and never the reverse: a pin recorded for a
    tree that was not checked out is a lie :func:`update` would then honour by
    skipping the tap forever.
    """
    tap = get(name)
    gitutil.checkout_commit(tap.path, commit, verify=_signing_guard(tap))
    return pin(name, commit)


def dependents(tap_name: str) -> list[tuple[str, str]]:
    """Installed items (kind, name) whose lock entry names `tap_name`.

    Skill, rule, workflow order, name-sorted within each — untapping the
    source of a live rule or workflow deserves the same warning as untapping
    the source of a skill.
    """
    return [(kind, n)
            for kind, section in lockfile.all_installed().items()
            for n, e in sorted(section.items())
            if e.get("tap") == tap_name]


def project_dependents(tap_name: str) -> list[str]:
    """Skills installed ``--local`` in the current repo whose row names `tap_name`.

    Name-sorted. :func:`dependents` reads the user lock only, so untapping the
    source of a project skill went through with no warning and left a row
    `drift` reads as source-missing. A project lock records skills only, and
    only this repo's is reachable: other checkouts are not known to boost.
    """
    pbase = scopes.resolve_base(scopes.SCOPE_PROJECT)
    if pbase is None:
        return []
    return [n for n, e in sorted(projectlock.installed(pbase).items())
            if e.get("tap") == tap_name]


def _shared(path: Path, others: list[Path]) -> bool:
    """True if `path` names the same file as one of `others`.

    Asked of the filesystem, not of the spelling: `repos/foo` and `repos/FOO`
    are one directory on APFS and two on ext4, and only the first must be kept.
    """
    for other in others:
        if other == path:
            return True
        try:
            if os.path.samefile(path, other):
                return True
        except OSError:
            continue
    return False


def remove(name: str) -> Tap:
    """Deregister a tap and delete its clone and cache file.

    Returns the removed Tap; raises BoostError if it does not exist.
    """
    tap = get(name)

    def drop(cfg: dict) -> None:
        rows = cfg.get("taps") or []
        # Drop only the row this is, and keep every other row as it was — a
        # malformed one included. `list_taps` reads a nameless or non-dict
        # row as no tap, so indexing `t["name"]` here crashed the one command
        # that could take the real tap out, and untap has no business
        # deleting data it does not own.
        if isinstance(rows, list):
            cfg["taps"] = [t for t in rows
                           if not (isinstance(t, dict)
                                   and t.get("name") == tap.name)]
    config.mutate(drop)
    # A config written before names were case-folded can hold `foo` and
    # `FOO`, which on a case-insensitive filesystem share one clone and one
    # cache. Deleting either would strip the tap that stays configured.
    others = list_taps()
    if not _shared(tap.path, [t.path for t in others]):
        _remove_clone(tap)
    if (tap.cache_file.exists()
            and not _shared(tap.cache_file, [t.cache_file for t in others])):
        _remove_cache(tap)
    return tap


def _remove_clone(tap: Tap) -> None:
    """Delete `tap`'s clone, warning rather than raising if it cannot."""
    try:
        util.remove_path(tap.path)
    except OSError as e:
        # Same reasoning as the cache file below, and the same order of
        # operations makes it worse: config has already been saved, so an
        # unhandled error here exits 70 with the tap deregistered and its clone
        # still on disk — `boost taps` no longer lists it, so nothing points at
        # the directory that is left.
        output.warn("could not remove the clone for %s (%s) — delete %s by "
                    "hand" % (tap.name, e.strerror or e,
                              paths.tilde(tap.path)),
                    stream=sys.stderr, wrap=True)


def _remove_cache(tap: Tap) -> None:
    """Delete `tap`'s catalog cache, warning rather than raising if it cannot."""
    if not tap.owns_cache_file:
        return      # boost's own index, not this tap's — see owns_cache_file
    try:
        tap.cache_file.unlink()
    except OSError as e:
        # A cache dir boost cannot write (doctor flags it) made untap exit
        # 70 here with the tap already deregistered. The file left behind
        # names no configured tap, which is what `boost clean` sweeps.
        output.warn("could not remove the catalog cache for %s (%s) — "
                    "make %s writable, then run `boost clean`"
                    % (tap.name, e.strerror or e,
                       paths.tilde(tap.cache_file.parent)),
                    stream=sys.stderr, wrap=True)


#: URL scheme marking a tap that ships inside the wheel rather than living on
#: a remote. :func:`update` refreshes such a tap by re-copying package data —
#: handing this to git is what made a revised built-in rule unreachable.
WHEEL_SCHEME = "builtin:"


def _update_needs_git(tap: Tap, force: bool) -> bool:
    """Whether :func:`update` runs git for `tap`: not for boost's own wheel
    tap, and not for a pinned clone it leaves alone."""
    if tap.url.startswith(WHEEL_SCHEME):
        return False
    cloned = tap.is_cloned and not tap.is_broken_clone
    return not (cloned and tap.pin and not force)


def _remote_host(tap: Tap, force: bool) -> str:
    """The remote :func:`update` asks about ``tap`` -- ``scheme://host``, or
    "" if it asks none.

    The transport is part of it: a firewall that drops port 22 says nothing
    about https to the same host, and ``git@github.com:o/r`` and
    ``https://github.com/o/r`` would otherwise share one first wave, where
    refused ssh taps fail at once and get the https ones skipped. A
    ``git@host:path`` remote is ``ssh://host``. "" for a tap it leaves alone
    (pinned, or boost's wheel tap) and for one whose remote is a local path
    or ``file://`` URL: none of those says anything about the network.
    """
    if not _update_needs_git(tap, force):
        return ""
    parts = _host_and_path(tap.url)
    if not parts or not parts[0]:
        return ""
    scheme = ("ssh" if tap.url.startswith("git@")
              else tap.url.split("://", 1)[0].lower())
    return "%s://%s" % (scheme, parts[0])


#: How :func:`update` reports a tap it never asked its remote about.
NOT_CHECKED = "not checked"


class Stopped(NamedTuple):
    """The taps :func:`update` gave up on, because their host looked down.

    ``hosts`` were given up on; ``cause`` is git's own words for the first
    host's first failure; ``failed`` are the taps whose failures decided it,
    each still in ``failures`` under its own message; ``skipped`` were never
    checked. ``answered`` is whether this run refreshed anything: a remote
    answered, or a tap that asks none -- a local path or ``file://`` remote,
    boost's own wheel tap -- was refreshed. False is a run whose every
    network tap sat on a host given up on and that did nothing else (a pin
    held still is nothing): it fails `boost update` and does not count as a
    refresh.
    """
    hosts: tuple[str, ...]
    cause: str
    failed: tuple[str, ...]
    skipped: tuple[str, ...]
    answered: bool

    def line(self) -> str:
        """The one line `boost update` prints in place of a failure per tap."""
        def taps(n: int) -> str:
            return "%d tap%s" % (n, "" if n == 1 else "s")
        return ("could not reach %s (%s) — %s failed, %s not checked; run "
                "`boost update` again once the network is back"
                % (", ".join(self.hosts), self.cause, taps(len(self.failed)),
                   taps(len(self.skipped))))


class _Reach:
    """When :func:`update` stops asking a host, and the switches it stops with.

    A tap whose update asks a remote (:func:`_remote_host`) is evidence about
    that host; any other tap is evidence of nothing and is never stopped. For
    each host the first ``min(jobs, taps there)`` taps to finish are its
    first wave. If every one of them failed to reach the remote
    (:func:`gitutil.network_cause`: no connection, no name lookup, a network
    subcommand out of time), the host is down: its switch is thrown, so a
    probe still running there is killed and every later tap there is
    reported :data:`NOT_CHECKED` without being tried. One tap in the wave
    with any answer -- success, or a refusal like a 404 -- and the host is
    reachable for the rest of the run, which goes exactly as before.

    **An answer counts the moment it is heard.** A network git under a
    host's switch that exits 0 -- a probe that answered, typically -- makes
    the host reachable then and there (:meth:`_heard`), not when that tap's
    whole update returns. A tap whose probe answered and whose fetch then
    took a minute used to be killed mid-fetch by a wave of its siblings
    stalling meanwhile, and the run said no remote answered. A tap with no
    clone is probed the same way before it is cloned
    (:func:`gitutil.probe_clone`), since a clone that is sent its refs and
    then waits on its pack hears nothing until it exits. A switch is only
    ever thrown for a host nothing has answered; the give-up and an answer
    take one lock, so whichever lands first decides.

    Per host, not per run: a refused connection fails in 0 ms where a
    healthy probe takes 0.4 s, so a dead self-hosted remote could fill the
    first completions on its own while github.com was still answering.

    A host given up on is reported (:meth:`stopped`) when some of its taps
    were never tried, or when the run refreshed nothing at all. One that
    failed all its taps and skipped none, while the run refreshed something
    -- a single tap on a dead domain beside live remotes or local taps, say
    -- reads exactly as it did before: each tap's own failure, today's exit
    code, today's refresh stamp.
    """

    def __init__(self, taps: list[Tap], jobs: int, force: bool):
        self._host = {t.name: _remote_host(t, force) for t in taps}
        sizes = Counter(h for h in self._host.values() if h)
        self._lock = threading.Lock()
        #: Finished taps each undecided host still needs; 0 once decided.
        self._left = {h: min(jobs, n) for h, n in sizes.items()}
        self._wave: dict[str, list[tuple[str, str]]] = {h: [] for h in sizes}
        # The taps that ask no remote share one switch nobody listens to:
        # Ctrl-C throws it, and a local fetch succeeding is no remote's answer.
        self._switch = {h: gitutil.KillSwitch(
            on_answer=functools.partial(self._heard, h)) for h in sizes}
        self._switch[""] = gitutil.KillSwitch()
        self.down: list[str] = []
        self.failed: set[str] = set()
        self.skipped: set[str] = set()
        #: Each down host's first failure, in git's words.
        self.cause: dict[str, str] = {}
        #: Whether any remote answered: a network git that succeeded, or a
        #: tap with a host that finished for any reason but the network.
        self.answered = False
        #: Whether a tap that asks no remote did work: a local path or
        #: ``file://`` remote pulled or cloned, the wheel tap re-copied, a
        #: pin put back. Not a pin held still, which did nothing at all.
        self.worked = False

    def _heard(self, host: str) -> None:
        """A network git for ``host`` succeeded: the host answered.

        Under the lock the give-up holds while it throws the host's switch.
        An answer first and the host is never given up, whatever its other
        taps do after. A give-up first and the answer changes nothing: the
        host's other taps are already killed and this tap's next git is
        refused, so it is "not checked" like them."""
        with self._lock:
            if host in self.down:
                return
            self.answered = True
            self._left[host] = 0

    def switch(self, name: str) -> gitutil.KillSwitch:
        """The switch tap ``name``'s git calls run under."""
        return self._switch[self._host[name]]

    def skip(self, name: str) -> str:
        """Record tap ``name`` as never checked; return its failure text."""
        with self._lock:
            self.skipped.add(name)
        return "%s: %s looked unreachable" % (NOT_CHECKED, self._host[name])

    def saw(self, name: str, cause: str, *, worked: bool = False) -> None:
        """Record a finished tap: ``cause`` is why its remote could not be
        reached, "" for any other outcome; ``worked`` is whether it
        succeeded having done something, which for a tap that asks no
        remote is all it can say."""
        host = self._host[name]
        with self._lock:
            if not host:
                self.worked = self.worked or worked
                return
            if not cause:
                self.answered = True
            if host in self.down:
                if cause:
                    self.failed.add(name)
                return
            left = self._left.get(host, 0)
            if not left:
                return
            if not cause:
                self._left[host] = 0
                return
            self._wave[host].append((name, cause))
            self._left[host] = left - 1
            if left > 1:
                return
            self.down.append(host)
            self.failed.update(n for n, _ in self._wave[host])
            self.cause[host] = self._wave[host][0][1]
            # Under the lock: a worker whose tap finishes next records it
            # here first, so its check of the switch before its next tap
            # cannot fall between "down" and "thrown". Throwing only signals.
            self._switch[host].throw()

    def throw_all(self) -> None:
        """Stop every tap: kill their network git, refuse any more."""
        for switch in self._switch.values():
            switch.throw()

    def stopped(self, order: list[str]) -> Stopped | None:
        """What was given up on and is worth one line, in ``order``; None if
        nothing was."""
        unseen = {self._host[n] for n in self.skipped}
        refreshed = self.answered or self.worked
        hosts = [h for h in self.down if h in unseen or not refreshed]
        if not hosts:
            return None
        return Stopped(
            tuple(hosts), self.cause[hosts[0]],
            tuple(n for n in order
                  if n in self.failed and self._host[n] in hosts),
            # A skipped tap's host is in ``unseen``, so always in ``hosts``.
            tuple(n for n in order if n in self.skipped),
            refreshed)


def update(name: str | None = None, force: bool = False,
           stopped: list[Stopped] | None = None) -> tuple[dict, dict]:
    """git-pull one tap (or all). Returns ``({name: summary}, {name: error})``.

    **A pinned, already-cloned tap is skipped** unless ``force``, which also
    clears the pin — an update that silently moved a pinned clone is what made
    `tap --at` a suggestion rather than a guarantee. **A pinned tap with no
    clone is not skipped**: there is no clone to hold still, so it is cloned
    and checked out at its pin (reusing the same checkout path `add(at=...)`
    uses), never left on HEAD with a pin that no longer describes it.

    **A named tap still raises.** ``boost update sometap`` is a request about
    that one tap, so its failure is the answer to the question asked.

    **Across all taps it does not.** Upstream repos get deleted, renamed and
    made private by people who have never heard of this machine, and one of them
    used to abort the whole loop: every tap after the dead one went unrefreshed,
    the ones already pulled never had their catalogs rebuilt, and the user saw a
    bare git error naming neither the tap nor the URL. With 80+ taps that is a
    near-certainty rather than an edge case. Collecting failures instead lets the
    other 79 refresh, and lets the caller name the broken one.

    This mirrors what the skill-update loop in ``cmd_update`` already does — warn
    per item and carry on. The tap loop was the one place that did not.

    Pulls run concurrently (mirroring :func:`add_many`'s clone pool) — a pull
    is latency, not CPU, so a plain sweep over dozens of already-current taps
    used to cost one network round trip per tap, serially.

    **A host whose first wave of taps all failed to reach it is not asked
    again** (:class:`_Reach` has the rule). On a stalled network each tap
    waited out its probe in turn — 185 taps in waves of eight, about two
    hours at 300 s — and then printed a failure apiece. Its remaining taps
    land in ``failures`` as :data:`NOT_CHECKED`, and a :class:`Stopped`
    saying what was given up on is appended to ``stopped`` when one is
    passed; a run that refreshed nothing -- no remote answered, and no tap
    that asks none did any work -- does not count as a refresh. A host that
    answered once, even only a probe whose fetch or clone is still running,
    is never given up on: a tap with no clone is probed before it is
    cloned, as a cloned one is before it is fetched.

    **Ctrl-C returns at once.** It lands in the main thread, which kills
    every network git still running in the pool and cancels the queue
    rather than waiting each probe out (measured: 301 s after the interrupt).
    """
    targets = [get(name)] if name else list_taps()
    if any(_update_needs_git(t, force) for t in targets):
        # Once, up front: per tap, a missing git became N copies of the same
        # failure and a summary advising `boost untap` for every healthy tap.
        gitutil.require_git()
    results: dict = {}
    failures: dict = {}

    def work(tap: Tap) -> tuple[str, bool, bool]:
        """Do the git work for one tap. Returns ``(summary, clear_pin,
        held)`` — ``clear_pin`` is true when ``force`` moved a previously
        pinned tap and its pin must be dropped. That drop is *reported* here
        but not *done* here: dropping a pin is a `config.json`
        read-modify-write, and doing it from a pool worker — once per tap —
        would race the same way concurrent `registry.add` calls do (see
        `add_many`'s own single-write comment). The caller collects every tap
        that needs one and clears them all in one write after the pool
        finishes. ``held`` is true for a pinned tap left exactly where it
        was: nothing ran, so it is no sign the run refreshed anything.
        """
        if tap.url.startswith(WHEEL_SCHEME):
            # boost's own tap arrives with the wheel, so there is no remote
            # to pull and the files are re-copied from package data. Git
            # was reached for anyway, against a directory with no .git —
            # `is_cloned` is false, so the *clone* branch handed
            # `builtin:boost` to git as a URL. It failed on every run, and
            # because every downstream loop skips a tap that is not in
            # `results`, a revised built-in rule could never reach a
            # machine that already had it. Imported here rather than at
            # module scope: `builtin` imports this module.
            from . import builtin
            builtin.ensure_tap()
            return "refreshed from the installed package", False, False
        elif not tap.is_cloned or tap.is_broken_clone:
            # A clone dir with no `.git` takes this branch too: `pull` can
            # only fail there ("not a git repository"), forever, and the
            # remedy is the same re-clone a missing dir gets.
            #
            # A missing clone has nothing to hold still, so a pin here is
            # a target to land on rather than a reason to skip — skipping
            # used to report "pinned … (skipped)" while leaving nothing on
            # disk at all. `force` means "stop holding this tap still", so
            # it clones at HEAD and drops the pin instead.
            #
            # `is_cloned` is `path.is_dir()`, which a *dangling* symlink
            # answers False to — so this branch is exactly where one lands,
            # and git refuses to clone onto an existing link ("could not
            # create work tree dir ... File exists"). Without the removal the
            # tap can never be recovered: doctor reports it not cloned and
            # points at `update`, and update fails the same way forever.
            pin = tap.pin if not force else None
            # The probe a pull starts with, before the clone: its answer is
            # the host's at once (see _Reach), where nothing in a clone is
            # until it exits 0, and a stalled host costs its 20 s, not 600.
            if _remote_host(tap, force):
                gitutil.probe_clone(tap.url)
            _reclone(tap, pin)
            if pin:
                return "cloned at %s" % pin[:7], False, False
            return "cloned", bool(tap.pin), False
        elif tap.pin and not force:
            # A pinned tap is held at one commit on purpose: prebuilt
            # vectors are keyed to it, and moving the clone would make
            # them stale while still present — the failure that looks
            # like nothing at all. Not an error, because "update
            # everything" over 400 taps should not fail because three are
            # pinned.
            #
            # Unless the clone is not *at* the pin (a hand checkout, or a
            # clone some older path made at HEAD): "skipped" would then name
            # a commit the tree does not sit on, forever. Put it back — the
            # remedy doctor prints for exactly this — and report it as a
            # move, so the caller rescans the catalog and resyncs vectors.
            head = off_pin(tap)
            if head:
                try:
                    gitutil.checkout_commit(tap.path, tap.pin,
                                            verify=_signing_guard(tap))
                except gitutil.CommitNotUpstream as err:
                    raise pin_missing(tap, tap.pin, err.url) from err
                return ("%s → %s (back on its pin)"
                        % (head[:7], tap.pin[:7]), False, False)
            return "pinned at %s (skipped)" % tap.pin[:7], False, True
        return (gitutil.pull(tap.path, verify=_signing_guard(tap)),
                bool(tap.pin), False)

    to_clear: list[str] = []

    def finalize(tap_name: str, summary: str, clear_pin: bool) -> str:
        if not clear_pin:
            return summary
        # `--force` is a decision to stop holding this tap still, so the pin
        # goes with the move — reported here rather than silently, so a
        # config that went from 20 pins to 0 says so once per tap instead of
        # leaving the reader to notice later. The drop itself is batched
        # below, not applied here.
        to_clear.append(tap_name)
        return summary + " (pin cleared)"

    stop: Stopped | None = None
    if name:
        # A single named target: nothing to parallelize, and its failure is
        # the direct answer to the question asked, not a collected one.
        tap = targets[0]
        summary, clear_pin, _ = work(tap)
        results[tap.name] = finalize(tap.name, summary, clear_pin)
    else:
        jobs = tap_jobs(None)
        reach = _Reach(targets, jobs, force)

        def run(tap: Tap) -> tuple[str, str | None, bool, str | None]:
            switch = reach.switch(tap.name)
            if switch.thrown:
                return tap.name, None, False, reach.skip(tap.name)
            try:
                with switch.bound():
                    summary, clear_pin, held = work(tap)
            except gitutil.Cancelled:
                return tap.name, None, False, reach.skip(tap.name)
            except BoostError as err:
                reach.saw(tap.name, gitutil.network_cause(err))
                # The caller prefixes the tap name, which is the part git
                # never says; git's own first line already carries the URL
                # or path. See gitutil._git_error for why that line is now
                # the one we show.
                return tap.name, None, False, err.message
            reach.saw(tap.name, "", worked=not held)
            return tap.name, summary, clear_pin, None

        # pool.map yields in call order regardless of completion order (same
        # guarantee `add_many` already relies on), so `results`/`failures`
        # come out in `targets` order exactly as the old serial loop did.
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            try:
                for tname, psummary, clear_pin, err in pool.map(run, targets):
                    if psummary is None:
                        failures[tname] = err or "unknown error"
                    else:
                        results[tname] = finalize(tname, psummary, clear_pin)
            except BaseException:
                # Ctrl-C. Leaving the `with` waits for every worker, so kill
                # the git they are waiting on; the queue then drains at once,
                # each tap finding its switch thrown.
                reach.throw_all()
                raise
        stop = reach.stopped([t.name for t in targets])
        if stop is not None and stopped is not None:
            stopped.append(stop)

    if to_clear:
        # One read-modify-write for every pin `force` dropped this sweep —
        # the same single-write discipline `add_many` uses for newly tapped
        # registries, and for the same reason: N threads each doing their own
        # `config.load()`/`save()` would lose each other's drops at random.
        wanted = set(to_clear)

        def drop_pins(cfg: dict) -> None:
            for row in cfg.get("taps", []) or []:
                if isinstance(row, dict) and row.get("name") in wanted:
                    row.pop("pin", None)
        config.mutate(drop_pins)

    if results and (stop is None or stop.answered):
        # Stamped on any successful sweep, including one where every tap was
        # already current: "refreshed" is about having asked, not about having
        # found something. A sweep that reached no remote and refreshed
        # nothing else did not ask.
        mark_refreshed()
    return results, failures
