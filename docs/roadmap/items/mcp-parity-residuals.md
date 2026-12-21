---
id: mcp-parity-residuals
board: code
section: planned
status: planned
category: MCP · Parity
complexity: S
impact: Medium
wow: 1
note: train 21 made the MCP tools report what the CLI reports; the verifiers found these outside its scope
order: 403
title: "MCP parity: what train 21's verifiers found outside its scope"
---
Train 21 made <code>boost_doctor</code>, <code>boost_install</code>, <code>boost_search</code>, <code>boost_list</code> and <code>boost_info</code> report what the CLI reports. Their verifiers found these cases, each with a repro in the train 21 notes (<code>~/.claude/debug/boost-cli-enhance-2026-12-06/train21/roadmap-items.txt</code>):
(1) <b>Every remote refused.</b> When every remote answers with a refusal, such as a repo that is gone, and nothing refreshes, <code>boost update</code> still ends on "✓ everything up to date, except the taps above" at exit 1. Train 21 changed that line only for unreachable hosts &middot;
(2) <b>Held copy gone.</b> The CLI's "quarantined, but its held copy is gone" check has no <code>boost_doctor</code> counterpart &middot;
(3) <b>Corrupt catalog cache.</b> A tap whose catalog cache is corrupt JSON shows as 0 items with no line in <code>boost_doctor</code>. It should say "catalog cache unreadable — run <code>boost update &lt;tap&gt;</code>" &middot;
(4) <b>First run.</b> On a first-run machine whose builtin tap has no catalog yet, <code>boost_doctor</code> and <code>boost doctor</code> count it as an issue. Decide whether boost's own tap should count &middot;
(5) <b>Read-only tools that write.</b> <code>boost_info</code> rebuilds a missing tap cache, <code>boost_search</code> builds the BM25 index on a cold install and creates <code>~/.agents/skills</code>, and <code>boost_doctor</code> writes <code>.skill-lock.json.corrupt</code> for a corrupt lock. These are read-only tools by contract. Every server start also appends to <code>boost.log</code> and touches onnxruntime's telemetry database &middot;
(6) <b>Install replies.</b> The <code>boost_install</code> refusal reply omits the listing gauge, the "tapped owner/repo" line after <code>tap: true</code>, and a "required skill was not installed" warning. Its declined-workflow line also names <code>boost reinstall</code>, which no MCP tool offers &middot;
(7) <b>Search.</b> A filtered miss on a home with one tap still points at GitHub, and a dense home never returns the filtered-miss reply &middot;
(8) <b>Mutation weights.</b> The weights for <code>checkup.py</code>, <code>mcp.store_line</code> and <code>mcp.meaning_only_note</code> are estimates until the next measured mutation run.
