---
id: search-tap-filters-after-ranking
board: code
section: dx
status: shipped
category: Search · Correctness
complexity: M
impact: High
wow: 3
note: --tap and --owner narrow the corpus before ranking, as MCP boost_search already did, so a tap's own copy of a mirrored skill is found and a narrowed dense search scores the scope exactly in one pass
order: 396
owner: fix/search-scope-before-dedupe
pr:
title: --tap JetBrains/skills "web design guidelines" did not show the tap's web-design-guidelines
---
<b>The gap.</b> `boost search --tap` ranked the whole catalogue and filtered the page
afterwards. Two things fell out. The byte-identical dedupe keeps one copy of a mirrored file,
preferring a curated tap, so a tap's own copy was folded into another tap's and then dropped by
the filter: on a 471-tap install, 503 non-curated rows duplicate curated ones, and
<code>--tap JetBrains/skills "web design guidelines"</code> showed neither of the tap's own
<code>web-design-guidelines</code> copies. And the dense pool is the store's nearest 480 rows, of
which a small tap holds a few or none, so the search widened round after round, re-embedding the
query each time. MCP's <code>boost_search</code> already narrowed the corpus first, so the CLI and
MCP answered the same question differently.

<b>The fix.</b> <code>catalog.source_scope</code> gives both the selected taps' rows, and the
engines rank only those. A quantized dense store scores a scope of up to 65,536 chunks exactly,
reading each vector once (<code>dense._knn_scoped</code>), so it finishes in one pass and the
result is complete rather than whatever of the scope sat in the global pool. Measured on a
2,717,866-chunk store, warm: JetBrains/skills 3.53 s to 0.50 s, with
<code>web-design-guidelines</code> first; trailofbits/skills on a CJK query 2.44 s to 0.51 s,
15 rows where it found 6; <code>--owner trailofbits</code> 0.98 s to 0.48 s. An unnarrowed search
is byte-identical. A narrowed search that matches nothing now says so for the taps it searched
("drop --tap to widen the search"), since the rest of the catalogue was never ranked.

<b>Not covered.</b> One tap of 487 holds more than 65,536 chunks and keeps the
whole-store pass. On a cold cache the 55,997-chunk tap's exact scan took 4.15 s, once.
