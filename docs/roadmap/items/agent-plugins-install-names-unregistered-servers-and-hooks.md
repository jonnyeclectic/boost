---
id: agent-plugins-install-names-unregistered-servers-and-hooks
board: code
section: compat
status: shipped
category: Compat · Install
complexity: S
impact: Medium
wow: 3
note: report only; boost never registers a plugin's servers or hooks
order: 380
owner: feat/plugin-declared-servers-note
pr:
title: Installing a skill from an Agent Plugins package names the MCP servers and hooks boost left behind
---
<a href="https://agent-plugins.org/specification">Agent Plugins</a> packages skills, MCP
servers and hooks in one directory. 1.0.0 was published on 2026-08-06, and 1.1.0, which adds a
portable <code>hooks.json</code>, on 2026-12-16. <code>plugin.json</code> sits at the plugin root,
its skills under <code>skills/&lt;name&gt;/</code>, its servers in a root <code>mcp.json</code>
and its hooks in a root <code>hooks.json</code>. A <code>./</code> command resolves against the
plugin root, and <code>${PLUGIN_ROOT}</code> expands in <code>args</code>, <code>env</code> and
<code>cwd</code>.

boost indexed such a skill as a loose skill and dropped everything around it without a word. The
sparse cone fetched Markdown only, so none of the three JSON files ever reached a tap's disk. A
fixture tap holding a 1.1.0 plugin with two servers and three hooks tapped as 3 items. Its clone
held only the <code>SKILL.md</code> files, and <code>boost install demo-skill</code> printed
"copied, linked, lock updated" and exited 0. <code>boost_install</code> replied the same way. An
agent reading either reported success over a skill whose server was never wired.

<b>Shipped.</b> The three names join <code>gitutil.SPARSE_PATTERNS</code> as bare names, so a
plugin at any depth is fetched. A clone made before that gets them at install through
<code>gitutil.complete_cone</code>. It runs <code>sparse-checkout add</code>, never
<code>set</code>, is a file read once the cone is complete, and leaves a full clone full. It adds
the three names and nothing else the cone lacks, so an older clone's <code>/.boost/*</code> and
the signature status it decides stay as they were. It runs only when the clone's index lists the
skill's root <code>plugin.json</code>, a local lookup, so installing any other skill under a
<code>skills/</code> fetches nothing and an offline install stays offline. <code>boost
compact</code> never <code>set</code>s a name an older clone lacks: it narrows each clone to its
own cone (<code>gitutil.cone_patterns</code>), so on a clone made before the names joined it
stays offline, fetches nothing, keeps every installed skill's files and previews exactly what it
does, as it did before. When the
catalog's <code>rel_dir</code> is <code>&lt;root&gt;/skills/&lt;name&gt;</code> and the root's
<code>plugin.json</code> carries an agent-plugins.org <code>$schema</code>,
<code>boost install</code> and <code>boost_install</code> both print the same two lines. For a
user install the first is "demo-skill: its Agent Plugins plugin demo-plugin declares 2 MCP
servers (validator, deploy-api) and 3 hooks; boost installed the skill alone and did not
register them". The second says wiring them is the user's call, and that a host which loads Agent
Plugins does it when the whole plugin is installed there, naming the tap that holds it by its
name. Never by its URL: a private tap's recorded URL carries its credential.

The servers never go into the skill's declared servers. That list is offered for machine-wide
registration at user scope and written to the repository's <code>.mcp.json</code> at project
scope. Here the commands run from a plugin root that boost's copy does not have, so registering
them would launch paths that are not there. No host command is printed, because none has been
verified. The lookup runs when an install report is about to print the note, never inside the
install: <code>bundle</code>, <code>profile</code>, <code>cohort</code> and <code>replay</code>
installs, which print no note, spawn no extra git command. Coming after the install, an
interrupt during its fetch cannot leave the install half-recorded, and <code>update</code> and
<code>reinstall</code> skip it. A config the decoder cannot parse,
including one nested past its recursion limit, reads as no config: it never turns a finished
install into a failed one. Every other skill's install output is byte-identical. The tests pin a plain skill and
a plugin that declares nothing.
