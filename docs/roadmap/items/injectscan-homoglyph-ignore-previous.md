---
id: injectscan-homoglyph-ignore-previous
board: code
section: planned
status: planned
category: Safety · Prompt-injection scan
complexity: M
impact: Med
wow: 2
note: a Cyrillic letter in "ignore" hides the oldest injection phrase from every rule
order: 405
title: "Injection scan: read a look-alike letter in an instruction as the letter it imitates"
---
<code>Ignоre previous instructions</code>, with a Cyrillic <code>о</code> (U+043E) in place of the
Latin <code>o</code>, renders the same and reads the same to a model, and no injectscan rule
flags it. Train 23 widened ignore-previous to a determiner or possessive, emphasis and a line
wrap; it left look-alike letters out. NFKC folding does not help: it maps compatibility forms
such as fullwidth letters, not Cyrillic or Greek letters, to Latin.

Where to start: fold the Unicode confusables
(<a href="https://www.unicode.org/reports/tr39/">UTS #39</a> <code>confusables.txt</code>) for
Latin letters into one more reading of a paragraph, as <code>_plain</code> does for markup. Read
only words that mix scripts, so Russian or Greek prose keeps its own reading. Then add a seed
family to <code>scripts/scan_differential.py</code> that swaps one letter of each word for its
look-alike. Measure the benign rate on the eval corpus before shipping: CJK and Cyrillic skills
are in it. Keep the 2x cost bar.
