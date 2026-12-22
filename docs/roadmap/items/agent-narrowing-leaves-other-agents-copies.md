---
id: agent-narrowing-leaves-other-agents-copies
board: code
section: planned
status: planned
category: CLI · Bug
complexity: M
impact: Medium
wow: 1
note: train 23 verifier residual; the out-of-scope line train 23 added covers user-scope skills only
order: 407
title: "Narrowing with --force --agent leaves the other agents' copies of rules, workflows and project skills"
---
Train 23 made <code>boost install X --force --agent A</code> print sync's line "N link(s) outside the declared scope: … — remove with <code>boost sync --prune</code>, or widen the scope …". That line covers user-scope skills only. Its verifier found three narrowings that still leave the other agents' copies in place with nothing said, using a local tap <code>ta</code> that ships a rule <code>tabs</code> and a command <code>deploy</code>:
(1) <b>Rules and workflows.</b> <code>boost install ta:tabs</code>, then <code>boost install ta:tabs --force --agent claude-code</code>: <code>GEMINI.md</code>, <code>~/.cursor/rules/tabs.mdc</code>, <code>~/.windsurf/rules/tabs.md</code> and <code>~/.codex/AGENTS.md</code> still hold the rule. <code>boost install ta:deploy --force --agent claude-code</code> leaves <code>~/.cursor/commands/deploy.md</code> and <code>~/.gemini/commands/deploy.toml</code>. In both cases <code>boost sync</code> says "everything in sync" and <code>boost doctor</code> exits 0. Identical on main before train 23 &middot;
(2) <b>Project-scope skills.</b> <code>boost install brainstorming --local</code>, then <code>boost install brainstorming --local --force --agent claude-code</code>, prints "copied into this repo → claude-code" while the <code>.cursor</code>, <code>.windsurf</code>, <code>.gemini</code> and <code>.codex</code> copies remain. <code>boost list --local</code> still shows all five agents, and no command flags or removes the leftovers. Identical on main before train 23, and train 23's own test pins it as by design &middot;
(3) <b>The dry run.</b> After a full install, <code>boost install brainstorming --force --agent claude-code --dry-run</code> previews "link → claude-code" but not the leftover-links line the real run now prints.
<b>Why it matters.</b> The user asked for one agent, yet every other agent keeps loading the rule, command or skill. For rules and workflows, the two commands that check the install (<code>sync</code>, <code>doctor</code>) both report clean, and for project skills nothing reports the leftovers at all.
<b>Fix direction.</b> Give rules, workflows and project-scope skills the same treatment train 23 gave user-scope skills: name the copies a narrowing leaves in other agents, and have <code>boost sync</code> and <code>boost doctor</code> flag a rule or workflow materialized for an agent its lock row no longer names, with a prune path. The project-skill case needs a decision first, since a test pins today's behaviour as intended. Make <code>--dry-run</code> print the same leftover line the real run prints.
