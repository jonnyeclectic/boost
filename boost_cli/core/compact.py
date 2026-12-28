# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""What `boost compact` will free, worked out before anything is freed.

`compact` has two modes and they remove different things, which is the whole
reason this module exists rather than one `rglob` in the command layer:

* the default narrows in place — `git sparse-checkout reapply`, which walks the
  **index**. A path git has never heard of is not in the index, so `reapply`
  leaves it exactly where it is. Counting the working tree therefore promised
  bytes the run could not free: a 1 MiB untracked `scripts/junk.bin` made
  `compact --dry-run` print "would free 1.0MB" and the live run print
  "every tap is already compact", with the file still on disk.
* `--reclone` swaps in a fresh blobless clone, so it removes the untracked
  freight *and* the old clone's whole `.git` — in exchange for a `.git` whose
  size only the remote decides. So it frees strictly more than the default and
  its net figure is unknowable; see :class:`Plan`.

It lives in `core/` because deciding what a run removes is behavior, and the
mutation gate only sees `core/`. It is a module of its own rather than part of
`gitutil` because the question is not a git question: it mixes the cone (which
`gitutil` owns, derived in turn from catalog's constants — `gitutil` cannot
import `catalog`, catalog imports gitutil) with the lock file's `source_dir`
entries, which `gitutil` has no business knowing about. Nothing imports this
module, so it is free to sit above both.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import gitutil, lockfile, projectlock, scopes, store, util


@dataclass(frozen=True)
class Plan:
    """What one `compact` run will do to one tap clone.

    ``net`` is ``None`` for a reclone on purpose. The bytes removed are known
    (``freight`` + ``git_bytes``); the bytes that come back are whatever the
    remote sends for a fresh `--filter=blob:none --sparse` clone, which boost
    cannot know without making the clone it is only previewing. A dry run may
    not be more confident than the real run can be, so `--reclone` predicts the
    *action* and names its two measured components instead of inventing a total.
    """

    freight: int      #: working-tree bytes this run removes
    git_bytes: int    #: `.git` bytes this run removes (0 unless reclone)
    reclone: bool

    @property
    def net(self) -> int | None:
        """Bytes the clone will shrink by, or None when that is unknowable."""
        return None if self.reclone else self.freight

    @property
    def removes(self) -> int:
        """Bytes this run deletes, not counting what a reclone downloads."""
        return self.freight + self.git_bytes


def in_cone(rel: str | PurePosixPath, ignorecase: bool = False,
            patterns=None) -> bool:
    """True when the sparse cone keeps `rel` (a path relative to the clone).

    Derived from `gitutil.SPARSE_PATTERNS` rather than restating `*.md` here,
    for the same reason those patterns are derived from catalog's constants
    (`tests/unit/test_gitutil_sparse.py`): three literal lists of the same set
    drift, and the one that drifts silently is the one in a preview.

    A `--no-cone` pattern is gitignore syntax, so it is tested against every
    component of the path, not only the leaf. git matches a file and then each
    directory above it, and keeps the file if any of them matches. An
    unanchored `*.md` or `.clinerules` names a directory as readily as a file,
    and everything under a matched directory stays: a tracked
    `.clinerules/state/x.json` or `docs.md/run.py` survives `reapply`. Matching
    the leaf alone promised those bytes, and the live run freed none of them.
    The anchored `/.boost/*` is the exception. It matches only below a root
    `.boost` directory, so a root *file* called `.boost` is not kept.

    ``ignorecase`` is the clone's `core.ignorecase` (:func:`folds_case`), which
    git's own sparse matching follows: on macOS `*.md` keeps a `README.MD`, on
    Linux it drops it. The patterns are lowercase literals, so folding the path
    alone is enough.

    ``patterns`` is the cone being applied, all of `gitutil.SPARSE_PATTERNS`
    by default; the default run narrows an existing clone to its own
    `gitutil.cone_patterns`, and the preview must judge by the same list.
    """
    parts = PurePosixPath(str(rel).lower() if ignorecase else rel).parts
    for pattern in (gitutil.SPARSE_PATTERNS if patterns is None
                    else patterns):
        if pattern.startswith("/") and pattern.endswith("/*"):
            if len(parts) > 1 and parts[0] == pattern[1:-2]:
                return True
        elif pattern.startswith("*"):
            if any(part.endswith(pattern[1:]) for part in parts):
                return True
        elif pattern in parts:
            return True
    return False


def folds_case(repo: Path) -> bool:
    """True when git matches paths in `repo` case-insensitively.

    git records `core.ignorecase = true` at clone time on a case-insensitive
    filesystem, and unset means false. Read with ``check=False`` so a clone git
    cannot open answers "no" here and fails in :func:`tracked_files` instead.
    """
    proc = gitutil.run(["-C", str(repo), "config", "--bool", "core.ignorecase"],
                       check=False)
    return proc.stdout.strip() == "true"


def tracked_files(repo: Path) -> set[str]:
    """Every path in `repo`'s index, as posix strings relative to the clone.

    Raises `BoostError` when git cannot read the directory — the same failure
    the real run takes one step later, so the preview reports it rather than
    answering "nothing to free" for a clone it never managed to read.
    """
    out = gitutil.run(["-C", str(repo), "ls-files", "-z"]).stdout
    return {p for p in out.split("\0") if p}


def keep_dirs(start=None) -> dict[str, list[str]]:
    """``{tap: [source_dir, ...]}`` that every lock in view still needs.

    `compact` keeps these when it narrows, so routine hashing
    (`outdated`, `drift`, `doctor`) stays offline once the freight is gone.
    Reading only the user lock missed a project-scope install: compact
    narrowed its `scripts/` away, the next `drift` put them back through
    `store.source_dir_for`, and every compact "freed" the same bytes again.
    The project is the one the cwd (or ``start``) resolves to, as `boost list`
    finds it — boost records no list of every project on the machine.
    """
    keep: dict[str, list[str]] = {}

    def add(entry: object) -> None:
        if not isinstance(entry, dict):
            return
        rel = entry.get("source_dir")
        if not rel or not isinstance(rel, str):
            return
        dirs = keep.setdefault(str(entry.get("tap", "")), [])
        if rel not in dirs:
            dirs.append(rel)

    for section in lockfile.all_installed().values():
        for entry in section.values():
            add(entry)
    base = scopes.resolve_base(scopes.SCOPE_PROJECT, start=start)
    if base is not None:
        for entry in projectlock.installed(base).values():
            add(entry)
    return keep


def link_targets(repo: Path, keep_dirs: list[str]) -> list[str]:
    """What the skills in ``keep_dirs`` link to elsewhere in ``repo``.

    Part of what an install copies and every later hash reads, so kept like
    the skill's own files: compact dropped a ``../../shared/helper.py``, the
    next `drift` put it back, and each compact freed it again. Read from the
    tree, so ask before the tree is narrowed.
    """
    found: dict[str, None] = {}
    for rel in keep_dirs:
        found.update(dict.fromkeys(
            store.link_closure(repo, Path(repo) / rel.strip("/"))))
    return list(found)


def restore(repo: Path, keep_dirs: list[str], links: list[str],
            fetch: bool = False) -> None:
    """Put back what `compact` keeps once ``repo`` holds only the cone:
    ``keep_dirs``, ``links`` (:func:`link_targets` of the tree before it was
    narrowed), and whatever those turn out to link to in a re-cloned tree.
    Costs no git call when `gitutil.narrow` was given both.

    ``fetch``, for a re-clone, also gets what the links lead to and is not
    here, as an install does: a chain only the new tree has."""
    gitutil.widen(repo, keep_dirs, links)
    done = set(links)
    while new := [t for t in link_targets(repo, keep_dirs) if t not in done]:
        gitutil.materialize_paths(repo, new)
        done.update(new)
    if fetch:
        for rel in keep_dirs:
            store.materialize_link_targets(repo, Path(repo) / rel.strip("/"))


def _kept_prefixes(keep_dirs: list[str]) -> tuple[str, ...]:
    """`source_dir` entries as directory prefixes, e.g. `skills/demo/`.

    A skill at the repo root (``"."``) keeps the whole tree, which ``compact``
    re-materializes as ``/*``, so its prefix is the empty string: ``./``
    matched no path and the preview promised to free every byte it keeps.
    """
    return tuple("" if d.strip("/") in ("", ".") else "%s/" % d.strip("/")
                 for d in keep_dirs)


def _as_git_matches(path: str, fold: bool) -> str:
    """``path`` as the run's patterns compare it: in one Unicode form, since
    the run hands git both, and in one ASCII case when the clone folds case
    (``fold``), which is all of the alphabet git folds."""
    path = unicodedata.normalize("NFC", path)
    if not fold:
        return path
    return "".join(c.lower() if c.isascii() else c for c in path)


def _off_cone_files(repo: Path, keep_dirs: list[str], patterns=None):
    """Yield (rel, size) for each on-disk file the cone does not keep.

    `source_dir` keeps an installed skill's own assets on disk, and what it
    links to elsewhere in the clone (:func:`link_targets`) — `compact` puts
    both back after narrowing — so they are never freight, in either mode.
    `.git` is walked by neither: the default never touches it, and
    `--reclone` accounts for it whole through `util.dir_size`.

    ``patterns`` is the cone the run applies (:func:`in_cone`).
    """
    links = link_targets(repo, keep_dirs)
    dirs = _kept_prefixes([*keep_dirs, *links])

    def kept(path: str, fold: bool) -> bool:
        if in_cone(path, fold, patterns):
            return True
        path = _as_git_matches(path, fold)
        # A link leads to a file as readily as to a directory.
        return path in files[fold] or path.startswith(prefixes[fold])

    # By whether case folds. A link names its target as its author typed it,
    # which on a clone that folds case need not be how the disk spells it.
    files = {f: {_as_git_matches(p, f) for p in links} for f in (False, True)}
    prefixes = {f: tuple(_as_git_matches(d, f) for d in dirs)
                for f in (False, True)}
    fold: bool | None = None
    for f in Path(repo).rglob("*"):
        if not f.is_file() or f.is_symlink():
            continue
        # Relative to the tap, never absolute: every clone lives *under*
        # ~/.boost, so testing the absolute parts for ".boost" excluded every
        # file in every tap and reported that nothing could be freed.
        rel = f.relative_to(repo)
        if ".git" in rel.parts:
            continue
        posix = rel.as_posix()
        if kept(posix, False):
            continue
        # Folding case only ever keeps more, so git is asked how this clone
        # folds once a file turns on the answer, and most clones have none.
        if fold is None:
            fold = folds_case(repo)
        if fold and kept(posix, True):
            continue
        yield posix, f.stat().st_size


def freight_bytes(repo: Path, keep_dirs: list[str]) -> int:
    """Bytes `git sparse-checkout reapply` will drop from `repo`.

    The index is the filter: `reapply` removes a path only if it is tracked.
    An untracked file outside the cone survives and must not be promised — the
    defect this function was rewritten to fix.

    git also declines to remove a tracked path with local modifications. In a
    clone boost owns, `gitutil.narrow` puts such a file back to the commit
    first, so it is freed and counted. Anywhere else narrow leaves it, so it
    is not promised: the dry run promised it, and the real run freed nothing.

    The cone is the one `gitutil.narrow` sets on this clone,
    `gitutil.cone_patterns`: a clone older than a pattern is not given it, so
    a file only that pattern would keep is freight here, as it is in the run.
    """
    # First, whatever the walk finds: it is what reports a clone git cannot
    # read. The other two questions wait for a file they could be about.
    tracked = tracked_files(repo)
    off_cone = list(_off_cone_files(repo, keep_dirs,
                                    gitutil.cone_patterns(repo)))
    if not off_cone:
        return 0
    if not gitutil.owned_clone(repo):
        tracked -= modified_files(repo)
    return sum(size for rel, size in off_cone if rel in tracked)


def modified_files(repo: Path) -> set[str]:
    """Tracked paths whose working-tree copy differs from the index."""
    out = gitutil.run(["-C", str(repo), "ls-files", "-m", "-z"]).stdout
    return {p for p in out.split("\0") if p}


def worktree_freight_bytes(repo: Path, keep_dirs: list[str]) -> int:
    """Bytes a `--reclone` removes from the working tree — tracked or not.

    `--reclone` replaces the whole clone with a fresh one, so whether git
    knows about a file has no bearing on whether it survives. This is the count
    the default path used to use, and it was right only for this mode. What
    comes back is the old clone's own cone, `gitutil.cone_patterns`, which
    the re-clone is given: a clone older than a pattern does not gain it.
    """
    return sum(size for _rel, size in _off_cone_files(
        repo, keep_dirs, gitutil.cone_patterns(repo)))


def plan(repo: Path, keep_dirs: list[str], reclone: bool = False) -> Plan:
    """What `compact` will do to one clone, without doing any of it."""
    if reclone:
        return Plan(freight=worktree_freight_bytes(repo, keep_dirs),
                    git_bytes=util.dir_size(Path(repo) / ".git"),
                    reclone=True)
    return Plan(freight=freight_bytes(repo, keep_dirs), git_bytes=0,
                reclone=False)
