---
id: rescan-after-upgrade-is-silent
board: code
section: dx
status: shipped
category: CLI · Feedback
complexity: S
impact: Medium
wow: 1
note: the commands after an upgrade that bumps CACHE_FORMAT say they are rescanning tap catalogues, on stderr, instead of sitting silent for minutes
order: 395
owner: fix/rescan-says-so
pr:
title: The first searches after an upgrade sat silent for minutes while every tap was rescanned
---
<b>The gap.</b> A <code>CACHE_FORMAT</code> bump is how a scanner fix reaches every tap on a
machine: <code>load_tap</code> rescans each cache an older boost wrote, reading every item file
once. Nothing said so. A command reads only the taps it needs, so the rescan spreads over the
next few commands. On a copy of a 471-tap install, the first <code>boost search</code> after
such a bump rescanned the 90 taps its dense pool reached and took 47 s; the second rescanned
the other 380 and rebuilt the BM25 index, 190 s. The first said nothing; the second showed only
&ldquo;refreshing the search index (taps changed)&rdquo;.

<b>The fix.</b> A process that rescans a stale cache says &ldquo;rescanning tap catalogues an
older boost wrote — each tap once, after an upgrade&rdquo;, once, muted, on stderr, so
<code>--json</code> and the MCP server's stdout stay clean. On a terminal it blanks the current
line first, which the search-index spinner may own, so the notice gets a line of its own. A
missing cache (a new tap, a cleaned cache) and a stale cache whose clone is gone, which is
served as it is, say nothing.

<b>Not covered.</b> The rescan still costs what it costs, spread over the commands that need
the taps.
