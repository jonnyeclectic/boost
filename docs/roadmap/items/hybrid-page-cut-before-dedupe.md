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
The top of every page is unchanged: on three real queries the 60 rows (name and tap) are
identical to main's, and only the count changes, to &ldquo;top 60 of 240+ retrieved&rdquo;.
The same tap-filtered search now lists its fifteen.

<b>Not covered.</b> A dense-only store (no BM25 index) still dedupes a page of
<code>max(k, 60)</code> and can come back short; that layout only exists while BM25 is
building.
