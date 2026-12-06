---
id: search-short-page-read-as-exhaustion
board: code
section: pipeline
status: shipped
category: Search · Correctness
complexity: S
impact: Medium
wow: 2
note: retrieve_any reports whether rows may sit past the page, and whether widening can reach them, from the engines and the dense KNN's own reach, so a page shortened by the dedupe, the collapse or the KNN cap no longer reads as every match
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

<b>The fix.</b> <code>retrieve_any(..., report=)</code> answers two questions. <code>more</code>:
rows may exist past this page, which the footer reads. <code>widen</code>: a larger <code>k</code> can
return rows this page lacks, which <code>retrieve_filtered</code> loops on. They differ for the dense
engine, which now says whether its KNN reached the end of the store and whether
<code>VEC0_K_MAX</code> clamped the fetch: past <code>k = 512</code> a dense pool stops at 4,096 chunks
however large the store, so widening it adds nothing while rows remain. The footer counts the rows
retrieved rather than <code>k</code>. A filtered search collapses near-duplicates once, over the rows
that pass, rather than on every widening round. The same searches now say &ldquo;top 15 of 54+
retrieved&rdquo; and, under the tap, &ldquo;top 6 of 1905+ retrieved&rdquo;, where the six are what
the dense pool reached, not the tap's every match.

<b>Not covered.</b> Each widening round embeds the query again (a network call when a Voyage or
OpenAI key is set) and repeats the dense scan, and a filter nothing satisfies widens to the
16,384-row ceiling: about 5.5 s warm on a 471-tap copy against 1.8 s before, when the first short
page stopped it with a wrong answer. Narrowing the pool to the tap or category before retrieval
would remove those rounds.
