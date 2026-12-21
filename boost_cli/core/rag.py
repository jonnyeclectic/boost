# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Full-content retrieval over tapped skills/rules/workflows (RAG — Phase 1).

Pure stdlib. Where `catalog.search` scores only an item's name + one-line
description + frontmatter, this indexes the *whole* body of every item and
ranks it with BM25, then optionally reranks the shortlist through the
`core.ai` bridge. See docs/rag-architecture.md.

The index is persisted at ``~/.boost/cache/rag_index.json`` and refreshed
per-tap, keyed on the git commit each tap cache was built from, so the
expensive step — reading and chunking thousands of files — happens once and
again only when a tap actually changes.

Everything degrades: no index -> callers fall back to ``catalog.search``;
no AI -> the BM25 order is returned as-is.
"""
from __future__ import annotations

import array
import contextlib
import gc
import hashlib
import json
import math
import operator
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from typing import cast

try:  # TypedDict lives in typing on 3.9+, kept optional for safety
    from typing import TypedDict
except ImportError:  # pragma: no cover - 3.9+ always has it
    TypedDict = None  # type: ignore

from ..errors import BoostError
from . import (
    ai,
    builtin,
    catalog,
    config,
    frontmatter,
    gitutil,
    jsonstate,
    paths,
    registry,
    typedvalue,
    util,
)

# v2: `snip` stores a larger head of the matched chunk (not just SNIP_WIDTH
# chars) so `retrieve` can window it onto the query terms; bump forces a
# one-time reindex.
# v7: postings interns term text into its own `terms` table instead of
# repeating it on every posting row — see `_write_postings`; bump forces a
# one-time reindex so every store gets the smaller layout.
# v8: `tokenize` folds `SYMBOL_ALIASES` (c++ -> cpp, c# -> csharp, ...), so a
# v7 store holds neither the aliased tokens nor the documents that would carry
# them; bump forces the one-time re-tokenize that makes `boost search 'C++'`
# reach the entries spelling it that way. `build` reuses a tap only when
# `_load_raw` returned an index, and a version mismatch returns None — so the
# bump re-indexes every tap rather than half of them.
# v10: each term's posting list is ONE delta+varint blob
# (`postings(term_id INTEGER PRIMARY KEY, plist BLOB)`) instead of one row per
# posting — see `_encode_plist`. Measured on a real store (20,108,624 postings
# over 251,864 terms): 563.7 MB -> 59.3 MB on disk, and the golden queries'
# postings read in 1.17 s instead of 3.31 s; `scripts/measure_keyword_index.py`
# re-derives the table. A v9 file read by the v10 reader would decode row
# integers as blobs, so the bump is what keeps the two from ever meeting.
# v11: `tokenize` folds Unicode first (`fold_text`: casefold, NFKD, combining
# marks dropped), so `résumé` in NFC, in NFD and `resume` are one term. A v10
# store split NFC `résumé` into `sum` and NFD into `re`+`sume`, so it holds
# none of the folded terms a v11 query asks for.
INDEX_VERSION = 11
ENGINE = "bm25"

# Chunking defaults (documented in docs/rag-architecture.md §4).
CHUNK_CHARS = 1000
OVERLAP = 150
MAX_CHUNKS = 40

# Width of the passage surfaced for display + rerank context, and how much of
# the matched chunk is stored to center that window on. SNIP_STORE bounds index
# growth: a match in the chunk's first half still lands in the window; storing
# the whole chunk instead bloated the index ~70%.
SNIP_WIDTH = 200
SNIP_STORE = 500

# BM25 parameters (§6a). Exposed in the persisted `params` so they are
# tunable without a format change.
K1 = 1.2
B = 0.75

# A deliberately tiny stopword list — full-content indexing already dilutes
# common words, so we only drop the most frequent glue.
_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "with",
    "is", "are", "be", "this", "that", "it", "as", "at", "by", "from",
    "your", "you", "can", "will", "if", "when", "how",
})


class Hit(TypedDict, total=False):  # type: ignore[misc]
    entry: dict     # the live catalog entry (name, tap, kind, skill_md, ...)
    score: float    # BM25 relevance (higher = better)
    snippet: str    # best-matching passage, for display + rerank context
    content: str    # digest of the body, for collapsing byte-identical copies.
                    # Optional: dense hits arrive without one and have it
                    # attached from the BM25 index (see `_with_content`).


# --------------------------------------------------------------- tokenizing

#: Language names whose meaning lives in the punctuation, mapped to a token
#: the index can hold. `C++` is four characters of which three the splitter
#: throws away; what survives is `c`, which the 1-char filter then drops too —
#: so `boost search 'C++'` scored zero documents on a corpus holding 45 entries
#: that name it, and `c++ testing`, `c# testing` and `testing` were three
#: spellings of one query with no notice that anything had been discarded.
#:
#: Every replacement must be a single `[a-z0-9]+` run: `stem_expansions`
#: range-scans the terms table on "tokenize emits only [a-z0-9]+", and a
#: replacement like `c-sharp` would re-split into a word plus the 1-char noise
#: this exists to avoid. `tests/unit/test_rag.py` pins that.
#:
#: Deliberately short. It holds the forms that tokenize to *nothing* or to the
#: wrong word — not every language with a symbol in it. `.NET` already reaches
#: its 124 entries through the token `net`, and `node.js` through `node`+`js`;
#: remapping those would change rankings that work today to fix nothing. Each
#: row here was checked against the 20-tap eval corpus (10,731 entries):
#: c++ 45, c# 30, f# 5, objective-c 3.
#:
#: `objective c` earns its own row rather than a widened pattern, and it is
#: the row that shows why the query side alone is never enough: aliasing only
#: the hyphen form would index those 3 entries as `objectivec` while a user
#: typing the space form still tokenized to `objective`, which used to match
#: them — a fix that broke a query that worked. Measured over the 10,731
#: full bodies: `objective-c` 12 occurrences, `objective c` **0**, so the
#: false positive this could invent ("our objective C grade") is not in the
#: corpus. A form separated by anything else (newline, two spaces) is not
#: covered; the table is surface forms, not a grammar.
SYMBOL_ALIASES = {
    "objective-c": "objectivec",
    "objective c": "objectivec",
    "c++": "cpp",
    "c#": "csharp",
    "f#": "fsharp",
}

# Longest first, so `objective-c` wins over any shorter row that prefixes it.
# The lookarounds are what keep this from inventing mentions: without the
# lookbehind, `basic++` contains `c++` and would index a document about BASIC
# as C++; without the lookahead, the musical note `c#5` becomes the language.
_ALIAS_RE = re.compile(
    r"(?<![a-z0-9])(?:%s)(?![a-z0-9])"
    % "|".join(re.escape(k)
               for k in sorted(SYMBOL_ALIASES, key=len, reverse=True)))

#: Every :data:`SYMBOL_ALIASES` surface contains one of these, so a folded
#: text holding none of them is one :data:`_ALIAS_RE` cannot change, and
#: :func:`tokenize` skips the pass. The regex ran over every document of
#: every tap, and on a 471-tap install only 3,614 of 52,023 texts held a
#: surface it could rewrite; `#` alone would not do, since 49,742 Markdown
#: bodies have a heading. A substring test runs in C. A new alias needs its
#: guard here, and `tests/unit/test_rag.py` fails until it has one.
_ALIAS_GUARDS = ("c#", "f#", "c++", "objective")

#: A run of two or more token characters. Greedy, so each match is a whole
#: run, which is exactly what splitting on ``[^a-z0-9]+`` and dropping the
#: 1-character pieces kept, in the same order, without building the pieces
#: the filter threw away.
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


#: The combining-mark blocks `fold_text` strips after NFKD. A range class
#: rather than a per-character ``unicodedata.combining`` test because this runs
#: over every chunk of every tap at index time; these blocks hold every mark
#: NFKD splits off a Latin, Greek or Cyrillic letter.
_COMBINING_RE = re.compile(
    "[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]+")


def fold_text(text: str) -> str:
    """``text`` casefolded, NFKD-decomposed and stripped of combining accents.

    Without it the same word landed under three disjoint index terms: NFC
    ``résumé`` split at each ``é`` into ``sum``, NFD (what macOS filenames and
    some editors produce) kept the marks as separators and gave ``re`` +
    ``sume``, and ``resume`` was ``resume`` — so no spelling found another's
    documents. Casefold runs first because it can itself emit a combining mark
    (``İ`` -> ``i`` + U+0307); NFKD also maps compatibility forms (``ﬁ``,
    full-width ``ＡＢＣ``) onto plain letters. Pure ASCII is returned lowered
    without the Unicode work, which is nearly every chunk.
    """
    if text.isascii():
        return text.lower()
    return _COMBINING_RE.sub("", unicodedata.normalize("NFKD", text.casefold()))


def tokenize(text: str) -> list[str]:
    """Fold (:func:`fold_text`), split on non-alphanumerics, drop stopwords
    and 1-char noise.

    :data:`SYMBOL_ALIASES` is folded in first, and on the **index** side as
    well as the query side — that symmetry is the whole point. A query-only map
    would reach the items already *named* `cpp-*` and still miss every entry
    whose description spells the language `C++`, which is most of them.

    A C source sample containing `for (i = 0; i++ ...)` is unaffected (`i++`
    is not an alias), but a literal `c++` in a code block does index as `cpp`.
    That is the same false positive prose already gives BM25, and the eval
    gate is what says whether it costs anything measurable.
    """
    lowered = fold_text(text)
    if any(g in lowered for g in _ALIAS_GUARDS):
        lowered = _ALIAS_RE.sub(
            lambda m: " %s " % SYMBOL_ALIASES[m.group(0)], lowered)
    return [t for t in _TOKEN_RE.findall(lowered) if t not in _STOPWORDS]


def dropped_terms(text: str) -> list[str]:
    """The words in ``text`` that :func:`tokenize` discards entirely.

    Erasure with no notice was the defect, not the discarding itself: a query
    is answered from the terms that survived, so `c++ testing` returned results
    for `testing` and said nothing about the half that had gone. A caller can
    now say which words were not searched.

    Two classes are deliberately *not* reported, because a notice that fires on
    ordinary queries is noise rather than information: a stopword, which is
    dropped by design, and punctuation carrying no alphanumerics at all — so
    `foo & bar` does not report `&`. A word the aliases rescue is not dropped,
    so nothing is said about it either.

    Surfaces are returned as the user typed them, in first-seen order: the
    point is that they recognise the word, which a lowercased or stripped form
    can defeat.
    """
    out: list[str] = []
    for word in text.split():
        if tokenize(word):
            continue
        parts = [p for p in re.split(r"[^a-z0-9]+", fold_text(word)) if p]
        if parts and all(p in _STOPWORDS for p in parts):
            continue
        # `isalnum` rather than the ASCII class above: a CJK query has no
        # `[a-z0-9]` runs at all and is exactly what this must report, while
        # `--` is punctuation the user did not mean as a term.
        if not parts and not any(ch.isalnum() for ch in word):
            continue
        out.append(word)
    return list(dict.fromkeys(out))


def ignored_by_design(text: str) -> bool:
    """True when ``text`` has content and the index ignores all of it on purpose.

    :func:`dropped_terms` leaves stopwords and bare punctuation out
    deliberately, so a query made of nothing else (`the and of`, `--`) never
    reached the "no searchable terms" branch: it tokenized to nothing, named
    nothing as dropped, and was reported as a real miss with a hint to search
    GitHub for it. This is the complement — no token survived, and nothing
    the user would recognise as a lost word was dropped either. Blank text is
    False: an empty query is a usage error for the caller to refuse, not a
    query that happened to match nothing.
    """
    return bool(text.strip()) and not tokenize(text) and not dropped_terms(text)


def tokenizer_is_the_only_reader() -> bool:
    """True when nothing but BM25 could have seen this query.

    Only BM25 tokenizes: :func:`dense.retrieve` embeds the raw query string and
    never calls :func:`tokenize`. So on a machine with vectors built, a term
    this module drops still reached an index, and telling that user the word
    "was not searched" is false. It is also the exact path both roadmap cards
    scoped their defect away from — a fix that speaks there breaks the scope it
    inherited.

    Deliberately asks ``dense.ready()`` rather than reading a result's engine
    label. A label is *more* precise (a ready-but-thin store answers ``[]`` and
    BM25 alone decides the ranking), but it is not always the retrieval's own:
    :func:`rerank` may replace it with the LLM's name and :func:`search` hands
    that string on, so a caller cannot tell the two apart. Staying quiet when
    we could have spoken is a smaller error than a confident false claim.
    """
    from . import dense
    return not dense.ready()


def chunk(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP,
          cap: int = MAX_CHUNKS) -> list[str]:
    """Split a body into passage-sized chunks on paragraph boundaries.

    Paragraphs are packed up to ``size`` chars; an oversized paragraph is
    hard-split with ``overlap`` carried across the cut so a match spanning a
    boundary is not lost. At most ``cap`` chunks are returned.
    """
    text = text.strip()
    if not text:
        return []
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    cur = ""
    for p in paras:
        while len(p) > size:
            chunks.append(p[:size])
            if len(chunks) >= cap:
                return chunks
            p = p[size - overlap:]
        if not cur:
            cur = p
        elif len(cur) + 1 + len(p) <= size:
            cur += "\n" + p
        else:
            chunks.append(cur)
            if len(chunks) >= cap:
                return chunks
            tail = cur[-overlap:] if overlap else ""
            cur = (tail + "\n" + p) if tail else p
    if cur and len(chunks) < cap:
        chunks.append(cur)
    return chunks


# ------------------------------------------------------------ body reading

def _tap_paths() -> dict[str, Path]:
    return {t.name: t.path for t in registry.list_taps()}


#: What a cache file starts with when an editor saved it with a UTF-8 BOM.
_UTF8_BOM = b"\xef\xbb\xbf"


def _memo_fields(t: registry.Tap) -> tuple[object, object] | None:
    """The raw ``commit`` and ``format`` of a tap's cache from catalog's memo
    (:func:`catalog.cache_fields`), or ``None`` to parse the file instead.

    A stale-index search has just parsed every cache through
    ``catalog.all_entries``, and :func:`_tap_commits` and :func:`_tap_formats`
    then parsed each of them whole again for one value: 0.35-0.45 s of the
    2.1 s a 471-tap install waited after a ``boost update`` that moved no
    tap. The memo was filled by ``jsonstate.read_object``, which reads past
    a UTF-8 BOM, and the parse here reads ``utf-8``, which does not: such a
    file records no commit or format here. So a file that starts with one is
    left to that parse, and the answer stays the parse's in every case.
    """
    fields = catalog.cache_fields(t)
    if fields is None:
        return None
    try:
        with t.cache_file.open("rb") as f:
            head = f.read(len(_UTF8_BOM))
    except OSError:
        return None
    return None if head == _UTF8_BOM else fields


def _tap_commits() -> dict[str, str]:
    """Map safe tap name -> the commit its cache was built from."""
    commits: dict[str, str] = {}
    for t in registry.list_taps():
        commit = ""
        fields = _memo_fields(t)
        if fields is not None:
            commit = str(fields[0] or "")
        else:
            # ValueError covers both invalid JSON and bytes that are not UTF-8.
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(t.cache_file.read_text(encoding="utf-8"))
                commit = str(data.get("commit") or "")
        if not commit and t.is_cloned:
            commit = gitutil.head_commit(t.path)
        commits[t.safe_name] = commit
    return commits


# Recorded for a tap whose documents predate format tracking; no cache's
# ``format`` is negative, so `_reusable` never matches it.
_UNKNOWN_FORMAT = -1


def _tap_formats() -> dict[str, int]:
    """Map safe tap name -> the ``CACHE_FORMAT`` its catalog cache was scanned at.

    Reuse in :func:`build` was keyed on the commit alone, but a scanner fix
    rescans a cache at the *same* commit (``load_tap`` backfills a stale
    ``format``), so the fixed entries reached ``boost info`` while the index
    kept the old documents: 11c4e7b1 (format 7) and 3b249ecc (format 8) both
    shipped at one INDEX_VERSION, and the text they restored stayed
    unsearchable until upstream moved or the user ran ``reindex --force``.
    A tap whose cache is missing or carries no integer format is left out.
    Kept apart from :func:`_tap_commits` so a caller faking one still gets
    the other, as with :func:`_tap_stamps`.
    """
    formats: dict[str, int] = {}
    for t in registry.list_taps():
        fields = _memo_fields(t)
        if fields is not None:
            fmt = fields[1]
        else:
            fmt = None
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(t.cache_file.read_text(encoding="utf-8"))
                fmt = data.get("format") if isinstance(data, dict) else None
        if isinstance(fmt, int) and not isinstance(fmt, bool):
            formats[t.safe_name] = fmt
    return formats


def _content_commits(commits: dict[str, str], entries: list[dict],
                     tap_paths: dict[str, Path]) -> None:
    """Give each tap with no commit one made from the text it indexes, in place.

    `_reusable` keys reuse on the commit, and ``boost/builtin`` never has one:
    it is package data copied out of the wheel, not a clone. So every build
    dropped its documents and made them again — on a 471-tap install, every
    incremental build spliced the postings of each word those two documents
    use, and a build with nothing else to do could never leave the others
    alone. The digest covers every input :func:`_make_docs` reads for such a
    tap: each catalog entry whole, and the body exactly as
    :func:`read_body_full` returns it (the wheel's copy included). Any change
    to either is a new identity and a re-index; nothing else is.

    Recorded in the index only, never in the catalog cache, so nothing that
    reads :func:`_tap_commits` as a git commit — shard export and sync,
    quickstart — ever sees it. The ``content:`` prefix keeps it from reading
    as one where it is stored.
    """
    digests = {safe: hashlib.sha256() for safe, commit in commits.items()
               if not commit}
    for e in entries:
        h = digests.get(e["tap"].replace("/", "__"))
        if h is not None:
            body, has_body = read_body_full(e, tap_paths)
            h.update(json.dumps([e, body, has_body], sort_keys=True,
                                default=str).encode("utf-8", "replace"))
    for safe, h in digests.items():
        commits[safe] = "content:" + h.hexdigest()


def _reusable(safe: str, commit: str, old: dict,
              formats: dict[str, int]) -> bool:
    """Whether ``safe``'s documents in index ``old`` still describe its cache.

    Same commit, and the same cache format. An index with no ``formats``
    key at all was written before formats were recorded, so nothing says
    which scanner its documents came from: it is rebuilt once, or the first
    CACHE_FORMAT bump after upgrading would hit this bug one last time. A
    tap missing from a recorded map (a shard import whose tap had no
    readable cache) is judged by commit alone.
    """
    if not commit or (old.get("commits") or {}).get(safe) != commit:
        return False
    old_formats = old.get("formats")
    if not isinstance(old_formats, dict):
        return False
    if safe not in old_formats:
        return True
    return old_formats[safe] == formats.get(safe)


def _stamp_of(path: Path) -> list[int] | None:
    """A cache file's ``[st_mtime_ns, st_size]``, or None when it cannot be stat'd.

    A list, not a tuple, because it round-trips through the index JSON and
    ``[1, 2] != (1, 2)`` — comparing a stored stamp with a fresh tuple would
    call every index stale and rebuild it on every search.
    """
    try:
        st = path.stat()
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def _tap_stamps() -> dict[str, list[int]]:
    """Map safe tap name -> the stamp of the catalog cache this build consumed.

    Kept apart from :func:`_tap_commits` so a caller faking one (tests do)
    still gets the other.
    """
    stamps: dict[str, list[int]] = {}
    for t in registry.list_taps():
        stamp = _stamp_of(t.cache_file)
        if stamp is not None:
            stamps[t.safe_name] = stamp
    return stamps


def entry_path(entry: dict, tap_paths: dict[str, Path] | None = None
               ) -> Path | None:
    """Where a catalog entry's defining file actually lives on this machine.

    ``skill_md`` is stored relative to the tap's repo root (see ``catalog``), so
    it is not openable on its own; joining it to that tap's clone directory is
    the only thing that makes it one. That join used to live inside
    ``read_body``, which kept the answer private — a caller that wanted the
    *location* rather than the *bytes* had nothing to call, and passed the
    relative path off as a real one instead. ``boost_langchain`` shipped exactly
    that bug in its Document metadata.

    Returns ``None`` when the entry names no defining file. A bare tap root is
    not where the item is, so returning one would hand the caller a path that
    opens the wrong thing rather than an absence it has to handle.

    boost's own tap is read from the wheel whenever the tap on disk does not
    hold the file, the rule :func:`builtin.wheel_source` applies:
    :func:`catalog.find` describes its items from package data without
    registering it (:func:`builtin.shipped_entries`), and a tap an older
    wheel registered lacks whatever shipped since. Only that tap pays the
    ``stat``; every other row is a string compare.
    """
    rel = entry.get("skill_md")
    if not rel:
        return None
    paths_map = _tap_paths() if tap_paths is None else tap_paths
    tap = str(entry.get("tap", ""))
    base = paths_map.get(tap)
    if builtin.is_builtin(tap) and (base is None
                                    or not (Path(base) / rel).exists()):
        shipped = builtin.shipped_path(rel)
        if shipped is not None:
            return shipped
    if base is None:
        base = paths.repos_dir() / tap.replace("/", "__")
    return Path(base) / rel


def read_body_full(entry: dict, tap_paths: dict[str, Path] | None = None
                   ) -> tuple[str, bool]:
    """Return ``(text, has_body)`` — the searchable text, and whether it is
    actually the item's body rather than its catalog metadata standing in.

    The degradation itself is unchanged and deliberate: a tap whose clone is
    absent still contributes its name and description, because a smaller index
    beats no index. What was missing is that it happened *silently*.
    ``boost catalog --import`` restores catalogues with zero repositories
    cloned, so every entry takes this path, and the index it produces is not
    the full-content index the ``evals`` gate floors — it is a frontmatter
    index wearing the same file name. Measured over 3,015 real entries,
    indexed with and then without their clones: 3,041,326 tokens against
    182,507, or **6.0%** of the searchable text, with nothing in the output
    saying so.

    ``has_body`` is False in both degrade cases, and they are one answer on
    purpose: whether the entry names no file or names one that cannot be read,
    the document carries only metadata, which is the thing a caller needs to
    know. :func:`build` counts them and :func:`index_completeness` reports the
    share.
    """
    header = "%s\n%s" % (entry.get("name", ""), entry.get("description", ""))
    src = entry_path(entry, tap_paths)
    if src is None:
        return header.strip(), False
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return header.strip(), False
    _meta, body = frontmatter.parse(text)
    return ("%s\n%s" % (header, body)).strip(), True


def read_body(entry: dict, tap_paths: dict[str, Path] | None = None) -> str:
    """An item's searchable text: name + description + prose body.

    The frontmatter is stripped (reusing ``frontmatter.parse``); the name and
    description are prepended so short items keep keyword parity with the old
    search. Missing files degrade to just the catalog metadata — ask
    :func:`read_body_full` when you need to know that it happened. This
    signature is load-bearing: ``dense`` and ``boost_langchain`` both call it
    and several tests monkeypatch it.
    """
    return read_body_full(entry, tap_paths)[0]


# ----------------------------------------------------------------- build

def index_path() -> Path:
    return paths.cache_dir() / "rag_index.json"


def surface(entry: dict) -> str:
    """The item's own identifying text, repeated ahead of its body.

    A chunked index got name matching for free: the name sat in whichever chunk
    happened to contain it. One document per entry has to state it.

    What the second, de-hyphenated copy buys is a **field weighting**, not
    hyphen handling. An earlier version of this docstring claimed the latter,
    and both halves of that claim were false at the commit that wrote them:
    `tokenize` splits on `[^a-z0-9]+`, which is hyphens and underscores
    included, so over the 20-tap eval corpus (10,731 entries) de-hyphenating
    the name changes the token list for **0** of them; and `read_body` already
    prepends the name and the description to every body, so the name reaches
    the index whether or not this function exists.

    The measured effect of naming the entry twice here, ahead of a body that
    names it once more, is that :func:`_make_docs` counts every name token
    **3x** and every description token **2x** — for every entry, hyphenated or
    not. That weighting, not hyphen handling, is what the copy is for.

    Ablating only the de-hyphenated copy — `surface` returning name plus
    description — moves no `eval` floor, which is why the guard on it has to
    be arithmetic rather than the gate. Measured over the 20-tap eval corpus
    (10,731 entries): recall@10 0.8407 and hit@1 0.4835 are identical either
    way, MRR goes 0.6065 -> 0.6048 and nDCG@k 0.6552 -> 0.6540. What moves is
    the order — across the 141 golden + golden-natural queries the raw
    :func:`retrieve` top-10 changes order for **20** and membership for
    **5**. Those are raw name lists, not the gate's
    content-hash-deduplicated ranks; do not conflate the two.

    Re-measure rather than carrying those numbers forward. The roadmap item
    that found this scored the same ablation at 1/91 = 0.011 recall@10, from
    before `SYMBOL_ALIASES` and the INDEX_VERSION 8 re-tokenize landed in
    this module; `tests/eval/taps.txt` has not moved since, so the corpus is
    the same pinned list and the index over it is not.

    `TestSurfaceFieldWeighting` in tests/unit/test_rag.py pins the exact
    multiplicities, because asserting membership alone ("reviewer" in tf)
    passes with the copy deleted — which is how this went unguarded.
    """
    name = entry.get("name", "")
    return " ".join([name, name.replace("-", " ").replace("_", " "),
                     entry.get("description") or ""])


def _make_docs(entries: list[dict], tap_paths: dict[str, Path]) -> list[dict]:
    """Tokenize every entry into ONE scored document.

    Chunking cost far more than it bought. Each 1000-char window carried its own
    copy of the shared per-doc fields and its own `snip`, which is how a 743-entry
    corpus became 3,740 documents and how the roadmap item measured a real
    83-tap install at 132 MB and 8-13 s of `json.loads` on *every cold search* —
    against 31-70 ms of actual BM25 scoring.

    The one thing chunking genuinely provided was locality: a term only had to
    beat the length normalisation of its own window, not of an entire long
    document. BM25's `b` parameter already handles that, and `retrieve` was
    collapsing chunks back to one hit per entry anyway (max score across
    chunks), so the extra documents were discarded at query time.
    """
    docs: list[dict] = []
    for e in entries:
        body, has_body = read_body_full(e, tap_paths)
        # The scanner already hashed this exact text (`catalog._content_digest`
        # assembles name + description + body, the same string `read_body`
        # returns), so an entry from a current cache hands the value over. The
        # fallback is not dead code: a cache written before CACHE_FORMAT, or an
        # entry synthesised by a caller rather than scanned, still has to index.
        digest = e.get("content") or hashlib.sha256(
            body.strip().encode("utf-8", "replace")).hexdigest()[:16]
        tf: dict[str, int] = defaultdict(int)
        for tok in tokenize(surface(e) + "\n" + body):
            tf[tok] += 1
        if not tf:
            continue
        docs.append({
            "n": e["name"], "t": e["tap"], "f": e["skill_md"], "h": digest,
            "k": e.get("kind", "skill"),
            # Written only when the body is MISSING, so a fully cloned corpus
            # pays nothing for the flag — which matters on an index measured at
            # 43.7 MB. Absence therefore means "has a body", and that reading
            # is only safe because INDEX_VERSION moved with it: `_load_raw`
            # rejects any other version outright, so no document written before
            # this change can be misread as complete.
            **({"m": 1} if not has_body else {}),
            "c": 0, "l": sum(tf.values()),
            "snip": body[:SNIP_STORE].strip(),  # windowed at retrieve time
            "tf": dict(tf),  # noqa: FURB123  tf is a defaultdict; .copy() would keep the factory
        })
    return docs


def _postings_to_doc_tf(raw: dict) -> dict[int, dict[str, int]]:
    """Invert persisted postings back to per-doc term frequencies.

    Pure: it inverts whatever ``raw`` carries and reads nothing. An earlier
    version fell back to the SQLite store with ``or``, which made a caller
    passing ``{}`` silently receive tens of thousands of postings from the live
    index — invisible in CI, where no store exists, and wrong everywhere else.
    Callers that need the store now say so; see :func:`_kept_docs`.
    """
    doc_tf: dict[int, dict[str, int]] = defaultdict(dict)
    for term, plist in (raw.get("postings") or {}).items():
        for doc_id, tf in plist:
            doc_tf[doc_id][term] = tf
    return doc_tf


def _kept_docs(raw: dict, keep_safe: set) -> list[dict] | None:
    """Recover cached docs (with term freqs) for taps that did not change.

    Term frequencies live in the SQLite postings store since they left the JSON
    index, so an index without an inline ``postings`` key is normal rather than
    empty — this is the caller that reaches for the store, explicitly.
    """
    docs = raw.get("docs", [])
    if not docs:
        # Nothing to reuse, so nothing to ask the store: reading it here would
        # turn a missing store into "unreadable" for an index with no docs.
        return []
    # Key ABSENCE, not falsiness: an index carrying an explicit empty
    # `postings` is stating it has none, and must not be answered from the
    # store. Only an index with no such key predates the SQLite move.
    stored = raw if "postings" in raw else {"postings": _all_postings()}
    if stored["postings"] is None:
        # Unreadable store (or a corrupt blob the one-row readiness probe
        # cannot see): reusing these docs would keep them with no term
        # frequencies, i.e. searchable by nothing. None tells `build` to
        # re-index those taps instead.
        return None
    doc_tf = _postings_to_doc_tf(stored)
    return [{**meta, "tf": doc_tf.get(doc_id, {})}
            for doc_id, meta in enumerate(docs)
            if meta["t"].replace("/", "__") in keep_safe]


#: One term carried over from the previous store: ``(blob, df, last_doc)``.
Carried = tuple[bytes, int, int]

#: Every byte value with the varint continuation bit clear, for
#: ``bytes.translate`` to count the varints in a blob without decoding it.
_VARINT_ENDS = bytes(range(0x80))


def _varints(blob: bytes) -> int:
    """How many varints ``blob`` holds, counted in C rather than decoded."""
    return len(blob) - len(blob.translate(None, _VARINT_ENDS))


def _intact(blob: bytes, df: int) -> bool:
    """Whether ``blob`` is ``df`` whole postings, checked without decoding it.

    What :func:`_decode_plist` would refuse, at C speed: a final byte that
    leaves a varint open, or varints that do not pair into the ``df`` the
    terms table records. Every carried blob passes this before it is written,
    the spliced ones too: `_splice` copies the bytes past the last dropped run
    without reading them, so unchecked, a damaged tail would reach the new
    store and an appended posting would fuse with its dangling byte into a
    doc id past the end — `_bm25` then raises IndexError on every search for
    that term, and every later build carries it again.
    """
    return bool(blob) and not blob[-1] & 0x80 and _varints(blob) == 2 * df


def _dropped_ranges(keep: Sequence[int], n: int) -> list[tuple[int, int]]:
    """The old doc ids in ``range(n)`` missing from ascending ``keep``, as runs."""
    out: list[tuple[int, int]] = []
    nxt = 0
    for i in (*keep, n):
        if i > nxt:
            out.append((nxt, i))
        nxt = i + 1
    return out


#: A varint longer than one byte: continuation bytes, then the byte ending it.
_MULTI_BYTE = re.compile(rb"[\x80-\xff]+[\x00-\x7f]")


def _varint_table(blob: bytes) -> tuple[list[int], list[int]] | None:
    """Each varint in ``blob`` and the offset it starts at, then ``len(blob)``.

    Only the multi-byte varints are decoded one by one; each stretch of
    one-byte varints between them is its own values, added at C speed. None
    when a varint spends a byte on a zero top group, a spelling no encoder
    writes and the only one that re-encodes to different bytes.
    Expects a blob that passes :func:`_intact`.
    """
    vals: list[int] = []
    starts: list[int] = []
    pos = 0
    for found in _MULTI_BYTE.finditer(blob):
        at, end = found.span()
        if not blob[end - 1]:
            return None
        vals += blob[pos:at]
        starts += range(pos, at)
        value = 0
        for byte in reversed(found[0]):
            value = value << 7 | byte & 0x7F
        vals.append(value)
        starts.append(at)
        pos = end
    vals += blob[pos:]
    starts += range(pos, len(blob))
    starts.append(len(blob))
    return vals, starts


def _splice(blob: bytes, df: int, last: int,
            drops: Sequence[tuple[int, int]]) -> Carried | None:
    """One term's postings without the ``drops`` runs, later ids shifted down.

    Two splices give the same bytes, df and last, at different costs.
    :func:`_splice_walk` decodes up to the end of the last run at or below
    ``last``, re-encodes every kept posting from the first run on, and copies
    the rest unread; :func:`_splice_copy` decodes the whole blob, several
    times faster per byte. So the walk takes a blob when what it reads plus
    what it re-encodes stays under half of ``last``'s ids, and the copy takes
    every other. Measured over the 256k terms of a 471-tap install: one moved
    tap at the front of doc order splices in 0.25 s by the walk and 1.55 s by
    the copy; at 60% of the way through, 1.47 s against 1.30 s; and five
    moved taps spread over the first 45%, 2.29 s against 1.66 s.
    """
    k = bisect_right(drops, last, key=operator.itemgetter(0))
    if k:
        read = drops[k - 1][1]
        redo = drops[k - 1][0] - drops[0][0]
        if 2 * (read + redo) < last:
            return _splice_walk(blob, df, last, drops)
    return _splice_copy(blob, df, last, drops)


def _splice_copy(blob: bytes, df: int, last: int,
                 drops: Sequence[tuple[int, int]]) -> Carried | None:
    """:func:`_splice`, by copying the bytes of each kept stretch.

    Between two dropped runs every kept id shifts by the same amount, so
    only the first gap after each run changes: the kept stretches are copied
    as bytes and that one posting re-encoded. The returned bytes, df and
    last are the ones :func:`_splice_walk` returns, which still takes every
    blob this cannot vouch for: one that fails :func:`_intact`, holds a
    varint an encoder would spell shorter, or ends on a doc other than
    ``last``. That keeps its errors and its corruption handling as they were.
    """
    table = _varint_table(blob) if _intact(blob, df) else None
    if table is None:
        return _splice_walk(blob, df, last, drops)
    vals, starts = table
    docs = list(accumulate(vals[::2]))
    if docs[-1] != last:
        return _splice_walk(blob, df, last, drops)
    # The kept postings, as (first, end, shift) stretches of posting
    # indexes: one before the first run, one after each run, each shifted
    # down by every run before it. Runs past `last` hold none of them.
    stretches: list[tuple[int, int, int]] = []
    first = shift = 0
    for s, e in drops[:bisect_right(drops, last, key=operator.itemgetter(0))]:
        stretches.append((first, bisect_left(docs, s), shift))
        first = bisect_left(docs, e)
        shift += e - s
    stretches.append((first, len(docs), shift))
    out = bytearray()
    kept = prev = 0
    for a, b, by in stretches:
        if b > a:
            out += _encode_plist([[docs[a] - by, vals[2 * a + 1]]], prev)
            out += blob[starts[2 * a + 2]:starts[2 * b]]
            kept += b - a
            prev = docs[b - 1] - by
    if not kept:
        return None
    return bytes(out), kept, prev


def _splice_walk(blob: bytes, df: int, last: int,
                 drops: Sequence[tuple[int, int]]) -> Carried | None:
    """One term's postings without the ``drops`` runs, by walking its bytes.

    :func:`_splice`'s route for a blob whose dropped runs all end early,
    :func:`_splice_copy`'s fallback for a blob it cannot vouch for, and the
    oracle the copy's tests compare it with.

    A doc below the first run keeps its id, so those bytes are copied; past
    the last run every id shifts by the same amount, so the gaps between
    them do not change and those bytes are copied too. Only the stretch
    between is decoded and re-encoded. None when no posting survives.
    Raises ValueError on a blob that ends inside a varint or a pair.
    """
    if last < drops[0][0]:
        return blob, df, last
    rel = [r for r in drops if r[0] <= last]
    lo = rel[0][0]
    total = sum(e - s for s, e in rel)
    # `last` itself dropped: nothing from the final run onward survives.
    ends_dropped = last < rel[-1][1]
    pairs: list[list[int]] = []
    doc = prefix_last = prefix_n = dropped = ri = cum = new_id = 0
    v = shift = pair_start = 0
    prefix_end = -1
    suffix_start: int | None = None
    keep = gap = True
    for pos, byte in enumerate(blob):
        v |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            continue
        if gap:
            doc += v
            if doc < lo:
                prefix_last = doc
            else:
                if prefix_end < 0:
                    prefix_end = pair_start
                while ri < len(rel) and doc >= rel[ri][1]:
                    cum += rel[ri][1] - rel[ri][0]
                    ri += 1
                keep = not (ri < len(rel) and doc >= rel[ri][0])
                if not keep and ends_dropped and ri == len(rel) - 1:
                    break       # every posting from here on is dropped
                new_id = doc - cum
        elif prefix_end < 0:
            prefix_n += 1
        elif keep:
            pairs.append([new_id, v])
            if ri == len(rel):
                suffix_start = pos + 1
                break
        else:
            dropped += 1
        pair_start = pos + 1
        gap = not gap
        v = shift = 0
    else:
        if shift or not gap:
            raise ValueError("posting blob ends inside a varint or a pair")
    if prefix_end < 0:
        # `last` >= lo promised a posting at or past the first run.
        raise ValueError("posting blob ends before its recorded last doc")
    if not (prefix_n or pairs):
        # Decided by what was read, not by `df`: a `df` one short would make
        # the arithmetic below say zero, and a surviving posting would
        # vanish where `_intact` never sees it.
        return None
    # Stopping in the final run left it uncounted, so count what is kept.
    # Past the cut, `df` says how many postings the copied tail holds; the
    # caller checks the result against it (`_intact`).
    kept_n = prefix_n + len(pairs) if ends_dropped else df - dropped
    base = prefix_last if prefix_n else 0
    head = blob[:prefix_end] + _encode_plist(pairs, base)
    if suffix_start is not None:
        return head + blob[suffix_start:], kept_n, last - total
    return head, kept_n, pairs[-1][0] if pairs else prefix_last


def _carry(raw: dict, keep_safe: set
           ) -> tuple[list[dict], dict[str, Carried]] | None:
    """The kept taps' documents and their postings, without re-deriving them.

    :func:`_kept_docs` inverted every posting in the store back into per-doc
    term frequencies so :func:`_save` could invert them straight back:
    measured 19 s of a 20.7 s search on a 471-tap, 52k-document index whose
    only news was one cache's mtime. Kept documents keep their order, so
    their postings only need their doc ids renumbered past the dropped ones
    (:func:`_splice`), and a term whose stored ``last`` doc is below every
    dropped one is copied as it is.

    Returns ``(kept_docs, carried)``, or None when the store cannot be read
    or holds a blob a decode would refuse, so :func:`build` re-indexes
    everything as :func:`_kept_docs` returning None makes it do.

    ``last`` is read from the terms table, never derived from the blob, and
    a store without that column is the one an older boost wrote: it never
    alters a store, it swaps in a fresh file with its own schema, so an
    MCP server still running it after an upgrade leaves the column absent,
    never stale. Absent and NULL both mean decode the blob to find it.
    """
    docs = raw.get("docs", [])
    keep = [i for i, meta in enumerate(docs)
            if meta["t"].replace("/", "__") in keep_safe]
    kept = [docs[i] for i in keep]
    if not kept:
        return kept, {}
    drops = _dropped_ranges(keep, len(docs))
    try:
        con = sqlite3.connect(_postings_ro_uri(), uri=True)
    except sqlite3.Error:
        return None
    carried: dict[str, Carried] = {}
    try:
        has_last = any(col[1] == "last" for col in
                       con.execute("PRAGMA table_info(terms)"))
        for term, df, blob, last in con.execute(
                "SELECT t.term, t.df, p.plist, %s FROM postings p "  # noqa: S608  a fixed column name, no input
                "JOIN terms t ON p.term_id = t.id ORDER BY t.id"
                % ("t.last" if has_last else "NULL")):
            if last is None:
                last = _decode_plist(blob)[-1][0]
            if not 0 <= last < len(docs):
                # A store ahead of its JSON half names documents this index
                # does not hold; `_kept_docs` dropped those ids silently,
                # and carrying them would score a doc id past the end.
                return None
            if drops and last >= drops[0][0]:
                # Past the first doc that moves; below it, copied whole.
                spliced = _splice(blob, df, last, drops)
                if spliced is None:
                    continue
                blob, df, last = spliced
            if not _intact(blob, df):
                return None
            carried[term] = (blob, df, last)
    except (sqlite3.Error, ValueError, IndexError):
        return None
    finally:
        con.close()
    return kept, carried


def _reuse(old: dict, keep_safe: set
           ) -> tuple[list[dict] | None, dict[str, Carried] | None]:
    """The docs of ``keep_safe``'s taps in ``old``, and their postings if carried.

    The one place :func:`build` and :func:`import_shards` choose how to keep
    documents. An index from before the SQLite store holds its postings
    inline, and only :func:`_kept_docs` reads those; any other index carries
    them out of the store (:func:`_carry`), so ``carried`` is None exactly when
    the kept docs bring their own ``tf``. Kept docs are None when the store
    cannot be read.
    """
    if "postings" in old:
        return _kept_docs(old, keep_safe), None
    return _carry(old, keep_safe) or (None, None)


@contextlib.contextmanager
def _collector_paused() -> Iterator[None]:
    """Run the block with Python's cyclic garbage collector off.

    Making and saving the documents of a full build allocates tens of
    millions of containers that all stay alive (a per-document term-count
    dict, ~17M postings on a 471-tap install), and none of them can be in a
    reference cycle. Each time a generation filled, the collector walked
    every one of them and freed nothing. Reference counting still frees
    everything that is dropped. The previous state comes back on every way
    out, and a collector already off stays off: it is one switch for the
    whole process, and the `boost mcp` server builds inside a long-lived one.
    """
    was = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was:
            gc.enable()


def build(entries: list[dict] | None = None, force: bool = False) -> dict:
    """(Re)build the full-content index, reusing unchanged taps.

    Returns stats: ``{"entries", "docs", "taps", "reindexed", "reused"}``.
    """
    entries = catalog.all_entries() if entries is None else entries
    tap_paths = _tap_paths()
    commits = _tap_commits()
    _content_commits(commits, entries, tap_paths)
    # After the caches were loaded, not before: `load_tap` may rewrite a stale
    # cache while loading it, and a stamp taken earlier would then call this
    # index stale on the very next search.
    stamps = _tap_stamps()
    formats = _tap_formats()

    old = _load_raw()
    reused_safe: set = set()
    # Reuse needs the old docs' term frequencies, which live in the SQLite
    # store unless the index predates it. A corrupt or missing store used to
    # read as "no postings", so the kept docs came back with empty `tf` and a
    # plain `boost reindex` reported "reused N unchanged taps" over an index
    # that matched nothing; only `--force` recovered. Rebuild everything.
    if old is not None and "postings" not in old and not postings_readable():
        old = None
    if old is not None and not force:
        reused_safe = {safe for safe, commit in commits.items()
                       if _reusable(safe, commit, old, formats)}

    # The store is read before any new document is made, as `_kept_docs`
    # always was: a build that finishes in between replaces it, and its
    # postings would then be read against the docs `old` lists. Making 20
    # taps' documents takes over a second, so the order is the race window.
    # With no tap to keep, `old` is not read at all: `--force` is how a user
    # recovers from an index nothing else heals, so it must not walk the
    # docs of the index it is replacing.
    kept, carried = (_reuse(old, reused_safe) if old is not None and reused_safe
                     else ([], None))
    if kept is None:
        reused_safe = set()
        kept = []
    fresh = [e for e in entries
             if e["tap"].replace("/", "__") not in reused_safe]
    with _collector_paused():
        docs = kept + _make_docs(fresh, tap_paths)
        saved = _save(docs, commits, stamps, formats,
                      carried=None if carried is None
                      else (len(kept), carried))
    reindexed = sorted({e["tap"] for e in fresh})
    # `reindexed` names taps by their real name ("owner/repo"); `reused_safe`
    # is keyed by the safe name ("owner__repo") that `_tap_commits` uses to
    # index the cache. Returning `reused_safe` as-is put both spellings in one
    # object, so `set(reindexed) | set(reused)` never equalled the tap-name
    # set a caller would diff against `taps --json`. Map back to real names
    # using `entries` itself (every reused tap still has entries in the full
    # list, just not in `fresh`) rather than `registry.list_taps()`, so the
    # mapping can't drift from what this build actually saw.
    safe_to_name = {e["tap"].replace("/", "__"): e["tap"] for e in entries}
    reused = sorted(safe_to_name.get(safe, safe) for safe in reused_safe)
    return {
        "entries": len({entry_key(e) for e in entries}),
        "docs": len(docs),
        "taps": len(commits),
        "reindexed": reindexed,
        "reused": reused,
        # Counted over every document written, reused ones included — an
        # incremental build that reported only what it re-indexed would say
        # zero on the run after a bundle import.
        "metadata_only": saved["metadata_only"],
    }


def postings_path() -> Path:
    return paths.cache_dir() / "rag_postings.sqlite"


def _postings_ro_uri() -> str:
    """A read-only SQLite URI for the postings store, percent-encoded.

    ``"file:%s?mode=ro" % path`` breaks on a home directory containing ``#``,
    ``?`` or ``%``: SQLite cuts the path at the first ``#``/``?``, drops
    ``mode=ro`` with it, and opens (creating) some other file — so
    ``postings_readable`` would read a healthy store as corrupt and every
    search would rebuild the index. ``as_uri`` escapes those and spells a
    Windows drive path as ``file:///C:/...``.
    """
    return postings_path().absolute().as_uri() + "?mode=ro"


def _encode_plist(plist: Sequence[Sequence[int]], prev: int = 0) -> bytes:
    """One term's ``[[doc, tf], ...]`` as delta+varint bytes.

    ``prev`` is the last doc id already encoded ahead of these bytes, so the
    result can be appended to an existing blob: decoding sums gaps from the
    start, and a continuation's first gap is taken from that blob's last doc.

    Doc ids within a term ascend (`_save` appends them in doc order), so each
    is stored as its gap from the previous one — the first as itself — and
    every gap and tf as an LEB128 varint: seven bits per byte, high bit set on
    every byte but the last. Over a real 20.1M-posting store 90% of gaps and
    99.99% of tfs are under 128, so a posting is ~2 bytes of payload where a
    SQLite row-plus-index-entry was ~28.
    A descending doc id would need a negative gap, which a varint cannot carry,
    so it is refused rather than silently corrupting every later doc id.
    """
    out = bytearray()
    append = out.append
    for doc, tf in plist:
        gap = doc - prev
        if gap < 0:
            raise ValueError("posting doc ids must ascend: %d after %d"
                             % (doc, prev))
        if gap < 0x80 and tf < 0x80:
            # Each is its own one-byte varint. Most postings land here (see
            # the share of gaps and tfs under 128 above), and skip building
            # a tuple and looping over it.
            append(gap)
            append(tf)
        else:
            for v in (gap, tf):
                while v >= 0x80:
                    append((v & 0x7F) | 0x80)
                    v >>= 7
                append(v)
        prev = doc
    return bytes(out)


def _decode_plist(blob: bytes) -> list[list[int]]:
    """Inverse of :func:`_encode_plist`: bytes back to ``[[doc, tf], ...]``."""
    vals: list[int] = []
    v = shift = 0
    for byte in blob:
        v |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
        else:
            vals.append(v)
            v = shift = 0
    if shift:
        # A continuation bit on the last byte: the blob stops inside a varint.
        # Dropping it would hand back a short list that looks whole.
        raise ValueError("posting blob ends inside a varint")
    out: list[list[int]] = []
    doc = 0
    it = iter(vals)
    for gap, tf in zip(it, it, strict=True):
        doc += gap
        out.append([doc, tf])
    return out


def _write_postings(postings: Mapping[str, Sequence[Sequence[int]]],
                    carried: dict[str, Carried] | None = None) -> None:
    """Persist the term -> [(doc, tf)] map to SQLite, replacing any existing one.

    Postings were the largest part of the JSON index — measured 64% of it after
    unchunking — and `json.loads` had to materialise every one of them to answer
    a query that touches a handful of terms. On a real 83-tap install that was
    8-13 s and multiple GB resident per cold `boost search`, against 31-70 ms of
    actual scoring.

    SQLite is used purely as an indexed key-value store here, not as a search
    engine: BM25 scoring stays in `_bm25` byte for byte, so this changes cold
    start cost and nothing about which results come back.

    Terms are interned into their own table rather than repeated on every
    posting row. Measured on a real 458-tap store: 18,619,658 posting rows over
    210,422 distinct terms averaging 6.6 characters — the term string alone was
    ~123 MB of the 653 MB file, stored on average 88 times over. `postings` now
    carries an integer `term_id`, and `terms` also carries each term's document
    frequency (`df`, the length of its posting list) so `stem_expansions` can
    read it directly instead of re-deriving it with `GROUP BY` on every lookup.

    Each term's posting list is then stored as ONE blob (`_encode_plist`)
    rather than one row per posting. Interning removed the repeated string but
    left ~20M rows, each paying SQLite's row header, rowid and a secondary
    index entry for three small integers; one row per term pays that 250k times
    instead. A query still reads one row per query term and decodes only
    those, which is the property `read_postings` exists for.
    """
    paths.ensure_dirs()
    final = postings_path()
    # A UNIQUE temp per build, not a fixed `.sqlite.tmp`, and this is a
    # concurrency fix rather than tidiness. Every build used to write the same
    # name and unlink it on entry, so a second build starting mid-flight
    # deleted the first's *finished* file and the first died on the swap:
    #
    #   FileNotFoundError: rag_postings.sqlite.tmp -> rag_postings.sqlite
    #
    # observed on a real 464-tap install. The loser threw away several minutes
    # of work and returned a crash report instead of an index. Nothing here is
    # exotic — `boost search` builds on a cold index, so two terminals is
    # enough to hit it. Same mkstemp-then-replace shape as
    # `util.atomic_write_text`, which every other file boost must not lose
    # already goes through.
    fd, tmp_name = tempfile.mkstemp(dir=str(final.parent),
                                    prefix="." + final.name + ".",
                                    suffix=".tmp")
    os.close(fd)                # SQLite opens the path itself
    tmp = Path(tmp_name)
    con = sqlite3.connect(str(tmp))
    try:
        _fill_postings(con, postings, carried)
    except BaseException:
        # Never leave a temp behind, and never mask the original error —
        # `util.atomic_write_text`'s rule, for the same reason.
        con.close()
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    else:
        con.close()
    tmp.replace(final)          # atomic swap, same as the JSON half


def _merged_rows(postings: Mapping[str, Sequence[Sequence[int]]],
                 carried: dict[str, Carried]
                 ) -> Iterator[tuple[str, int, bytes, int]]:
    """``(term, df, blob, last_doc)`` for every term, carried ones first.

    A carried term the new documents also use gets their postings appended
    to its blob; their doc ids all follow the carried ones, so the gaps
    continue from the carried blob's last doc.
    """
    for term, (blob, df, last) in carried.items():
        fresh = postings.get(term)
        if fresh:
            blob += _encode_plist(fresh, last)
            df += len(fresh)
            last = fresh[-1][0]
        yield term, df, blob, last
    for term, plist in postings.items():
        if term not in carried:
            yield term, len(plist), _encode_plist(plist), plist[-1][0]


def _fill_postings(con: sqlite3.Connection,
                   postings: Mapping[str, Sequence[Sequence[int]]],
                   carried: dict[str, Carried] | None = None) -> None:
    """Create and fill the postings schema on an empty connection.

    Split from :func:`_write_postings` so `scripts/measure_keyword_index.py`
    measures the layout boost ships rather than a re-typed copy of it.
    ``carried`` holds terms already encoded by :func:`_carry`.
    """
    # No durability needed: this file is a derived cache, and a crash
    # mid-build leaves the .tmp behind rather than a torn index.
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    # `last` is the term's highest doc id, so an incremental build can append
    # to a blob, or tell it holds nothing past a cut, without decoding it.
    con.execute("CREATE TABLE terms (id INTEGER PRIMARY KEY, "
                "term TEXT NOT NULL, df INTEGER NOT NULL, last INTEGER)")
    # `term_id` IS the rowid, so a term's blob is one B-tree lookup and there
    # is no secondary index on postings at all.
    con.execute("CREATE TABLE postings (term_id INTEGER PRIMARY KEY, "
                "plist BLOB NOT NULL)")
    rows = list(_merged_rows(postings, carried or {}))
    con.executemany(
        "INSERT INTO terms (id, term, df, last) VALUES (?, ?, ?, ?)",
        ((term_id, term, df, last)
         for term_id, (term, df, _blob, last) in enumerate(rows)))
    con.executemany(
        "INSERT INTO postings (term_id, plist) VALUES (?, ?)",
        ((term_id, blob)
         for term_id, (_term, _df, blob, _last) in enumerate(rows)))
    # Built after the insert: maintaining it per-row is far slower.
    con.execute("CREATE UNIQUE INDEX terms_term ON terms(term)")
    con.commit()


def read_postings(terms: Sequence[str]) -> dict[str, list[list[int]]]:
    """Postings for just these terms — the whole point of the SQLite store.

    A query touches a handful of terms out of tens of thousands, so this reads
    kilobytes where the JSON index read the entire file.
    """
    uniq = sorted(set(terms))
    if not uniq:
        return {}
    try:
        con = sqlite3.connect(_postings_ro_uri(), uri=True)
    except sqlite3.Error:
        return {}
    out: dict[str, list[list[int]]] = {}
    try:
        # Chunked: SQLite caps host parameters (999 on older builds), and a
        # long query can exceed it.
        for i in range(0, len(uniq), 500):
            batch = uniq[i:i + 500]
            q = ("SELECT t.term, p.plist FROM postings p "  # noqa: S608  interpolates only `?` placeholders; terms are bound params
                 "JOIN terms t ON p.term_id = t.id "
                 "WHERE t.term IN (%s)" % ",".join("?" * len(batch)))
            for term, blob in con.execute(q, batch):
                out[term] = _decode_plist(blob)
    except (sqlite3.Error, ValueError):
        # ValueError: a corrupt blob (`_decode_plist`) degrades like any
        # other store fault rather than crashing the search.
        return {}
    finally:
        con.close()
    return out


# A query term shorter than this expands to noise: `cal` prefixes `calendar`,
# `calculate` and `callbacks` alike, and picking one of them for the user is a
# guess rather than a correction.
STEM_MIN_LEN = 4


def stem_expansions(terms: Sequence[str]) -> dict[str, str]:
    """Map each term that indexes *nothing* to the commonest term it prefixes.

    `tokenize` is exact-match, so a query term and its own inflection are
    unrelated strings: `boost search brainstorm` returned zero matches while
    `brainstorming` returned the skill, and `boost chat` had the same hole.
    Measured over the 461 tap caches on one real machine, 4,663 of 29,607 item
    names (15.7%) were unreachable by an attested stem — `pattern` missed 474
    names ending `-patterns`, `skill` missed 252 ending `-skills`.

    **A term that has postings is never expanded.** That is the whole safety
    argument: this can only ever add signal where `_bm25` scored exactly none
    (it skips a term with no posting list), so a query whose terms all exist
    ranks byte-identically and the retrieval floors cannot move. It is also why
    this is a fallback rather than a stemmer — a real stemmer conflates terms
    that both exist, which changes established rankings and needs an index
    format bump and a regenerated baseline.

    Returns ``{}`` — never raises — when the store is missing or unreadable,
    matching :func:`read_postings`.
    """
    uniq = [t for t in dict.fromkeys(terms) if len(t) >= STEM_MIN_LEN]
    if not uniq:
        return {}
    indexed = read_postings(uniq)
    missing = [t for t in uniq if not indexed.get(t)]
    if not missing:
        return {}
    try:
        con = sqlite3.connect(_postings_ro_uri(), uri=True)
    except sqlite3.Error:
        return {}
    out: dict[str, str] = {}
    try:
        for term in missing:
            # `tokenize` emits only [a-z0-9]+, and "~" sorts above every
            # character it can produce — so this half-open range is exactly the
            # terms beginning with `term`, and it rides the terms_term index
            # instead of scanning. `df` (document frequency) is stored per term
            # at build time, so this needs no join and no GROUP BY. Ties break
            # on the term itself so the choice is deterministic across
            # machines.
            row = con.execute(
                "SELECT term FROM terms WHERE term > ? AND term < ? "
                "ORDER BY df DESC, term LIMIT 1",
                (term, term + "~")).fetchone()
            if row:
                out[term] = row[0]
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    return out


def _all_postings() -> dict[str, list[list[int]]] | None:
    """Every posting — only the incremental rebuild path needs this.

    ``None`` when the store cannot be read, never ``{}``: "unreadable" and
    "holds no postings" are different answers, and conflating them is how an
    incremental build kept docs with no term frequencies.
    """
    try:
        con = sqlite3.connect(_postings_ro_uri(), uri=True)
    except sqlite3.Error:
        return None
    out: dict[str, list[list[int]]] = {}
    try:
        for term, blob in con.execute(
                "SELECT t.term, p.plist FROM postings p "
                "JOIN terms t ON p.term_id = t.id"):
            out[term] = _decode_plist(blob)
    except (sqlite3.Error, ValueError):
        return None
    finally:
        con.close()
    return out


def postings_readable() -> bool:
    """True when the postings store opens and answers a one-row probe.

    ``postings_path().exists()`` was the old test, and a file full of garbage
    exists: every search then read ``{}`` from it and answered "no matches"
    for an exact skill name, rc 0, while doctor said healthy. ``connect``
    succeeds lazily on a non-database, so only a query proves the file is one.
    Cheap enough for the search path: one indexed probe, no scan.
    """
    try:
        con = sqlite3.connect(_postings_ro_uri(), uri=True)
    except sqlite3.Error:
        return False
    try:
        con.execute("SELECT t.term FROM postings p "
                    "JOIN terms t ON p.term_id = t.id LIMIT 1").fetchall()
    except sqlite3.Error:
        return False
    finally:
        con.close()
    return True


def postings_fault() -> str | None:
    """Why an index that has documents cannot score them, or ``None``.

    For ``boost doctor``: a docs index over an unreadable postings store is a
    search that matches nothing, which no other check would notice.
    """
    raw = _load_raw()
    if not (raw and raw.get("docs")) or postings_readable():
        return None
    if not postings_path().exists():
        return "the BM25 postings store is missing"
    return "the BM25 postings store is unreadable"


def _save(docs: list[dict], commits: dict[str, str],
          stamps: dict[str, list[int]] | None = None,
          formats: dict[str, int] | None = None,
          carried: tuple[int, dict[str, Carried]] | None = None
          ) -> dict:
    """Persist the index and return the ``stats`` block it wrote.

    Returning the stats rather than recomputing them in :func:`build` keeps one
    definition of "how much of this index is real body text": the totals are
    summed here, over the same documents that are being written.

    ``carried`` is ``(n, plists)`` from :func:`_carry`: the first ``n`` docs
    carry no ``tf`` and their postings are ``plists``, already encoded.

    The store is rewritten even when nothing was dropped or appended. Leaving
    it alone would save one write, but a build that finished in between may
    have replaced it, and this build's JSON half would then describe another
    build's postings.
    """
    # Tuples, not lists: the collector stops tracking a tuple that holds only
    # ints, and a full build makes ~17M of these.
    postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
    meta_docs: list[dict] = []
    total_len = 0
    metadata_only = 0
    metadata_only_len = 0
    first_new = carried[0] if carried is not None else 0
    for doc_id, d in enumerate(docs):
        if doc_id >= first_new:
            for term, tf in d["tf"].items():
                postings[term].append((doc_id, tf))
        total_len += d["l"]
        # `.get`, because a document reused from the previous index carries
        # whatever it was written with, and a hand-built one (several tests)
        # carries nothing. Absence is "has a body" — see `_make_docs`.
        bodyless = bool(d.get("m"))
        if bodyless:
            metadata_only += 1
            metadata_only_len += d["l"]
        meta_docs.append({"n": d["n"], "t": d["t"], "f": d["f"], "k": d["k"],
                          "h": d.get("h", ""),
                          **({"m": 1} if bodyless else {}),
                          "c": d["c"], "l": d["l"], "snip": d["snip"]})
    stats: dict = {"docs": len(docs),
                   "avg_len": (total_len / len(docs)) if docs else 0.0,
                   "tokens": total_len,
                   "metadata_only": metadata_only,
                   "metadata_only_tokens": metadata_only_len}
    payload = {
        "version": INDEX_VERSION,
        "engine": ENGINE,
        "generated": _now(),
        "commits": commits,
        "params": {"chunk_chars": CHUNK_CHARS, "overlap": OVERLAP,
                   "k1": K1, "b": B},
        "stats": stats,
        "docs": meta_docs,
    }
    if stamps is not None:
        # Each consumed tap cache's [mtime_ns, size], which `stale()` compares
        # for equality. Written even when empty: key presence is what tells
        # `stale()` this index can be judged by stamps at all. A writer that
        # cannot vouch for the caches passes None and leaves the key out, so
        # the index falls back to the mtime rule instead of being called
        # stale on every search.
        payload["stamps"] = stamps
    if formats is not None:
        # Each tap's cache format at build time, which `build` compares
        # before reusing that tap's documents (see `_tap_formats`).
        payload["formats"] = formats
    p = index_path()
    # Atomic swap: a bare write_text here can leave a truncated/corrupt index
    # on disk if the process dies mid-write or a query reads concurrently.
    try:
        paths.ensure_dirs()
        _write_postings(postings, None if carried is None else carried[1])
        util.atomic_write_text(p, json.dumps(payload))
    except OSError as e:
        raise _unsaved(e) from e
    # Drop the mtime-keyed cache so a reindex is visible to an immediately
    # following query even when the filesystem mtime granularity is coarse.
    _CACHE.pop(str(p), None)
    return stats


def _unsaved(e: OSError) -> BoostError:
    """The error for an index this process could not write to disk.

    Unlike a tap cache (catalog.rebuild_tap), the index is not a side effect
    here: `boost reindex` exists to write it, so failing to is an error. It
    used to surface as exit 70 and a crash report for a PermissionError on
    the temp file, in a cache dir doctor already flags. The directory named is
    the one the write was refused in, so a missing cache dir under a read-only
    ~/.boost names ~/.boost. `reindex` only gets here in that state because
    catalog.rebuild_tap tolerates the same refused mkdir while loading taps.
    chmod is offered only for a permission error, since it cannot help a full
    or read-only disk, and it is :func:`paths.chmod_command`'s: a cache dir at
    ``0o600`` lacks the search bit, which ``chmod u+w`` leaves exactly as
    stuck — the hint used to repeat itself after being followed.
    """
    d = Path(e.filename).parent if e.filename else paths.cache_dir()
    return BoostError("could not save the search index in %s (%s)"
                      % (paths.tilde(d), e.strerror or e),
                      hint=("run `%s`" % paths.chmod_command(d)
                            if isinstance(e, PermissionError) else None))


# ---------------------------------------------------------- published shards
#
# The keyword index is rebuilt on every machine from the same registries at
# the same pinned commits, and on one kind of machine it cannot be rebuilt
# properly at all: `boost catalog --import` restores catalogues with no clone
# behind them, so `read_body_full` degrades every entry to its metadata — 6.0%
# of the searchable text, measured. A shard carries one registry's documents as
# CI built them from a real clone, so importing it gives that machine the body
# index it could not make.
#
# THE FORMAT IS LOGICAL, NOT THE STORE. A shard holds each document's metadata
# and its own term frequencies — exactly what `_make_docs` produces — and never
# the SQLite layout. Doc ids are positional (`_save` enumerates), so merging is
# concatenation; and the on-disk layout can change again (v7 interned terms,
# v10 blobbed postings) without the merge logic caring.
#
# BM25 has no frozen global statistics to reconcile: `_bm25` derives `n` and
# every `df` from whatever is loaded, and `_save` recomputes `avg_len` from the
# documents it writes. That is why there is no analogue of
# `shards.incompatible` beyond the version check in `shard_problem`.

#: Shard schema this build reads and writes.
SHARD_FORMAT = 1

#: The per-document keys a shard must carry, with the type each must have.
_SHARD_DOC_FIELDS: dict[str, type] = {
    "n": str, "t": str, "f": str, "k": str, "l": int, "snip": str, "tf": dict}


def export_shard(tap: str) -> dict:
    """One registry's keyword documents plus the provenance to validate them.

    Built from the clone, not read back out of the index: an index on this
    machine may hold a stale or metadata-only copy of the tap, and a shard is
    published to *everyone*. For the same reason a tap with no clone is refused
    outright rather than exported — that is the bundle-import machine, whose
    documents are labels standing in for bodies, and publishing them would
    hand the 6% index to every machine that imports it.

    Deterministic for one (tap, commit, INDEX_VERSION): documents are sorted by
    path, so an unchanged registry exports identical bytes.
    """
    found = [t for t in registry.list_taps() if t.name == tap]
    if not found:
        raise BoostError("%r is not tapped here" % tap)
    t = found[0]
    if not t.is_cloned:
        raise BoostError(
            "%s has no clone here, so its index would hold catalog metadata "
            "instead of item bodies — refusing to export it" % tap,
            hint="`boost update` clones it")
    commit = _tap_commits().get(t.safe_name, "")
    if not commit:
        raise BoostError("cannot tell which commit %s is at" % tap)
    entries = [e for e in catalog.load_tap(t) if e.get("tap") == tap]
    docs = _make_docs(entries, {tap: t.path})
    docs.sort(key=operator.itemgetter("f", "n"))
    return {"format": SHARD_FORMAT, "engine": ENGINE,
            "index_version": INDEX_VERSION, "tap": tap, "commit": commit,
            "docs": [{k: v for k, v in d.items() if k != "c"} for d in docs]}


def _int(v: object) -> bool:
    """A real int — `bool` is an int subclass, and True is not a length."""
    return isinstance(v, int) and not isinstance(v, bool)


def shard_problem(shard: object, commit: str) -> str | None:
    """Why `shard` must not be merged for a tap at `commit`, or None.

    Every check runs before anything is written, and each is a refusal rather
    than a repair:

    * the engine, format and ``index_version`` must be this build's — the
      tokenizer and the document fields move with INDEX_VERSION, and a shard
      tokenized by another version would score against this index without
      raising;
    * the commit must be the tap's commit, and **two absences are not a
      match**: an empty commit on either side is refused. Accepting a stale
      shard would let :func:`build` mark that tap reused and serve it forever;
    * every document must belong to the shard's own tap and carry a whole,
      self-consistent term table (``l`` is the sum of ``tf``) — a truncated or
      edited document fails here instead of as a wrong ranking later.
    """
    if not isinstance(shard, dict):
        return "shard is not an object"
    if shard.get("engine") != ENGINE:
        return "shard is for engine %r, not %r" % (shard.get("engine"), ENGINE)
    if shard.get("format") != SHARD_FORMAT:
        return "shard format %r, this boost reads %d" % (
            shard.get("format"), SHARD_FORMAT)
    if shard.get("index_version") != INDEX_VERSION:
        return "shard is index version %r, this boost builds %d" % (
            shard.get("index_version"), INDEX_VERSION)
    tap = shard.get("tap")
    if not isinstance(tap, str) or not tap:
        return "shard names no tap"
    have = str(shard.get("commit") or "")
    if not have or not commit:
        return "commit unknown: shard %r, tap %r" % (have, commit)
    if have != commit:
        return "commit mismatch: shard %s, tap %s" % (have[:12], commit[:12])
    docs = shard.get("docs")
    if not isinstance(docs, list) or not docs:
        return "shard has no documents"
    for i, d in enumerate(docs):
        if not isinstance(d, dict):
            return "document %d is not an object" % i
        for key, typ in _SHARD_DOC_FIELDS.items():
            val = d.get(key)
            if not isinstance(val, typ) or (typ is int and not _int(val)):
                return "document %d has no valid %r" % (i, key)
        if not d["n"] or not d["f"]:
            return "document %d has an empty name or path" % i
        if not isinstance(d.get("h", ""), str):
            return "document %d has no valid 'h'" % i
        if d.get("m", 1) != 1 or isinstance(d.get("m"), bool):
            return "document %d has no valid 'm'" % i
        if d["t"] != tap:
            return "document %d belongs to %r, not %r" % (i, d["t"], tap)
        tf = d["tf"]
        if not tf or not all(isinstance(term, str) and term and _int(n)
                             and n > 0 for term, n in tf.items()):
            return "document %d has a malformed term table" % i
        if sum(tf.values()) != d["l"]:
            return "document %d length %d disagrees with its terms (%d)" % (
                i, d["l"], sum(tf.values()))
    return None


def import_shards(batch: Sequence[tuple[dict, str]]
                  ) -> list[tuple[str, bool, str]]:
    """Merge several shards, each against its tap's commit, in ONE write.

    Returns ``(tap, ok, reason)`` per input, in order. One write rather than
    one per shard because merging rewrites every posting already in the index:
    a catalogue of 460 shards imported one at a time would rewrite the whole
    store 460 times. The other taps' postings are carried, as in
    :func:`build`, rather than decoded and re-encoded.

    Verify before replacing: every shard is checked by :func:`shard_problem`
    first, and only the ones that pass touch the index. A refused shard leaves
    whatever this machine already had for that tap in place, and if none pass
    nothing is written at all.
    """
    results: list[tuple[str, bool, str]] = []
    accepted: dict[str, dict] = {}
    for shard, commit in batch:
        tap = str(shard.get("tap") or "") if isinstance(shard, dict) else ""
        why = shard_problem(shard, commit)
        if why is None and tap in accepted:
            why = "a second shard for %s in one import" % tap
        if why:
            results.append((tap, False, why))
            continue
        accepted[tap] = shard
        results.append((tap, True, "%d documents" % len(shard["docs"])))
    if not accepted:
        return results
    old = _load_raw()
    new_safe = {tap.replace("/", "__") for tap in accepted}
    commits: dict[str, str] = {}
    docs: list[dict] = []
    # Stamps carry over for the taps kept as they were; an imported tap gets
    # its cache's stamp now. An old index with no stamps stays without them,
    # so `stale()` keeps judging it by mtime rather than by an empty map that
    # would call every cached tap changed on every search.
    stamps: dict[str, list[int]] | None = None
    formats: dict[str, int] = {}
    carried: dict[str, Carried] | None = None
    if old is not None:
        commits = {k: v for k, v in (old.get("commits") or {}).items()
                   if k not in new_safe}
        old_formats = old.get("formats")
        if isinstance(old_formats, dict):
            formats = dict(old_formats)
        else:
            # An index from before formats were recorded: its kept taps are
            # unvouched, and leaving them out of the map written below would
            # let `_reusable` judge them by commit alone. A format no cache
            # carries makes the next build re-index them once instead.
            formats = dict.fromkeys(old.get("commits") or {}, _UNKNOWN_FORMAT)
        old_stamps = old.get("stamps")
        if isinstance(old_stamps, dict):
            stamps = dict(old_stamps)
        keep = {d["t"].replace("/", "__") for d in old.get("docs", [])}
        kept, carried = _reuse(old, keep - new_safe)
        if kept is None:
            # The other taps' term frequencies are unreadable, so keeping
            # their docs would keep rows no query can reach. Drop them with
            # their commits: `stale()` then sees those taps missing and the
            # next search re-indexes them.
            commits, kept = {}, []
        docs = kept
    if stamps is not None:
        current = _tap_stamps()
        stamps = {k: v for k, v in stamps.items() if k in commits}
        stamps |= {k: current[k] for k in new_safe if k in current}
    # Kept taps keep the format their docs were built against; an imported
    # tap is recorded at its cache's format now, so the next build does not
    # throw the import away. A tap with no readable cache stays unrecorded.
    current_formats = _tap_formats()
    formats = {k: v for k, v in formats.items() if k in commits}
    formats |= {k: current_formats[k] for k in new_safe if k in current_formats}
    # Counted before the shards' docs are appended: they bring their own tf.
    carry = None if carried is None else (len(docs), carried)
    for tap, shard in accepted.items():
        commits[tap.replace("/", "__")] = str(shard["commit"])
        docs.extend({**d, "c": 0} for d in shard["docs"])
    _save(docs, commits, stamps, formats, carried=carry)
    return results


def import_shard(shard: dict, commit: str) -> tuple[bool, str]:
    """:func:`import_shards` for one shard: ``(ok, reason)``."""
    _tap, ok, reason = import_shards([(shard, commit)])[0]
    return ok, reason


def complete_tap_commits() -> dict[str, str]:
    """Tap name -> commit, for taps this index holds WITH their bodies.

    The "already current, skip the download" question for keyword shards, and
    it cannot be the recorded commit alone. A bundle-import machine indexed
    every tap at exactly the commit the manifest publishes — from metadata —
    so a commit-only test would call its 6% index current and never fetch the
    shard that fixes it. A tap with any metadata-only document is left out.
    """
    raw = _load_raw()
    if raw is None:
        return {}
    partial: set[str] = set()
    names: dict[str, str] = {}
    for d in raw.get("docs", []):
        safe = d["t"].replace("/", "__")
        names[safe] = d["t"]
        if d.get("m"):
            partial.add(safe)
    out: dict[str, str] = {}
    for safe, commit in (raw.get("commits") or {}).items():
        if safe in names and safe not in partial and commit:
            out[names[safe]] = str(commit)
    return out


def _now() -> str:
    return util.now_iso()


# ----------------------------------------------------------------- query

_CACHE: dict[str, object] = {}


def _load_raw() -> dict | None:
    p = index_path()
    key = str(p)
    try:
        st = p.stat()
    except OSError:
        _CACHE.pop(key, None)
        return None
    # (mtime_ns, size), not bare mtime: a rewrite landing inside one mtime
    # tick would otherwise serve the previous index from this cache forever —
    # the same stamp `catalog._cached_tap` already uses, for the same reason.
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _CACHE.get(key)
    if isinstance(cached, tuple) and cached[0] == stamp:
        return cached[1]  # type: ignore[return-value]
    data = jsonstate.read_object(p)[0]
    if data is None or data.get("version") != INDEX_VERSION:
        return None
    _CACHE[key] = (stamp, data)
    return data


def ready() -> bool:
    """True when a usable index exists on disk.

    Both halves are required: the JSON carries the documents, the SQLite file
    carries the postings, and scoring needs both. A docs-only index — or one
    whose store exists but is not a readable database — reports not ready
    rather than silently returning zero hits for every query, so ``ensure``
    rebuilds it.
    """
    raw = _load_raw()
    return bool(raw and raw.get("docs") and postings_readable())


def index_completeness() -> dict | None:
    """How much of the index on disk is the corpus, and how much is its labels.

    Returns ``None`` when there is no readable index — the same answer
    :func:`_load_raw` gives, rather than a zeroed dict, because "no index" and
    "an index carrying no bodies" are different situations with different
    remedies and must not render alike.

    ``body_share`` is a share of **tokens**, not of documents, and that is the
    whole point. An entry whose body is missing still produces a document, so a
    document share sits at 1.0 until the moment it drops to 0.0 and tells a
    partially-cloned machine nothing.

    It describes **this index**, not the corpus behind it: the fraction of the
    tokens actually indexed that came from a document carrying a body. The
    share of the *corpus's* text that made it in is a different number, and it
    is not computable here — the bodies that were never read have no token
    count to compare against, by construction. An earlier version of this
    docstring claimed the value "reproduces the measurement the roadmap card
    made by hand ... or 6.0% of the searchable text". It does not: for that
    input every token indexed came from metadata, so it returns **0.0**. The
    two move in opposite directions, and because a body runs about an order of
    magnitude longer than the metadata standing in for it, presenting this as
    corpus completeness overstates a half-cloned machine badly. Callers must
    say which share they are quoting; :func:`cmd_reindex` quotes
    ``metadata_only_tokens / tokens`` and names it.

    Reads the persisted totals rather than re-deriving them, so asking is a
    stat plus a cached parse — nothing walks the corpus.
    """
    raw = _load_raw()
    if raw is None:
        return None
    stats = raw.get("stats") or {}
    tokens = int(stats.get("tokens") or 0)
    metadata_only_tokens = int(stats.get("metadata_only_tokens") or 0)
    return {
        "docs": int(stats.get("docs") or 0),
        "metadata_only": int(stats.get("metadata_only") or 0),
        "tokens": tokens,
        "metadata_only_tokens": metadata_only_tokens,
        # Guarded on `tokens`, not on `docs`: an index of documents that all
        # tokenized to nothing would divide by zero, and 0.0 is the honest
        # answer there — no body text is present.
        "body_share": (1.0 - metadata_only_tokens / tokens) if tokens else 0.0,
    }


def stale() -> bool:
    """True when the index no longer reflects the taps on disk.

    ``ready()`` only asks whether an index *exists*, which is why ``ensure()``
    would serve a first build forever: ``boost tap X`` rebuilds X's catalog
    cache but nothing rebuilt the BM25 index, so ``boost search`` answered "no
    matches" — and suggested searching GitHub — for a skill ``boost info`` could
    already describe from the same machine.

    Deliberately **stat-only**. The obvious test, comparing ``_tap_commits()``
    against the stored commits, means parsing every tap's catalog JSON on every
    search — reintroducing exactly the cold-start cost that moving postings into
    SQLite existed to remove. Two cheap signals cover it instead:

    * the tap set must still match the set the index recorded (catches a tap
      added or removed, neither of which need touch an existing cache file);
    * every tap's catalog cache must still carry the ``(mtime_ns, size)``
      stamp it had when ``build()`` consumed it (catches a tap whose contents
      moved and were re-cached).

    The stamp is compared for **equality**, never ordered against the index's
    own mtime. "Cache newer than index" only works while the clock never runs
    backwards: an index built while the clock ran ahead stayed "fresh" until
    the wall clock caught up with it, and every tap update in between went
    unsearchable while doctor said healthy. Equality also closes the gap where
    a cache was rewritten inside the index's own mtime tick.

    An index written before stamps were recorded has no ``stamps`` key and is
    judged the old way, so upgrading does not force a full rebuild; its next
    build records stamps. The one exception is such an index whose mtime is in
    the future, which the old rule can never call stale: it rebuilds once.
    """
    raw = _load_raw()
    if raw is None:
        return True
    taps = registry.list_taps()
    if {t.safe_name for t in taps} != set(raw.get("commits") or {}):
        return True
    stamps = raw.get("stamps")
    if isinstance(stamps, dict):
        # A tap recorded with no stamp had no cache at build time; one that
        # has a cache now is new content. A recorded stamp whose file is gone
        # is a change too. `.get` on both sides makes those two cases fall out
        # of the same inequality.
        return any(_stamp_of(t.cache_file) != stamps.get(t.safe_name)
                   for t in taps)
    try:
        built_at = index_path().stat().st_mtime
    except OSError:
        return True
    if built_at > time.time():
        # An index stamped in the future was built while the clock ran ahead,
        # and nothing can be "newer" than it until the clock catches up — the
        # bug stamps fix. Rebuild once; that build records stamps.
        return True
    for t in taps:
        try:
            if t.cache_file.stat().st_mtime > built_at:
                return True
        except OSError:
            continue        # no cache yet — build() will pick it up regardless
    return False


def ensure() -> bool:
    """Ensure a *current* full-content index exists, building it on first use.

    This makes BM25 search the default for every surface (CLI + MCP) without the
    user having to run ``boost reindex`` first. Returns True when RAG is usable.
    Never raises: with no taps, or if the build fails, it returns False so the
    caller degrades to frontmatter search instead of erroring.

    A stale index rebuilds rather than being served: ``build()`` reuses every
    tap whose commit is unchanged, so noticing one new tap costs one tap's
    indexing, not the whole corpus.
    """
    if ready() and not stale():
        return True
    if not registry.list_taps():
        return False
    try:
        build()
    except Exception:
        return False
    return ready()


def _bm25(query_terms: list[str], raw: dict,
          postings: dict[str, list[list[int]]]) -> dict[int, float]:
    """Score documents for ``query_terms``. Pure: postings are passed in.

    Reading them inside would hide I/O in the one function whose arithmetic is
    pinned exactly (`TestBm25Math`), and would tie the scorer to where postings
    happen to live — which is the thing this change moved.
    """
    docs = raw["docs"]
    n = len(docs)
    avg = raw.get("stats", {}).get("avg_len") or 1.0
    scores: dict[int, float] = defaultdict(float)
    for term in set(query_terms):
        plist = postings.get(term)
        if not plist:
            continue
        df = len(plist)
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for doc_id, tf in plist:
            dl = docs[doc_id]["l"] or 1
            denom = tf + K1 * (1 - B + B * dl / avg)
            scores[doc_id] += idf * (tf * (K1 + 1)) / denom
    return scores


def _passage(text: str, terms: Sequence[str], width: int = SNIP_WIDTH) -> str:
    """A ``width``-char window of ``text`` centered on the first query term.

    The stored ``snip`` is a large head of the matched chunk (``SNIP_STORE``);
    this surfaces the passage that earned the match rather than the chunk's
    first ``SNIP_WIDTH`` chars, improving both
    display and the rerank context sent to the LLM. Falls back to the head (the
    old ``piece[:width]`` behavior) when no term is present. Trimmed edges are
    marked with a single-character ellipsis.
    """
    text = text.strip()
    if len(text) <= width:
        return text
    low = text.lower()
    positions = [p for p in (low.find(t) for t in terms) if p >= 0]
    if not positions:
        return text[:width].rstrip() + "…"
    start = max(0, min(min(positions) - width // 4, len(text) - width))
    end = start + width
    snip = text[start:end].strip()
    lead = "…" if start > 0 else ""
    tail = "…" if end < len(text) else ""
    return lead + snip + tail


def snippets_by_key(hits: Sequence[Hit]) -> dict[tuple[str, str], str]:
    """Each hit's passage on one line, keyed by ``entry_key``.

    The passage is the engine's display window: the head of the best-matching
    chunk the index stored (``SNIP_STORE``), centred on the first query term
    found in it. It is evidence for a rank, not a proof of it: for "commit
    message conventions" the top row's description is about code in agent
    replies, and its passage reads "…the commit message conventions for this
    app". A term past the stored head is not in it, and a dense-only hit's
    passage is its nearest chunk. Keyed by row, not by position or name,
    because ``--smart`` reorders the rows and a filter drops some, and one
    name can be several rows. The stored text is Markdown with its line
    breaks, so whitespace collapses to single spaces; a hit with no passage
    has no key.
    """
    found: dict[tuple[str, str], str] = {}
    for h in hits:
        text = " ".join((h.get("snippet") or "").split())
        if text:
            found[entry_key(h["entry"])] = text
    return found


def entry_key(entry: dict) -> tuple[str, str]:
    """Identity of a catalog entry: the tap it came from and its file.

    NOT ``(name, tap)``, which both engines used and which is not unique. On the
    pinned 6-tap eval corpus 743 entries collapse to 694 such pairs; on a real
    83-tap install the roadmap item measures 1,557 of 11,147 (14.0%) colliding,
    worst case ``('survivorforge/cursor-rules', 'rule')`` x47. One tap can
    legitimately ship two different files under one name —

        docs/rules/backend/nodejs/express-mongodb/admin-interface-rule.mdc
        docs/rules/backend/nodejs/fullstack-mern-guide/admin-interface-rule.mdc

    — and keying on the name made the second shadow the first in a dict
    comprehension, so a query matching the first's body was reported under the
    second's name and description. ``skill_md`` is the tap-relative path, so
    ``(tap, skill_md)`` is 743/743 and 11,147/11,147 distinct respectively.

    Deliberately strict. An earlier draft fell back to the name when
    ``skill_md`` was missing, on the theory that a malformed row should not
    crash a search. It is the worse failure: the index side and the entry side
    then degrade differently, the keys stop matching, and retrieval silently
    returns *nothing* — which takes far longer to diagnose than a KeyError
    naming the field. Every catalog entry has ``skill_md`` (743/743 on the eval
    corpus), and INDEX_VERSION rejects any index built without it.
    """
    return (entry["tap"], entry["skill_md"])


@lru_cache(maxsize=1)
def _confidence_map() -> dict[str, str]:
    """``tap name -> confidence`` from the shipped registry catalog.

    Cached because dedup asks per hit and the catalog is 466 rows; parsing it
    inside a search loop would be a real cost for a value that cannot change
    while the process runs. A tap held under a row's former name has the
    row's confidence (:func:`config.registry_rows_by_name`).
    """
    return {name: str(row["confidence"])
            for name, row in config.registry_rows_by_name().items()
            if row.get("confidence")}


def registry_confidence(tap: str) -> str | None:
    """The shipped confidence for a tap, or None if it is not catalogued."""
    return _confidence_map().get(tap)


# Lower sorts better. Unknown registries rank below every known one rather than
# above, so an uncatalogued tap never outranks a vetted one by default.
_CONFIDENCE_ORDER = {"high": 0, "med": 1, "low": 2}


def source_rank(entry: dict) -> tuple[int, int]:
    """How much this copy's *source* is worth, for choosing between identical bodies.

    Only ever used inside a content cluster, where every candidate has the same
    body — so this decides where the user installs from, not what they find.

    The user's own ``curated`` flag comes first and the shipped ``confidence``
    second, deliberately: a maintainer opinion baked into the package should
    never override a decision the machine's owner made with `boost tap
    --curated`.
    """
    curated = 0 if entry.get("curated") else 1
    conf = _CONFIDENCE_ORDER.get(registry_confidence(entry.get("tap", "")) or "",
                                 len(_CONFIDENCE_ORDER))
    return (curated, conf)


def dedupe_by_content(hits: list[Hit], limit: int) -> list[Hit]:
    """Collapse byte-identical copies, then take ``limit``.

    Measured over 77 tapped registries: 78.3% of 29,938 entries are
    byte-identical duplicates (largest cluster 40 copies), and the
    natural-language query set averaged 4.94 of 10 result slots consumed by a
    repeat — worst case 9 of 10. Registries mirror each other, so N copies of one
    rule across N taps ate N of the ten slots a user sees.

    Clustering is on the **body**, never the name. 82.7% of entries share a name
    but only 78.3% share a body, and that ~4.4% gap is real distinct content —
    the ``admin-interface-rule`` pair fixed in #366 is two different rules under
    one name. Clustering on content cannot make that mistake: of 14,153 distinct
    bodies, the number of clusters spanning more than one name is zero.

    Within a cluster every copy is byte-identical, so *which* one survives is
    purely about where the user would rather install from: a ``curated`` tap wins
    over a better-ranked uncurated one. The cluster keeps its best score either
    way, so promoting the trusted copy never demotes the result.

    A hit with no recorded content hash is always kept — two unknowns must not
    collapse into each other, which would hide real results.
    """
    best: dict[str, int] = {}          # content hash -> index into `out`
    out: list[Hit] = []
    for hit in hits:
        digest = hit.get("content")
        if not digest:
            out.append(hit)            # unknown content is never a match
            continue
        seen = best.get(digest)
        if seen is None:
            best[digest] = len(out)
            out.append(hit)
            continue
        # Same body already shown. Keep its rank, but prefer a better source.
        kept = out[seen]
        if source_rank(hit["entry"]) < source_rank(kept["entry"]):
            # Copy the kept hit wholesale and swap only the entry: a literal
            # rebuild here would silently drop anything else the caller
            # carried on the hit (retrieve defers snippet windowing through
            # this function, so the carry is load-bearing, not hygiene).
            out[seen] = cast(Hit, {**kept, "entry": hit["entry"]})
    return out[:limit]


#: Cosine-similarity floor for two entries to collapse as near-duplicates.
#:
#: Deliberately conservative and deliberately unproven. `dedupe_by_content`
#: above shipped only after one count settled its safety: of 14,153 distinct
#: bodies, the clusters spanning more than one *name* numbered zero, so
#: collapsing on content hash could not merge two different skills. No
#: equivalent count exists yet for near-identical clustering — the measurement
#: the roadmap card asks for is "over a real corpus, at the chosen threshold,
#: count clusters spanning more than one meaning" and nobody has run it. Until
#: someone does, `collapse_near_duplicate_hits` stays reachable only opt-in
#: (see `retrieve_any`'s `collapse_near_duplicates` parameter), so the default
#: search path is unaffected by a threshold nobody has validated.
NEAR_DUPLICATE_THRESHOLD = 0.97


def _decode_vector(blob: bytes) -> array.array:
    """A stored float32 embedding blob as a sequence of floats."""
    vec = array.array("f")
    vec.frombytes(blob)
    return vec


def _cosine(a: array.array, b: array.array) -> float:
    """Cosine similarity of two float32 vectors, 0.0 for any comparison that
    cannot be trusted: a dimension mismatch (different embedding models) or
    either side being the zero vector. An ambiguous comparison must never read
    as a match, the same rule a missing content hash follows above.
    """
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if 0.0 in (norm_a, norm_b):
        return 0.0
    return dot / (norm_a * norm_b)


def collapse_near_duplicate_hits(hits: list[Hit],
                                  vectors: dict[tuple[str, str], bytes],
                                  limit: int,
                                  threshold: float = NEAR_DUPLICATE_THRESHOLD,
                                  ) -> list[Hit]:
    """Collapse entries whose embeddings are near-identical, then take ``limit``.

    Runs on the output of :func:`dedupe_by_content`, on the same contract —
    keep the earliest rank slot, promote a better source into it — for the
    residual that survives byte-identical dedup: the same skill translated or
    paraphrased across mirrors. Observed on a real 466-tap install: the query
    ``exa search`` returned ten rows that were all one skill in Japanese,
    Chinese, and five English variants, none sharing a body digest, so
    ``dedupe_by_content`` correctly kept every one of them apart.

    ``vectors`` maps ``entry_key(hit["entry"])`` to a raw float32 embedding
    blob, looked up by the caller (:func:`boost_cli.core.dense.entry_vectors`)
    rather than fetched here — this stays pure so it is cheap to test with
    synthetic vectors, and clustering ``hits`` is O(n * clusters), never
    O(n^2) against the whole store.

    A hit with no vector — no dense store built, or the entry never got one —
    is never merged into anything: two unknowns must not collapse into each
    other, the same rule :func:`dedupe_by_content` follows for a missing
    content hash.
    """
    out: list[Hit] = []
    reps: list[array.array | None] = []   # parallel to `out`
    for hit in hits:
        blob = vectors.get(entry_key(hit["entry"]))
        vec = _decode_vector(blob) if blob else None
        merge_at = None
        if vec is not None:
            for i, rep in enumerate(reps):
                if rep is not None and _cosine(vec, rep) >= threshold:
                    merge_at = i
                    break
        if merge_at is None:
            out.append(hit)
            reps.append(vec)
            continue
        kept = out[merge_at]
        if source_rank(hit["entry"]) < source_rank(kept["entry"]):
            out[merge_at] = cast(Hit, {**kept, "entry": hit["entry"]})
    return out[:limit]


def name_key(text: str) -> str:
    """``text`` as a name comparison key: case-folded, runs of ``-``, ``_``
    and whitespace folded to one ``-``, ends trimmed — so ``code_review``,
    ``Code-Review`` and ``code review`` are one key."""
    return re.sub(r"[\s_-]+", "-", text.casefold()).strip("-")


def promote_exact_name(hits: list[Hit], query: str) -> list[Hit]:
    """``hits`` with every hit whose name is the query moved to the front.

    Ranking is BM25 (or fused ranks), where a name is only a 3x-weighted
    field: a keyword-denser competitor outscored the item the user typed the
    exact name of — installed, even — and `boost search code_review` listed
    it second. Stable within both groups, so several items sharing the name
    keep their relative order, and scores are left as ranked: the score says
    how well the text matched, the position says what the user asked for.
    """
    want = name_key(query)
    if not want:
        return hits
    exact = [h for h in hits if name_key(str(h["entry"].get("name") or "")) == want]
    if not exact:
        return hits
    return exact + [h for h in hits if name_key(str(h["entry"].get("name") or "")) != want]


def _windowed(hits: list[Hit], terms: Sequence[str]) -> list[Hit]:
    """Window each hit's raw stored snip onto the query terms.

    Deferred to the hits actually returned: ranking carries the raw ``snip``
    through dedupe, and only the survivors pay ``_passage`` — the eager
    version computed 39,726 windows on a real machine to display 60.
    """
    return [cast(Hit, {**h, "snippet": _passage(h["snippet"], terms)})
            for h in hits]


def _retrieve_from_index(docs: list[dict], scores: dict[int, float],
                         terms: list[str], k: int, kind: str | None,
                         want: str = "") -> list[Hit] | None:
    """Rank from the index's own doc metadata — no full-catalogue parse.

    The slow path builds a ``live`` map by parsing every tap cache on the
    machine (458 files, ~100 MB, 0.32 s measured) to serve two needs: filter
    docs whose entry is gone, and hand back real entry dicts. On a fresh index
    both are answerable cheaper: every doc of a still-configured tap is live
    by construction (``ensure()`` rebuilds on staleness), and only the final
    ``k`` survivors need materialising — so only *their* taps' caches load.

    Ranking, dedupe and tie-breaks use index-side values (``n``/``h``/``k``)
    that ``build()`` copied from the same cache entries the slow path reads,
    plus a shadow entry carrying the two fields ``source_rank`` consults
    (``tap``, ``curated``) from one ``registry.list_taps()`` snapshot — never
    a second config read, and never :func:`registry.get`, which raises for a
    concurrently-untapped name.

    Returns ``None`` when any survivor's entry cannot be materialised (a tap
    cache vanished or moved under a stat-fresh index): the caller reruns the
    query through the explicit-entries path, whose output is the contract.
    Byte-identical-or-fall-back, never approximate.
    """
    taps = {t.name: t for t in registry.list_taps()}
    best: dict[tuple[str, str], tuple[float, str, str, str]] = {}
    for doc_id, score in scores.items():
        d = docs[doc_id]
        if kind is not None and d["k"] != kind:
            continue
        if d["t"] not in taps:      # untapped repos stop ranking, stale or not
            continue
        key = (d["t"], d["f"])
        prev = best.get(key)
        if prev is None or score > prev[0]:
            best[key] = (score, d["snip"], d.get("h", ""), d["n"])
    # An exact name match sorts first (see `promote_exact_name`), and does so
    # here, before the `k` cut, so it cannot be truncated away.
    ranked = sorted(best.items(),
                    key=lambda kv: (name_key(kv[1][3]) != want, -kv[1][0],
                                    kv[1][3], kv[0]))
    # The shadow entry carries exactly what downstream code reads before
    # materialisation: `source_rank` consults tap + curated, and the loop
    # below reads tap + skill_md. Nothing else — an extra field here would
    # be dead weight pretending to be contract.
    hits: list[Hit] = [
        {"entry": {"tap": key[0], "skill_md": key[1],
                   "curated": taps[key[0]].curated},
         "score": score, "content": digest,
         "snippet": snip}  # type: ignore[typeddict-item]
        for key, (score, snip, digest, _name) in ranked]
    # The FULL ranked list flows through dedupe, exactly as the slow path's
    # does: a curated duplicate at rank 3,000 legally replaces the displayed
    # source of survivor #1, so the promotion scan cannot be truncated.
    survivors = dedupe_by_content(hits, len(hits))
    loaded: dict[str, dict[tuple[str, str], dict]] = {}
    out: list[Hit] = []
    for hit in survivors:
        if len(out) == k:
            break
        tap_name = hit["entry"]["tap"]
        tap = taps.get(tap_name)
        if tap is None:             # promoted source raced an untap
            return None
        if tap_name not in loaded:
            loaded[tap_name] = {entry_key(e): e
                                for e in catalog.load_tap(tap)}
        entry = loaded[tap_name].get((tap_name, hit["entry"]["skill_md"]))
        if entry is None:
            return None
        out.append(cast(Hit, {**hit, "entry": entry,
                              "snippet": _passage(hit["snippet"], terms)}))
    return out


def retrieve(query: str, k: int = 60, kind: str | None = None,
             entries: list[dict] | None = None) -> list[Hit]:
    """Top-k full-content hits for ``query``. ``[]`` if the index is empty."""
    raw = _load_raw()
    if not raw or not raw.get("docs"):
        return []
    terms = tokenize(query)
    if not terms:
        return []
    # Substitute before scoring, not after: the expanded term has to reach the
    # snippet windowing too, or the hit is highlighted on a word it does not
    # contain.
    substitutions = stem_expansions(terms)
    if substitutions:
        terms = [substitutions.get(t, t) for t in terms]
    docs = raw["docs"]
    scores = _bm25(terms, raw, read_postings(terms))
    want = name_key(query)
    if entries is None:
        fast = _retrieve_from_index(docs, scores, terms, k, kind, want)
        if fast is not None:
            return fast
        # An entry vanished between index and cache: answer from the full
        # catalogue exactly as before the fast path existed. One side effect
        # rides along only here now — load_tap's rescan of old-CACHE_FORMAT
        # caches, which otherwise happens on tap operations and build().
        entries = catalog.all_entries()
    live = {entry_key(e): e for e in entries}
    best: dict[tuple[str, str], tuple[float, str, str]] = {}
    for doc_id, score in scores.items():
        d = docs[doc_id]
        if kind is not None and d["k"] != kind:
            continue
        key = (d["t"], d["f"])
        if key not in live:
            continue
        prev = best.get(key)
        if prev is None or score > prev[0]:
            best[key] = (score, d["snip"], d.get("h", ""))
    # Tie-break on the displayed name, not the identity key: the key is now
    # (tap, path), and ordering by it would silently reshuffle equal-scoring
    # results relative to every previous release.
    ranked = sorted(best.items(),
                    key=lambda kv: (name_key(live[kv[0]]["name"]) != want,
                                    -kv[1][0], live[kv[0]]["name"], kv[0]))
    # Over-fetch, then collapse byte-identical copies before taking k — the
    # duplicates have to be removed from the pool, not from the visible page,
    # or they still consume the slots they were removed from.
    hits: list[Hit] = [
        {"entry": live[key], "score": score, "content": digest,
         "snippet": snip}  # type: ignore[typeddict-item]
        for key, (score, snip, digest) in ranked]
    return _windowed(dedupe_by_content(hits, k), terms)


def rerank_cache_path() -> Path:
    """Where cached rerank orders live; in ``paths.INTERNAL_CACHE_FILES``."""
    return paths.cache_dir() / "rerank_cache.json"


#: FIFO cap on cached rerank orders. 200 entries is a few days of real use at
#: a few KB total; the point is bounding the file, not maximising hits.
RERANK_CACHE_CAP = 200


def _rerank_cache_load() -> dict:
    """The cache as a dict, ``{}`` for missing/corrupt — never an error."""
    return jsonstate.read_object(rerank_cache_path())[0] or {}


def _rerank_cache_get(key: str) -> list | None:
    """A cached name order for ``key``, or None on any doubt at all."""
    order = _rerank_cache_load().get(key)
    return order if isinstance(order, list) and order else None


def _rerank_cache_put(key: str, order: list) -> None:
    """Store ``order``, evicting oldest-inserted beyond the cap.

    JSON objects round-trip in insertion order, so the dict itself is the
    FIFO — no timestamps to tie-break. Best-effort on purpose: a read-only
    cache dir loses the cache, never the search, and a concurrent writer
    clobbering this write costs a future miss, not corruption.
    """
    cache = _rerank_cache_load()
    cache.pop(key, None)
    cache[key] = order
    while len(cache) > RERANK_CACHE_CAP:
        cache.pop(next(iter(cache)))
    with contextlib.suppress(OSError):
        paths.ensure_dirs()
        util.atomic_write_text(rerank_cache_path(), json.dumps(cache))


#: The label `rerank` returns when the LLM pass actually ran. Every other value
#: is a retrieval engine's own name, i.e. "the rerank did not happen". Callers
#: that quote what the rerank buys have to be able to tell those apart without
#: string-matching a literal that could drift.
LLM_RANKER = "Claude relevance"


def rerank(query: str, hits: list[Hit], limit: int = 10,
           engine: str = "BM25 full-content") -> tuple[list[Hit], str]:
    """Reorder the shortlist with the LLM bridge; degrade to ``engine`` order.

    ``engine`` is the label from whichever retrieval actually produced ``hits``.
    Both degrade paths below return it rather than a hard-coded string: this
    function does not know how the shortlist was built, and guessing was wrong
    for every user whose dense store worked. Naming a specific wrong engine is
    worse than naming none — the label is the only signal about which engine
    answered, so a confident "BM25 full-content" sent debugging somewhere else.

    The default keeps direct callers unchanged; ``search`` passes the real one.

    Repeat calls answer from a small on-disk cache keyed on a hash of exactly
    what the LLM would see — query, limit, and the candidate listing — so it
    self-invalidates on any reindex, ranking drift, or snippet change without
    ever inspecting why. Only the parsed name order is stored; a hit replays
    through the same deterministic reorder below, and keeps the LLM_RANKER
    label because it *is* the LLM's ordering. ``BOOST_NO_RERANK_CACHE=1``
    bypasses both read and write (the Tier 2a eval sets it, so a graded
    rerank is always live).
    """
    top = hits[:max(limit, 15)]
    if not ai.available():
        return hits[:limit], engine
    listing = "\n".join(
        "- %s [%s]: %s" % (h["entry"]["name"], h["entry"].get("kind", "skill"),
                           (h["snippet"] or h["entry"].get("description", ""))[:180])
        for h in top)
    caching = not typedvalue.env_flag("BOOST_NO_RERANK_CACHE", unknown=True)
    cache_key = hashlib.sha256(
        ("%s\n%d\n%s" % (query, limit, listing)).encode("utf-8", "replace")
    ).hexdigest()
    order = _rerank_cache_get(cache_key) if caching else None
    if order is None:
        reply = ai.ask(
            "Task: %s\n\nCandidate skills (name, kind, best matching text):\n%s\n\n"
            "Order the skill names best-match-first for the task. "
            "Reply with ONLY a JSON array of names." % (query, listing),
            system="You rank AI coding skills by how well they fit a task.",
            max_tokens=400)
        order = _json_array(reply)
        if not order or not names_any(hits, order, lambda h: h["entry"]["name"]):
            # The model answered but not with a JSON array — or with one that
            # names no candidate, which reorders nothing — so the ordering
            # falls back to whatever retrieval produced, and so must the
            # label. Not cached: a degrade reply is a retry, not an answer.
            if reply:
                ai.note_bad_reply("no JSON array of names" if not order
                                  else "named none of the candidates", reply)
            return hits[:limit], engine
        if caching:
            _rerank_cache_put(cache_key, [str(n) for n in order])
    return (reorder_by_names(hits, order, lambda h: h["entry"]["name"])[:limit],
            LLM_RANKER)


def names_any(items: list, order: Sequence, name_of) -> bool:
    """True when the LLM's name ``order`` names at least one of ``items``.

    :func:`reorder_by_names` always returns a permutation, so a reply of
    invented names hands back the input order unchanged — and a caller that
    labelled that "ranked by the AI" credited it with retrieval's order.
    """
    names = {str(name_of(it)) for it in items}
    return any(str(n) in names for n in order)


def reorder_by_names(items: list, order: Sequence, name_of) -> list:
    """``items`` reordered by an LLM's name ``order``, losing none of them.

    The model answers with names, but a name is not an identity: two taps can
    ship different skills both called ``brainstorming``, and a rule and a skill
    can share one. Mapping each name to a *single* item kept the last homonym
    and dropped the others, so a rerank meant to reorder the shortlist shrank
    it. Each name therefore selects every item carrying it, in their incoming
    (retrieval) order; a name the model repeats or invents selects nothing new;
    items it did not name follow in their incoming order. The output is always
    a permutation of the input.
    """
    groups: dict[str, list] = {}
    for it in items:
        groups.setdefault(str(name_of(it)), []).append(it)
    named = list(dict.fromkeys(str(n) for n in order))
    picked = [it for n in named for it in groups.pop(n, [])]
    return picked + [it for it in items if str(name_of(it)) in groups]


# The damping constant from the original reciprocal-rank-fusion paper. It is
# why plain RRF needs no tuning: large enough that the top few ranks are close
# together, so one engine's confident #1 cannot bury the other engine's #2.
RRF_K = 60


def rrf_fuse(rankings: list[list[Hit]], limit: int = 60) -> list[Hit]:
    """Fuse ranked hit lists by reciprocal rank: ``sum 1/(RRF_K + rank)``.

    Fuses on **ranks, not scores**, which is the whole point. A BM25 score and
    a cosine similarity are on incomparable scales, so blending them needs a
    calibration step that has to be fitted and re-fitted per corpus; rank
    fusion sidesteps it entirely and is the respected zero-tuning default.

    Entries are identified by ``entry_key`` — the same key both engines dedupe
    on — and the first ranking's hit object wins, so the caller passes BM25
    first and keeps its query-term-highlighted snippet for display.

    The returned ``score`` is the fused rank score, not a BM25 score: it exists
    to order these hits against each other, and comparing it to a raw BM25
    score from elsewhere would be meaningless.
    """
    scores: dict[tuple[str, str], float] = {}
    chosen: dict[tuple[str, str], Hit] = {}
    for hits in rankings:
        for rank, hit in enumerate(hits, start=1):
            entry = hit["entry"]
            key = entry_key(entry)
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            chosen.setdefault(key, hit)
    ordered = sorted(scores, key=lambda key: (-scores[key], key[0], key[1]))
    fused: list[Hit] = [
        {"entry": chosen[key]["entry"], "score": scores[key],
         "snippet": chosen[key]["snippet"]}  # type: ignore[typeddict-item]
        for key in ordered[:limit]]
    return fused


def content_hashes() -> dict[tuple[str, str], str]:
    """``entry_key`` -> content hash, read from the BM25 index.

    The dense store does not carry the hash and does not need to: BM25 indexes
    the same entries and auto-builds on first search, so one map serves every
    engine. Keeping it in one place also means the two engines can never
    disagree about which copies are identical.
    """
    raw = _load_raw()
    if not raw:
        return {}
    return {(d["t"], d["f"]): d["h"]
            for d in raw.get("docs", []) if d.get("h")}


def _with_content(hits: list[Hit]) -> list[Hit]:
    """Attach content hashes to hits that lack them (dense, and fused output)."""
    if all(h.get("content") for h in hits):
        return hits
    hashes = content_hashes()
    if not hashes:
        return hits
    filled: list[Hit] = []
    for h in hits:
        if h.get("content"):
            filled.append(h)
            continue
        filled.append(cast(Hit, {
            "entry": h["entry"], "score": h["score"], "snippet": h["snippet"],
            "content": hashes.get(entry_key(h["entry"]), "")}))
    return filled


#: :func:`retrieve_any`'s label when the dense store answered alone: either no
#: BM25 index exists, or one does and matched nothing. A caller that built the
#: BM25 index first (``cmd_search`` does, via ``ensure``) can read it as "no
#: keyword matched" — k-NN returns its whole pool for any query at all, so
#: those rows are the nearest by meaning, not matches. Measured on a real
#: install: BM25 returns rows for all 141 golden queries and for none of the
#: keyboard-mash queries tried, so the signal needs no score threshold.
DENSE_ONLY_ENGINE = "dense vectors"


def retrieve_any(query: str, k: int = 60, kind: str | None = None,
                 entries: list[dict] | None = None,
                 collapse_near_duplicates: bool = False,
                 report: dict | None = None,
                 ) -> tuple[list[Hit] | None, str]:
    """Fuse BM25 and dense when both are available; floor to whichever is.

    Returns ``(hits, engine_label)``; ``hits`` is ``None`` only when no index of
    any kind exists so the caller can fall back to ``catalog.search``.

    Public because every retrieval entry point must make the same engine
    choice: `cmd_search` calling ``retrieve`` directly meant the CLI could
    never use a built dense index, while the MCP path could.

    This used to *prefer* dense whenever it was ready. The golden-set eval
    retired that: over 91 queries BM25 and local dense tie on hit@1, with the
    recall and MRR gaps inside the noise floor, while human-phrased queries
    separate them sharply in opposite directions. Preferring either one hands
    half the queries to the engine that is worse at them, so they are fused.

    Both engines are over-fetched to ``RRF_K`` before fusing. Fusing only the
    top-k of each would discard exactly the candidates the other engine was
    going to promote, which is most of the value.

    ``collapse_near_duplicates`` runs :func:`collapse_near_duplicate_hits` over
    the result, on top of the byte-identical dedup every branch below already
    does — off by default (see :data:`NEAR_DUPLICATE_THRESHOLD` for why) and a
    no-op whenever no dense store is built, since that is the only source of
    the embeddings the collapse needs.

    ``report``, when given, gets two answers about what lies past this page.
    A page shorter than ``k`` answers neither by itself: rows leave it *after*
    the engines answer (the byte-identical dedupe, the near-duplicate
    collapse), and the dense engine stops at its KNN cap, not at the end of
    its store.

    - ``more``: rows may exist past this page, so its length is not a count
      of every match. The footer reads it.
    - ``widen``: asking again with a larger ``k`` can return rows this page
      lacks. :func:`retrieve_filtered` reads it. It is False where ``more``
      is True only for a dense pool clamped at :data:`dense.VEC0_K_MAX`.

    Both are False with no index.
    """
    from . import dense
    if report is not None:
        report.update(more=False, widen=False)
    pool = max(k, RRF_K)
    reach: dict = {}
    dense_hits = dense.retrieve(query, k=pool, kind=kind, entries=entries,
                                report=reach) if dense.ready() else None
    # An empty list is not the same answer as None. ``dense.retrieve`` returns
    # ``[]`` whenever every KNN neighbour was dropped for a kind mismatch or
    # for no longer being live, which is a *thin index*, not a verdict on the
    # query — and taking it as final short-circuits the documented "everything
    # degrades to BM25" contract, so `boost search` answered "no results" while
    # a perfectly good BM25 index sat unused. Only a non-empty dense result
    # counts as a ranking to fuse.
    bm25_hits = retrieve(query, k=pool, kind=kind,
                         entries=entries) if ready() else None
    # Dedupe at this seam as well as inside `retrieve`, because dense hits carry
    # no hash of their own and fusion can reintroduce a duplicate that BM25
    # already dropped — the copies are distinct `(tap, path)` keys, so RRF has
    # no reason to treat them as one.
    if dense_hits and bm25_hits:
        # Fuse the whole union and cut to `k` only after the dedupe. Cutting
        # first let mirrored copies spend the page: each dense hit of a mirror
        # tap ties its BM25 original, the pair takes two of `k` slots and
        # collapses into one, and a page of mirrors came back at half of `k`.
        # `boost search` read that short page as every match there was, and
        # `retrieve_filtered` as the engine running out, so it stopped
        # widening. Clusters keep their order; a cluster may now be shown by a
        # better-sourced copy that sat past the old cut, as BM25's own dedupe
        # already chooses, and the tail fills.
        fused = rrf_fuse([bm25_hits, dense_hits],
                         limit=len(bm25_hits) + len(dense_hits))
        hits, engine = dedupe_by_content(_with_content(fused), k), \
            "hybrid RRF (BM25 + dense)"
    elif dense_hits:
        hits, engine = dedupe_by_content(_with_content(dense_hits), k), \
            DENSE_ONLY_ENGINE
    elif bm25_hits is not None:
        hits, engine = bm25_hits[:k], "BM25 full-content"     # already deduped
    else:
        return None, ""
    # BM25 needs no term here: it dedupes its whole ranking before the cut,
    # so a short BM25 list is the end and a full one fills the page. A short
    # dense list is the end only if its KNN reached the end of the store; a
    # stub that reports nothing is read by its length.
    dense_used = bool(dense_hits)
    dense_full = dense_used and len(dense_hits or ()) >= pool
    dense_end = reach.get("end", not dense_full)
    # A narrowed pass that scored the whole store (`dense.SCOPE_EXACT_MAX`, or
    # a store that is not quantized) filters its nearest pool down to
    # ``entries``, which can leave nothing while the scope's rows sit further
    # out. Its reach still says whether a larger k gets further.
    dense_ran = dense_used or (entries is not None and dense_hits is not None)
    widen = dense_ran and (
        dense_full or not (dense_end or reach.get("clamped", False)))
    beyond = widen or (dense_ran and not dense_end)
    # Again after fusion: RRF can still seat a competitor first (BM25 #2 +
    # dense #1 outranks BM25 #1 + dense #5), and dense alone never saw it.
    hits = promote_exact_name(hits, query)
    # Before the collapse, which shortens a full page without ending it.
    page_full = len(hits) >= k
    if collapse_near_duplicates:
        hits = _collapse_near(hits, k)
    if report is not None:
        report.update(more=page_full or beyond, widen=page_full or widen)
    return hits, engine


def _collapse_near(hits: list[Hit], limit: int) -> list[Hit]:
    """:func:`collapse_near_duplicate_hits` over ``hits`` with the store's
    vectors, or ``hits`` unchanged when there is no dense store to ask."""
    from . import dense
    if not hits or not dense.ready():
        return hits
    vectors = dense.entry_vectors([entry_key(h["entry"]) for h in hits])
    return collapse_near_duplicate_hits(hits, vectors, limit) if vectors else hits


#: How far :func:`retrieve_filtered` widens the pool before giving up: a
#: filter matching nothing in the first 16k hits is answered as capped rather
#: than ranking the whole catalogue (70k+ entries on a real machine).
FILTER_POOL_CEILING = 16384


def retrieve_filtered(query: str, k: int, want: int,
                      keep: Callable[[dict], bool], kind: str | None = None,
                      collapse_near_duplicates: bool = False,
                      ceiling: int = FILTER_POOL_CEILING,
                      entries: list[dict] | None = None,
                      ) -> tuple[list[Hit] | None, str, int, bool]:
    """:func:`retrieve_any`, widened until ``want`` hits pass ``keep``.

    Returns ``(hits, engine, k, more)`` — every hit of the last round,
    *unfiltered*, the ``k`` that round used, and ``retrieve_any``'s ``more``
    for it, so the caller knows whether rows may sit past the final pool.
    ``boost search --category`` filtered one page of ``max(60, limit * 4)``
    and returned whatever of it passed: 10 of a category's 20 matches against
    a ``--limit`` of 15, with nothing saying the rest sat past the cut. The
    pool grows fourfold until enough pass, a larger ``k`` can add nothing
    (``retrieve_any``'s ``widen``), or ``ceiling`` is reached. A page shorter
    than ``k`` is not the stop: duplicates leave the page after the engines
    answer, and a page of mirrors once stopped the widening on its first
    round. Stopping is not exhaustion: a dense pool clamped at its KNN cap
    stops the widening and still returns ``more``.

    The near-duplicate collapse runs once, after the last round and over
    only the rows that pass ``keep``. Inside the loop it compared every row
    with every cluster, round after round, up to the ceiling. A collapse over
    the whole pool could also fold a passing row into a cluster whose
    representative the filter then drops.

    ``entries`` narrows the corpus before ranking (:func:`retrieve_any`), as
    ``catalog.source_scope`` does for ``--tap``; ``keep`` then filters within it.
    """
    while True:
        report: dict = {}
        hits, engine = retrieve_any(query, k=k, kind=kind, entries=entries,
                                    report=report)
        if hits is None:
            return None, engine, k, False
        # An engine that does not report (a stub, a wrapper) keeps the old
        # reading of the page length.
        more = bool(report.get("more", len(hits) >= k))
        widen = bool(report.get("widen", more))
        if (sum(1 for h in hits if keep(h["entry"])) >= want
                or not widen or k >= ceiling):
            break
        k = min(k * 4, ceiling)
    if collapse_near_duplicates:
        passing = [h for h in hits if keep(h["entry"])]
        hits = (_collapse_near(passing, len(passing))
                + [h for h in hits if not keep(h["entry"])])
    return hits, engine, k, more


HEURISTIC_ENGINE = "heuristic relevance"


def retrieve_or_fallback(query: str, k: int, kind: str | None = None,
                         ) -> tuple[list[Hit], str]:
    """``retrieve_any`` with ``boost search``'s fallback: never ``None``.

    For a library caller that has no "no index" branch of its own. When the
    index cannot be made current (:func:`ensure` swallows every build failure
    and answers False — a read-only cache dir, a corrupt postings file) or no
    index answers, rank with ``catalog.search`` exactly as ``cmd_search`` does,
    narrowed to ``kind`` and cut to ``k``. Returning ``[]`` there instead told
    a chain "nothing matches" about items the CLI found on the same machine.
    An empty list therefore means nothing matched or nothing is tapped.
    """
    if ensure():
        hits, engine = retrieve_any(query, k=k, kind=kind)
        if hits is not None:
            return hits, engine
    scored = [(e, s) for e, s in catalog.search(query)
              if kind is None or e.get("kind", "skill") == kind]
    return ([Hit(entry=e, score=float(s)) for e, s in scored[:k]],
            HEURISTIC_ENGINE)


def search(query: str, limit: int = 10, kind: str | None = None,
           smart: bool = True,
           entries: list[dict] | None = None,
           report: dict | None = None) -> tuple[list[Hit], str] | None:
    """Two-stage RAG search: dense-or-BM25 retrieve -> optional LLM rerank.

    Returns ``(hits, ranker_label)``, or ``None`` when no index exists yet so
    the caller can fall back to ``catalog.search``.

    ``report``, when given, gets ``engine``: the retrieval label, which a
    successful rerank replaces in the return value. It is the one thing that
    says whether any keyword matched (:data:`DENSE_ONLY_ENGINE`), and
    "ranked by Claude relevance" over rows no keyword matched read as a
    confident answer.
    """
    k = max(60, limit * 4)
    if entries is None:
        hits, engine = retrieve_any(query, k, kind, entries)
    else:
        # A scope widens as `boost search --tap` does: a dense pass over the
        # whole store (`dense.SCOPE_EXACT_MAX`, or a store that is not
        # quantized) can hold none of its rows in the first pool, and one
        # call answered MCP `boost_search` with nothing.
        hits, engine, _k, _more = retrieve_filtered(
            query, k=k, want=limit, keep=lambda _e: True, kind=kind,
            entries=entries)
    if hits is None:
        return None
    if report is not None:
        report["engine"] = engine
    if smart:
        # Hand the retrieval label down rather than dropping it: when the
        # rerank degrades, this is the only thing that knows what actually ran.
        return rerank(query, hits, limit, engine=engine)
    return hits[:limit], engine


def _json_array(text):
    m = re.search(r"\[.*\]", text or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, list) else None
