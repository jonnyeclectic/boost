---
id: update-gate-fuzz-follow-ups
board: code
section: planned
status: planned
category: Safety · Update gate
complexity: M
impact: Med
wow: 2
note: the update gate's host-differential fuzz is a local script; five gaps it does not cover yet
order: 397
title: "Update gate: run the host-differential fuzz in CI and close its five known gaps"
---
<code>boost update</code> asks before it applies an update that widens what a skill, command or
agent can do (train 18, #1493). The gate's correctness rests on
<code>tests/fuzz/diff_update_gate.py</code>. It generates <code>(old, new)</code> frontmatter
pairs, asks Claude Code 2.1.337's own readers whether <code>new</code> grants something
<code>old</code> did not, and checks that boost asks. Those readers are the frontmatter cut, the
YAML parse, the tool tokenizer, the deny lists and the two loader guards, cut from the installed
binary and run under Bun. At merge it measured <b>0 fail-open over 500,057 pairs</b> (seeds 18 to
20), and reverting any one of the fixes in a copy turned it red. Five things it does not cover
yet:

1. <b>It is not in CI.</b> It needs Bun and the pinned Claude Code binary, so only a small
   deterministic slice runs in the unit suite. A scheduled job could install both and run the
   300k-pair sweep, so that a hostview change cannot pass the gate untested.
2. <b>Bun drift.</b> The oracle ran Bun 1.4.5; Claude Code 2.1.337 embeds 1.4.6. A YAML
   difference between the two is invisible to the fuzz. Pin the oracle to the embedded version,
   or extract the embedded runtime.
3. <b>The oracle models only some of the loaders' refusals.</b> A missing or non-string
   <code>name</code>, a missing <code>description</code>, and schema validation also make the
   loader drop an item. On the <em>old</em> side, such a refusal means an update grants
   everything the new file declares, and the oracle under-reports that. The gap is documented in
   <code>host_replay.js</code>.
4. <b>The typed-key class is caught only by the committed seeds.</b> Typed keys are mapping keys
   Bun types, such as <code>01</code> and <code>1</code> both becoming <code>"1"</code>. With the
   fix reverted, generated cases catch them only as <em>plain-but-different</em>. Add a shape that
   drops one server of a colliding pair, so generated cases reach a fail-open.
5. <b>Small harness and wording gaps.</b>
   - <code>cutModule</code> has no uniqueness check. <code>cutFunction</code> and
     <code>find</code> already have one.
   - The agent-guard reason says "agent" for a command copy too.

Also relevant to the next version bump: every host function the oracle cuts is located by
signature in a pinned binary. A Claude Code upgrade means re-cutting them, re-running the sweep,
and updating the pinned version in the README.
