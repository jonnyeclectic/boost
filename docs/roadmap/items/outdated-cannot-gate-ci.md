---
id: outdated-cannot-gate-ci
board: code
section: dx
status: shipped
category: CLI · UX
complexity: S
impact: Med
wow: 3
note:
order: 387
owner: feat/outdated-exit-code
pr:
title: <code>boost outdated</code> printed &ldquo;1 outdated&rdquo; and exited 0, so a CI step could not fail on it
---
<code>boost outdated; echo $?</code> printed <code>1 outdated &middot; `boost update` upgrades
&hellip;</code> and exited <b>0</b>. <code>--help</code> offered only <code>--json</code>, so a
CI job had to parse the table or the JSON to fail on an outdated install. vercel-labs/skills
documents the opposite for its counterpart (<code>docs/commands.md</code>, CLI v1.10.1,
2026-12-04): &ldquo;<code>skills check</code> &hellip; exits with code 1 when any skill has an
update or local changes, so it can gate CI.&rdquo;

<b>Fix:</b> <code>boost outdated --exit-code</code> exits 1 when the report lists any row and
0 when it lists none, worded after <code>git diff --exit-code</code>. Every row counts:
version and content updates, pinned, quarantined and locally edited rows, source missing or
changed, and project-lock (<code>--local</code>) rows, which the report already lists. With
<code>--json</code> the array still prints. Without the flag the exit status stays 0. Measured
on a copy of a 52,023-entry install with one stale lock row: rc 1 with the flag, rc 0 without.
