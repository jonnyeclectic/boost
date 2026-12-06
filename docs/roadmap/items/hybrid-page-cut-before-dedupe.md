---
id: hybrid-page-cut-before-dedupe
board: code
section: pipeline
status: shipped
category: Search · Correctness
complexity: S
impact: High
wow: 3
note: hybrid fusion cuts to k after the content dedupe, not before, so a mirrored page fills, the count stops claiming to be complete, and --tap/--category keep widening until they find their matches
order: 392
owner: fix/hybrid-dedupe-after-cut
pr:
title: A filtered hybrid search said "no matches" for a tap that had fifteen, because mirrors spent the page
---
<b>The gap.</b> <code>rag.retrieve_any</code> fused BM25 and dense with
<code>rrf_fuse(..., limit=max(k, RRF_K))</code> and then collapsed byte-identical copies. A
dense hit from a mirror tap ties its BM25 original on rank, so the pair took two of the
<code>k</code> slots and collapsed into one. A page of mirrors came back at about half of
<code>k</code>, and two readers took the short page at its word:

- <code>boost search</code> printed it as every match there was: &ldquo;220 matches&rdquo; at
  <code>--limit 60</code>, from a pool of 240, on a copy of a 471-tap install.
- <code>rag.retrieve_filtered</code>, which widens the pool until <code>--limit</code> rows pass
  <code>--tap</code> or <code>--category</code>, reads fewer than <code>k</code> rows as the engine
  running out, and stopped at its first round. <code>boost search "set up code review" --tap
  trailofbits/skills</code> answered &ldquo;no matches &hellip; it matches outside that filter
  &mdash; drop --tap&rdquo;. The tap has fifteen.

<b>The fix.</b> Fuse the whole union of both rankings, then dedupe, then cut to <code>k</code>.
Clusters keep their order. On three real queries the 60 rows (name and tap) are identical to
main's, and only the count changes, to &ldquo;top 60 of 240+ retrieved&rdquo;. Two things
can differ elsewhere, both as BM25&rsquo;s own dedupe already behaves: a cluster may now be
shown by a better-sourced copy (<code>curated</code>, or higher shipped confidence) that sat
past the old cut, and when the old page was short, an exact-name hit admitted into the new
tail is promoted to row 1. The same tap-filtered search now lists its fifteen.

<b>Not covered.</b> A page shorter than <code>k</code> is still read as the engine running out
on three paths, all as on main: the dense-only branch (the BM25 index exists but matches
nothing, which is every non-ASCII query), where mirrors in the dense pool still collapse; a
hybrid page whose BM25 side has fewer than <code>k</code> distinct matches and whose dense side
is mostly their mirrors; and <code>--collapse-near-duplicates</code>, which can only shrink the
page after the cut. The fix is for <code>retrieve_any</code> to report exhaustion from the
engines&rsquo; raw lengths rather than the page&rsquo;s, for <code>retrieve_filtered</code> and
<code>boost search</code> to read.
