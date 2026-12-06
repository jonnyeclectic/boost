---
id: search-short-page-read-as-exhaustion
board: code
section: pipeline
status: shipped
category: Search · Correctness
complexity: S
impact: Medium
wow: 2
note: retrieve_any reports whether rows may sit past the page from the engines' own lengths, so a page shortened by the dedupe or the near-duplicate collapse no longer reads as every match, and filtered searches keep widening
order: 393
owner: fix/search-exhaustion-signal
pr:
title: A non-ASCII search said "54 matches", and "no matches" under --tap, because a short page was read as the end
---
<b>The gap.</b> <code>boost search</code> printed &ldquo;N matches&rdquo; when the page came back
shorter than <code>k</code>, and <code>rag.retrieve_filtered</code> stopped widening on the same
reading. Rows leave a page <em>after</em> the engines answer, to the byte-identical dedupe and
to <code>--collapse-near-duplicates</code>, so a short page was not the end on three paths
(<code>hybrid-page-cut-before-dedupe</code> names them): a dense-only page of mirrors, which is
every non-ASCII query because BM25 matches nothing; a hybrid page whose BM25 side has few
matches and whose dense side is their mirrors; and a collapsed page. On a copy of a 471-tap
install, <code>boost search 代码审查 --limit 15</code> said &ldquo;54 matches&rdquo; and, under
<code>--tap trailofbits/skills</code>, &ldquo;no matches&rdquo;.

<b>The fix.</b> <code>retrieve_any(..., report=)</code> fills <code>more</code>: a full page, or
an engine that answered its whole pool. Past <code>VEC0_K_MAX</code> a dense pool comes back
short whatever the store holds, so dense stops counting exactly where widening it stops
returning anything new. <code>retrieve_filtered</code> widens while <code>more</code> and returns
it; <code>boost search</code> reads it for &ldquo;top N of K+ retrieved&rdquo;. A caller or stub
that does not report keeps the old page-length reading. The same searches now say &ldquo;top 15
of 60+ retrieved&rdquo; and find six in the tap.
