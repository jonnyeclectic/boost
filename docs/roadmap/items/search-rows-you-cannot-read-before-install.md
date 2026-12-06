---
id: search-rows-you-cannot-read-before-install
board: code
section: dx
status: shipped
category: CLI · Search · Read
complexity: S
impact: High
wow: 4
note: for 2,130 same-tap twins the piped search's own "read one" command failed; for 1,702 namespaced workflows info and deps failed until installed
order: 385
owner: fix/read-any-search-row
pr:
title: Search rows the CLI could not inspect before installing &mdash; <code>cat</code> failed on 2,130 same-tap twins, <code>info</code>/<code>deps</code> on 1,702 namespaced workflows
---
Two gaps, both measured on a real 471-tap install (52,023 entries).

<b>One tap, one name, several items.</b> 2,130 (tap, name) keys hold more than one distinct item
(1,744 by content digest, names without <code>/</code>). <code>boost cat affaan-m/ECC:e2e-runner</code>
answered "matches 9 different workflows", and <code>cat</code>, <code>info</code>,
<code>preview</code> and <code>deps</code> refused <code>--path</code> as an unrecognized argument.
The piped search's next-step line printed exactly that failing <code>boost cat tap:name</code>. MCP
already handled this case: boost_search's line carries <code>[path: …]</code>, and boost_read takes
<code>path</code>.

<b>Namespaced workflows.</b> <code>boost info</code> and <code>boost deps</code> on
<code>rohitg00/awesome-claude-code-toolkit:git/pr-review</code> failed with "invalid skill name
'git/pr-review'" before install and worked after. Both called <code>store.skill_store_dir(name)</code>
unconditionally, and its safe-name guard rejects <code>/</code>. Every one of the 1,702 entries with
a <code>/</code> in the name is a workflow, so none can ever be in the store.

<b>Change.</b> <code>cat</code>, <code>info</code>, <code>preview</code> and <code>deps</code> take
<code>--path P</code>. It filters the catalog rows of that (tap, name) by <code>rel_dir</code> through
<code>resolve_one</code>, the same matching as <code>install --path</code> and MCP. It is never joined
into a disk path, so <code>--path ../../x</code> matches no row and the error lists the valid paths.
The picked copy is the one described, even when another copy is installed.

The piped search's next-step line appends <code>--path &lt;rel_dir&gt;</code> to both commands when
the top row is ambiguous in its tap. The decision is <code>catalog.same_tap_paths</code>, now shared
with MCP's search line. It reads only that tap's cache: 35&nbsp;ms cold on the largest tap (6,965
rows). The ambiguity hint names the read form too: <code>boost cat tap:name --path &lt;one of the
above&gt;</code>.

<code>info</code> asks the store only about a name the lock holds as a skill. <code>deps</code> takes
the resolved row from the read instead of re-resolving the bare name, which had dropped the tap
qualifier. The safe-name guard is unchanged (see
<code>path-traversal-unsanitized-rule-workflow-name</code>).

<b>Residual.</b> A workflow's <code>rel_dir</code> is its directory, so two different items with one
name in the same directory cannot be told apart by <code>--path</code>. There are 4 such keys, covering
10 of the 8,066 copies (for example <code>github/awesome-copilot</code>'s <code>c-expert</code>, from
<code>CSharpExpert.agent.md</code> and <code>expert-cpp-software-engineer.agent.md</code>). MCP has the
same limit.
