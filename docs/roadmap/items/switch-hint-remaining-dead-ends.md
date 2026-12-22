---
id: switch-hint-remaining-dead-ends
board: code
section: planned
status: planned
category: CLI · UX
complexity: M
impact: Medium
wow: 1
note: train 23 verifier residuals of the already-installed-from-another-tap hint
order: 408
title: "The switch-copy hint: the cases that still dead-end"
---
Train 23 made the "X is already installed from A, not B" refusal name a working remedy, <code>boost install B:X --force</code>, with <code>--path P</code> added when tap B ships X more than once, for skills, rules and workflows at both scopes. Its verifier found these cases still ending without a command that works:
(1) <b>Same tap, different copy.</b> A local tap <code>tc</code> ships <code>tabs</code>, <code>deploy</code> and <code>lint</code> each in more than one dir. Install <code>tc:tabs --path team/rules</code>, <code>tc:deploy --path ops/commands</code> and <code>tc:lint --path plugins/p/skills/lint</code>. Then <code>boost install tc:tabs --path rules</code> and <code>boost install tc:deploy --path commands</code> print "X is already installed / <code>boost reinstall X</code> to force" (exit 1), and <code>boost install tc:lint --path skills/lint</code> prints "! lint is already installed (v1.0.0)" (exit 0). <code>boost reinstall X</code> keeps the old copy. The cause is that <code>_other_tap</code> compares taps, not <code>rel_dir</code>. The remedy that works is <code>boost install tc:X --path P --force</code>. Identical on main before train 23 &middot;
(2) <b>Multi-spec refusals drop the hint.</b> With <code>ta</code>'s copies installed, <code>boost install tb:tabs tb:deploy tb:lint</code> prints only "! X is already installed from ta, not tb" per item, without the <code>boost install tb:X --force</code> remedy. Pre-existing &middot;
(3) <b><code>boost import</code>.</b> Its warning suggests <code>boost install A:x --force</code> with no <code>--path</code> &middot;
(4) <b>MCP grammar.</b> The <code>boost_install</code> refusal still uses CLI grammar (<code>--path</code>, <code>--force</code>) rather than the tool's own arguments &middot;
(5) <b>Rows no path can select.</b> The 4 <code>code-reviewer</code> rows in <code>NeoLabHQ/context-engineering-kit</code> (two files with one name in <code>agents/</code> and <code>antigravity/agents</code>) cannot be selected by any <code>--path</code> &middot;
(6) <b>A curated tap skipped.</b> The cross-tap example can now skip a tap the user starred with <code>--curated</code> when that tap ships the name as two different files in one dir (<code>tf:dupw</code> → <code>tg:dupw</code>). That is correct, since the example must resolve, but it was missing from train 23's list of user-visible changes and should be stated where users will see it.
Items 3 to 5 were reported by train 23's implementer and confirmed by its verifier, but not re-run.
<b>Why it matters.</b> The hint exists so an agent or user can act on a refusal in one step. Each case above either names a command that does not do what it says (<code>boost reinstall X</code> keeps the old copy), names none, or names one in the wrong grammar for the caller.
<b>Fix direction.</b> Have <code>_other_tap</code> compare <code>rel_dir</code> as well as the tap, so a same-tap copy switch gets the <code>--path P --force</code> hint. Route the multi-spec and <code>boost import</code> refusals through the same hint builder. Word the MCP refusal in the tool's own arguments, as train 23 already did for the multi-tap example's JSON <code>{name, path}</code>, and say so plainly when the remedy needs a step no MCP tool offers. Decide what a selector looks like for rows that share a name and a path suffix.
