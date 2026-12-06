---
id: nonsense-search-reads-as-a-confident-match
board: code
section: dx
status: shipped
category: UX · Search
complexity: S
impact: Med
wow: 4
note: fixed — the count line says no keyword matched, and the piped hint drops install
order: 385
owner: fix/search-meaning-only-matches
pr:
title: <code>boost search "asdfghjkl qwertyuiop"</code> answered &ldquo;59 matches&rdquo; and told an agent to install the top row
---
On a real 470-tap install with dense vectors built, a keyboard mash printed three rows, a full
meter, <code>59 matches · ranked by dense vectors</code>, and, piped as an agent reads it,
<code>install: boost install affaan-m/ECC:windows-desktop-e2e</code>. Exit 0.
<code>zzqxqzzqx</code> read <code>top 3 of 60+ retrieved</code>. With <code>--json</code> it returned
15 rows, each <code>"ranker": "dense vectors"</code>, the top one scoring 0.7121.

<code>rag.retrieve_any</code> labels a result <code>dense vectors</code> exactly when the BM25
index matched nothing. <code>cmd_search</code> always builds that index first. k-NN returns its whole
pool for any query, so the "matches" were nearest neighbours. BM25 returns rows for all 141 golden
queries and for none of the keyboard-mash queries tried, so the label needs no score threshold.
A typo can still land well: <code>kubernetes operator</code> misspelt in both words still finds <code>operating-kubernetes</code>.
So the rows stay and only the wording changes.

With that label, the count line now reads <code>no keyword matched 'Q' — nearest N by meaning
only; check the spelling</code>, in place of both the count and the <code>top N of 60+</code>
form. A query with no indexed term at all reads <code>no searchable keyword in 'Q'</code> and
gets no spelling advice. That covers <code>how to</code>, and also a script BM25 cannot index:
<code>小红书笔记</code> lands well, on <code>dbs-xhs-title</code>, and now carries no install hint. The piped hint keeps <code>read
one:</code> and drops <code>install:</code>. The rows, the per-page meter, the discover line and
<code>--json</code> are unchanged. The JSON stays byte-identical on the real install. The MCP
reply already said its rerank did not run, so it is untouched.
