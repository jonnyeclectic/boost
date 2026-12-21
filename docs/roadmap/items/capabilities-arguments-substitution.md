---
id: capabilities-arguments-substitution
board: code
section: planned
status: planned
category: Safety · Capabilities
complexity: M
impact: Med
wow: 2
note: an inline command assembled by $ARGUMENTS substitution is not counted as shell; the fuzz generator rarely exercises line-separator cases
order: 399
title: "Capabilities: count inline commands that $ARGUMENTS substitution assembles, and widen the fuzz generator"
---
Train 19 counts frontmatter <code>hooks:</code>/<code>shell:</code>, inline
<code>!`cmd`</code> (inside fences too) and the <code>```!</code> block as the detected
capability <code>shell</code>. The rule is checked by a host-differential fuzz
(<code>tests/fuzz/diff_capabilities.py</code>) against Claude Code 2.1.337's own frontmatter cut,
YAML parse and inline-command collector, run under Bun. Two gaps remain.

<b>1. <code>$ARGUMENTS</code> substitution.</b> Substitutions run before the inline-command
collector. A body containing <code>Run $ARGUMENTS!`id`</code> becomes the command
<code>!`id`</code> when the arguments are empty, unless the remote flag
<code>bot_protected_tengu_resilient_duckling</code> turns on the host's guard
(<code>iRn</code>). Neither boost nor the fuzz oracle models this. A deny-shell policy
therefore admits a skill that runs a command when it is invoked with no arguments.
Fix: run the collector over the body with each substitution token replaced by the empty
string as well as verbatim, and count <code>shell</code> if either form yields a command.
Add the substitution step to the oracle so the fuzz can see the class.

<b>2. Generator rate for line separators.</b> With the <code>_lines_apart</code> fix reverted in
a copy, the 40k-text seed-19 run missed only on the 17 hand-written seeds. None of the 3,271
generated seed-19 texts that only <code>_lines_apart</code> counts is run by the host. Seeds 20
and 21 produce 1 and 2 such host-run texts. Raise how often the generator puts a U+2028/U+2029
or other separator next to a <code>hooks</code>/<code>shell</code> key that the host loads, so the
fuzz alone, without the fixed seeds, would catch a regression.
Repro: revert <code>or _lines_apart(block)</code> in a copy, run
<code>diff_capabilities.py --texts 40000 --seed 19</code>, and count the misses whose id is an
integer. Today that count is 0.
