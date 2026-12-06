---
id: unused-skills-report
board: code
section: health
status: shipped
category: CLI · UX
complexity: M
impact: High
wow: 4
note: decay --unused lists the skills linked into Claude Code with no use in 30 days in any profile's undocumented skillUsage record, costliest first, with their listing chars; doctor notes how many
order: 387
owner: feat/unused-skills
pr:
title: Nothing said which installed skills Claude Code never uses, though each one costs listing characters every session
---
<b>The gap.</b> Every skill linked into Claude Code costs characters in its always-loaded
skill listing, used or not, and the gauge (<code>skill-listing-gauge</code>) now says how many.
Users pile up skills they never invoke, and nothing in boost said which ones they were. Claude
Code records each invocation in its profile&rsquo;s global config file under a
<code>skillUsage</code> key, undocumented, read from two real files on 2026-12-06 as
<code>{"name": {"usageCount": n, "lastUsedAt": epoch-ms}}</code>. A plain key is a flat personal
or project skill; a key with a colon is a plugin&rsquo;s (<code>plugin:skill</code>) or a nested
skill&rsquo;s (<code>dir:name</code>), neither of which boost links, so those are dropped. A skill
never invoked has no key, and a key is added only on a real dispatch, so an empty map is read as
no data.

<b>The reader.</b> <code>core/usage.py</code> asks every Claude Code profile boost links into:
the <code>claude-code</code> row, whose record is <code>~/.claude.json</code> beside the default
<code>~/.claude</code> and inside any other home (including <code>~/.claude</code> itself when
an absolute <code>CLAUDE_CONFIG_DIR</code> names it), and any other linking row whose dir is
<code>&lt;p&gt;/skills</code> beside a <code>&lt;p&gt;/.claude.json</code>. Each file is opened
non-blocking, only as a regular file of at most 64 MB, and only its <code>skillUsage</code>
value is kept: the file also holds auth state, so nothing else from it is logged, printed or
stored. Anything unexpected is &ldquo;no usage data&rdquo;, never an error, and one bad entry
spoils the lot: skipping it would call a used skill unused. A <code>lastUsedAt</code> below
10<sup>12</sup> is refused too, since a seconds-valued stamp read as milliseconds would date
every last use to 1970.

<b>The report.</b> <code>boost decay --unused [--days N]</code> lists the user-scope skills
whose entry in a profile&rsquo;s skills dir is boost&rsquo;s link and that have no use in N days
(default 30) in the record of any profile they are linked into, matched by directory name or
frontmatter <code>name</code>; uses add across profiles and the newest counts. A profile with no
readable record leaves its skills out, counted, rather than calling them unused. Each row has its
age, its last use or &ldquo;none recorded&rdquo;, and its listing cost; costliest first, then the
total with the undocumented source named, then the way out: <code>boost uninstall NAME</code>.
It does not suggest <code>disable-model-invocation: true</code>, which would edit a
boost-managed SKILL.md that <code>verify</code> then reports as modified and <code>boost
update</code> may overwrite. A skill is too new to judge until it has been linked for the whole
window: its age is the later of the lock&rsquo;s <code>installed_at</code> and its link&rsquo;s
own mtime, because a quarantine release or a <code>sync</code> after an agent is re-enabled keeps
the first and makes a fresh link, while <code>sync</code>, <code>update</code> and
<code>heal</code> leave a standing link&rsquo;s mtime alone. Too-new skills are left out and
counted. With nothing linked it says so; without usage data it says so in one line rather than
calling every skill unused. <code>--json</code> keeps one shape with or without data, and the
exit is 0 either way, as for <code>decay</code>.

<b>Doctor.</b> An <code>unused-skills</code> note, never an issue, appears only when a skill
qualifies, and a profile&rsquo;s config file is opened only once a skill linked into it is old
enough to judge.
