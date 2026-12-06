---
id: taps-and-list-redo-per-row-work
board: code
section: internals
status: shipped
category: Performance
complexity: S
impact: Med
wow: 3
note: boost taps 471 → 186 git log spawns (table), concurrent; boost list 469 → 1 known_agents() reads; output byte-identical
order: 385
owner: perf/taps-and-list
pr:
title: <code>boost taps</code> spawned 471 serial <code>git log</code>s to print 186 dates, and <code>boost list</code> read the agent table 469 times for one answer
---
<b>Measured on a copy of a real install</b> (471 taps, 285 of them pinned; 92 installed
skills). Both commands repeated per-row work whose answer was either thrown away or the
same every time.

<b><code>boost taps</code></b> ran <code>_tap_updated</code> &mdash; one
<code>git log -1 --date=short</code> &mdash; for every tap, one after another, while the table
prints <code>@sha</code> for a pinned clone and <code>not cloned</code> for a missing one. 471
spawns bought 186 printed dates. The table now reads a date only for a row whose cell is a
date (<code>_undated_cell</code>, the same predicate that renders the cell, so the two cannot
drift), and runs the reads eight at a time with <code>ThreadPoolExecutor</code>, in row order.
<code>--json</code> still publishes <code>updated</code> for every row, also eight at a time.
Spawns: table <b>471 &rarr; 186</b>, <code>--json</code> 471 (concurrent). In-process wall
time inside the macOS sandbox, which inflates process spawns: table 7.5&ndash;8.6 s &rarr;
1.7&ndash;1.9 s, <code>--json</code> 8.0 s &rarr; 3.1&ndash;3.6 s; most of what is left is
loading 471 catalogues.

<b><code>boost list</code></b> asked <code>agents.known_agents()</code> once per agent per row
through <code>_materialized_agents</code> &rarr; <code>written_agent_names</code> &rarr;
<code>materialization_is_written</code> &rarr; the write-set helpers: <b>469 reads</b>, 3,283
<code>aliases_store</code>, 6,572 <code>Path.resolve</code> and 59,611 <code>lstat</code> calls,
~90% of the command. <code>cmd_list</code> now reads the table once, after the
<code>--json</code> and empty-state returns that never needed it, and hands it down as
<code>known=</code>; every helper on the chain still reads a fresh one when given none. Reads:
<b>469 &rarr; 1</b>; 423&ndash;444 ms &rarr; 106&ndash;178 ms in the same sandbox. Deliberately not a process
memo: <code>boost mcp</code> is long-lived and an agent dir can appear between two calls, which
a test pins by disabling an agent between two <code>list</code> runs.

Output is byte-identical before and after for <code>taps</code>, <code>taps --json</code>,
<code>list</code> and <code>list --json</code> on that install (same sha1).
