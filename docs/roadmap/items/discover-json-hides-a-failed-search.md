---
id: discover-json-hides-a-failed-search
board: code
section: dx
status: shipped
category: CLI · Bug
complexity: S
impact: Med
wow: 3
note:
order: 386
owner: fix/discover-json-failure-envelope
pr:
title: With <code>gh</code> not logged in, <code>discover code review --json</code> printed <code>[]</code> and exited 0, and the hint called it a rate limit
---
With <code>gh</code> 2.106 installed but not logged in, <code>gh api</code> exits <b>4</b> with
&ldquo;To get started with GitHub CLI, please run: gh auth login / Alternatively, populate the
GH_TOKEN environment variable&rdquo;. <code>boost discover code review --json</code> then printed
<code>[]</code> with exit <b>0</b>, the same output as &ldquo;GitHub has no matches&rdquo;. The
per-row <code>source</code> key from <code>discover-searches-github-not-a-stale-sample</code>
cannot tell the two apart when there are no rows. <code>boost index --json</code> exits 1 with
<code>{"error", "hint"}</code> in the same state. Both said &ldquo;GitHub rate limit hit &mdash;
wait a minute&rdquo;, because <code>_RATE_LIMIT_MARKERS</code> counted <code>gh auth login</code>
as a rate-limit marker.

<b>Fix:</b> when the live search failed and the local index has nothing to show (not built, or
no match), <code>discover</code> raises <code>GitHub code search failed</code>. It exits 1, and
under <code>--json</code> it prints the same envelope <code>index</code> does. It no longer says
it is falling back, or suggests <code>boost index</code>, which fails the same way. The
fall-back notice prints only when the index has rows. <code>gh_failure_hint</code> checks a
rate-limit message first, then a missing login (<code>gh auth login</code> or
<code>GH_TOKEN</code> in gh's words, or exit 4), then a bare 403. A missing login reads
&ldquo;GitHub code search needs authentication &mdash; run <code>gh auth login</code> or set
GH_TOKEN&rdquo;. <code>index</code> and the MCP <code>boost_discover_github</code> tool use the
same wording. A successful search with no results still prints <code>[]</code> and exits 0, and
so do a bare browse and <code>--local</code>. A missing <code>gh</code> is unchanged.
