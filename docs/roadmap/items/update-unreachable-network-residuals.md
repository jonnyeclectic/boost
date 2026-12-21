---
id: update-unreachable-network-residuals
board: code
section: planned
status: planned
category: UX · Update
complexity: S
impact: Medium
wow: 1
note: a dead network now costs 20 s and one line; four smaller cases are left
order: 402
title: "boost update on a dead network: the success line, partial hosts and the first wave"
---
Train 20 gives up an unreachable host after one 20-second probe, with one line for the host.
Before, every tap waited git's own timeout and printed its own line: 300 s per fetch and 600 s
per clone. These cases are left:

<ol>
<li><b>Green success line when nothing was reached.</b> On a fully stalled network
<code>boost update</code> prints the host's "could not reach …" line and then
"✓ everything up to date, except the taps above", and exits 1. When no tap was refreshed it
should say that, not show a check mark. Main never got this far: it waited out the clone
timeout first.</li>
<li><b>Partly answering host.</b> Once one tap on a host answers, the host is never given up, so
each stalled sibling still costs its own 20 s probe and prints its own line. In the U60
scenario that is 11 lines and 60.6 s, against 300 s per tap on main. One line per host here
would need a second give-up rule.</li>
<li><b>First wave.</b> If a host's first <code>min(jobs, n)</code> taps all stall before a later
tap's probe could answer, that later tap is reported "not checked", where main would have
refreshed it. To reproduce, put the answering repo ninth in <code>config.json</code>, with
the router set to <code>s00=pack:5 default=stall</code>.</li>
<li><b>An answer just after the give-up.</b> A probe that exits 0 in the instant after the wave
fills changes nothing, so its tap is still reported "not checked". It is a race and rare.</li>
<li><b>Single-tap update.</b> <code>boost update &lt;name&gt;</code> on one uncloned tap now
probes first too. On a stalled network it fails after 20 s with
"git ls-remote timed out after 20s", where main waited 600 s and printed git's clone
timeout.</li>
</ol>

The harness that reproduces each case is a git daemon, a per-repo stall/forward/pack router
and a tarpit. It is kept in
<code>~/.claude/debug/boost-cli-enhance-2026-12-06/train20-net-harness/</code>.
