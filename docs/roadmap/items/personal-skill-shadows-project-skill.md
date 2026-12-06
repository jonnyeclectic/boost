---
id: personal-skill-shadows-project-skill
board: code
section: dx
status: shipped
category: UX · Project scope
complexity: S
impact: Med
wow: 3
note: fixed — install --local and doctor name the personal copy Claude Code runs instead
order: 386
owner: fix/personal-skill-shadows-project
pr:
title: <code>install --local</code> told you to commit a project skill that Claude Code would not run on your machine
---
Claude Code resolves a skill name two scopes share as &ldquo;Enterprise over personal, and personal over
project&rdquo; (code.claude.com/docs/en/skills): with <code>deploy</code> in both <code>~/.claude/skills</code>
and the project's <code>.claude/skills</code>, <code>/deploy</code> runs the personal one. With a personal
<code>notes</code> that differed from the project's, <code>boost install notes --local</code> still said
&ldquo;commit &hellip; to share this with the team&rdquo; and <code>boost doctor</code> said &ldquo;1 project
skill intact&rdquo;. Neither said this machine runs the other copy. Both now say &ldquo;Claude Code runs
your personal ~/.claude/skills/notes instead of this project copy&rdquo;. The remedy depends on whose the
personal copy is: <code>boost uninstall notes --global</code> when it is a link into boost&rsquo;s store, and renaming
or removing the directory otherwise. That is judged by where the path leads, not by the lock: a user
install whose Claude Code link was refused has a lock row while the directory is the user&rsquo;s own. Identical copies and rows with no Claude Code copy say nothing.
<code>doctor</code> records a note, not an issue: personal-over-project is how one person overrides a
team's skill, so the exit code does not change.
