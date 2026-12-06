---
id: rescan-after-upgrade-is-silent
board: code
section: dx
status: shipped
category: CLI · Feedback
complexity: S
impact: Medium
wow: 1
note: the first command after an upgrade that bumps CACHE_FORMAT says it is rescanning tap catalogues, once, on stderr, instead of sitting silent for minutes
order: 395
owner: fix/rescan-says-so
pr:
title: The first search after an upgrade sat silent for three minutes while every tap was rescanned
---
<b>The gap.</b> A <code>CACHE_FORMAT</code> bump is how a scanner fix reaches every tap on a
machine: <code>load_tap</code> rescans each cache an older boost wrote, reading every item file
once. Nothing said so. On a copy of a 471-tap install the first <code>boost search</code> after
such a bump took 168 s, 137 s of it in <code>scan_dir</code> inside dense retrieval, with nothing
on screen; the next search then rebuilt the BM25 index for 111 s, under its own spinner.

<b>The fix.</b> <code>load_tap</code> says &ldquo;rescanning tap catalogues written by an older
boost — once, after an upgrade&rdquo; the first time in a process it rescans a stale cache, muted,
on stderr, so <code>--json</code> and the MCP server's stdout stay clean. A missing cache (a new
tap, a cleaned cache) and a stale cache whose clone is gone, which is served as it is, say
nothing.

<b>Not covered.</b> The rescan still costs what it costs, and the BM25 rebuild still lands on the
following search rather than this one.
