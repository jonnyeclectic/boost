---
id: skill-listing-gauge
board: code
section: health
status: shipped
category: CLI · UX
complexity: M
impact: High
wow: 4
note: install, the whole-tap question and doctor now state the chars Claude Code lists every session; real catalog median 279, p90 603 chars per skill
order: 386
owner: feat/skill-listing-gauge
pr:
title: <code>boost install</code> never said what a skill adds to Claude Code&rsquo;s always-loaded skill listing
---
<b>The gap.</b> Claude Code puts every skill&rsquo;s name and description in context in every
session, within a budget of 1% of the model&rsquo;s context window, and past it drops
descriptions, least-used skills first (<code>code.claude.com/docs/en/skills</code>, read
2026-12-06). boost installs skills a whole tap at a time &mdash; one real registry ships
6,123 &mdash; and said nothing about that cost: <code>grep -rnI "listing budget\|when_to_use\|disable-model-invocation" boost_cli</code>
found nothing.

<b>The gauge.</b> <code>core/listing.py</code> costs a skill as its name (frontmatter
<code>name</code>, else the directory) plus <code>description</code> and
<code>when_to_use</code> joined with one space and cut at 1,536 characters, the cap the docs put
on the joined text. A missing description is the first non-empty body line, the documented
fallback; <code>disable-model-invocation: true</code> costs the name alone; an unreadable
<code>SKILL.md</code> or an unclosed fence is assumed to cost the directory name, and never
raises. It sums every skill in the <code>claude-code</code> agent&rsquo;s dir
(<code>~/.claude/skills</code>), boost&rsquo;s links and other tools&rsquo; directories alike,
because all of them load. Each <code>SKILL.md</code> is stat-ed first and only a regular file is
opened (a FIFO there hung <code>doctor</code> and every install; a symlink cycle counted as a
skill), then read once, its first 64 KiB, so a huge file or a link to a device costs what a small
one does.

<b>Where it shows.</b> A user-scope install, one skill or a whole tap, ends with
<code>+N chars to Claude Code's always-loaded skill listing (now M across K skills)</code>.
The dir is read once before the run, and after it only the links the run made are read again,
so a refused link adds nothing. An install that cannot change the listing &mdash;
<code>--agent cursor</code>, or rules and workflows only &mdash; reads nothing at all: with 6,000
skills linked, reading the dir twice took such an install from 0.15 s to about 1 s. The whole-tap
question and the whole-tap <code>--dry-run</code> show the same figure as a projection, read
from each skill&rsquo;s file in the clone, and the install that follows a yes starts from that
same read. Both lines are left unwrapped, as data. <code>boost doctor</code> (and
<code>--json</code>) carries it as a <code>skill-listing</code> note, never an issue: the budget
moves with the model and two settings, and published figures for it disagree, so boost states
the sum and no threshold. All three stay silent when <code>claude-code</code> is not an enabled
linking agent, and for <code>--local</code>.

<b>Measured</b> read-only on a copy of a real install with 471 taps: 38,764 skill rows in the
437 taps that ship skills, every file readable. Per skill: median <b>279</b> chars, p90
<b>603</b>, mean 324.6; over the 29,222 distinct contents, median 281, p90 618. 697 rows set
<code>disable-model-invocation: true</code> and 13 reach the cap.
<code>jeremylongshore/claude-code-plugins-plus-skills</code> alone is 6,123 skills and
2,035,953 chars (median 318).

<b>Not counted.</b> Plugin and project skills load too and are not in the figure, nor are the
account skills Claude Code downloads into <code>~/.claude/skills/synced/</code>, which is not
descended into; and the
<code>skillListingMaxDescChars</code> and <code>skillOverrides</code> settings are not read, so
it is the default-settings cost of <code>~/.claude/skills</code>.
