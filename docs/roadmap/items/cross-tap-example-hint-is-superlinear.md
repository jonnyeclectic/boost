---
id: cross-tap-example-hint-is-superlinear
board: code
section: planned
status: planned
category: Performance
complexity: S
impact: Low
wow: 1
note: train 23 verifier residual; adversarial taps only, the real-corpus worst case is unchanged at 27 ms
order: 409
title: "The cross-tap example hint rebuilds a tap's name index once per candidate path"
---
Train 23's "exists in multiple taps" example checks that the path it suggests settles the name. To do that, <code>_cross_tap_example</code> calls <code>_settles</code>, which calls <code>catalog.find(spec)</code> once per candidate <code>rel_dir</code>, and each call rebuilds the tap's name index. The cost therefore grows faster than linearly in the number of copies a tap ships.
<b>Repro.</b> Build 3 local taps that each ship <code>dup</code> in N dirs, with two different same-name files in each dir (so no <code>--path</code> settles it), plus 3,000 filler items. Tap each, then run <code>boost info dup</code>. Before train 23 against train 23: 0.14 s → 1.2 s at N=200, and 0.40 s → 4.1 s at N=400. The real-corpus worst case is unchanged at 27 ms.
<b>Why it matters.</b> Only an adversarial or unusually large tap reaches it today. The growth is superlinear, though, so a tap that ships one name in many dirs makes every lookup that builds the example slower than the tap's size explains.
<b>Fix direction.</b> Call <code>find(spec)</code> once per tap and filter the result by path in memory.
