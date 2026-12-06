---
id: noop-update-restamps-the-builtin-cache
board: code
section: internals
status: shipped
category: Performance · Bug
complexity: S
impact: High
wow: 3
note: every "everything up to date" rewrote one 3.5 KB file, and the next search paid a full BM25 rebuild for it
order: 385
owner: perf/builtin-noop-update
pr:
title: A no-op <code>boost update</code> rewrote the built-in tap's cache, so the next search rebuilt the whole 52k-entry BM25 index
---
<b>The rescan guard had a tap it could never spare.</b> <code>update</code> and <code>heal</code>
skip a tap whose cache <code>catalog.cache_is_fresh</code>, which compares the commit the cache
was scanned at against the clone's HEAD. <code>boost/builtin</code> has no <code>.git</code>, so its
HEAD is <code>""</code>, and "an unresolvable HEAD is never fresh". It started going through
<code>update</code> with <code>boost-first-carried-the-losing-trigger</code> (#491), which made
<code>update</code> re-copy it from the wheel, and from then on every run rescanned it and
<code>rebuild_tap</code> rewrote <code>boost__builtin.json</code>. The new file differed from the
old one only in its <code>generated</code> stamp. <code>rag.stale</code> is stat-only, though, so
the changed <code>(mtime_ns, size)</code> stamp marked the index stale, and the next CLI or MCP
search ran <code>rag.build</code>. On a real 471-tap install (52,023 indexed entries), the
audit timed that search at <b>22.2&ndash;22.5 s, 21.0 s of it in <code>rag.build</code></b>,
against 0.95 s warm. The MCP <code>boost_search</code> took 21,643 ms. <code>d1efd142</code> had
already removed the same rewrite for git taps. This only covers an update where no tap moves.
About 185 of those 471 taps follow HEAD, so a real update often moves one, and then the rebuild is
owed anyway (<code>bm25-index-is-one-json-blob</code>). What this removes is the rebuild that was
paid for nothing.

The first repro passed vacuously. Its fixture HOME has no built-in tap, because nothing there runs
<code>builtin.ensure_tap()</code>. On a real machine, <code>store.install</code>,
<code>setup</code> and the <code>mcp register</code> offer all run it, and the real
<code>config.json</code> lists <code>boost/builtin</code>.

<b>Fixed in <code>rebuild_tap</code>, where every caller benefits.</b> Before writing,
<code>catalog._holds</code> reads the cache on disk, gives it the new <code>generated</code>
stamp, re-serializes it the way <code>rebuild_tap</code> writes and compares the text. When the
text matches, the write is skipped and the file keeps its bytes and its mtime. Any other
difference is still written: an entry, the commit, the tap category, the format or a missing
stamp. A missing, unreadable or corrupt cache counts as holding nothing, so it is written over as
before, and a stale cache is never an error. The same goes for a cache dir that is not searchable
(0o600): there, <code>Path.exists</code> raises EACCES instead of answering, so the write is
tried and its failure is the warning the user gets, as before, not an exit 70. The comparison is on text, not on parsed values,
because parsed JSON treats <code>1</code> and <code>true</code> as equal.

Measured on a copy-on-write clone of that install, inside the macOS sandbox, which inflates
process spawns, over two rounds. <b>Before:</b> one builtin rescan (0.02 s) led to 1 write,
<code>rag.stale()</code> went from False to True, and the next <code>boost search</code> took
<b>37.8 s and 33.4 s</b>. <b>After:</b> the same rescan led to 0 writes,
<code>rag.stale()</code> stayed False, and the next search took <b>1.03 s and 0.58 s</b>.

The added check costs <b>0.11 s</b> on the largest cache on the machine (6,965 entries, 16.6
MB), and only when that tap is rescanned anyway. The same check round-trips that real file
byte-for-byte, so caches written by the shipped release are recognised as unchanged.

The same skip covers <code>heal</code>, <code>store.install</code> of a built-in item and both
built-in offers in <code>configuration.py</code>. One side effect: for a tap without git,
<code>generated</code> now records when its contents last changed, not when it was last
rescanned. That is the value <code>boost taps</code> UPDATED already claimed to show.

Pinned by <code>tests/unit/test_catalog_unchanged_rescan.py</code> (a no-op rescan of a git tap
and of the builtin keeps the bytes and the mtime, while a changed entry, commit, category,
stamp, corrupt file, missing file or unsearchable cache dir is still written or tried) and by
<code>tests/functional/test_update_heal_rescan.py::TestBuiltinTap</code>. That second test
registers the builtin, builds the index, runs <code>update</code> and <code>heal</code>, and
asserts <code>rag.stale()</code> stays False. It also checks that a revised built-in rule still
reaches the cache.
