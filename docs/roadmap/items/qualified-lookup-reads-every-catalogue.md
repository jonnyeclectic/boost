---
id: qualified-lookup-reads-every-catalogue
board: code
section: pipeline
status: shipped
category: Performance · Lookup
complexity: S
impact: Medium
wow: 3
note: boost info owner/repo:name 0.42 s to 0.18 s on a 471-tap install; the find inside it 408 ms to 2 ms, same rows
order: 388
owner: perf/lazy-catalog-loads
pr:
title: A tap-qualified name parsed all 471 catalogues to read one
---
<b>The cost.</b> <code>owner/repo:name</code> is the form <code>boost search</code>
prints as the next step (<code>boost cat X:y</code>, <code>boost install X:y</code>),
and <code>catalog.find</code> answered it by reading every catalogue on the
machine &mdash; <code>pool = all_entries()</code> &mdash; and only then keeping
the rows of the tap the qualifier names. Measured on a copy of a real install
(471 taps, 52,023 entries): <code>boost info minio/skills:pr-review</code> spent
408 ms of its run in <code>find</code>, 380 ms of that in <code>all_entries</code>
(471 <code>load_tap</code> calls) to return the one row a single
<code>load_tap</code> finds in about 1 ms. Same regression class as the shipped
<i>cold-search-reads-the-whole-catalogue</i>: the answer already said which
taps could hold it.<br><br>
<b>Shipped.</b> <code>find</code> now reads only the configured taps the
qualifier can select (<code>catalog.tap_entries</code>, through the same
<code>tap_matches</code> tiers), and then runs <code>_in_tap</code> over them
unchanged. That is the same answer by construction: <code>_in_tap</code> keeps a
row only when its tap passes a tier, so a tap passing none contributes nothing;
an earlier tier matching one tap's <i>name</i> still cannot hide a later tier
whose tap ships the item. A qualifier selecting no configured tap reads
everything exactly as before, and the builtin fallback, the cross-tap ambiguity
error, the in-tap typo suggestions and the <code>stale_commit_hint</code> miss
path are untouched. The narrowed rows are indexed per call and kept out of the
four-slot name-index memo, so a run of qualified lookups cannot evict the
whole-catalogue index (rebuilding it costs about 0.1 s; indexing the largest
real tap, 6,965 entries, costs 3 ms).<br><br>
<b>Measured</b> (wall clock, median of 5, interleaved with the old tree):
<code>boost info minio/skills:pr-review</code> 422 ms to 177 ms, most of what
is left being interpreter start and imports; a fresh MCP server&rsquo;s first
<code>boost_read</code> of it 236 ms to 5 ms, and a repeat 9.3 ms to 3.1 ms.
<code>info</code> and <code>cat</code> on 15 inputs (every tier, a tap held under
a former name and its renamed row, two ambiguous tails, the builtin, typos, an
unknown qualifier, a path-shaped tail) and MCP <code>boost_read</code> /
<code>boost_info</code> on the same 15 print byte-identical output before and
after.
