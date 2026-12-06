---
id: typo-suggestions-lose-to-shared-tokens
board: code
section: dx
status: shipped
category: DX · Bug
complexity: S
impact: Med
wow: 3
note: regression of audit-name-miss-errors-unknown-tap-qualifier-unnamed-no-close-matc at real catalogue size
order: 385
owner: fix/typo-close-matches
pr:
title: "On 52,023 entries, <code>boost info pr-reveiw</code> suggested <code>0-preflight</code>: the difflib fallback never fired, and 4 of 6 one-letter typos never surfaced the name they misspelled"
---
This is a regression of <code>audit-name-miss-errors-unknown-tap-qualifier-unnamed-no-close-matc</code>
at real catalogue size. That item named the inversion ("nonsense sharing a token scores and a
near-miss does not") and shipped a <code>difflib</code> fallback. The fallback ran only when
<code>search()</code> scored <em>nothing</em>. Over 52,023 entries some name always shares a token
with the query, and ties sort alphabetically, so the fallback never ran.
<code>boost info pr-reveiw</code> answered <code>hint: closest matches: 0-preflight,
000-project-conventions, agent-platform-prompt-management</code>.

Of six one-letter typos (<code>pr-reveiw</code>, <code>code-reveiw</code>, <code>frontend-desgin</code>,
<code>test-driven-developmnet</code>, <code>systematic-debuging</code>,
<code>playwright-e2e-builderr</code>), four never surfaced the intended name and one ranked it
second. Over the same 33,087 names, <code>difflib.get_close_matches(q, names, n=3, cutoff=0.8)</code>
ranks it first for all six. It returns nothing for <code>definitely-not-a-skill-xyz</code>.

<b>What changed.</b> <code>resolve_one</code>'s miss hint now has three tiers. Names within the 0.8
cutoff come first, in difflib order. Copies of one name are ordered by <code>rag.source_rank</code>,
and a name that more than one tap ships is tap-qualified, as a scored hit already was. If no name is
that close, the BM25 suggestions answer as before. If BM25 scores nothing, the old default-cutoff
difflib fallback runs. On the 471-tap install all six typos now lead with the intended name:
<code>pr-reveiw</code> suggests <code>davepoon/buildwithclaude:pr-review</code>, followed by two
more taps' <code>pr-review</code>. <code>code-reveiw</code> suggests three curated taps'
<code>code-review</code>. Nonsense gets the same hint as before, after one extra difflib pass. A
typo hit makes 0 <code>search()</code> calls instead of 1.

The cross-tap ambiguity error's example ("qualify it, e.g. …") used <code>taps[0]</code>, the first
tap in its own list. It now names the copy <code>rag.source_rank</code> prefers, which puts the
user's own ★ first. On a tie it still names the first tap listed, and the list order is unchanged.
For <code>boost info review</code> (18 taps) the example moved from
<code>davepoon/buildwithclaude</code> to the curated <code>wshobson/agents</code>.
