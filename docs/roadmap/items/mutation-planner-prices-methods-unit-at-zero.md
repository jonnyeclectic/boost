---
id: mutation-planner-prices-methods-unit-at-zero
board: code
section: planned
status: planned
category: CI speed · Bug
complexity: S
impact: Low
wow: 1
note: harmless at 18 shards (the three split files' methods are small); bites the day hostview.py is split
order: 414
title: "The mutation planner prices a split file's class methods at 2 ms"
---
When <code>scripts/mutation_shards.py</code> splits a file, it gives the file one extra unit, <code>ǁ</code> (<code>METHODS</code>), for every method of every class in it. <code>unit_weight</code> prices each unit by its share of the recorded per-function times in <code>millis_by_symbol</code>. That table never holds a method: <code>cmd_weights</code> builds each key by stripping <code>__mutmut_&lt;n&gt;</code> and requiring an <code>x_</code> prefix, and mutmut names a method's mutants <code>xǁ&lt;Class&gt;ǁ&lt;method&gt;__mutmut_&lt;n&gt;</code>. So the <code>ǁ</code> unit falls through to <code>unmeasured_share</code> and comes out at the 1&nbsp;ms floor, rounded up to <b>2&nbsp;ms in all 22 class-bearing files</b> of <code>boost_cli/core</code>. The methods' real time is spread over the file's functions instead, so the units still sum to the file. One unit is under-priced and its siblings over-priced.

<b>Measured</b> on main <code>84f65c92</code> plus #1510's weights: the file weight minus the sum of its function records, which is an upper bound on its method time, is <b>6,665,158&nbsp;ms in <code>hostview.py</code></b> (44% of its 15.2M), 1.1M in <code>logs.py</code>, 322k in <code>injectscan.py</code> and 113k in <code>registry.py</code>. Across the 22 files it is 8.49M&nbsp;ms. At <code>--shards 18</code> only <code>gitutil.py</code>, <code>registry.py</code> and <code>catalog.py</code> split besides <code>store.py</code>, which has no methods. Their <code>ǁ</code> units all land in shard 14 and add up to about two minutes, so today's plan is not hurt. The cost arrives when <code>hostview.py</code> is split: about 111 minutes of mutant time would be packed as 2&nbsp;ms.

<b>Fix:</b> have <code>cmd_weights</code> also record method time under the <code>ǁ</code> key (sum every <code>xǁ…ǁ…__mutmut_*</code> mutant of the file) and keep <code>load_durations</code>' top-level-only guard for the other keys. Pin it with a test where a class-bearing file's <code>ǁ</code> unit is priced at its recorded time, not 2&nbsp;ms.
