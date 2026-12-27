---
id: rules-follow-claude-config-dir
board: code
section: planned
status: planned
category: CLI · Bug
complexity: L
impact: High
wow: 2
note: built and verified on fix/rules-follow-claude-config-dir (6f3b3eed); not ready, 2 blocking; parked by the owner's one-verify rule
order: 415
title: "User-scope rules land in a CLAUDE.md that Claude Code no longer reads when CLAUDE_CONFIG_DIR is set"
---
Claude Code 2.1.347 (Dec 14) stopped loading <code>~/.claude/CLAUDE.md</code> when <code>CLAUDE_CONFIG_DIR</code> is set. It loads <code>$CLAUDE_CONFIG_DIR/CLAUDE.md</code> instead. boost still writes user-scope rule blocks to <code>~/.claude/CLAUDE.md</code>, so on such a machine <code>boost install &lt;rule&gt;</code> reports success and Claude Code never loads the rule.

<b>Owner design ("record it once").</b> boost records the config dir in <code>config.json</code> (<code>claude_config_dir</code>) the first time a command that touches user-scope claude-code rules runs with the variable set. Every later run uses the recorded value, whatever the shell says, including scheduled runs. doctor prints a note when the shell's value differs from the recorded one. Project scope and skills are unchanged.

<b>Branch <code>fix/rules-follow-claude-config-dir</code> @ <code>6f3b3eed</code></b> builds this design. Its round-5 independent verify (2026-12-26) found two blocking bugs. (1) <b>sync and heal print a stale warning after their own repair.</b> They print the <code>rule_block_lines</code> computed <em>before</em> the repair. Rule blocks are now keyed by (name, file), so the warning names blocks the repair has just written. Repro without the variable: a rule installed while claude-code was disabled, plus an edited block of it in <code>~/.claude/CLAUDE.md</code>. <code>boost heal</code> then prints "carries the block of rule … which the lock does not record there" and exits <b>1</b>, where main exits 0. doctor reports healthy straight after. <code>heal --dry-run</code> also exits 1, and sync prints the same false line.
(2) <b>The undo path never clears.</b> boost's record line says "undo it with <code>boost config unset claude_config_dir</code>". If a block in the recorded dir was edited, doctor afterwards names <code>boost sync</code>. sync reports success every time and doctor stays at rc 1. <code>reinstall</code> doesn't clear it either. Only uninstall plus install does, and doctor never names that.
The verify also listed output changes beyond the approval, for the owner's ruling before any merge: dry runs (<code>install --dry-run</code>, <code>heal --dry-run</code>, <code>sync --diff</code>) and skill-only or <code>--local</code> installs record the dir and print the record line &middot; a plain <code>doctor</code> in an empty HOME now creates <code>~/.boost/config.json</code> &middot; a stray block of a rule installed with <code>--agent cursor</code> or <code>--local</code> becomes a doctor issue &middot; edited blocks left in a previously recorded dir are no longer scanned &middot; the snapshot sidecar gains a key, and <code>list --json</code>/<code>info</code> show the dir &middot; doctor's note prints the raw value without <code>~</code>. A value equal to <code>~/.claude</code> (a trailing slash or a symlink) gets recorded, and the note then repeats on every doctor run from a shell without the variable.
Evidence: <code>t26-evidence/cfgdir/r4verify1/</code> in the session scratchpad. The full report is in workflow run <code>wf_c0c53f9f-171</code>.

<b>Next step if picked up:</b> fix 1 by computing the post-repair rule-block lines after the repair runs. Fix 2 by having <code>config unset</code> move the recorded blocks back, or by making doctor name a remedy that clears the state. Then ask the owner about the beyond-approval list before the branch is verified again.
