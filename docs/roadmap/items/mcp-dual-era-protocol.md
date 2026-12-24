---
id: mcp-dual-era-protocol
board: code
section: compat
status: shipped
category: Compat · MCP
complexity: M
impact: High
wow: 3
note: Phase 1 of serving skills over MCP — the protocol move on its own, behind a flag that is off by default
order: 98
owner: feat/mcp-dual-era-protocol
pr:
title: "<code>mcp_protocol: dual</code> — <code>boost mcp --stdio</code> also answers MCP 2026-07-28, off by default"
---
Claude Code only loads skills from an MCP server that answers <code>server/discover</code>, the probe of MCP
revision 2026-07-28. Answering it changes every reply on the wire, because a probing host then sends all later
messages the modern way. So the protocol move ships first, on its own and behind a flag, before any skill is
served. <b>This card serves no skills.</b> There is no <code>skills/list</code>, <code>skills/get</code>, no
resources, no shelf and no skills capability. Those are Phase 2.
<b>The flag.</b> <code>boost config set mcp_protocol dual</code>, or <code>BOOST_MCP_PROTOCOL=dual</code> for
testing. The default is <code>legacy</code>. <code>config set</code> checks the value the way it checks
<code>logging.format</code>, and <code>config list</code> shows it. The server reads the mode once at startup.
A value it cannot read falls back to <code>legacy</code> and goes to the log, so a typo never costs the host its
server.
<b>legacy (default)</b> is the server byte for byte as it was in 1.2.275. That includes <code>server/discover</code>
getting <code>-32601</code>, which keeps every probing client on legacy.
<code>tests/unit/test_mcp_legacy_wire.py</code> compares golden replies captured from 803372d0 as text, so a
change in key order would fail too. A real-subprocess transcript with boost's own seven tools is also
byte-identical.
<b>dual</b> routes each message by how it opens:
<code>initialize</code> gets today's exact reply, even when it carries modern <code>_meta</code>.
<code>server/discover</code> gets a <code>DiscoverResult</code> with <code>supportedVersions: ["2026-07-28"]</code>.
Any request with <code>_meta["io.modelcontextprotocol/protocolVersion"]</code> is served statelessly.
Everything else is legacy, so a legacy client (Gemini CLI, agy, Claude Code before it probes) reads the same
bytes under either value.
Modern requests are checked like this. An unsupported version is <code>-32022</code> with
<code>data: {supported, requested}</code>. A missing <code>clientCapabilities</code>, which the spec requires, is
<code>-32602</code>, and so is a non-string version.
One function, <code>mcpera.stamp</code>, adds <code>resultType: "complete"</code> and the server's identity in
<code>_meta</code> to every modern result. It also adds <code>ttlMs: 300000</code> + <code>cacheScope:
"private"</code> to discover, any <code>*/list</code> and any <code>*/read</code>, and a test walks the dispatch
table to check it.
An unknown tool was already <code>-32602</code> in both eras, and nothing emits <code>-32002</code>.
Notifications are still ignored, and boost never sends <code>notifications/message</code>.
<b>Cost of the probe</b>, measured as time to first byte on fresh <code>boost mcp --stdio</code> processes, median
of 7 (with <code>BOOST_NO_AI=1</code>):
discover 0.175 s against initialize 0.168 s on an empty HOME.
0.185 s against 0.167 s on a populated 20-tap catalogue.
0.190 s against 0.211 s with a built local dense store.
The worst single run was 0.30 s, against Claude Code's 3 s stdio budget. discover builds the same instructions
<code>initialize</code> does and loads no catalogue, which a test enforces by making every catalogue and index
loader raise.
<b>Rollback has a caveat boost cannot close from its side.</b> The versioning page lets a client keep a
"modern" verdict across restarts. Claude Code may skip the probe for 7 days for a server that "exits when asked".
A client that cached "modern" and then meets a server set back to <code>legacy</code> never probes again. It gets
legacy answers to modern requests: no <code>resultType</code> (which it must read as "complete"), no cache hints
and no <code>-32022</code>. Tools keep working, because boost's legacy path never required
<code>initialize</code> first. <code>test_flag_off_after_modern</code> pins this.
Whether Claude Code persists the era is not documented. Checking it needs a real-host spike: enable dual, connect,
flip it off, restart. <code>/mcp</code> Reconnect or <code>MCP_PROTOCOL_NEGOTIATION=auto</code> forces a fresh
probe.
<b>Next:</b> dogfood <code>dual</code>, then flip the default one release later if Claude Code, Gemini CLI and
agy show no regressions. After that comes Phase 2, the shelf.
