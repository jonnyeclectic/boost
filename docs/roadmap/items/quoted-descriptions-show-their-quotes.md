---
id: quoted-descriptions-show-their-quotes
board: code
section: internals
status: shipped
category: Catalog · Correctness
complexity: S
impact: Medium
wow: 2
note: the frontmatter parser reads a quoted value as YAML does, across lines and through its escapes, so 3,722 real descriptions stop showing their own quotes, doubled quotes and \u escapes
order: 394
owner: fix/frontmatter-multiline-quoted
pr:
title: 3,599 descriptions showed their own quotes, and 366 showed '' for an apostrophe
---
<b>The gap.</b> A quoted value that ran past its first line was folded as plain text, quotes
and all, so <code>boost info</code>, <code>boost search</code> and the MCP tools showed
<code>'Detect flaky tests. Use when tests fail intermittently. '</code> and
<code>"Designs analytics end-to-end—events, and dashboards\ \ linked to GTM KPIs."</code>.
On a copy of a 471-tap install, 3,599 of 52,023 descriptions began with a literal quote
(3,284 of them from one registry). A one-line single-quoted value kept YAML's
<code>''</code> for an apostrophe (366, &ldquo;the user''s photos&rdquo;), and a double-quoted
one decoded only the three escapes boost's own <code>dump</code> writes, so 214 showed
<code>\u</code> escapes as text.

<b>The fix.</b> <code>frontmatter.parse_block</code> keeps a quoted value open until an
unescaped closing quote, reads every line inside it as text (an item-shaped or
<code>k: v</code>-shaped line included), joins the lines as YAML folds them, honours an
escaped line break, and decodes <code>''</code> and every YAML 1.2 double-quoted escape
(surrogate pairs included). A quoted value may start on the line after its key; a comment
after the closing quote is dropped. A quote that never closes is folded as plain text,
exactly as before. Because the reader now decodes every escape, <code>dump</code> escapes
everything it decodes, so a store copy never holds a raw <code>\r</code> or ESC that ends
the line for another YAML reader. Re-parsing every item on that install with the old and
new parser: 3,722 descriptions and 7 other fields change, every one from its written form
to its YAML reading, no changed value still starts with a quote, and nothing else differs.
<code>CACHE_FORMAT</code> 13 rescans existing caches so the fix reaches them without a re-tap.

The rescan also changes the content digest of every item whose reading changed, and the
lock compares an unversioned re-install by that digest. Measured on a fixture installed
by the old parser: <code>boost install</code> of the same unversioned skill, rule or
workflow went from "already installed" (exit 0) to an error (exit 1) that only
<code>boost reinstall</code> cleared, while <code>boost outdated</code> called it up to
date. For a skill at the directory it was installed from, when the digests are all that
differ, the refusal now asks what <code>outdated</code> asks (the tap at its install commit,
or the tree and exec bits as installed), writes nothing, and never fetches: a tree that
<code>boost compact</code> took off disk, or a link leading out of the clone's cone, keeps
the refusal. A rule or workflow keeps it too, and its <code>boost reinstall</code> hint is
the remedy: it is rendered from its parsed description (a Gemini command's TOML, the lock's
<code>description</code>), so a changed reading is a changed install.

<b>Not covered.</b> A blank line inside a quoted value joins with a space where YAML keeps a
line break, because every reader of a description shows it on one line. <code>boost info</code> on an
installed rule or workflow from an affected tap shows an <code>upstream</code> line beside
its description until it is reinstalled, because the store copy still holds the old
reading.
