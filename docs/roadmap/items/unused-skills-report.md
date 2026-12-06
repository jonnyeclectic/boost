---
id: unused-skills-report
board: code
section: health
status: shipped
category: CLI · UX
complexity: M
impact: High
wow: 4
note: decay --unused lists the skills linked into Claude Code it records no use of in 30 days, costliest first, with their listing chars; doctor notes how many
order: 387
owner: feat/unused-skills
pr:
title: Nothing said which installed skills Claude Code never uses, though each one costs listing characters every session
---
<b>The gap.</b> Every skill linked into Claude Code costs characters in its always-loaded
skill listing, used or not, and the gauge (<code>skill-listing-gauge</code>) now says how many.
Users pile up skills they never invoke, and nothing in boost said which ones they were. Claude
Code records each invocation in its global config file under a <code>skillUsage</code> key,
undocumented, read from two real files on 2026-12-06 as
<code>{"name": {"usageCount": n, "lastUsedAt": epoch-ms}}</code>: a plain key for a personal or
project skill, <code>plugin:skill</code> for a plugin&rsquo;s, and no key at all for a skill
never invoked.

<b>The reader.</b> <code>core/usage.py</code> opens the <code>.claude.json</code> of the Claude
Code home boost links into (<code>~/.claude.json</code> beside the default
<code>~/.claude</code>, else inside the relocated dir), non-blocking and only as a regular file,
and keeps the <code>skillUsage</code> value alone: the file also holds auth state, so nothing else
from it is logged, printed or stored. Anything unexpected is &ldquo;no usage data&rdquo;, never an
error, and one bad entry spoils the lot: skipping it would call a used skill unused. A
<code>lastUsedAt</code> below 10<sup>12</sup> is refused too, since a seconds-valued stamp read as
milliseconds would date every last use to 1970.

<b>The report.</b> <code>boost decay --unused [--days N]</code> lists the user-scope skills whose
entry in Claude Code&rsquo;s dir is boost&rsquo;s link and that have no recorded use in N days
(default 30), matched by directory name or frontmatter <code>name</code>. Each row has its age
since <code>installed_at</code>, its last use or &ldquo;never&rdquo;, and its listing cost;
costliest first, then the total, then the way out: <code>boost uninstall NAME</code>. It does not
suggest <code>disable-model-invocation: true</code>, which would edit a boost-managed SKILL.md that
<code>verify</code> then reports as modified and <code>boost update</code> may overwrite. A skill
installed within the window is left out and counted, as too new to judge. Without usage data it
says so in one line rather than calling every skill unused. <code>--json</code> keeps one shape
with or without data, and the exit is 0 either way, as for <code>decay</code>.

<b>Doctor.</b> An <code>unused-skills</code> note, never an issue, appears only when a skill
qualifies, and the config file is opened only once a linked skill is old enough to judge.
