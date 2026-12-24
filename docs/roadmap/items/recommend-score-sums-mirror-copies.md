---
id: recommend-score-sums-mirror-copies
board: code
section: dx
status: shipped
category: CLI · Bug
complexity: M
impact: Med
wow: 2
note: a skill mirrored N times scored N times; FastAPI's top 3 were copy counts, not matches
order: 413
owner: fix/recommend-list-discover
title: "boost recommend scored a skill once per copy, so mirrors crowded out purpose-built skills"
---
<code>cmd_recommend</code> added a name's score once per catalogue row, so a skill shipped in five plugin directories scored five times. On the 20-repo eval corpus a FastAPI + pytest project got <code>python-patterns</code> 1560 (twelve rows, a python-only match), <code>python-testing</code> 1176 and <code>fastapi-pro</code> 840 (5 &times; 168), while the purpose-built <code>python-fastapi-ddd-*</code> skills sat at ranks 27&ndash;31, outside both the shown rows and the AI shortlist.

<b>Fix.</b> <code>core/recommend.rank</code> scores each (kind, name) once, from its single strongest copy; mirrors and translated copies (different digests, same name) no longer add up. The row shown, its JSON <code>tap</code>/<code>rel_dir</code>, and the printed <code>boost install</code> spec all name that copy. FastAPI's top 3 is now <code>python-fastapi-ddd-testing-skill</code> 278, <code>-tooling-skill</code> 278, <code>-presentation-skill</code> 240.

<b>Golden set</b> (<code>tests/eval/recommend.jsonl</code>, 8 stacks, k=5, no AI), precision / any-hit: base 0.100 / 0.375, digest-only collapse 0.050 / 0.125, best copy per name 0.250 / 0.750.

The golden set never names an <code>affaan-m/ECC</code> row as relevant, so the score shift away from ECC's copies partly reflects how the set was built, not only ranking quality.
