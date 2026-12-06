---
id: per-tap-git-spawns-in-status-commands
board: code
section: internals
status: shipped
category: Performance
complexity: S
impact: High
wow: 3
note: doctor forked git 755 times on 471 taps, and now forks it 0 times
order: 376
owner: perf/git-head-in-process
pr:
title: <code>boost doctor</code> forked <code>git rev-parse HEAD</code> 755 times on 471 taps &mdash; HEAD is a file
---
Every status question about a tap asked git for its HEAD, one process per tap per question.
On a real 471-tap install, <code>boost doctor</code> made <b>755</b> <code>git rev-parse HEAD</code>
spawns: 471 from <code>catalog.stale_commit</code>, plus 284 from <code>registry.off_pin</code>
resolving each pinned tap's HEAD a second time. <code>boost health</code> and
<code>boost fingerprint</code> made 471 (<code>_fingerprint</code>). A mistyped skill name made 470,
through <code>catalog.stale_commit_hint</code> on <code>resolve_one</code>'s miss path. That path
is shared by <code>info</code>, <code>cat</code> and <code>install</code> and by MCP's
<code>boost_read</code> and <code>boost_install</code>. All of them go through
<code>gitutil.head_commit</code>.

<b>What changed.</b> <code>head_commit</code> now reads <code>.git/HEAD</code> itself when
<code>.git</code> is a directory. A detached 40-hex hash is the answer. A
<code>ref: refs/&hellip;</code> resolves through its loose ref file, or through
<code>packed-refs</code> only when the loose file is absent, since a loose ref shadows the
packed one. Every other layout goes to the old <code>git rev-parse HEAD</code>, unchanged: a
<code>.git</code> <em>file</em> (worktree or submodule) &middot; reftable (a
<code>.git/reftable</code> dir, or HEAD naming <code>refs/heads/.invalid</code>) &middot; a 64-hex
SHA-256 id &middot; an unborn branch, or a ref that is itself a symref &middot; a ref name with
<code>..</code> or an empty component &middot; an unreadable or non-UTF-8 file &middot; no
<code>.git</code> at all (the builtin tap, where rev-parse still walks up to parent dirs).

The <code>has_git()</code> gate stays first, and nothing is cached: <code>pull</code> reads HEAD on
both sides of a fetch, and <code>boost mcp</code> lives for a whole session. Doctor also reads a
pinned clone's HEAD once and hands it to both <code>off_pin(head=)</code> (a new optional
parameter) and <code>stale_commit(head=)</code>.

<b>Measured</b> on a copy-on-write clone of the 471-tap install. 470 clones resolve in-process:
285 detached and 185 symbolic, one of them packed-only. The builtin falls back to git. There
were <b>0 mismatches</b> against <code>git rev-parse HEAD</code>.

<code>git rev-parse HEAD</code> spawns: <code>doctor</code> 755 &rarr; <b>0</b> (470 file reads)
&middot; <code>health</code> and <code>fingerprint</code> 471 &rarr; <b>1</b> each (the builtin)
&middot; <code>info &lt;typo&gt;</code> 470 &rarr; <b>0</b>. Output was byte-identical before and
after for <code>health</code>, <code>fingerprint</code> and <code>info</code>.
<code>doctor</code>'s tap rows and verdict were identical too.

The spawn counts are the claim. For scale, in-process wall time over two runs each, measured
inside the macOS sandbox (which inflates every process spawn): <code>doctor</code>
17.2&ndash;22.3&nbsp;s &rarr; 3.2&ndash;3.5&nbsp;s &middot; <code>health</code>
9.3&ndash;11.9&nbsp;s &rarr; 0.37&ndash;0.42&nbsp;s &middot; <code>fingerprint</code>
7.2&ndash;7.7&nbsp;s &rarr; 0.25&ndash;0.27&nbsp;s &middot; <code>info &lt;typo&gt;</code>
11.3&ndash;12.2&nbsp;s &rarr; 1.0&ndash;1.5&nbsp;s.

The in-process read skips checks git itself would make, such as <code>safe.directory</code>
ownership and a <code>GIT_DIR</code> in the environment. So it can name a commit where
rev-parse would have refused and returned <code>""</code>. A clone boost made is owned by its
user, so the gap is theoretical there.
