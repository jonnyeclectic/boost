---
id: lint-triggers-script-residuals
board: code
section: planned
status: planned
category: Quality · Lint
complexity: S
impact: Low
wow: 1
note: the trigger notes read English and CJK; six smaller cases are still noted wrongly or not at all
order: 401
title: "lint --triggers: close the script and when-clause residuals left after train 19"
---
Train 19 made <code>boost lint --triggers</code> read Chinese, Japanese and Korean text by character and count their own when-forms. Text whose letters are mostly Latin is judged exactly as on main, plus a "Use this skill for/to" rule. A property test pins that rule. These cases remain: (1) <b>CJK-only when-clause in English prose.</b> 46 catalogue rows and 4 eval rows, among them <code>zhaoxuya520/reverse-skill</code>, keep main's false no-when-clause note. Example: "Translates UI strings, e.g. 保存する場合は確認してください, for mobile apps." Every looser gate that was tried also matched CJK nouns (使用时段, 定时触发器) inside English. A fix needs a grammar check that the CJK run is a clause, not a noun. &middot; (2) <b>Other scripts.</b> Text whose letters are mostly Cyrillic, Greek or Arabic gets no note at all, where main noted it. One case is "Deploys apps to Яндекс Облако and VK Облако Сервисы платформы." The check should say it is English-only rather than stay silent. &middot; (3) <b>Thin note counts CJK punctuation.</b> <code>_thin_note</code> counts ・ (U+30FB) as a CJK character. So "Use when ・・・・・・・・・・・・・・・・" passes, where main said "0 content words". Fix: count only letters there, as the script measure already does. &middot; (4) <b>"Use this skill if".</b> The WHEN extension is <code>(?:\s+skill)?</code>, so it also accepts "use this skill if" and "use it skill for". It clears 0 catalogue rows. Narrow it if the rule should be literally for/to. &middot; (5) <b>Strict output.</b> Under <code>--triggers --strict</code>, the score's "description is thin (&lt;40 chars)" line is dropped when a trigger thin note exists. Without <code>--strict</code>, the thin advice prints twice. &middot; (6) <b>Unread forms.</b> Spanish and other Latin-script when-clauses are noted, 当…时 and トリガー are not read, and a CJK text of single-character tokens ("cjk-singles") gets a new thin note.

Fixtures and repros are in the train 19 verifier notes (<code>~/.claude/debug/boost-cli-enhance-2026-12-06/</code>, workflow <code>wf_66d278cb-e88</code>).
