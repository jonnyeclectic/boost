---
id: hybrid-search-reads-every-catalogue
board: code
section: pipeline
status: shipped
category: Performance · Search
complexity: M
impact: Medium
wow: 3
note: a hybrid search parsed all 471 catalogues for its live filter; now only the KNN pool's taps, 1.11 s to 0.98 s wall, same output
order: 389
owner: perf/lazy-catalog-loads
pr:
title: Once a dense store was built, every search parsed all 471 catalogues again
---
<b>The regression.</b> The shipped <i>cold-search-reads-the-whole-catalogue</i>
taught <code>rag.retrieve</code> to materialise only its survivors&rsquo; taps,
but <code>dense.retrieve(entries=None)</code> still built its <code>live</code>
filter from <code>catalog.all_entries()</code>. So on any machine with a dense
store, hybrid search paid the whole parse anyway: on a copy of a real install
(471 taps, 52,023 entries) <code>all_entries</code> was 207&ndash;293 ms of a
~0.95 s <code>boost search</code>, for a KNN pool whose candidates come from
about 100 taps. Inside that parse, <code>_cache_record</code> asked
<code>config.registry_categories()</code> once per tap, re-keying all 686
bundled rows 471 times (38 ms) &mdash; a regression of the memo
<i>recategorised-taps-never-reach-a-tapped-machine</i> added for the file read.<br><br>
<b>Shipped.</b> <code>dense.retrieve</code> now reads only the configured taps
among its candidates&rsquo; (<code>catalog.tap_entries</code>). The filter
itself stays, because it is load-bearing: the store only syncs on a dense
build, so it can hold rows for a file since removed and for a tap since
untapped, and both are still dropped while the walk carries on to the next
live candidate. A handed-in corpus is still the live set as before.
<code>registry_rows_by_name</code> and <code>registry_categories</code> are
derived once per parse of <code>registries.json</code>, kept while the loader
hands back the same row objects (exactly as long as the file&rsquo;s stat stamp
holds), so a rewritten file or a swapped loader derives them again; callers
still get their own copies. <code>dense.build</code>&rsquo;s own
<code>all_entries</code> stays: it prunes rows against the whole corpus, and a
narrowed list there would delete live vectors.<br><br>
<b>Measured</b> (median of 5, interleaved with the old tree): <code>boost
search "review a pull request"</code> 1,109 ms to 976 ms wall; in process,
main() 985 ms to 784 ms, catalogue loading 216 ms (471 taps) to 97 ms (the
pool&rsquo;s 101), category lookups 38 ms to 3 ms. Seven queries in text and
<code>--json --limit 40</code>, the same seven through MCP
<code>boost_search</code>, and <code>--category</code>, <code>--owner</code>,
<code>--tap</code> and <code>--collapse-near-duplicates</code> runs print
byte-identical output before and after.<br><br>
<b>Left on the table.</b> Loading only the taps the final page reaches
(26&ndash;32 rather than ~100) would save another ~50 ms, but equal scores
are ordered by the candidates&rsquo; names, which only their rows carry, so a
walk that loads taps as it goes has to reproduce that order exactly. Not
attempted here.
