---
id: doctor-codex-duplicate-yaml-model
board: code
section: planned
status: planned
category: Health · Project scope
complexity: M
impact: Low
wow: 1
note: train 22 accepted these residuals of the project-duplicate check rather than extend _codex_refuses_yaml further
order: 404
title: "doctor's Codex duplicate check models four YAML refusals, not Codex's parser"
---
<code>boost doctor</code>'s <code>project-duplicate</code> line asks <code>store._host_name</code> whether each host loads a copy. For Codex, that reads boost's lenient parser plus four refusals measured past it (an alias, an unclosed quote, a quote closed before more text, a key given twice), not Codex's own strict YAML. The residual false lines touch about 5 real skills of the 39,691 tapped <code>SKILL.md</code> files, and only when a same-named <code>.agents/skills</code> copy also exists. Train 22 accepted these cases rather than model more, each measured on Codex 0.179.0 and Gemini CLI 0.61.0:
(1) <b>minhnv0807/ai-business-skills</b> <code>skills/en/13-data-analysis-global</code>: <code>license: MIT</code> then <code>  language: en</code> one indent deeper. Codex refuses it ("mapping values are not allowed in this context at line 7 column 11"), and doctor still prints a Codex line &middot;
(2) <b>Microck/ordinary-claude-skills</b> <code>backend-ai-guide</code>: a <code>description: |</code> block, then <code> allowed-tools: WebFetch, Read</code> at a one-space indent. Codex refuses it ("did not find expected key at line 16 column 2"), and doctor still prints a Codex line &middot;
(3) <b>Not UTF-8.</b> A <code>description</code> holding the Latin-1 byte <code>\xe9</code>. Codex refuses it ("failed to read file: invalid utf-8 sequence"), but boost reads it with replacement characters and prints a Codex line. Gemini CLI loads it, so its line is right &middot;
(4) <b>Gemini CLI's fallback parser.</b> <code>name: "x"</code> in YAML that js-yaml rejects (add <code>license: MIT</code> then <code>  language: en</code>). Gemini CLI's simple parser keeps the quotes and lists the copy as <code>-x-</code>, so it prints no conflict, yet doctor prints a Gemini CLI line, and a Codex line as well &middot;
(5) <b>Renamed dir, a miss.</b> <code>.agents/skills/renamed-dir/SKILL.md</code> with <code>name: x</code> beside boost's <code>.gemini/skills/x</code>. Gemini CLI prints "Skill conflict detected" and Codex lists both copies, but doctor looks the <code>.agents</code> copy up by dir name and says nothing.
Closing these means running each host's real parser, or a faithful port of it, over both copies. Check what that costs on every doctor run before choosing it.
