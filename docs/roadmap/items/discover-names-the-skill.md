---
id: discover-names-the-skill
board: code
section: dx
status: shipped
category: Search · MCP
complexity: M
impact: High
wow: 3
note: boost_discover_github named a repo's GitHub blurb instead of the skill that matched, repeated repos, and returned fewer rows than asked; search never said discover existed once dense vectors made empty results rare
order: 384
owner: fix/discover-names-the-skill
pr: 1406
title: "<code>boost_discover_github</code> names the matched skill, one row per untapped repo — and search says where discover reaches"
---
<b>Why.</b> Measured over 12 niche queries on 2026-11-29, GitHub code search on
<code>filename:SKILL.md</code> found an on-task skill for 11 of 12, the best of every source
tried. The MCP tool kept that precision and hid it. A row showed the repo's GitHub blurb, which
named the matched path on 11% of rows. 18% of rows repeated a repo, and <code>limit=10</code>
returned 7 to 10 rows because the tapped filter ran after the cut. Files such as
<code>flutter-skill.md</code>, which boost cannot install as a skill, were listed. A rate limit
read "check <code>gh auth status</code>". And search pointed to discover only on a literally empty
result, which never happens once dense vectors are built: 0 of 10 true misses on the default taps.

<b>Shipped.</b> The CLI and MCP share one shaping path in <code>core/discovery.py</code>: exact
<code>SKILL.md</code> files only, untapped repos only, one row per repo, and the cut to
<code>limit</code> last. An MCP row names up to five of its matched paths and may quote the text
GitHub matched, from the same request. That text is folded to one line, cut to 160 characters and
scanned with <code>injectscan</code>. It is withheld on any finding, and the block ends with a line
saying the text is unreviewed. A failed search is worded from what <code>gh</code> said. A
<code>boost_search</code> hit reply ends with how many registries it searched and where discover
reaches, and <code>boost search</code> prints the same line under its footer.
