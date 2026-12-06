---
id: mcp-install-hides-listing-cost
board: code
section: health
status: shipped
category: MCP · UX
complexity: S
impact: Medium
wow: 3
note: boost_install now ends with the listing figure boost install prints, and boost_doctor carries doctor's two listing notes, uncounted, from one shared function
order: 390
owner: feat/mcp-listing-figure
pr:
title: An agent installing over MCP was never told what the install added to Claude Code's always-loaded listing
---
<b>The gap.</b> <code>boost install</code> ends a user-scope skill install with
&ldquo;+N chars to Claude Code&rsquo;s always-loaded skill listing (now M across K
skills)&rdquo;, and <code>boost doctor</code> notes the listing&rsquo;s size and the skills
with no recorded use (<code>skill-listing-gauge</code>, <code>unused-skills-report</code>). MCP
<code>boost_install</code> said neither, and it is the path where an agent installs with nobody
watching, per its own docstring. <code>boost_doctor</code> and <code>boost doctor</code>
disagreed by both notes.

<b>The fix.</b> <code>boost_install</code> reads the listing before the run under the same gate
as the CLI (no project install, no install without a skill) and ends with the same line, from
<code>listing.report_after</code>, which both installs now call. <code>boost_doctor</code> adds
the two notes as <code>note:</code> lines from <code>usage.listing_notes</code>, the one
function CLI <code>doctor</code> now reads them from as well, so the two cannot drift apart
again. Neither note counts toward the issue total, as on the CLI.

<b>Left as it was.</b> When the item asked for fails after its <code>requires:</code> installed,
<code>boost_install</code> still replies with the bare error, as it did before this change: no
line for the dependency that did install and no figure, where <code>boost install</code> warns,
keeps going and prints both. That reply shape predates the figure, and changing it means
reporting a partial success through an error reply.
