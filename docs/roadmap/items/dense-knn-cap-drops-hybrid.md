---
id: dense-knn-cap-drops-hybrid
board: code
section: internals
status: shipped
category: Search · Correctness
complexity: S
impact: Medium
wow: 2
note: every vec0 KNN query is clamped to sqlite-vec's 4096-row limit, so a page past 512 hits keeps the dense half of hybrid search instead of silently dropping to BM25
order: 391
owner: fix/dense-knn-k-limit
pr:
title: A search page past 512 hits silently dropped the dense half of hybrid search
---
<b>The gap.</b> sqlite-vec refuses a KNN <code>LIMIT</code> above 4096 (&ldquo;k value in knn
query too large, provided 4104 and the limit is 4096&rdquo;). <code>dense.retrieve</code>
over-fetches eight chunks per hit, so any <code>k</code> over 512 raised. The
<code>OperationalError</code> handler meant for a Windows query-shape bug turned that into
<code>None</code>, and <code>rag.retrieve_any</code> read <code>None</code> as &ldquo;no dense
store&rdquo; and ranked by BM25 alone. On a copy of a 471-tap install,
<code>boost search --limit 128</code> was ranked by &ldquo;hybrid RRF (BM25 + dense)&rdquo; and
<code>--limit 130</code> by &ldquo;full-content BM25&rdquo;. A <code>--category</code> search
widens its pool fourfold until enough rows pass, so it crossed the line at its third round.

<b>The fix.</b> <code>VEC0_K_MAX = 4096</code>, and both <code>MATCH</code> queries (the binary
pass and the legacy float32 one) clamp their <code>LIMIT</code> to it. A page that wants more
than 4096 chunks gets the nearest 4096, which is what the rescore re-ranks anyway at
<code>RESCORE_POOL</code> 2048. <code>tests/unit/test_dense_quantized.py::TestAPagePastTheKnnCap</code>
retrieves at k=513 and 1000 on both layouts, and pins the constant against the loaded
extension: <code>LIMIT VEC0_K_MAX</code> answers and one more raises.
