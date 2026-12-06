# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Optional dense vector backend for RAG Phase 2 (the ``[rag]`` extra).

Embeds every chunk (via :mod:`embed`) into a ``sqlite-vec`` virtual table and
answers queries by cosine KNN. It needs *both* the ``[rag]`` extra (``sqlite-vec``)
*and* an embeddings provider; when either is missing, or the persisted vectors
were built with a different provider/model, :func:`ready` is ``False`` and
callers fall back to the always-on BM25 engine in :mod:`rag`.

The vector store lives beside the BM25 index at ``~/.boost/cache/rag_vectors.sqlite``
and is refreshed per-tap on the git commit each tap was built from — embeddings
are the expensive step, so an unchanged tap is never re-embedded.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import suppress
from pathlib import Path

from ..errors import BoostError
from . import catalog, embed, paths, util
from .rag import Hit, chunk, entry_key, read_body

# 3 -- `chunks.digest` carries each row's entry content digest, which is what
#      lets reuse be decided per ENTRY rather than per tap. Bumping this is the
#      migration: a v2 store has no such column, `_ensure_schema` cannot add one
#      to an existing table (CREATE TABLE IF NOT EXISTS), and `build` already
#      wipes on a version change. That costs one full re-embed, once — the same
#      price v2 charged when it landed, and the last one this mechanism needs.
INDEX_VERSION = 3
_BATCH = 128            # texts per embedding request

#: Rows between commits while storing vectors. Small enough that an interrupted
#: build keeps almost everything it embedded, large enough that the commits are
#: not the cost — on a 750k-chunk store this is ~150 commits.
_COMMIT_EVERY = 5000
_POOL = 8              # chunk over-fetch factor for KNN before per-entry reduce

#: Ids per `DELETE ... IN (...)`. Under SQLite's oldest still-shipping limit
#: (999 bound parameters) rather than the current one, because the only caller
#: that gets near it is a migration, where raising is the worst outcome.
_DELETE_BATCH = 500


def _load():
    """The sqlite_vec module, or None when the [rag] extra isn't installed."""
    try:
        import sqlite_vec  # type: ignore
    except ImportError:
        return None
    return sqlite_vec


def have_backend() -> bool:
    """True when the ``sqlite-vec`` backend (the ``[rag]`` extra) imports."""
    return _load() is not None


def db_path() -> Path:
    """Path of the vector store: ``rag_vectors.sqlite`` in the cache dir."""
    return paths.cache_dir() / "rag_vectors.sqlite"


def _connect() -> sqlite3.Connection | None:
    """Open the vector DB with the sqlite-vec extension loaded, or None."""
    mod = _load()
    if mod is None:
        return None
    paths.ensure_dirs()
    p = db_path()
    # Sized before the connect, because `sqlite3.connect` creates the file. A
    # Python whose sqlite3 cannot load extensions used to leave a 0-byte store
    # behind on every `reindex --dense`, which doctor then read as a broken
    # build. Only an empty file is removed: it holds nothing to lose.
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    con = sqlite3.connect(str(p))
    try:
        con.enable_load_extension(True)
        mod.load(con)
        con.enable_load_extension(False)
    except (AttributeError, sqlite3.OperationalError):
        # Closed before the unlink: Windows refuses to delete an open file.
        con.close()
        if size == 0:
            with suppress(OSError):
                p.unlink()
        return None
    return con


def extension_error() -> str | None:
    """Why this Python's sqlite3 cannot load sqlite-vec, or None.

    The ``[rag]`` extra can be fully installed and still unusable: a Python
    built without loadable SQLite extensions (some pyenv and system builds)
    imports ``sqlite_vec`` fine and then cannot load it. Every remedy that says
    "install the extra" is a no-op for that user, so this is its own rung.

    Probed on an in-memory database, never the store, so it writes nothing.
    None when there is no backend to probe — that is the ``no-backend`` rung.
    """
    mod = _load()
    if mod is None:
        return None
    load = getattr(mod, "load", None)
    if not callable(load):
        return None
    con = sqlite3.connect(":memory:")
    try:
        try:
            enable = con.enable_load_extension
        except AttributeError:
            return "this Python's sqlite3 was built without extension loading"
        try:
            enable(True)
            load(con)
        except sqlite3.OperationalError as exc:
            return str(exc) or type(exc).__name__
        return None
    finally:
        con.close()


def unreadable() -> bool:
    """True when a store file exists, is non-empty, and SQLite rejects it.

    A truncated download, a disk error or a stray file at this path reads as
    "file is not a database" on the first query. That used to escape as exit
    70 from `boost search` and from the `reindex --dense --force` meant to
    repair it, while doctor called the store "not configured".
    """
    p = db_path()
    try:
        if p.stat().st_size == 0:
            return False
    except OSError:
        return False
    try:
        con = sqlite3.connect(str(p))
    except sqlite3.Error:
        return True
    try:
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.OperationalError:
        # "database is locked" is an OperationalError too: a store another
        # boost is writing (a long VACUUM holds the lock for minutes) is busy,
        # not corrupt, and calling it corrupt would send the user to the
        # `--force` that deletes it.
        return False
    except sqlite3.DatabaseError:
        return True                 # "file is not a database", "malformed"
    finally:
        con.close()
    return False


def _remove_store() -> None:
    """Delete the store file and any journal SQLite left beside it."""
    p = db_path()
    for suffix in ("", "-journal", "-wal", "-shm"):
        with suppress(FileNotFoundError):
            Path(str(p) + suffix).unlink()


# How many binary candidates the exact rescore re-ranks. `vec0` has no ANN
# index — a `MATCH` is a full scan — so this is the only knob that decides how
# much of the store a query touches.
#
# Measured on a real 750,416-chunk / 1024-d store: 2048 gives recall@60 of
# 1.000 against a full float32 scan, for 0.35 s of rescore. 4096 costs 0.57 s
# and returns the same 60 rows, so the extra candidates are pure overhead.
RESCORE_POOL = 2048

#: The largest ``LIMIT`` a vec0 KNN query accepts: past it sqlite-vec raises
#: "k value in knn query too large, provided N and the limit is 4096"
#: (``SQLITE_VEC_VEC0_K_MAX``). Every ``MATCH`` below is clamped to it.
#: ``retrieve`` over-fetches :data:`_POOL` chunks per hit, so unclamped, any
#: ``k`` over 512 raised, ``retrieve`` answered ``None``, and hybrid search
#: quietly became BM25 alone for ``boost search --limit 129`` and for a
#: ``--category`` search widening its pool past 512.
VEC0_K_MAX = 4096

#: How many result entries may share one byte-identical embedding.
#:
#: Registries paste boilerplate. On a real 657,587-chunk store the largest
#: cluster of byte-identical vectors is **1,464 copies spanning 1,464 distinct
#: skills across 2 taps** — one Composio/Rube tool-calling paragraph, vendored
#: into every skill in two registries. Identical vectors score an identical
#: distance, so `retrieve`'s tie-break (the displayed name) decided the page:
#: a query landing near that paragraph returned the alphabetically-first 60 of
#: the 1,464, measured **60 of 60 slots**, and every one of them matched on
#: text its skill did not write.
#:
#: `rag.dedupe_by_content` cannot reach this. It keys on the *entry* body
#: digest, and these are 1,464 genuinely different entries — correctly kept
#: apart. The repetition is one chunk *inside* each of them, which is a
#: different axis and the one `near-duplicate-items-eat-the-result-slots`
#: leaves open.
#:
#: Not 1, because two skills can legitimately share a paragraph that really is
#: the best answer; a handful shows that without letting it own the page.
MAX_PER_VECTOR = 3


def _quantizable(dim: int) -> bool:
    """Whether ``dim`` can be binary-quantized at all.

    `bit[N]` packs eight dimensions per byte, so sqlite-vec rejects any N that
    is not a multiple of 8. Every real embedding width is (384, 768, 1024,
    1536); the toy 3-d vectors in the unit suite are not, which is what keeps
    the float32 path exercised rather than dead.
    """
    return bool(dim) and dim % 8 == 0


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE name = ? LIMIT 1",
                           (name,)).fetchone() is not None
    except sqlite3.DatabaseError:
        return False


def _has_column(con: sqlite3.Connection, table: str, col: str) -> bool:
    """Whether ``table`` carries ``col``. Missing table reads as missing column."""
    try:
        # The table name is a literal from this module, never caller data.
        rows = con.execute("PRAGMA table_info(%s)" % table).fetchall()
    except sqlite3.DatabaseError:
        return False
    return any(r[1] == col for r in rows)


def _vid_col(con: sqlite3.Connection) -> str:
    """The ``chunks`` column that names a row's vector.

    ``vid`` once the store carries the :func:`_adopt_vectors` relation, and
    ``id`` on one built before it — where every chunk owns its own vector row
    and those two numbers are already the same. Returning a *name* rather than
    a boolean is what keeps every vector-joining query in this module one
    statement instead of two: the pre-dedup store is not a second layout, it is
    this layout with the indirection collapsed.
    """
    return "vid" if _has_column(con, "chunks", "vid") else "id"


def quantized(con: sqlite3.Connection) -> bool:
    """True when this store holds the two-stage (binary + exact) layout.

    Both halves are required and neither is useful alone: `vec_chunks_bin`
    ranks, `vec_raw` re-ranks. A store carrying only one is a half-finished
    migration, and answering True for it would route queries into a rescore
    with nothing to rescore against.
    """
    return _has_table(con, "vec_chunks_bin") and _has_table(con, "vec_raw")


def _adopt_vectors(con: sqlite3.Connection) -> int:
    """Give a store built before the ``vectors`` relation the shape it needs.

    Structural only, and deliberately so: it reads no embeddings. A store that
    predates this already holds one vector per chunk, keyed by the chunk's own
    id — so ``vid = id`` is not a placeholder, it is the identity those two
    numbers already had. That makes the step two DDL statements and one pass
    over an integer column rather than a pass over every 4 KB blob, which is
    what lets it run inside :func:`_ensure_schema` on the way into an ordinary
    build. Collapsing the copies is :func:`deduplicate`, which is where the
    blobs actually get read, and it is opt-in for exactly that reason.

    The adopted rows get a NULL ``hash``, which is the honest value: nothing
    here has hashed them. A NULL never matches in :func:`_vector_id`, so a
    later build stores its own copy rather than claiming a vector it has not
    compared — the cost is a missed saving, which :func:`deduplicate` reclaims,
    and the alternative would be a wrong answer nothing later notices.

    Returns the number of rows adopted; 0 when the store already has them.

    This is an in-place migration rather than an ``INDEX_VERSION`` bump on
    purpose. v3's bump charged every user a full re-embed and this module says
    in writing that it was the last one this mechanism needs; reclaiming disk
    is not a reason to break that.
    """
    if _has_column(con, "chunks", "vid"):
        return 0
    con.execute("ALTER TABLE chunks ADD COLUMN vid INTEGER")
    con.execute("UPDATE chunks SET vid = id")
    con.execute("INSERT OR IGNORE INTO vectors (vid, hash) "
                "SELECT id, NULL FROM chunks")
    return int(con.execute("SELECT COUNT(*) FROM vectors").fetchone()[0])


def _ensure_schema(con: sqlite3.Connection, dim: int) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT, tap TEXT, path TEXT, kind TEXT, cix INTEGER, snip TEXT,"
        " digest TEXT, vid INTEGER)")
    con.execute("CREATE INDEX IF NOT EXISTS chunks_tap ON chunks(tap)")
    # One row per DISTINCT embedding, keyed by the hash of its bytes. `chunks`
    # is already the chunk-to-tap relation, so nothing else is needed: a chunk
    # names its vector through `vid`, and many chunks may name the same one.
    #
    # `hash` is UNIQUE and NULLABLE, and both halves are load-bearing. UNIQUE
    # is what makes "have I stored this vector before?" one index probe.
    # NULLABLE is how a store that predates this relation joins it without its
    # blobs being read (see `_adopt_vectors`): SQLite holds NULLs distinct in a
    # unique index, so an unknown hash never collides with another unknown —
    # the same rule CLAUDE.md sets for a missing content digest. Two absences
    # are two unknowns, never a match.
    con.execute("CREATE TABLE IF NOT EXISTS vectors "
                "(vid INTEGER PRIMARY KEY AUTOINCREMENT, hash BLOB)")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS vectors_hash "
                "ON vectors(hash)")
    _adopt_vectors(con)
    # Scopes the refcount question — "does any chunk still name this vector?" —
    # to a b-tree descent. Without it `_gc_vectors` would scan `chunks` once
    # per deleted row.
    con.execute("CREATE INDEX IF NOT EXISTS chunks_vid ON chunks(vid)")
    # Keyed by (tap, path) because that is `rag.entry_key` — row identity, the
    # thing an entry's chunks belong to. Keying it on `digest` alone would be
    # the content question, which is a different one: two taps shipping the
    # same file share a digest and must still be deleted independently.
    con.execute("CREATE INDEX IF NOT EXISTS chunks_entry ON chunks(tap, path)")
    con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
    if _quantizable(dim):
        # Two relations, because one cannot do both jobs. `vec0` is the only
        # thing that can run a KNN, and it cannot fetch a row by rowid: an
        # `id IN (...)` against it plans as `SCAN ... VIRTUAL TABLE`, and 256
        # single-row lookups measured 3.2 s. A plain rowid-keyed table is the
        # opposite — useless for KNN, O(log n) per row — so the coarse pass
        # lives in `vec_chunks_bin` and the exact rescore reads `vec_raw`.
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks_bin USING "
                    "vec0(embedding bit[%d])" % dim)
        con.execute("CREATE TABLE IF NOT EXISTS vec_raw "
                    "(id INTEGER PRIMARY KEY, embedding BLOB)")
    else:
        con.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING "
            "vec0(embedding float[%d] distance_metric=cosine)" % dim)


def _store_vector(con: sqlite3.Connection, rowid: int | None,
                  blob: bytes) -> int:
    """Write one vector into whichever layout this store uses. Returns its id.

    Quantization happens in SQL rather than in Python: `vec_quantize_binary`
    is the same function the query side calls on the query vector, so the two
    can never disagree about how a float becomes a bit.

    ``rowid`` is a caller's ``cursor.lastrowid``, which sqlite3 types as
    optional. It is None only if the INSERT that produced it did not happen, so
    this refuses rather than storing a vector nothing can join back to — an
    orphan in `vec_raw` outlives every tap deletion, since those are scoped
    through `chunks.tap`.
    """
    if rowid is None:
        raise BoostError("vector store insert produced no row id")
    if quantized(con):
        con.execute("INSERT INTO vec_chunks_bin (rowid, embedding) "
                    "VALUES (?, vec_quantize_binary(vec_f32(?)))", (rowid, blob))
        con.execute("INSERT INTO vec_raw (id, embedding) VALUES (?, ?)",
                    (rowid, blob))
    else:
        con.execute("INSERT INTO vec_chunks (rowid, embedding) VALUES (?, ?)",
                    (rowid, blob))
    return rowid


def _vector_id(con: sqlite3.Connection, blob: bytes) -> int:
    """The id of the row holding exactly these bytes, storing them if new.

    **The key is the embedding blob, not the chunk text**, and that constraint
    decides the design rather than merely permitting it. `export_shard` ships
    ``name/tap/path/kind/cix/snip/digest/embedding`` and ``snip`` is
    ``text[:200]``, so the full chunk text is in neither the store nor the
    shard: a ``text_hash`` column would be unpopulatable on the import path.
    ``sha256(embedding)`` answers the same question — a provider is
    deterministic, so identical texts serialize to identical bytes — and it
    answers it identically for a local build, an imported shard and the
    migration, which is what lets one relation serve all three.

    Reuse is therefore persistent rather than per-build: `_embed_and_store`'s
    local `seen` dict only ever collapsed the copies inside one run, while this
    table also collapses them across runs and across taps. A newly tapped
    mirror registry costs no new vector rows for content already stored.
    """
    h = hashlib.sha256(blob).digest()
    row = con.execute("SELECT vid FROM vectors WHERE hash = ?", (h,)).fetchone()
    if row is not None:
        return int(row[0])
    cur = con.execute("INSERT INTO vectors (hash) VALUES (?)", (h,))
    return _store_vector(con, cur.lastrowid, blob)


def _drop_vectors(con: sqlite3.Connection, vids: list[int]) -> None:
    """Remove these vector ids from every relation the store has."""
    for i in vids:
        # vec0 deletes one rowid at a time; the plain table takes a set.
        for tbl in ("vec_chunks", "vec_chunks_bin"):
            if _has_table(con, tbl):
                con.execute("DELETE FROM %s WHERE rowid = ?" % tbl, (i,))  # noqa: S608  table name from a literal tuple
    for tbl, col in (("vec_raw", "id"), ("vectors", "vid")):
        if not _has_table(con, tbl):
            continue
        # Batched, because `deduplicate` hands this every duplicate in the
        # store at once — 260,949 of them on a real install — and SQLite caps a
        # statement's bound parameters (999 on builds still in the wild). One
        # `IN` list of every id is a migration that raises rather than runs.
        for start in range(0, len(vids), _DELETE_BATCH):
            batch = vids[start:start + _DELETE_BATCH]
            con.execute("DELETE FROM %s WHERE %s IN (%s)"  # noqa: S608  names from a literal pair; ids are bound
                        % (tbl, col, ",".join("?" * len(batch))), batch)


def _gc_vectors(con: sqlite3.Connection, vids: list[int]) -> int:
    """Drop whichever of ``vids`` no chunk row references any more.

    **Call this AFTER the chunk rows are gone, never before.** The refcount is
    derived — one indexed probe of `chunks` per candidate — rather than stored,
    so running it while the rows are still there counts references that are
    about to vanish and leaves the vector behind for good: nothing later
    revisits it, because every other sweep in this module is scoped through
    `chunks`. Deriving the count is also what makes it impossible for a stored
    counter to drift out of step with the rows it claims to describe.

    Correct on a store that predates the `vectors` relation too: there
    :func:`_vid_col` reads ``id``, every vector has exactly one referent, and
    the probe therefore answers "orphan" for precisely the rows just deleted —
    the behaviour tap deletion always had.
    """
    if not vids:
        return 0
    col = _vid_col(con)
    orphans = [v for v in dict.fromkeys(vids)
               if con.execute("SELECT 1 FROM chunks WHERE %s = ? LIMIT 1"  # noqa: S608  column name from _vid_col
                              % col, (v,)).fetchone() is None]
    _drop_vectors(con, orphans)
    return len(orphans)


def _gc_orphan_vectors(con: sqlite3.Connection) -> int:
    """Sweep every vector row nothing references. Whole-store, so rarely.

    :func:`_gc_vectors` keeps the store clean as rows are deleted, which is the
    cheap, scoped mechanism and the one an ordinary build uses. This is the
    repair: it costs a pass over the whole vector relation, so only
    :func:`deduplicate` runs it — where a full pass is already being paid for,
    and where an orphan would otherwise be counted as a distinct vector and
    make the migration's own verification refuse a store that is merely untidy.
    """
    tbl, key = ("vec_raw", "id") if quantized(con) else ("vec_chunks", "rowid")
    if not _has_table(con, tbl):
        return 0
    col = _vid_col(con)
    orphans = [r[0] for r in con.execute(
        "SELECT %s FROM %s WHERE %s NOT IN "  # noqa: S608  names from a literal pair and _vid_col
        "(SELECT %s FROM chunks WHERE %s IS NOT NULL)"
        % (key, tbl, key, col, col))]
    _drop_vectors(con, orphans)
    return len(orphans)


def _read_meta(con: sqlite3.Connection) -> dict[str, object]:
    try:
        rows = con.execute("SELECT k, v FROM meta").fetchall()
    except sqlite3.DatabaseError:
        # OperationalError is "no meta table"; its parent is also "file is
        # not a database", which a caller must survive the same way.
        return {}
    out: dict[str, object] = {}
    for k, v in rows:
        try:
            out[k] = json.loads(v)
        except (json.JSONDecodeError, TypeError):
            out[k] = v
    return out


def _write_meta(con: sqlite3.Connection, meta: dict[str, object]) -> None:
    con.executemany("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)",
                    [(k, json.dumps(v)) for k, v in meta.items()])


def _wipe(con: sqlite3.Connection) -> None:
    con.execute("DROP TABLE IF EXISTS chunks")
    con.execute("DROP TABLE IF EXISTS vec_chunks")
    # Both halves of the quantized layout, or a --force rebuild leaves the old
    # vectors behind to be merged with the new ones under reused rowids.
    con.execute("DROP TABLE IF EXISTS vec_chunks_bin")
    con.execute("DROP TABLE IF EXISTS vec_raw")
    # The identity relation goes with them: a `vectors` row surviving the wipe
    # would hand a rebuilt store a `vid` for a vector no relation holds, which
    # is a chunk that can never rank and nothing reports.
    con.execute("DROP TABLE IF EXISTS vectors")


def _chunk_texts(entry: dict, tap_paths: dict[str, Path] | None
                 ) -> list[str]:
    body = read_body(entry, tap_paths)
    return chunk(body) or [body]


def _chunk_total(con: sqlite3.Connection, meta: dict,
                 *, exact: bool) -> tuple[int | None, bool]:
    """``(count-or-None, has-any-rows)`` — O(1) unless ``exact`` is asked for.

    Counting `chunks` was the single most expensive thing a `boost search` did.
    Every BM25-only search ends in a hint that calls :func:`status`, and
    `SELECT COUNT(*) FROM chunks` scans the whole `chunks_tap` covering index:
    measured on a real 445-tap store, 8,419 pages / 34.5 MB inside a 3.4 GB
    file, 1.94 s with those pages already warm and the dominant term in a
    33.9 s cold search — about 79% of a warm one, to choose the wording of a
    single muted line.

    The hot path never actually needed the number. It needs to know whether the
    store has *any* rows, which is one indexed probe, and one `fix_hint` branch
    wants the total, which a store built after this change records in `meta` —
    9 pages, read anyway.

    Three sources, cheapest first:

    * ``meta["chunks"]``, stamped by :func:`build` and :func:`import_shard`;
    * a ``LIMIT 1`` existence probe, which answers the `empty` reason exactly
      and leaves the total unknown;
    * the full scan, only when a caller says it can afford one (`boost doctor`).

    Returning ``None`` for "not recorded" rather than ``0`` is the load-bearing
    part: a legacy store has vectors the user paid to embed, and reporting zero
    would route it to advice that re-embeds all of them.
    """
    recorded = meta.get("chunks")
    if isinstance(recorded, int) and not isinstance(recorded, bool) and recorded >= 0:
        return recorded, recorded > 0
    try:
        if exact:
            n = int(con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            return n, n > 0
        # Stops at the first row: a b-tree descent, not a walk.
        row = con.execute("SELECT 1 FROM chunks LIMIT 1").fetchone()
    except sqlite3.DatabaseError:
        # No `chunks` table at all — nothing built, which is the ordinary
        # empty case rather than the corrupt one. Exact by definition.
        return 0, False
    return None, row is not None


def _recorded_meta(*, count: bool = False) -> dict:
    """What an existing store says it was built with, read WITHOUT sqlite-vec.

    Deliberately not routed through :func:`_connect`, which loads the extension
    and returns ``None`` without it: the most useful diagnostic line ("your
    store was built with voyage-3") would then vanish in exactly the case that
    needs it — a user who dropped the ``[rag]`` extra and wants to know why
    dense went quiet. ``meta`` is a plain table, so plain sqlite3 can read it.

    The private keys say what is on disk: ``_store`` is a store anything
    built (a ``meta`` row or a chunk), so an empty file — what a failed
    extension load used to leave — is no store rather than "an older build";
    ``_corrupt`` is a file SQLite rejects, which is a store and a broken one.
    """
    p = db_path()
    if not p.exists():
        return {}
    if unreadable():
        # Never raise into a health check whose whole job is to survive a
        # broken install — but never call it "no store" either: that sent
        # doctor to "not configured" and the build that then crashed on it.
        return {"_corrupt": True, "_store": True}
    try:
        con = sqlite3.connect(str(p))
    except sqlite3.Error:
        return {"_corrupt": True, "_store": True}
    try:
        meta = _read_meta(con)
        built = bool(meta)
        meta["_chunks"], meta["_nonempty"] = _chunk_total(con, meta, exact=count)
        meta["_quantized"] = quantized(con)
        meta["_store"] = built or bool(meta["_nonempty"])
        return meta
    except sqlite3.OperationalError:
        return {}                   # busy (locked), not broken: see unreadable()
    except sqlite3.DatabaseError:
        return {"_corrupt": True, "_store": True}
    finally:
        con.close()


def tap_commits() -> dict[str, str]:
    """Which registry commit this store holds vectors for, per tap safe-name.

    The store already records this — ``build`` writes it and ``import_shard``
    updates it — but only as a private meta field, so every caller that wanted
    to ask "are these vectors for the commit I have?" had to re-open the
    database. That question is the whole basis of skipping work: a weekly shard
    refresh is a no-op exactly when the answer is yes, and without an accessor
    the refresh would download and re-import a store's own rows every week.

    Read without sqlite-vec (see :func:`_recorded_meta`) so a machine that lost
    the extra still gets a truthful answer rather than an empty one.
    """
    meta = _recorded_meta()
    if meta.get("version") != INDEX_VERSION:
        # A store from an older boost is about to be discarded — `build` wipes
        # it and so does `import_shard` — so it holds no vectors anyone can
        # reuse, and saying otherwise is worse than saying nothing. The caller
        # asking this question is deciding which taps to SKIP: answering with a
        # stale store's commits let `ingest` skip 417 taps as "already current"
        # and then wipe their vectors on the first import, leaving a store that
        # was silently missing them while the output said they were fine.
        return {}
    commits = meta.get("commits")
    if not isinstance(commits, dict):
        return {}
    return {str(k): str(v) for k, v in commits.items() if v}


#: The requirement that pulls in the extra. Never shown bare: unquoted, zsh
#: reads ``[rag]`` as a glob and answers "no matches found" instead of running
#: the command. Every surface gets it through :func:`install_extra`.
EXTRA_SPEC = "boost-skill-cli[rag]"

#: Stands in for :func:`install_extra`'s answer inside ``_FIX``, which is data
#: built at import time and cannot know how this boost was installed.
_INSTALL = "{install-extra}"
#: ``_FIX``'s placeholders for :func:`_move_python` and this interpreter's
#: version, filled the same way and for the same reason.
_MOVE = "{move-python}"
_HERE = "{this-python}"


def install_extra() -> str:
    """The one command that adds the ``[rag]`` extra to *this* boost.

    One answer for every surface — quickstart, reindex, doctor, search — because
    three used to give three: a pipx line, a quoted pip line, and an unquoted
    pip line that zsh refuses to run. Asked of the install rather than fixed,
    because the wrong manager is not a style problem: under pipx, `pip install`
    lands the extra in some other Python, and boost goes on without it.

    Double quotes around the requirement, as README and docs/semantic-search.md
    print it: they stop the glob in every POSIX shell and PowerShell, and
    cmd.exe strips them where it would pass single quotes through to pip. A
    *path* (the interpreter, a checkout's editable target) is a different
    case — see :func:`_shell_word`.

    The same holds for every manager :func:`selfupdate.detect` can name: a uv
    tool venv has no pip at all, so it is reinstalled with the extra; a
    ``uv pip`` install is told ``uv pip install --python <this python>``; a pip
    install is told ``<this python> -m pip``, never a bare ``pip`` that can
    belong to another interpreter (as :func:`selfupdate.upgrade_command`
    does); and a source checkout installs its *own* extra, editable, rather
    than a PyPI copy beside it. Only an install nobody recorded falls back to
    a plain ``pip install``.
    """
    from . import selfupdate
    method = selfupdate.detect()
    if method == selfupdate.PIPX:
        return 'pipx inject %s "%s"' % (selfupdate.DIST, EXTRA_SPEC)
    if method == selfupdate.UV_TOOL:
        return 'uv tool install "%s"' % EXTRA_SPEC
    if method == selfupdate.PIP:
        return '%s -m pip install "%s"' % (_shell_word(sys.executable),
                                           EXTRA_SPEC)
    if method == selfupdate.UV_PIP:
        # A `uv pip install`ed boost: its venv may have no pip to run.
        return 'uv pip install --python %s "%s"' % (_shell_word(sys.executable),
                                                    EXTRA_SPEC)
    if method == selfupdate.GIT:
        extra = EXTRA_SPEC[len(selfupdate.DIST):]
        return '%s -m pip install -e %s' % (
            _shell_word(sys.executable),
            _shell_word("%s%s" % (paths.repo_root(), extra), always=True))
    return 'pip install "%s"' % EXTRA_SPEC


def relocate_extra() -> str | None:
    """The command that installs boost *with* the extra on an older Python.

    For an interpreter the extra's onnxruntime has no wheel for (see
    :func:`localembed.no_wheel_here`), where :func:`install_extra` is a dead
    end: pip honours the extra's ``python_version`` marker, installs sqlite-vec
    and the tokenizer, skips the runtime, and leaves a store that can import
    vectors and never embed a query. Only the two managers that own their
    interpreter can be told to move it — pipx fetches a standalone build,
    uv uses its own managed one — so None for every other method, whose venv
    boost did not make and cannot rebuild.

    pipx needs two steps: ``install --force --python`` keeps the existing
    venv's interpreter (pipx 1.18.5's help says so, and a probe stayed on
    3.15), and ``reinstall`` replays the original spec, which has no extra.
    Its fetch flag is :data:`selfupdate.FETCH_ALWAYS`, unprobed: this renders
    on every search past the ceiling, and asking pipx its version costs a
    subprocess each time (see :func:`selfupdate.fetch_flag_here`).
    """
    from . import localembed, selfupdate
    method = selfupdate.detect()
    py = localembed.RECOMMENDED_PYTHON
    if method == selfupdate.PIPX:
        return ('pipx uninstall %s && pipx install --python %s %s "%s"'
                % (selfupdate.DIST, py, selfupdate.FETCH_ALWAYS, EXTRA_SPEC))
    if method == selfupdate.UV_TOOL:
        return ('uv tool install --force --managed-python --python %s "%s"'
                % (py, EXTRA_SPEC))
    return None


def extra_hint() -> str:
    """The command a user *should* run to get the extra working, here.

    :func:`install_extra`, except on an interpreter the local model cannot run
    on, where that command succeeds and changes nothing a user can see — so
    every surface that offers the extra for semantic search (quickstart, the
    reindex fallback note, doctor and search) asks this instead, and moves a
    pipx or uv install to a Python that has the wheel, and any other install
    to the command that gets boost there (:func:`selfupdate.move_command`) —
    on 3.15 a plain install would bring the store and no model to fill it.
    Not with a key set: Voyage and OpenAI embed over HTTP, so there the
    extra's sqlite-vec is all that is missing and the plain install is right.
    `_unreadable_vectors` keeps :func:`install_extra`: it is after sqlite-vec,
    which installs on any interpreter.

    Always a bare command — callers wrap it in backticks.
    """
    from . import localembed, selfupdate
    if (localembed.no_wheel_here()
            and not embed.any_key()):
        return relocate_extra() or selfupdate.move_command(
            selfupdate.detect(), localembed.RECOMMENDED_PYTHON)
    return install_extra()


def _move_python() -> str:
    """How to get boost onto a Python the local model has a wheel for.

    Fills ``_FIX["no-local-wheel"]`` at call time, because it depends on how
    this boost was installed: the two managers that own their interpreter get
    the one command that rebuilds the venv on 3.13 and keeps the extra
    (:func:`selfupdate.reinstall_command`); any other install is told what to
    do, since boost did not make that venv and cannot rebuild it.
    """
    from . import localembed, selfupdate
    py = localembed.RECOMMENDED_PYTHON
    method = selfupdate.detect()
    if method in (selfupdate.PIPX, selfupdate.UV_TOOL):
        return ("`boost self-update --python %s` moves boost there and keeps "
                "the extra" % py)
    return selfupdate.move_hint(method, py)


def _shell_word(word: str, always: bool = False) -> str:
    """``word`` (a path) as one shell word.

    POSIX gets ``shlex.quote``: quoting only on whitespace left an apostrophe
    in the interpreter path (``/x/o'brien/venv/bin/python``) as an unmatched
    quote, and double quotes still expand a ``$`` or backtick in a checkout
    path. Windows keeps double quotes, as :func:`util.shell_arg` does — when
    the word has whitespace, or ``always`` for one that carries ``[rag]``.
    """
    if always and sys.platform == "win32":
        return '"%s"' % word
    return util.shell_arg(word)


# Why dense retrieval isn't serving, keyed by the `reason` status() returns.
# Each names the ONE next action; the reason order in status() guarantees only
# the first missing link is ever reported, so these never chain.
#
# Lives here rather than in a command module because two surfaces need the same
# answer — `boost doctor` and `boost search` — and two copies would drift, which
# is how a surface ends up telling a user to set an API key that the [rag]
# extra's local model already made unnecessary.
_FIX = {
    # First rung, and deliberately above `no-backend`: BOOST_NO_EMBED is read
    # inside `embed.provider()` before any key or backend is looked at, so
    # every other remedy in this table is a measured no-op while it is set.
    # Telling that user to install a 133 MB extra, or to export a key, is the
    # failure mode this whole table exists to prevent.
    "disabled": "unset the kill switch: `unset BOOST_NO_EMBED`",
    "no-backend": "install the extra: `%s`" % _INSTALL,
    # The extra is installed and cannot run: reinstalling it changes nothing,
    # which is what this machine used to be told.
    "no-extension-load": ("this Python's sqlite3 cannot load extensions, "
                          "which sqlite-vec needs — reinstall boost under a "
                          "Python built with loadable SQLite extensions, "
                          "then `boost reindex --dense`"),
    # SQLite rejects the file outright. Only `--force` may replace it: the
    # plain build refuses, so a store is never deleted without being asked.
    "corrupt": ("rebuild it: `boost reindex --dense --force` replaces the "
                "unreadable store and re-embeds every entry"),
    # Names the keyless remedy first: since the [rag] extra carries a local
    # embedding model, an API key is the quality ceiling, not the entry fee.
    # This reason means "no key AND no local backend", which in practice is a
    # partial install — the extra present but its model backend not importable.
    # The kill switch is no longer one of these: it has its own rung above.
    "no-key": ("reinstall the extra: `%s` "
               "(or set VOYAGE_API_KEY / OPENAI_API_KEY for a larger model)"
               % _INSTALL),
    # The extra is in and its model runtime cannot be: onnxruntime publishes
    # no wheel for this interpreter, so pyproject's marker skipped it. Every
    # remedy above reinstalls the same half on the same Python. The key is the
    # alternative it really is — Voyage and OpenAI embed over HTTP and need no
    # onnxruntime — and is named second for the reason the no-key row gives.
    "no-local-wheel": ("the local model needs onnxruntime, which has no wheel "
                       "for Python %s yet — %s (or set VOYAGE_API_KEY / "
                       "OPENAI_API_KEY, which need no local model)"
                       % (_HERE, _MOVE)),
    # Keyless, or keyed with no local model to fall back on. A key that
    # outranks an installed local model is answered by `free_shard_path`
    # instead: with it in force, this build goes through the paid API.
    "no-store": "build it: `boost reindex --dense`",
    "version-changed": "rebuild it: `boost reindex --dense --force`",
    # Only right when the live space is the one the user wants. Two kinds of
    # store land here without wanting it: one built through a paid provider
    # that has merely lost its key, and one the local model built on a machine
    # that has since exported a key. For both this row is the bill the guards
    # in `fix_hint` exist to prevent, so it answers from the status dict —
    # `_restore_built_space` and `_restore_local_space` — before reaching here.
    "provider-changed": "rebuild it: `boost reindex --dense --force`",
    "model-changed": "rebuild it: `boost reindex --dense --force`",
    "dim-changed": "rebuild it: `boost reindex --dense --force`",
    "empty": "rebuild it: `boost reindex --dense --force`",
    # The store is fine and the query embedder is not: the local model could
    # not be fetched or loaded. Not `--force` — every vector on disk is still
    # good, and re-embedding them needs the very model that is missing.
    # Searches hold back a retry for an hour; this command retries at once.
    "model-unavailable": ("retry the local model (a 133 MB download from "
                          "huggingface.co): `boost reindex --dense`"),
}


def free_shard_path(prov: str | None) -> str | None:
    """Drop the key and take the published vectors, or None if that cannot work.

    The free route for a machine whose API key outranks an installed local
    model: `embed.provider` prefers any key, so the published shards — keyless
    by policy, 384-d local vectors — are refused while it is set, and `boost
    reindex --dense` embeds through the paid API instead. Unsetting every key
    that outranks local, not only the one in force (dropping ``VOYAGE_API_KEY``
    alone falls through to ``OPENAI_API_KEY``, which is no nearer the published
    space), is what lets `boost update --shards` load them.

    None when ``prov`` is not a paid provider, or when the local model is not
    installed: dropping the key then leaves no provider at all, and the shards
    still cannot load. A pure function of the environment — no manifest, no
    network, and no ONNX runtime (`embed.local_installed` looks the packages
    up rather than importing them) — because `boost search` prints it, and
    search must neither fetch nor load a backend to word a hint.
    `shards.remedy` and `fix_hint` both return it, so the two surfaces that
    answer this state cannot drift into two answers.
    """
    if prov not in embed.KEY_ENV or not embed.local_installed():
        return None
    keys = [env for name, env in embed.KEY_ENV.items()
            if name == prov or os.environ.get(env)]
    return ("`unset %s`, then `boost update --shards` loads the published "
            "vectors free — or keep the key%s, and `boost reindex --dense` "
            "embeds through %s's paid API"
            % (" ".join(keys), "s" if len(keys) > 1 else "", prov))


def _restore_built_space(built: str, env: str) -> str | None:
    """How to put a store's own provider back in force, or None if nothing can.

    ``built`` is the provider the vectors were embedded with and ``env`` its
    key variable. Like :func:`free_shard_path` above, a pure function of the
    environment: both facts it needs are read from ``os.environ`` through
    :data:`embed.KEY_ENV`, so its answer cannot disagree with what
    :func:`embed.provider` will do next.

    **Two independent things can be wrong, and an earlier draft ordered them
    instead of combining them.** The key can be gone, and a key the resolver
    prefers can be in force; either alone, or both at once:

    * the key is gone — ``export`` brings it back;
    * something outranks it — ``unset`` what is in front hands the store back
      its own provider;
    * both — an OpenAI-built store with no OpenAI key on a machine holding a
      Voyage one. Answering only the first is what the ordered version did,
      and ``export OPENAI_API_KEY=...`` moves ``provider()`` not at all: the
      user runs it, lands on the same reason, and is then told to unset the
      other key. A remedy that has to be followed twice to do anything is the
      no-op this branch exists to replace, arrived at one step at a time.

    None when the key is in force and nothing outranks it: whatever else is
    wrong with that store, a key is not it.
    """
    gone = not os.environ.get(env)
    # Not `live != built`: inequality says another provider won, not that it
    # would *keep* winning once this one's key came back. A voyage-built store
    # displaced by an OpenAI key needs the export alone, because voyage
    # outranks openai — `unset OPENAI_API_KEY` there is a step that buys
    # nothing. `outranking` reads the one preference order there is.
    drop = embed.outranking(built)
    # `unset A B` rather than one command per key: it is a single shell verb
    # taking a list, and the surfaces that print this have one line. No
    # `if drop else ""` guard — every branch that reads this one has already
    # tested `drop`, so the guard was a value nothing could observe, which is
    # a mutant no test can kill rather than a safety net.
    unset = "`unset %s`" % " ".join(drop)
    if gone and drop:
        return ("set the key it was built with: `export %s=...`, then %s "
                "puts it back in front" % (env, unset))
    if gone:
        return "set the key it was built with: `export %s=...`" % env
    if drop:
        return "%s puts the store's own key back in front" % unset
    return None


def _restore_local_space() -> str | None:
    """How to put the *local* model back in front of a key, or None.

    The mirror of :func:`_restore_built_space`, and the expensive direction.
    A store the local model built is displaced by exactly the mechanism that
    displaces a keyed one — a provider `embed.provider` prefers appears on the
    machine — and it is the common case rather than the exotic one: `boost
    quickstart` imports the published shards, those are keyless 384-d local
    vectors by policy, so the default on-ramp leaves every user one `export`
    away from this.

    Separate from :func:`_restore_built_space` rather than a fourth branch in
    it, because the predicate is different in two ways:

    * **`unset` is only right advice when the local model is installed.**
      Dropping the one key in force on a partial ``[rag]`` install sends
      `embed.provider` to ``None`` and the ladder to ``no-key`` — advice that
      switches off the only backend that was working. :func:`free_shard_path`
      guards the same way and for the same reason; ``local_installed`` rather
      than ``local_available`` because wording a hint must not import an ONNX
      runtime.
    * **There is no ``export`` half.** Local has no key, so the two-fact shape
      collapses to one, and the sentence has to say what is being put back —
      the local model, not "the store's own key", which a keyless store does
      not have.

    None when nothing outranks local, which through :func:`status` means the
    store is not displaced at all. :func:`fix_hint` is a pure function of its
    arguments, though, so the case is reachable by a caller and answered.
    """
    if not embed.local_installed():
        return None
    # `outranking` reads the one preference order there is. Local is not in
    # `KEY_ENV`, and its docstring is explicit that a name outside the table
    # is outranked by every key in force — which is the semantics wanted here:
    # dropping `VOYAGE_API_KEY` alone falls through to `OPENAI_API_KEY`, no
    # nearer the local space than the key it replaced.
    drop = embed.outranking("local")
    if not drop:
        return None
    return "`unset %s` puts the local model back in front" % " ".join(drop)


def fix_hint(reason: str, status: dict | None = None) -> str:
    """The single next action for a `status()` reason, or a safe default.

    Pass the whole ``status()`` dict when you have one. The reason alone is
    ambiguous for ``no-key``, and getting it wrong there is expensive rather
    than merely unhelpful: the table's generic answer is "reinstall the extra",
    which for a user whose store was built against an API provider installs the
    *local* model, flips ``provider()`` to ``local``, and turns their next
    status into ``provider-changed`` — a full re-embed of every vector they
    already paid for. Seen in the wild at 750,416 chunks.

    ``no-key`` means no key *and* no local backend, which in practice is a
    partial install. A complete install whose key merely went missing does
    **not** land there — ``provider()`` falls through to the local model that
    the ``[rag]`` extra ships, so the ladder reaches ``provider-changed``
    instead, whose table row is that same full re-embed. The guard was written
    for a reason it could not be reached through: measured on a voyage-4 store
    with the key unexported, `boost doctor` prescribed
    `boost reindex --dense --force`. So both reasons consult the status, and
    ``built_provider`` is what separates a store worth reviving from an
    unfinished install with nothing to revive.

    ``built_provider`` is also read for the mirror case, which is the one most
    users can reach: a store the **local** model built, on a machine that has
    since exported a key. `boost quickstart` imports keyless 384-d shards, so
    that is the default shape, and one `export` for an unrelated tool takes
    semantic search off. `_restore_local_space` answers it with the `unset`
    that is free, where the table would sell a re-embed through the very API
    whose key caused the problem. Only ``local`` and the names in
    :data:`embed.KEY_ENV` are admitted — a blank ``built_provider`` is not a
    store to revive, and `embed.outranking` would answer for it with every
    key on the machine.

    The two remedies differ in their tail, because the cost differs. Under
    ``no-key`` the local model is missing, so the alternative is installing it
    — which is what re-embeds everything. Under ``provider-changed`` a
    provider resolved, so *some* backend is already in force and "reinstall
    the extra" names a remedy for a state this is not. (Not "the user already
    has the local model": the provider that displaced this store may well be
    another key, and that machine need never have installed it.) The
    alternative there is the explicit rebuild, named with the space it would
    land in.

    ``no-store`` needs the status too. With a key in force and the local model
    installed, the table's "build it" is the paid build, while `boost
    quickstart` and `boost update --shards` (through ``shards.remedy``) tell
    the same user to drop the key and download the vectors free. Doctor and
    search now give that answer as well, read off ``status["provider"]`` — the
    live provider, not a manifest. It cannot reach a user whose vectors were
    built with the key: ``no-store`` means there is no store, so a store in
    any space lands on a different reason and keeps its own answer.

    Backwards compatible on purpose — every existing single-argument call keeps
    the table's answer, so a caller with no status in hand is never worse off.
    """
    if reason == "no-store" and status:
        free = free_shard_path(status.get("provider"))
        if free:
            return free
    if reason in ("no-key", "no-local-wheel", "provider-changed") and status:
        # `or ""` rather than a `get` default: a status that carries the key
        # explicitly set to None must reach the same lookup as one that omits
        # it, and `KEY_ENV` is missed either way.
        built = status.get("built_provider") or ""
        env = embed.KEY_ENV.get(built)
        # `chunks` guards the unfinished-install case: without vectors on disk
        # there is nothing to revive, and "build it" is the real next step.
        count = status.get("chunks")
        # `None` is "a store is here and never recorded its total" — a legacy
        # store, not an unfinished one. Only a *known* zero means there are no
        # vectors to revive; reading unknown as zero would send exactly the
        # user this branch exists to protect to the re-embed-everything answer.
        #
        # `env or built == "local"` is the admission test, and it is spelled
        # out rather than "has a recorded provider" on purpose: `outranking`
        # answers for a name outside `KEY_ENV` with *every* key in force, so a
        # store whose meta records no provider — `""` here, from a legacy
        # cache or a synthesised status — would be handed `unset` over the
        # machine's entire keyring on the strength of a blank field.
        if (env or built == "local") and (count is None or count > 0):
            n = (f"{int(count):,} vector{'' if count == 1 else 's'}"
                 if count else "vectors")
            if reason in ("no-key", "no-local-wheel"):
                if env and reason == "no-key":
                    return ("set the key it was built with: `export %s=...` — "
                            "reinstalling the extra swaps in the local model "
                            "and forces all %s to be re-embedded" % (env, n))
                if env:
                    # No extra reinstall brings a model here; moving boost
                    # to an interpreter with the wheel is what would.
                    return ("set the key it was built with: `export %s=...` — "
                            "moving boost to a Python with onnxruntime swaps "
                            "in the local model and forces all %s to be "
                            "re-embedded" % (env, n))
                # Local-built, and the model it was built with is what went
                # missing. The table's row would be nearly right and ends in
                # the one suggestion that is wrong for this store: setting a
                # key displaces it into another space, and with the local
                # backend still absent the next status is `provider-changed`
                # with nothing to unset back to — the full re-embed.
                if reason == "no-key":
                    return ("reinstall the extra: `%s` — it is the model all "
                            "%s were built with, and a key instead re-embeds "
                            "them" % (extra_hint(), n))
                # On an interpreter with no wheel the same model comes back
                # only by moving boost, and the table row's "or set a key" is
                # the re-embed this branch exists to keep off the table.
                return ("the local model all %s were built with needs "
                        "onnxruntime, which has no wheel for Python %d.%d yet "
                        "— %s; a key instead re-embeds them"
                        % (n, *sys.version_info[:2], _move_python()))
            live = status.get("provider")
            restore = (_restore_built_space(built, env) if env
                       else _restore_local_space())
            if restore:
                # Names the live space rather than "the local model": the
                # provider that displaced this store is whatever `provider()`
                # picked, and a rebuild lands the vectors in *its* space.
                return ("%s — or `boost reindex --dense --force` re-embeds "
                        "all %s in %s's space"
                        % (restore, n, live or "the live provider"))
    if (reason == "model-unavailable" and status
            and (status.get("model_failure") or {}).get("stage") == "load"):
        # The files are on disk and the load itself failed: promising a
        # download here contradicted reindex's own warning, which already
        # leaves the network out for this stage.
        return "retry loading the local model: `boost reindex --dense`"
    return _render(_FIX.get(reason, "see `boost reindex --dense`"))


def _render(hint: str) -> str:
    """A ``_FIX`` row with its placeholders filled for this install.

    Each is asked only when its row needs it: detecting the install method
    reads package metadata, and the rows that do not name a command — most of
    them — should not pay for it.
    """
    if _INSTALL in hint:
        hint = hint.replace(_INSTALL, extra_hint())
    if _MOVE in hint:
        hint = hint.replace(_MOVE, _move_python())
    if _HERE in hint:
        hint = hint.replace(_HERE, "%d.%d" % sys.version_info[:2])
    return hint


def status(*, count: bool = False) -> dict:
    """Why dense retrieval is, or is not, serving queries.

    ``count`` buys an exact ``chunks`` total at the price of scanning the store
    (see :func:`_chunk_total`). It is off by default because the caller that
    runs on every single search — `boost search`'s one-line hint — does not use
    the number, while paying for it made that scan ~79% of a warm search and
    the bulk of a cold one. `boost doctor` prints the total, so it asks.

    With ``count=True`` the total is always an int. Without it, ``chunks`` is
    ``None`` whenever a pre-existing store never recorded its own total;
    ``chunks_exact`` says which you got, and ``reason`` is still exact either
    way — emptiness comes from a cheap probe, not from the count.

    Pure inspection — never builds, never embeds, never needs the extra. Three
    independent things must line up (the ``[rag]`` extra, an embeddings key, a
    built store whose space matches the live one) and every one of them fails
    *silently* today, because :func:`rag.retrieve_any` floors to BM25 and
    returns. ``reason`` names which link is missing so a caller can say so.

    ``disabled`` is a fourth state and not a missing link at all: it is the
    ``BOOST_NO_EMBED`` kill switch, which :func:`embed.provider` reads before
    any key. It used to read as ``no-key``, which made every remedy this module
    offers inert — measured on a 5-chunk voyage-4 store, exporting the key the
    hint named produced a byte-identical status and the byte-identical hint.

    ``model-unavailable`` is the last link: a store that matches the live
    space but whose query embedder cannot run, because the local model could
    not be fetched or loaded. Nothing in the store shows that, so it is read
    from the failure :mod:`core.localembed` records — never probed, since the
    probe *is* the 133 MB fetch. It used to report ready: doctor green-ticked
    a tier that never ran and every search re-paid the failed fetch.
    ``model_failure`` carries the record (stage, error, when).

    ``degraded`` is the load-bearing distinction: a user who never configured
    dense search is *healthy* (BM25 is the documented default), while a user
    who did all three steps and is still on BM25 has a real problem no other
    surface reports. Only the latter should move an exit code.
    """
    have_be = have_backend()
    prov, mdl, dim = embed.provider(), embed.model(), embed.dimension()
    meta = _recorded_meta(count=count)
    b_prov = meta.get("provider")
    b_mdl = meta.get("model")
    b_dim = meta.get("dim")
    b_ver = meta.get("version")
    commits = meta.get("commits")
    raw_chunks = meta.get("_chunks")
    chunks = int(raw_chunks) if isinstance(raw_chunks, int) else None
    # Emptiness is answered by the probe, never by the count — that is what
    # lets the count stay unknown without any reason becoming a guess.
    nonempty = bool(meta.get("_nonempty"))
    corrupt = bool(meta.get("_corrupt"))
    store_exists = bool(meta.get("_store"))
    # Probed only once a backend imports: without one there is nothing to load.
    ext_err = extension_error() if have_be else None
    # Only the local provider records one: an API key's failures are not
    # tracked, and a record left by the local model says nothing about Voyage.
    failure = embed.local_failure() if prov == "local" else None

    # Order matters: report the *first* missing link, so the message names the
    # next action rather than a downstream symptom of the same gap.
    if not embed.enabled():
        # The kill switch outranks every other rung because `provider()` reads
        # it first: with BOOST_NO_EMBED set, installing the extra and exporting
        # a key both leave this status byte-identical, so naming any other link
        # would send the user to a remedy that provably cannot work.
        reason: str | None = "disabled"
    elif corrupt:
        # Above the backend: the file is unreadable whatever else is missing,
        # and every rung below it would describe a store that is not there.
        reason = "corrupt"
    elif not have_be:
        reason = "no-backend"
    elif ext_err is not None:
        # Above the key: no provider can help a store that cannot be opened.
        reason = "no-extension-load"
    elif prov is None:
        # Split by interpreter: on a Python onnxruntime publishes no wheel for,
        # the extra installs *without* its model runtime (pyproject's marker)
        # and "reinstall the extra" — the no-key remedy — reinstalls the same
        # half. Below the backend rung on purpose: sqlite-vec is present, so
        # this is precisely "the extra is in, its local model cannot be".
        from . import localembed
        reason = "no-local-wheel" if localembed.no_wheel_here() else "no-key"
    elif not store_exists:
        reason = "no-store"
    elif b_ver != INDEX_VERSION:
        reason = "version-changed"
    elif b_prov != prov:
        reason = "provider-changed"
    elif b_mdl != mdl:
        reason = "model-changed"
    elif b_dim != dim:
        reason = "dim-changed"
    elif not nonempty:
        reason = "empty"
    elif failure is not None:
        # Last, below every store rung: a stale store needs rebuilding either
        # way, and rebuilding needs this same model, so naming the store first
        # names the one step the user would take next anyway.
        reason = "model-unavailable"
    else:
        reason = None

    # Unconfigured is not degraded; a built-but-unusable store is. Vectors on
    # disk are the proof of intent — the user paid to embed them, so anything
    # that stops them serving (a dropped extra, an unset key, a changed model)
    # is a real fault. Without a store there is nothing to have regressed:
    # "no-store" is an unfinished setup, and it is the one reason that implies
    # store_exists is False, so that side needs no clause of its own.
    #
    # "disabled" is the exception, and the only one: the user turned dense off
    # on purpose, so a store sitting idle behind their own kill switch is not a
    # fault and must not move an exit code. Counting it did — `boost doctor`
    # returned 1 forever on any machine that set BOOST_NO_EMBED after building
    # a store, which breaks it as a CI gate for exactly the user who opted out.
    degraded = store_exists and reason is not None and reason != "disabled"

    return {
        "backend": have_be,
        "provider": prov, "model": mdl, "dim": dim,
        "store_exists": store_exists,
        "corrupt": corrupt,
        "extension_error": ext_err,
        "built_provider": b_prov, "built_model": b_mdl,
        "built_dim": b_dim, "built_version": b_ver,
        "chunks": chunks,
        "chunks_exact": chunks is not None,
        # Ready-but-unquantized is a real state and the only one that is fast
        # to fix and expensive to leave: correct answers, at a full scan per
        # query. Nothing else in this dict distinguishes it.
        "quantized": bool(meta.get("_quantized")),
        "taps": len(commits) if isinstance(commits, dict) else 0,
        "model_failure": failure,
        "ready": reason is None,
        "reason": reason,
        "degraded": degraded,
    }


def ready() -> bool:
    """True when a usable, provider-matched vector index exists on disk.

    The stat comes first, deliberately: on a machine with no vector store —
    every BM25-only install — this must answer False without importing the
    backend, because ``have_backend()`` drags in numpy via sqlite_vec
    (~120 ms measured) and every cold ``boost search`` asks.

    It answers for the *store*, not the query embedder, so it stays True where
    ``status()`` says ``model-unavailable``. That is deliberate: re-importing
    shards after a tap moves and the near-duplicate collapse read stored
    vectors and need no model, and a query embedding that cannot be made is
    refused cheaply inside ``core.localembed`` while its failure is recent.
    """
    if not db_path().exists():
        return False
    if not have_backend() or not embed.available():
        return False
    con = _connect()
    if con is None:
        return False
    try:
        return _ready_on(con)
    except sqlite3.DatabaseError:
        # An unreadable store is not ready; `boost search` falls back to BM25
        # and `status()` names it, rather than this escaping as exit 70.
        return False
    finally:
        con.close()


def _ready_on(con: sqlite3.Connection) -> bool:
    """Whether the store open on `con` matches the live embedding space."""
    meta = _read_meta(con)
    if meta.get("version") != INDEX_VERSION:
        return False
    if meta.get("provider") != embed.provider():
        return False
    # Model, not just provider+dim: two models from one provider can share
    # a dimension and still be different embedding spaces (voyage-3 and
    # voyage-4 are both 1024-d), so serving stale vectors would silently
    # mix spaces rather than fail loudly.
    if meta.get("model") != embed.model():
        return False
    if meta.get("dim") != embed.dimension():
        return False
    # Existence, not a total: this runs on every search that has a store to
    # consult, and counting `chunks` walks its whole covering index — 34.5
    # MB on a real 445-tap store — to answer a yes/no question. `LIMIT 1`
    # stops at the first row. See `_chunk_total` for the measurements.
    return _chunk_total(con, meta, exact=False)[1]


def refusal_text(refused: dict, st: dict | None = None) -> tuple[str, str]:
    """``(message, hint)`` for a :func:`build` refusal.

    The hint is :func:`fix_hint`'s, so `reindex` names the remedy doctor and
    search name; the message says what was kept and what replacing it costs.
    """
    reason = str(refused.get("refused") or "")
    hint = fix_hint(reason, status() if st is None else st)
    if reason == "corrupt":
        return ("dense index not rebuilt — %s is not a readable SQLite "
                "database, and only `--force` replaces it"
                % db_path().as_posix(), hint)
    n = refused.get("chunks")
    held = (f"{n:,} vector{'' if n == 1 else 's'}"
            if isinstance(n, int) and not isinstance(n, bool) else "vectors")
    live = refused.get("provider")
    how = ("through %s's paid API" % live) if live in embed.KEY_ENV else "locally"
    return ("dense index not rebuilt — the store holds %s built with %s %s "
            "(%s-d) and this machine embeds with %s %s (%s-d); only `--force` "
            "replaces them, re-embedding every entry %s"
            % (held, refused.get("built_provider"), refused.get("built_model"),
               refused.get("built_dim"), live, refused.get("model"),
               refused.get("dim"), how), hint)


def build(entries: list[dict] | None = None, force: bool = False,
          on_progress=None) -> dict | None:
    """(Re)embed and store chunk vectors, reusing unchanged taps.

    Returns stats, or ``None`` if the backend or an embeddings provider is
    unavailable (nothing is written in that case). Without ``force`` it also
    writes nothing and returns ``{"refused": <status reason>, ...}`` for a
    store it would have to destroy: one SQLite cannot read (``corrupt``), or
    one holding vectors in another embedding space (``provider-changed``,
    ``model-changed``, ``dim-changed``). :func:`refusal_text` words it.

    ``on_progress(done, total)`` is called before the first batch and after
    each one. It exists because this is the longest-running thing boost does —
    a full catalogue is tens of thousands of distinct chunks at roughly a
    second each — and it used to run under a bare spinner that said "embedding
    chunks into the dense store" for hours without a number. A user cannot
    tell that apart from a hang, and the honest fix is to say how many there
    are and how far in we got.
    """
    from .rag import _tap_commits, _tap_paths
    if not have_backend() or not embed.available():
        return None
    if unreadable():
        # Without --force, say so and leave the file: it is the user's to
        # inspect, and a plain reindex must never delete what it cannot read.
        if not force:
            return {"refused": "corrupt"}
        _remove_store()
    entries = catalog.all_entries() if entries is None else entries
    tap_paths = _tap_paths()
    commits = _tap_commits()
    dim = embed.dimension()
    prov = embed.provider()
    mdl = embed.model()
    con = _connect()
    if con is None or dim is None:
        return None
    try:
        meta = _read_meta(con)
        # The stored INDEX_VERSION has to be part of this. `_ensure_schema` uses
        # CREATE TABLE IF NOT EXISTS, so it cannot add a column to a store built
        # by an older boost — leaving the build to fail on the first INSERT with
        # "table chunks has no column named path". `status()` already treated a
        # version change as a reason to rebuild; only the build path did not.
        same_version = meta.get("version") == INDEX_VERSION
        same_backend = (same_version
                        and meta.get("provider") == prov
                        and meta.get("model") == mdl
                        and meta.get("dim") == dim)
        if not force and same_version and not same_backend:
            # A store in another embedding space. Wiping it is the re-embed
            # `fix_hint` reserves for `--force` — and for a paid space, a bill
            # restoring the key would have avoided. Refuse while it holds
            # vectors; an empty one has nothing to lose. A version change
            # still rebuilds: those vectors cannot be served by any space.
            held, nonempty = _chunk_total(con, meta, exact=False)
            if nonempty:
                if meta.get("provider") != prov:
                    why = "provider-changed"
                elif meta.get("model") != mdl:
                    why = "model-changed"
                else:
                    why = "dim-changed"
                return {"refused": why, "chunks": held,
                        "built_provider": meta.get("provider"),
                        "built_model": meta.get("model"),
                        "built_dim": meta.get("dim"),
                        "provider": prov, "model": mdl, "dim": dim}
        if force or not same_backend:
            _wipe(con)
        _ensure_schema(con, dim)

        reused: set = set()
        if same_backend and not force:
            old_commits = meta.get("commits", {})
            if isinstance(old_commits, dict):
                for safe, commit in commits.items():
                    if commit and old_commits.get(safe) == commit:
                        reused.add(safe)

        candidates = [e for e in entries
                      if e["tap"].replace("/", "__") not in reused]
        changed_taps = sorted({e["tap"] for e in candidates})
        # Prune taps that are gone entirely, not only the ones that changed.
        # `boost untap` removes a tap's entries, so it can never appear in
        # `candidates` and its vectors survived every later incremental build —
        # crowding the KNN pool on every query with rows `retrieve` then
        # discards for not being live, which is how a dense search quietly
        # returns fewer hits the longer an index has been in use.
        removed_taps = sorted(_indexed_taps(con) - {e["tap"] for e in entries})
        _delete_taps(con, removed_taps)

        # Second-level reuse, and the reason it is worth the column. A tap's
        # commit moving says *something* in that clone changed — not that
        # anything boost indexes did. Measured on a real 464-tap install: 19
        # taps drifted in 6.85 h, and 10 of them changed nothing indexed at all
        # (badge JSON, star-history SVGs, CI YAML, e2e TypeScript), yet cost
        # 44,866 chunks — 40.0% of the incremental bill. Across all 19, 967
        # changed files mapped to 39 indexed entries owning 659 chunks, against
        # 112,081 re-embedded: 170x the actual change.
        #
        # The digest is not new identity machinery. `catalog._content_digest`
        # already stamps every entry with a hash of exactly what `read_body`
        # assembles, and `tests/unit/test_content_identity.py` pins that parity
        # — so an entry whose digest matches the one stored beside its chunks
        # is one whose embedded text is byte-identical.
        fresh, kept = _split_by_digest(con, candidates)
        _delete_entries(con, [entry_key(e) for e in fresh])
        # An entry deleted upstream keeps answering queries otherwise: whole-tap
        # deletion used to sweep it for free, and reuse is exactly what stops
        # that happening.
        _prune_stale_entries(con, changed_taps, {entry_key(e) for e in entries})

        added, failed_taps = _embed_and_store(con, fresh, tap_paths,
                                             on_progress=on_progress)
        # Only record a commit for a tap whose chunks actually landed. Recording
        # one for a tap that stored nothing makes every later non-forced run
        # treat it as already built and skip it — one transient rate limit would
        # otherwise leave the store permanently empty until `--force`.
        failed_safe = {t.replace("/", "__") for t in failed_taps}
        recorded = {safe: c for safe, c in commits.items()
                    if safe not in failed_safe}
        # Counted before the meta write, not after, so the total can be stamped
        # into `meta` — that is what lets every later `status()` skip the scan
        # (see `_chunk_total`). The build already paid for this count.
        total = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        _write_meta(con, {"version": INDEX_VERSION, "provider": prov,
                          "model": mdl, "dim": dim, "commits": recorded,
                          "chunks": total})
        con.commit()
        return {
            "entries": len({entry_key(e) for e in entries}),
            "chunks": total,
            "added": added,
            "taps": len(commits),
            "reindexed": changed_taps,
            "pruned": removed_taps,
            "reused": sorted(reused),
            # Entries inside a moved tap whose content had not changed. This is
            # the number the tap-level `reused` cannot show — a tap appears in
            # `reindexed` the moment its commit moves, and on real data most of
            # its entries are still untouched.
            "reused_entries": len(kept),
            "embedded_entries": len(fresh),
            "failed": sorted(failed_taps),
            "provider": prov,
            "model": mdl,
        }
    finally:
        con.close()


def export_shard(tap: str) -> dict:
    """One tap's vectors plus the provenance needed to validate them later.

    Embedding is the expensive half of the keyless tier — measured at ~1.2 s per
    chunk on CPU, so 74 minutes for 743 entries — while querying is milliseconds.
    A shard lets that cost be paid once in CI and downloaded by everyone else.

    The provenance fields are not decoration: vectors are only comparable inside
    the embedding space that produced them, so provider/model/dim have to travel
    with the rows, and the registry commit has to travel too or a stale shard
    would be indistinguishable from a current one.

    Raises :class:`BoostError` when the rows are present and unreadable, which is
    a different problem from having none — see below.
    """
    if not db_path().exists():
        return {"tap": tap, "chunks": []}
    # `vec_chunks` is a vec0 VIRTUAL table, so reading an embedding needs the
    # extension loaded: on a plain connection the join below raises `no such
    # module: vec0`, every time, for every tap. An earlier revision opened
    # plainly on the theory that export "reads ordinary tables" — true of
    # `chunks` and `meta`, false of the one relation holding the vectors — and
    # the resulting failure was swallowed into an empty shard. That is why no
    # scheduled `shards` run has ever produced an artifact. Fall back to a plain
    # connection anyway: it still serves a store whose vectors live in an
    # ordinary table, and it is what makes the distinction below observable
    # rather than an exception from the connect call.
    con = _connect()
    if con is None:
        try:
            con = sqlite3.connect(str(db_path()))
        except sqlite3.Error:
            return {"tap": tap, "chunks": []}
    try:
        meta = _read_meta(con)
        commits = meta.get("commits")
        commit = ""
        if isinstance(commits, dict):
            commit = str(commits.get(tap.replace("/", "__")) or "")
        # `chunks` alone, first, because it is an ordinary table and therefore
        # always readable. It answers the question the caller's error message
        # depends on: are there rows for this tap at all?
        expected = _tap_chunk_count(con, tap)
        chunks = []
        try:
            # `vec_raw` on a quantized store is an ordinary table, so this
            # join needs no extension at all — which is the failure this
            # function's docstring describes, gone rather than worked around.
            # Through `vid`, because a chunk no longer owns its vector — it
            # names one. Leaving this as `v.id = c.id` is the same shape whose
            # breakage this docstring already records as having killed two
            # scheduled `shards` runs, and it would fail the same way: rows for
            # a tap that has chunks, silently unjoinable.
            col = _vid_col(con)
            vt = ("vec_raw v ON v.id = c.%s" % col) if quantized(con) \
                else ("vec_chunks v ON v.rowid = c.%s" % col)
            rows = con.execute(
                "SELECT c.name, c.tap, c.path, c.kind, c.cix, c.snip, "  # noqa: S608  relation name from a literal pair
                "c.digest, v.embedding "
                "FROM chunks c JOIN %s WHERE c.tap = ? ORDER BY c.id" % vt,
                (tap,)).fetchall()
        except sqlite3.Error as exc:
            # Only a tap that HAS chunks can have unreadable ones. With none,
            # the vector relation not resolving says nothing about this tap —
            # it is the ordinary "nothing built here" case, and the caller's
            # "build them first" is the right answer.
            if not expected:
                return {"tap": tap, "chunks": []}
            raise _unreadable_vectors(tap, expected, exc) from exc
        if expected and not rows:
            # The join resolved but produced nothing for a tap that has chunks:
            # the vector rows are gone or unlinked. Still not "never built".
            raise _unreadable_vectors(tap, expected, None)
        for row in rows:
            name, ctap, path, kind, cix, snip, digest, emb = row
            chunks.append({
                "name": name, "tap": ctap, "path": path, "kind": kind,
                "cix": cix, "snip": snip,
                # The digest travels with the vector or the shard defeats its
                # own purpose: `_split_by_digest` reuses an entry only when the
                # stored digest matches the catalog's, so an imported chunk
                # without one is re-embedded on the very next build — paying
                # in CPU exactly what downloading the shard was meant to save.
                "digest": digest,
                # base64 so the shard is plain JSON and can be published as a
                # release artifact without a binary format of its own.
                "embedding": base64.b64encode(bytes(emb)).decode("ascii"),
            })
        return {"tap": tap, "commit": commit,
                "provider": meta.get("provider"), "model": meta.get("model"),
                "dim": meta.get("dim"), "version": INDEX_VERSION,
                "chunks": chunks}
    finally:
        con.close()


def _tap_chunk_count(con: sqlite3.Connection, tap: str) -> int:
    """How many chunk rows this tap has, or 0 when `chunks` is unreadable.

    Deliberately forgiving: a store with no `chunks` table has nothing built,
    which is the ordinary empty case rather than the corrupt one.
    """
    try:
        row = con.execute("SELECT COUNT(*) FROM chunks WHERE tap = ?",
                          (tap,)).fetchone()
    except sqlite3.Error:
        return 0
    return int(row[0]) if row else 0


def _unreadable_vectors(tap: str, expected: int,
                        exc: sqlite3.Error | None) -> BoostError:
    """The error for "the rows are there, and this process cannot read them".

    Kept apart from the empty case on purpose. Both used to surface as `no
    vectors for <tap>` with the hint `build them first with reindex --dense` —
    advice that is correct for an unbuilt store and a dead end for this one,
    because `reindex --dense` is what wrote the rows the message says are
    missing. Two scheduled `shards` runs died against that loop.
    """
    detail = ": %s" % exc if exc is not None else ""
    return BoostError(
        "%s has %d embedded chunk%s but its vectors cannot be read%s"
        % (tap, expected, "" if expected == 1 else "s", detail),
        hint="reading vectors needs the sqlite-vec extension — install the "
             "`rag` extra (`%s`); the rows themselves are intact, so no "
             "re-embedding is required" % install_extra())


def import_shard(shard: dict, commit: str) -> tuple[bool, str]:
    """Merge a prebuilt shard into this machine's store. ``(ok, reason)``.

    Refuses rather than degrades. A vector is only meaningful against others
    from the same embedding space, so a shard from a different provider, model
    or dimension cannot be mixed in: doing so would not raise, it would quietly
    return nonsense rankings, which is the worse failure. A shard whose commit
    does not match the tap as it stands now is refused for a different reason —
    accepting it would let `build()` mark that tap "reused" and never re-embed
    it, pinning the user to stale vectors indefinitely.
    """
    for field in ("provider", "model", "dim"):
        if shard.get(field) in (None, ""):
            return False, "shard is missing %s" % field
    if str(shard.get("commit") or "") != commit:
        return False, ("commit mismatch: shard %r, tap %r"
                       % (shard.get("commit"), commit))
    con = _connect()
    if con is None:
        return False, "no vector backend available"
    try:
        meta = _read_meta(con)
        if meta.get("version") not in (None, INDEX_VERSION):
            # The same wipe `build` does, for the same reason: `_ensure_schema`
            # is CREATE TABLE IF NOT EXISTS, so it cannot add v3's `digest`
            # column to a table built by an older boost, and the INSERT below
            # would fail per row with "table chunks has no column named
            # digest". On a real machine that is 449 shards reporting a sqlite
            # message about a column, where the honest answer is that the store
            # predates this format. Wiping loses nothing that was in use — a
            # stale-version store is already dead weight, refused by `ready()`
            # and wiped by `build()` on its next run.
            _wipe(con)
            meta = {}
        # An empty store has no opinion yet, so it adopts the shard's backend.
        if meta.get("provider"):
            for field in ("provider", "model", "dim"):
                if meta.get(field) != shard.get(field):
                    return False, ("%s mismatch: store %r, shard %r"
                                   % (field, meta.get(field), shard.get(field)))
        dim = int(shard["dim"])
        _ensure_schema(con, dim)
        # Replace, never append: re-importing must not double a tap's rows.
        _delete_taps(con, [str(shard.get("tap") or "")])
        mod = _load()
        for c in shard.get("chunks") or []:
            # The vector first, because the chunk row has to name it. Keying on
            # the blob is what lets an import share storage with rows already
            # here: a shard for a mirror registry stores no new vectors at all.
            vid = _vector_id(con, base64.b64decode(c["embedding"]))
            con.execute(
                "INSERT INTO chunks (name, tap, path, kind, cix, snip, digest,"
                " vid) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (c.get("name"), c.get("tap"), c.get("path"), c.get("kind"),
                 c.get("cix"), c.get("snip"),
                 # A shard published before the digest travelled has none, and
                 # None is the honest value: that tap re-embeds once, which is
                 # what it did before this existed. Never a placeholder — a
                 # wrong digest would suppress a real re-embed forever.
                 c.get("digest"), vid))
        commits = meta.get("commits")
        commits = dict(commits) if isinstance(commits, dict) else {}
        commits[str(shard.get("tap") or "").replace("/", "__")] = commit
        _write_meta(con, {"version": INDEX_VERSION,
                          "provider": shard.get("provider"),
                          "model": shard.get("model"), "dim": dim,
                          "commits": commits,
                          # Keep the recorded total true after a merge, or the
                          # next `status()` serves a stale number forever.
                          "chunks": con.execute(
                              "SELECT COUNT(*) FROM chunks").fetchone()[0]})
        con.commit()
        _ = mod          # extension loaded by _connect; kept for symmetry
        return True, "imported %d chunks" % len(shard.get("chunks") or [])
    except sqlite3.Error as exc:
        return False, "store error: %s" % exc
    finally:
        con.close()


def _indexed_taps(con: sqlite3.Connection) -> set:
    """Every tap name the vector index currently holds chunks for."""
    try:
        return {r[0] for r in con.execute("SELECT DISTINCT tap FROM chunks")}
    except sqlite3.DatabaseError:
        return set()          # no chunks table yet — nothing indexed, nothing stale


def _delete_matching(con: sqlite3.Connection, where: str,
                     params: tuple) -> int:
    """Drop the chunk rows matching ``where``, and their vectors. Rows hit.

    Deleting a chunk is three statements that must not drift apart, and the
    **order reversed** when vectors became shared. It used to drop the vectors
    first and the rows second, which was right while the two were one-to-one.
    Under dedup a vector may still be needed, so the rows go first and
    :func:`_gc_vectors` then asks which of their vectors nobody names any more.
    Asking first would count references that the very next statement removes:
    every shared vector would look live, survive the deletion, and never be
    revisited — because every sweep in this module is scoped through ``chunks``.

    Tap-level and entry-level deletion had this written out twice, which is one
    copy too many for a rule this easy to half-apply.

    ``where`` is a literal from this module, never caller data; the parameters
    are bound.
    """
    # `%` rather than `+`, to match every other interpolated statement in this
    # module: those are the shapes ruff's S608 is known to flag here, so the
    # suppression is one ruff actually consumes rather than an unused `noqa`
    # that RUF100 would then reject.
    col = _vid_col(con)
    rows = con.execute(
        "SELECT id, %s FROM chunks WHERE %s" % (col, where), params).fetchall()  # noqa: S608  literal clause
    if not rows:
        return 0
    con.execute("DELETE FROM chunks WHERE %s" % where, params)  # noqa: S608  same literal
    _gc_vectors(con, [r[1] for r in rows if r[1] is not None])
    return len(rows)


def _delete_entries(con: sqlite3.Connection,
                    keys: list[tuple[str, str]]) -> int:
    """Drop every chunk row for these ``(tap, path)`` entries. Returns rows hit.

    The entry-level counterpart to :func:`_delete_taps`, and it must stay
    row-scoped rather than content-scoped: two taps can ship a byte-identical
    file, so deleting by digest would take another tap's rows with it.
    """
    return sum(_delete_matching(con, "tap = ? AND path = ?", (tap, path))
               for tap, path in keys)


def _prune_stale_entries(con: sqlite3.Connection, taps: list[str],
                         live: set[tuple[str, str]]) -> int:
    """Drop rows in ``taps`` for entries the catalog no longer has.

    Whole-tap deletion used to do this for free: a changed tap was emptied and
    rebuilt, so an entry deleted upstream simply never came back. Reuse keeps
    the rows instead, which means a file removed from a registry would answer
    queries forever — the same silent-stale-row failure `_delete_taps`'s
    `removed_taps` sweep exists to prevent, one level down.
    """
    stale = [(tap, path) for tap in taps
             for (path,) in con.execute(
                 "SELECT DISTINCT path FROM chunks WHERE tap = ?", (tap,))
             if (tap, path) not in live]
    return _delete_entries(con, stale)


def _split_by_digest(con: sqlite3.Connection,
                     entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """Partition ``entries`` into ``(to_embed, already_stored)``.

    An entry is already stored when the store holds chunks for its
    ``(tap, path)`` **and every one of them** carries its current content
    digest. Every one, not any: a partially-written entry — an interrupted
    build, or one whose digest changed mid-run — would otherwise be reused
    with a mixture of two versions' vectors, which is worse than re-embedding
    because nothing later notices.

    An entry with no digest is never reused. `catalog._content_digest` stamps
    them at scan time, but a cache written before ``CACHE_FORMAT`` has none,
    and CLAUDE.md's rule is explicit: consumers degrade cleanly when ``content``
    is absent and **must never treat two absences as a match**. Two entries
    with no digest are not the same entry; they are two unknowns.
    """
    # Nothing to decide, and the early return is the common case rather than a
    # guard: on a build where no tap moved, `candidates` is empty, and without
    # this the store gets scanned end to end to answer a question nobody asked.
    if not entries:
        return [], []
    # Scoped to the taps actually in play, via the `chunks_tap` index. Reading
    # the whole table instead measured 3.75 s cold (0.17 s warm) against 0.08 s
    # for the nineteen largest taps and under 0.01 s for nineteen typical ones,
    # on a real 657,587-chunk store. The full read was also the wrong shape: it
    # grows with the store while the work grows with the drift.
    stored: dict[tuple[str, str], set] = {}
    for tap in sorted({e["tap"] for e in entries}):
        for path, digest in con.execute(
                "SELECT path, digest FROM chunks WHERE tap = ?", (tap,)):
            stored.setdefault((tap, path), set()).add(digest)
    to_embed, kept = [], []
    for e in entries:
        digest = e.get("content")
        have = stored.get(entry_key(e))
        if digest and have == {digest}:
            kept.append(e)
        else:
            to_embed.append(e)
    return to_embed, kept


def _delete_taps(con: sqlite3.Connection, taps: list[str]) -> None:
    """Drop every chunk row belonging to these taps, and their vectors."""
    for tap in taps:
        _delete_matching(con, "tap = ?", (tap,))


def _embed_and_store(con: sqlite3.Connection, entries: list[dict],
                     tap_paths: dict[str, Path] | None,
                     on_progress=None) -> tuple[int, set]:
    """Embed every chunk of ``entries``; returns ``(added, failed_taps)``.

    A batch the provider rejects (rate limit, quota, oversized input) yields no
    vectors. Its taps are reported back rather than silently dropped, so the
    caller can avoid recording a commit for a tap that stored nothing.
    """
    mod = _load()
    if mod is None:          # [rag] extra absent — nothing to serialize into
        # Report every tap as failed so the caller records no commits: marking
        # them built with zero vectors stored is what leaves the store
        # permanently empty. (callers fall back to BM25; see module docstring)
        return 0, {e["tap"] for e in entries}
    rows: list[tuple[dict, int, str]] = []   # (entry, chunk_ix, text)
    for e in entries:
        for ci, text in enumerate(_chunk_texts(e, tap_paths)):
            rows.append((e, ci, text))

    # Embed each DISTINCT text once. Registries mirror each other, so one text
    # arrives many times in a single build: 42.9% of 750,416 chunks on a real
    # 460-tap install are repeats, worst case 1,464 identical copies. The
    # provider is deterministic, so the copies were being bought at full price
    # for a byte-identical vector — and `retrieve_any` runs `dedupe_by_content`
    # on every retrieval path, so they were discarded before reaching a result
    # slot. Insertion below is still per row, because `chunks.tap` is what
    # scopes tap deletion and collapsing rows would strand a tap's vectors.
    order: list[str] = []
    seen: set[str] = set()
    for _e, _ci, text in rows:
        if text not in seen:
            seen.add(text)
            order.append(text)

    vec_of: dict[str, object] = {}
    if on_progress is not None:
        # Reported before the first request, so the size of the job is known
        # up front rather than inferred from how long it has already taken.
        on_progress(0, len(order))
    for start in range(0, len(order), _BATCH):
        batch = order[start:start + _BATCH]
        vecs = embed.embed(batch, input_type="document")
        if vecs and len(vecs) == len(batch):
            vec_of.update(zip(batch, vecs, strict=True))
        # else: taps are attributed per row below, not per batch — but the
        # progress count still advances, or a run with a few rejected batches
        # would appear to stall.
        if on_progress is not None:
            on_progress(min(start + _BATCH, len(order)), len(order))

    added = 0
    failed_taps: set = set()
    # Durability, not speed. Every row used to land in one transaction that
    # committed only after the last one, so interrupting a three-hour build —
    # or losing the machine to a sleep or an OOM — threw away every vector it
    # had paid for. Committing as the rows accumulate keeps the work, and
    # re-running is still correct because `_delete_taps` has already removed
    # each changed tap's old rows, so a partial store is replaced rather than
    # doubled.
    since_commit = 0
    # Which vector row each distinct text landed in. `_vector_id` would answer
    # the same from the index, so this only saves the probe — but it saves it
    # once per repeated chunk, which on a real install is 39.7% of them.
    vid_of: dict[str, int] = {}
    for e, ci, text in rows:
        vec = vec_of.get(text)
        if vec is None:
            # Every tap owning a copy of a text the provider rejected, not just
            # whichever copy happened to sit in the failed batch.
            failed_taps.add(e["tap"])
            continue
        vid = vid_of.get(text)
        if vid is None:
            vid = _vector_id(con, mod.serialize_float32(vec))
            vid_of[text] = vid
        # One `chunks` row per copy, still: tap deletion is scoped through
        # `chunks.tap`, so collapsing the rows would strand a tap's vectors.
        # Only the *storage* behind them is shared.
        con.execute(
            "INSERT INTO chunks (name, tap, path, kind, cix, snip, digest, vid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (e["name"], e["tap"], e["skill_md"],
             e.get("kind", "skill"), ci, text[:200].strip(),
             # None where the catalog has no digest, which `_split_by_digest`
             # then refuses to reuse — the honest answer for a cache written
             # before CACHE_FORMAT stamped one.
             e.get("content"), vid))
        added += 1
        since_commit += 1
        if since_commit >= _COMMIT_EVERY:
            con.commit()
            since_commit = 0
    con.commit()
    return added, failed_taps


def quantize() -> dict | None:
    """Convert an existing float32 store to the two-stage layout, in place.

    Offline and free: it re-reads vectors the user already paid to embed and
    re-encodes them locally. No provider is called, no text is re-chunked, and
    nothing is lost — `vec_raw` receives the *same* float32 blobs `vec_chunks`
    held, so dropping `vec_chunks` relocates the data rather than discarding it.

    It costs disk, in two ways worth stating plainly. While it runs the copy
    sits beside the original, so the file grows to roughly twice the store
    before the ``DROP`` and ``VACUUM``. And it does not come all the way back:
    an ordinary table pays overflow-page overhead on 4 KB blobs that vec0's
    packed storage does not, so `vec_raw` lands ~12% larger than the
    `vec_chunks` it replaces, and the binary index adds its own 114 MB.
    Measured end to end on a real 750,416-chunk store: **3.40 GB -> 3.87 GB**,
    a 14% permanent increase, in 1360 s. That is the price of the 19-27x query
    speedup, and it is a trade rather than a free win.

    Returns None when there is nothing to do (no store, no backend, a
    non-quantizable width, or a store already converted).
    """
    if not db_path().exists():
        return None
    con = _connect()
    if con is None:
        return None
    try:
        meta = _read_meta(con)
        dim = meta.get("dim")
        if not isinstance(dim, int) or not _quantizable(dim):
            return None
        if quantized(con) or not _has_table(con, "vec_chunks"):
            return None
        before = _chunk_total(con, {}, exact=True)[0] or 0
        _ensure_schema(con, dim)
        con.execute("INSERT INTO vec_raw (id, embedding) "
                    "SELECT rowid, embedding FROM vec_chunks")
        con.execute("INSERT INTO vec_chunks_bin (rowid, embedding) "
                    "SELECT rowid, vec_quantize_binary(vec_f32(embedding)) "
                    "FROM vec_chunks")
        moved = con.execute("SELECT COUNT(*) FROM vec_raw").fetchone()[0]
        # Verify before destroying. A short copy means the drop below would be
        # the one step in this function that loses vectors, and re-embedding
        # 750,416 chunks is a bill, not an inconvenience.
        if moved != before:
            con.rollback()
            raise BoostError(
                "quantize copied %d of %d vectors — store left unchanged"
                % (moved, before),
                hint="rebuild instead: `boost reindex --dense --force`",
                wrap=True)
        con.execute("DROP TABLE IF EXISTS vec_chunks")
        _write_meta(con, {"chunks": before})
        con.commit()
    finally:
        con.close()
    # Outside the transaction: VACUUM cannot run inside one, and without it the
    # freed float32 pages stay allocated to the file.
    con2 = _connect()
    if con2 is not None:
        try:
            con2.execute("VACUUM")
        except sqlite3.DatabaseError:
            pass            # a bigger file is a cosmetic loss, not a failure
        finally:
            con2.close()
    return {"chunks": before, "bytes": db_path().stat().st_size}


def deduplicate() -> dict | None:
    """Collapse byte-identical vectors so the store holds one copy of each.

    Offline and free, the posture :func:`quantize` established: every input is
    already on disk, so this re-*keys* vectors rather than re-embedding them.
    No provider is called and no text is re-chunked. It is an in-place
    migration rather than an ``INDEX_VERSION`` bump for the reason this module
    states above the constant — v3's bump charged every user a full re-embed
    and was meant to be the last one — and reclaiming disk is not a reason to
    go back on that, even where the embedder is free.

    **Measured on a real 657,587-chunk / 384-d store**: the vector rows collapse
    to 396,638 distinct — 39.7% repeats. `vec_raw` is 1,287.6 MB and
    `vec_chunks_bin` 45.1 MB of a 1,634 MB file, so vectors are 81.6% of it;
    deduplicating them saves 529 MB, and the `vid` column plus two indexes take
    some back, for **1,634 -> ~1,140 MB, 1.43x whole-store**. On a 1024-d store,
    where vectors are ~90% of the file, it lands nearer 1.6x.

    The canonical row for a cluster is its **lowest id**, which is why nothing
    is rewritten: that row is already in `vec_raw` and `vec_chunks_bin` at that
    rowid, so the migration only redirects `chunks.vid` and deletes the copies.

    Three refusals, all before anything is destroyed, because a wrong answer
    here is silent — a chunk pointing at a vector that is gone simply stops
    being findable, and nothing counts it:

    * orphan vectors are swept first, or they would be counted as distinct and
      make the arithmetic below refuse a store that is merely untidy;
    * the surviving vector count must equal the number of distinct hashes;
    * every chunk must still resolve to a vector row.

    Returns None when there is nothing to do (no store, no backend, no recorded
    width, or a store already deduplicated).
    """
    if not db_path().exists():
        return None
    con = _connect()
    if con is None:
        return None
    try:
        meta = _read_meta(con)
        dim = meta.get("dim")
        if not isinstance(dim, int):
            # No recorded width means no store this function can reason about;
            # `quantize` refuses the same case for the same reason.
            return None
        _ensure_schema(con, dim)
        tbl, key = ("vec_raw", "id") if quantized(con) else ("vec_chunks", "rowid")
        if not _has_table(con, tbl):
            return None
        # Everything already hashed is already distinct — `vectors.hash` is
        # UNIQUE, so two hashed rows cannot hold the same bytes. Duplicates
        # therefore live only among the rows `_adopt_vectors` left unhashed,
        # and this probe is what keeps the pass from re-reading 1.3 GB of
        # blobs on every `boost reindex --dense` to discover it has nothing to
        # do. It is a b-tree descent, not a heuristic.
        pending = {int(r[0]) for r in con.execute(
            "SELECT vid FROM vectors WHERE hash IS NULL")}
        if not pending:
            return None
        _gc_orphan_vectors(con)
        before = int(con.execute("SELECT COUNT(*) FROM %s" % tbl).fetchone()[0])  # noqa: S608  name from a literal pair
        # Seeded with what is already known, so an unhashed row can collapse
        # onto a vector a later build had already stored under its hash.
        canonical: dict[bytes, int] = {
            bytes(h): int(vid) for vid, h in con.execute(
                "SELECT vid, hash FROM vectors WHERE hash IS NOT NULL")}
        dupes: list[tuple[int, int]] = []
        for vid, blob in con.execute(
                "SELECT %s, embedding FROM %s ORDER BY %s"  # noqa: S608  names from a literal pair
                % (key, tbl, key)):
            if vid not in pending:
                continue
            pending.discard(vid)
            h = hashlib.sha256(bytes(blob)).digest()
            keep = canonical.get(h)
            if keep is None:
                canonical[h] = vid
                # Backfilling the hash is what makes the saving persist: a row
                # adopted with a NULL hash is invisible to `_vector_id`, so the
                # next build would store its own copy all over again.
                con.execute("UPDATE vectors SET hash = ? WHERE vid = ?",
                            (h, vid))
            else:
                dupes.append((vid, keep))
        # An identity row the scan never reached names no vector at all. Left
        # alone it would keep the probe above answering "there is work to do"
        # forever, so a full pass would run on every reindex; the `dangling`
        # check below still refuses if a chunk was relying on it.
        _drop_vectors(con, sorted(pending))
        for vid, keep in dupes:
            con.execute("UPDATE chunks SET vid = ? WHERE vid = ?", (keep, vid))
        _drop_vectors(con, [vid for vid, _keep in dupes])
        after = int(con.execute("SELECT COUNT(*) FROM %s" % tbl).fetchone()[0])  # noqa: S608  name from a literal pair
        dangling = int(con.execute(
            "SELECT COUNT(*) FROM chunks c WHERE NOT EXISTS "
            "(SELECT 1 FROM vectors v WHERE v.vid = c.vid)").fetchone()[0])
        if after != len(canonical) or dangling:
            con.rollback()
            raise BoostError(
                "deduplicate left %d of %d vectors and %d unresolved chunk%s — "
                "store left unchanged"
                % (after, len(canonical), dangling,
                   "" if dangling == 1 else "s"),
                hint="rebuild instead: `boost reindex --dense --force`")
        con.commit()
    finally:
        con.close()
    # Outside the transaction: VACUUM cannot run inside one, and without it the
    # pages the duplicates held stay allocated to the file — which is the whole
    # point of this pass. Only when something was actually freed: a VACUUM
    # rewrites the entire database, which on the 1.6 GB store this exists for
    # is minutes of I/O to reclaim nothing.
    if before > after:
        con2 = _connect()
        if con2 is not None:
            try:
                con2.execute("VACUUM")
            except sqlite3.DatabaseError:
                pass        # a bigger file is a cosmetic loss, not a failure
            finally:
                con2.close()
    return {"vectors": after, "freed": before - after,
            "bytes": db_path().stat().st_size}


def _expand(con: sqlite3.Connection, ranked: list[tuple[int, float, bytes]],
            pool: int, taps: list[str] | None = None,
            ) -> list[tuple[int, float, bytes]]:
    """Turn ranked *vectors* into the ranked *chunk rows* that name them.

    One vector now backs many chunks, so this is where the store's compression
    is undone for the caller — `retrieve` still reduces over chunk rows and
    must not learn about `vid`.

    Two bounds, and both matter. :data:`MAX_PER_VECTOR` is applied **in SQL**,
    through a window rather than in Python, because the cluster this exists for
    is 1,464 chunks behind one vector on a real store: reading them all in
    order to keep three is the shape the cap was written to avoid, one level
    down. And the walk stops at ``pool``, so the rows that fill it are the
    nearest ones and a vector short of the cap costs nothing.

    On a store that predates the relation :func:`_vid_col` reads ``id``, each
    vector has exactly one chunk, and both bounds are no-ops — the same rows
    the previous shape returned.

    ``taps`` narrows the chunks to those taps *before* the cap picks its
    three, for :func:`_knn_scoped`: a vector behind 1,464 chunks in two taps
    otherwise keeps its three lowest ids, and a scope holding the 4th has none.
    """
    if not ranked:
        return []
    col = _vid_col(con)
    ids = [vid for vid, _d, _k in ranked]
    holes = ",".join("?" * len(ids))
    scope = "" if taps is None else " AND tap IN (%s)" % ",".join("?" * len(taps))
    per_vector: dict[int, list[int]] = {}
    for cid, vid in con.execute(
            "SELECT id, vid FROM (SELECT id AS id, %s AS vid, ROW_NUMBER() "  # noqa: S608  column name from _vid_col; ids and taps are bound
            "OVER (PARTITION BY %s ORDER BY id) AS rn FROM chunks "
            "WHERE %s IN (%s)%s) WHERE rn <= ?"
            % (col, col, col, holes, scope),
            (*ids, *(taps or ()), MAX_PER_VECTOR)):
        per_vector.setdefault(vid, []).append(cid)
    out: list[tuple[int, float, bytes]] = []
    for vid, dist, vkey in ranked:
        for cid in per_vector.get(vid, ()):
            if len(out) >= pool:
                return out
            out.append((cid, dist, vkey))
    return out


def _knn(con: sqlite3.Connection, qblob: bytes, pool: int,
         reach: dict | None = None) -> list[tuple[int, float, bytes]]:
    """``(chunk_id, cosine_distance, vector_key)`` for the nearest chunks.

    ``reach``, when given, gets two facts a caller cannot read off the rows:
    ``end`` (the store ran out of vectors before the fetch did) and
    ``clamped`` (:data:`VEC0_K_MAX` cut the fetch short of what ``pool``
    asked for). A short answer that is not ``end`` is not the whole store.

    ``vector_key`` identifies the *embedding*, not the row: byte-identical
    vectors share one key, which is what :data:`MAX_PER_VECTOR` caps on.

    Two-stage on a quantized store, one stage on a legacy one, and the answer
    is the same either way — which is the whole point. `vec0` has no ANN index,
    so a float32 `MATCH` computes a distance against every vector in the store:
    on a real 750,416-chunk / 1024-d install that is 3.08 GB read and 28.2 s of
    arithmetic **per query**, and it was ~85% of a 33.9 s `boost search`.

    Binary quantization makes the same comparison 32x smaller — one bit per
    dimension, 128 bytes instead of 4096, 114 MB instead of 3.08 GB — and
    Hamming distance over it is a popcount. That pass alone takes 0.70 s, but
    it is an *approximation*: measured against a full float32 scan it recovers
    only 0.667 of the true top 60, which is a quality regression no amount of
    speed pays for.

    So it is a filter, not an answer. The 2048 nearest binary candidates are
    re-ranked on their exact float32 vectors, which restores the true ordering
    — measured recall@60 of **1.000**, the same rows in the same order — for
    0.35 s more. Together: 28.2 s -> 1.05 s, 27x, with identical results.
    """
    if quantized(con):
        want = max(pool, RESCORE_POOL)
        limit = min(want, VEC0_K_MAX)
        cand = [r[0] for r in con.execute(
            "SELECT rowid FROM vec_chunks_bin "
            "WHERE embedding MATCH vec_quantize_binary(vec_f32(?)) "
            "ORDER BY distance LIMIT ?",
            (qblob, limit))]
        if reach is not None:
            reach.update(end=len(cand) < limit, clamped=limit < want)
        if not cand:
            return []
        # Exact cosine over the candidates only. `vec_raw` is an ordinary
        # rowid-keyed table precisely so this `IN` is an index lookup; the same
        # clause against a vec0 table plans as a full scan (see _ensure_schema).
        #
        # The embedding comes back too, and it is not waste: hashing it is what
        # lets `retrieve` tell "60 entries that each matched something" from
        # "60 copies of one paragraph". The bytes were already read to compute
        # the distance, so the only new cost is one sha256 per candidate.
        # No LIMIT, and that is the point: sqlite computes a distance for all
        # `cand` rows either way — a LIMIT only truncates what it hands back.
        # Truncating here is what let one cluster own the pool. The largest on
        # a real store is 1,464 copies of one pasted paragraph, so a 480-row
        # cut was 480 copies of it and the page had nothing else to rank.
        rows = con.execute(
            "SELECT id, vec_distance_cosine(embedding, ?) AS d, embedding "  # noqa: S608  interpolates only `?` placeholders
            "FROM vec_raw WHERE id IN (%s) ORDER BY d"
            % ",".join("?" * len(cand)), (qblob, *cand)).fetchall()
        # Thin to `pool` while letting no single embedding take more than
        # MAX_PER_VECTOR of it. Rows arrive sorted, so the copies that survive
        # are the nearest ones and the slots freed go to the next *distinct*
        # vector rather than to the next copy of this one.
        #
        # On a deduplicated store this cap is already structural — one row per
        # distinct vector — and the hash costs one sha256 over bytes that were
        # read anyway. It stays because it is what still thins a store that has
        # not run `deduplicate()` yet, where the copies are real rows.
        ranked: list[tuple[int, float, bytes]] = []
        per: dict[bytes, int] = {}
        for rid, dist, blob in rows:
            if len(ranked) >= pool:
                break
            vkey = hashlib.sha256(blob).digest()[:16]
            if per.get(vkey, 0) >= MAX_PER_VECTOR:
                continue
            per[vkey] = per.get(vkey, 0) + 1
            ranked.append((rid, dist, vkey))
    else:
        # Legacy float32 layout: no separate blob table, so there is nothing
        # cheap to hash and each vector row becomes its own group. Correct
        # rather than clever — this path exists for widths `bit[N]` cannot take
        # and no real store is on it.
        limit = min(pool, VEC0_K_MAX)
        ranked = [(rid, dist, b"%d" % rid) for rid, dist in con.execute(
            "SELECT rowid, distance FROM vec_chunks "
            "WHERE embedding MATCH ? ORDER BY distance LIMIT ?",
            (qblob, limit)).fetchall()]
        if reach is not None:
            reach.update(end=len(ranked) < limit, clamped=limit < pool)
    return _expand(con, ranked, pool)


#: The most chunks :func:`retrieve` scores exactly for a caller that narrows
#: the corpus (``entries``: ``--tap``, ``--owner``, MCP ``tap``/``owner``).
#: Above it the scope is searched like the whole store and its rows filtered
#: out of the answer, as before. Measured in :func:`_knn_scoped`'s docstring.
SCOPE_EXACT_MAX = 65536


def _scope_size(con: sqlite3.Connection, taps: list[str], cap: int) -> int:
    """How many chunks ``taps`` hold, counted no further than ``cap``.

    A bounded probe on the ``chunks_tap`` index. ``COUNT(*)`` over the scope
    would read every row of a large tap only to learn it is too large.
    Measured at 1.3-1.8 ms for every tap of a 487-tap store at once.
    """
    return int(con.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM chunks WHERE tap IN (%s) LIMIT ?)"  # noqa: S608  interpolates only `?` placeholders
        % ",".join("?" * len(taps)), (*taps, cap)).fetchone()[0])


def _narrows(con: sqlite3.Connection, taps: list[str]) -> bool:
    """Whether the store holds a chunk outside ``taps``.

    `boost chat` hands :func:`retrieve` every entry it knows. That scope is the
    whole store, and scoring it exactly would trade the two-stage pass for a
    full scan to answer the same question. Called only once the scope is
    known to be small, so a store it covers is small too and the probe is
    bounded by :data:`SCOPE_EXACT_MAX`.
    """
    return con.execute(
        "SELECT 1 FROM chunks WHERE tap NOT IN (%s) LIMIT 1"  # noqa: S608  interpolates only `?` placeholders
        % ",".join("?" * len(taps)), taps).fetchone() is not None


#: Embeddings hashed per round trip while :func:`_knn_scoped` thins its ranking.
_HASH_BATCH = 512


def _knn_scoped(con: sqlite3.Connection, qblob: bytes, pool: int,
                taps: list[str], reach: dict | None = None,
                ) -> list[tuple[int, float, bytes]]:
    """:func:`_knn` over the chunks of ``taps`` only, every vector scored exactly.

    A global KNN filtered afterwards answers a narrowed search with whatever
    of the scope sat in the store's nearest ``pool``: two of a tap's rows, or
    none, and ``retrieve_filtered`` widened round after round to find more,
    re-embedding the query each time. Scoring the scope's own vectors is exact
    and finishes in one pass, so ``reach`` reports ``end`` once the scope's
    vectors are all ranked.

    It keeps :data:`VEC0_K_MAX` vectors at most, as :func:`_knn` does, and
    reports ``clamped`` when that is less than ``pool``. Not for the same
    reason: every vector id it keeps is bound into :func:`_expand`'s ``IN``
    and every chunk id into ``retrieve``'s, and `retrieve_filtered` widens
    ``k`` to 16,384, a pool of 131,072. Unclamped, a 55,997-chunk scope at a
    pool of 40,000 raised "too many SQL variables" (SQLite's limit: 32,766).

    The thinning is :func:`_knn`'s, applied inside the scope: at most
    :data:`MAX_PER_VECTOR` per byte-identical embedding, and per vector the
    scope's own chunks (:func:`_expand` with ``taps``).

    Measured on a 2,717,866-chunk, 384-d store over 487 taps (chunks per tap:
    median 348, p90 2,461, p99 17,773; one tap of 102,716 is past
    :data:`SCOPE_EXACT_MAX`). This call alone: 0.2-0.7 s on a cold cache up to
    31,417 chunks and 4.15 s at 55,997, and at most 0.06 s warm, against
    0.33 s for a warm whole-store pass. End to end, `boost search --tap`, warm:
    JetBrains/skills (1,184 chunks) 3.53 s -> 0.50 s, trailofbits/skills on
    a CJK query 2.44 s -> 0.51 s with 15 rows where it found 6, the
    55,997-chunk tap 2.10 s -> 0.61 s, `--owner trailofbits` 0.98 s -> 0.48 s.
    An unnarrowed search does not come here, and its output is byte-identical.
    """
    col = _vid_col(con)
    holes = ",".join("?" * len(taps))
    # Distances first, without the blobs: the sort then holds 16 bytes a row,
    # not a whole embedding. Blobs are read again below only for the rows the
    # walk reaches, to hash them.
    scored = con.execute(
        "SELECT r.id, vec_distance_cosine(r.embedding, ?) AS d FROM vec_raw r "  # noqa: S608  column name from _vid_col; taps are bound
        "WHERE r.id IN (SELECT %s FROM chunks WHERE tap IN (%s)) "
        "ORDER BY d, r.id" % (col, holes), (qblob, *taps)).fetchall()
    limit = min(pool, VEC0_K_MAX)
    ranked: list[tuple[int, float, bytes]] = []
    per: dict[bytes, int] = {}
    walked = 0
    while walked < len(scored) and len(ranked) < limit:
        batch = scored[walked:walked + _HASH_BATCH]
        blobs = dict(con.execute(
            "SELECT id, embedding FROM vec_raw WHERE id IN (%s)"  # noqa: S608  interpolates only `?` placeholders
            % ",".join("?" * len(batch)), [vid for vid, _d in batch]))
        for vid, dist in batch:
            walked += 1
            blob = blobs.get(vid)
            if blob is None:
                # Deleted since the scoring read: a build or shard import
                # committed between this search's two statements.
                continue
            vkey = hashlib.sha256(blob).digest()[:16]
            if per.get(vkey, 0) >= MAX_PER_VECTOR:
                continue
            per[vkey] = per.get(vkey, 0) + 1
            ranked.append((vid, dist, vkey))
            if len(ranked) >= limit:
                break
    # One past the pool, so a cut is visible: a vector backs a chunk in each
    # scoped tap holding its text, and a walk that reached the last vector
    # has not reached the last row when `_expand` cut some.
    rows = _expand(con, ranked, pool + 1, taps)
    if reach is not None:
        reach.update(end=walked >= len(scored) and len(rows) <= pool,
                     clamped=limit < pool)
    return rows[:pool]


def entry_vectors(entry_keys: list[tuple[str, str]],
                  ) -> dict[tuple[str, str], bytes]:
    """Raw float32 embedding for each entry's first chunk, keyed by ``(tap, path)``.

    Feeds `rag.collapse_near_duplicate_hits`, whose clustering needs one
    representative vector per *entry* rather than per chunk. The lowest-``cix``
    chunk is that representative: `rag.chunk` always emits the name+description
    chunk first, which is enough signal to place a translation or a paraphrase
    near its original without reading the rest of the body.

    Only a quantized store answers this cheaply: `vec_raw` is a plain
    rowid-keyed table, so looking vectors up by id is an index probe (see
    `_knn`'s comment on why the same lookup against a `vec0` table plans as a
    full scan instead). A legacy float32 store returns ``{}``, and near-dup
    collapsing degrades to a no-op there — the same way every other feature on
    that path degrades, rather than paying a full-scan cost per entry.
    """
    if not entry_keys:
        return {}
    con = _connect()
    if con is None:
        return {}
    try:
        if not quantized(con):
            return {}
        col = _vid_col(con)
        vids: dict[tuple[str, str], int] = {}
        for tap, path in entry_keys:
            row = con.execute(
                "SELECT %s FROM chunks WHERE tap = ? AND path = ? "  # noqa: S608  col is a literal from _vid_col; tap/path are bound
                "ORDER BY cix LIMIT 1" % col, (tap, path)).fetchone()
            if row is not None and row[0] is not None:
                vids[(tap, path)] = row[0]
        if not vids:
            return {}
        ids = sorted(set(vids.values()))
        rows = con.execute(
            "SELECT id, embedding FROM vec_raw WHERE id IN (%s)"  # noqa: S608  interpolates only `?` placeholders; ids are bound
            % ",".join("?" * len(ids)), ids).fetchall()
        blobs = dict(rows)
        return {key: blobs[vid] for key, vid in vids.items() if vid in blobs}
    finally:
        con.close()


def _live_entries(entries: list[dict] | None,
                  taps: set[str]) -> dict[tuple[str, str], dict]:
    """``entry_key -> entry`` for every row a hit may still be served from.

    The filter is load-bearing: the store only syncs on a dense build, so it
    can hold rows for a file since removed and for a tap since untapped. But
    with no corpus handed in, only the candidates' own ``taps`` can supply a
    match, so only those — the configured ones — are read. Reading every
    catalogue instead (:func:`catalog.all_entries`) was 213 ms of a ~0.95 s
    hybrid search over 471 taps, to check a pool spanning 56-98 of them.
    """
    if entries is None:
        entries = catalog.tap_entries(taps.__contains__) or []
    return {entry_key(e): e for e in entries}


def retrieve(query: str, k: int = 60, kind: str | None = None,
             entries: list[dict] | None = None,
             report: dict | None = None) -> list[Hit] | None:
    """Top-k dense hits for ``query``, or None to signal 'fall back to BM25'.

    ``report``, when given, gets :func:`_knn`'s ``end`` and ``clamped``. Fewer
    than ``k`` hits is not the end of the store on its own: each hit is
    reduced from up to ``_POOL`` chunks, and past ``k = 512`` the chunk fetch
    is clamped at :data:`VEC0_K_MAX`.
    """
    if not ready():
        return None
    qv = embed.embed([query], input_type="query")
    if not qv:
        return None
    mod = _load()
    con = _connect()
    if con is None or mod is None:
        return None
    try:
        pool = max(k * _POOL, 200)
        qblob = mod.serialize_float32(qv[0])
        scope = (sorted({str(e.get("tap") or "") for e in entries})
                 if entries is not None else None)
        try:
            if (scope is not None and quantized(con)
                    and _scope_size(con, scope, SCOPE_EXACT_MAX + 1)
                    <= SCOPE_EXACT_MAX and _narrows(con, scope)):
                knn = _knn_scoped(con, qblob, pool, scope, report)
            else:
                knn = _knn(con, qblob, pool, report)
        except sqlite3.OperationalError:
            # Some sqlite3/sqlite-vec combinations (observed on Windows)
            # reject this exact query shape ("a LIMIT or 'k = ?' constraint
            # is required") despite the bound LIMIT above — dense retrieval
            # is genuinely unusable here, so fall back to BM25 rather than
            # crash the search command.
            return None
        if not knn:
            return []
        by_id = {r[0]: (r[1], r[2], r[3], r[4]) for r in con.execute(
            "SELECT id, tap, path, kind, snip FROM chunks WHERE id IN (%s)"  # noqa: S608  interpolates only `?` placeholders; ids are bound params
            % ",".join("?" * len(knn)), [rid for rid, _d, _v in knn])}
    finally:
        con.close()

    live = _live_entries(entries, {meta[0] for meta in by_id.values()})
    best: dict[tuple[str, str], tuple[float, str]] = {}
    # Which embedding won each entry its score. An entry that also matched on
    # a chunk of its own keeps *that* pairing, because `best` only records the
    # winner — so capping below never costs an entry a hit it earned itself.
    won_by: dict[tuple[str, str], bytes] = {}
    for rid, dist, vkey in knn:
        meta = by_id.get(rid)
        if meta is None:
            continue
        tap, path, ckind, snip = meta
        if kind is not None and ckind != kind:
            continue
        key = (tap, path)
        if key not in live:
            continue
        score = 1.0 - dist                       # cosine distance -> similarity
        prev = best.get(key)
        if prev is None or score > prev[0]:
            best[key] = (score, snip)
            won_by[key] = vkey
    # Tie-break on the displayed name (see rag.retrieve for why).
    ranked = sorted(best.items(),
                    key=lambda kv: (-kv[1][0], live[kv[0]]["name"], kv[0]))
    hits: list[Hit] = []
    seen_vec: dict[bytes, int] = {}
    for key, (score, snip) in ranked:
        if len(hits) >= k:
            break
        # The cap, and the reason the sort above is not enough on its own:
        # byte-identical vectors produce a byte-identical distance, so every
        # entry sharing one arrives with the *same* score and the tie-break
        # decides the page alphabetically. Measured on a real store, one
        # 1,464-copy cluster took 60 of 60 slots that way. Skipping past the
        # cap rather than truncating keeps the page full: the freed slots go
        # to the next entries that matched on something else.
        vkey = won_by[key]
        if seen_vec.get(vkey, 0) >= MAX_PER_VECTOR:
            continue
        seen_vec[vkey] = seen_vec.get(vkey, 0) + 1
        hits.append({"entry": live[key], "score": score,
                     "snippet": snip})  # type: ignore[typeddict-item]
    return hits
