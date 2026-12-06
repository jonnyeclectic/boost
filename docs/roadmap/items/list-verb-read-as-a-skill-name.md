---
id: list-verb-read-as-a-skill-name
board: code
section: dx
status: shipped
category: CLI · UX
complexity: S
impact: Low
wow: 2
note:
order: 385
owner: fix/list-verb-is-not-a-skill
pr:
title: <code>tag list</code>, <code>quarantine list</code>, <code>pin list</code> and <code>focus list</code> answered &ldquo;list is not installed&rdquo; and pointed at <code>boost list</code>
---
Eight commands take <code>list</code> as an action (<code>config</code>, <code>policy</code>,
<code>profile</code>, <code>cohort</code>, <code>replay</code>, <code>trust</code>,
<code>hooks</code>, <code>snapshot</code>). These four read it as an item name: all four exited 1
with <code>Error: list is not installed</code> and the hint <code>see what is with `boost
list`</code>, which names installed skills, not the listing the user asked for.
<code>quarantine list --json</code> died as a usage error (<code>--json is only supported with
--list</code>). Their listings are <code>tag --list</code>, <code>quarantine --list</code> and
<code>focus --status</code>; <code>pin</code> has none.

<b>Fix:</b> <code>integrity.listing_word</code> reads <code>list</code>, <code>ls</code> or
<code>status</code> as a listing while nothing installed in either lock, of any kind, has that
name. <code>tag</code>, <code>quarantine</code> and <code>focus</code> then run their own listing,
<code>--json</code> included. <code>pin</code> and <code>unpin</code> say they take a name and
have no listing, with the hint &ldquo;pinned items show <code>pinned</code> in <code>boost
list</code>'s FLAGS column&rdquo;. An item really called <code>list</code> keeps today's
behaviour, and so do <code>tag list +x</code> and <code>focus list other</code>.
