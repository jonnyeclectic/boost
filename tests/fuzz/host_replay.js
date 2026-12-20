// Copyright the boost contributors.
// SPDX-License-Identifier: Apache-2.0
//
// Claude Code's own reading of a frontmatter update, for diff_update_gate.py.
//
//     bun tests/fuzz/host_replay.js <claude-code-binary> <cases.jsonl> <out.jsonl>
//
// Nothing here re-types the host. Every function that decides what a skill or
// an agent is granted is cut out of the installed Claude Code binary at run
// time, by an exact signature, and evaluated under Bun (whose Bun.YAML.parse
// is the parser Claude Code itself calls):
//
//   Dd        the frontmatter reader: EC (byte-order mark), efs (the fence
//             cut, with its indexOf guard), Psr (Bun.YAML.parse, then on an
//             error the D re-quoting retry and the CRLF retry), _ (a root that
//             is not a mapping reads as {}). Taken as its whole module.
//   Msr       disable-model-invocation, through h2e and Ie/Ws.
//   ibi       shell.
//   Q, Bf     the tool-list tokenizer; oWe (allowed-tools), qUe
//             (disallowed-tools ?? disallowedTools), spt (an agent's tools
//             and disallowedTools).
//
// A missing signature, or a binary that is not the pinned version, is a hard
// error: an oracle that silently fell back to a guess would make a passing
// fuzz run mean nothing.
//
// GRANT, per case, on the values those readers return (never on text):
//
//   hooks       gains(old.hooks, new.hooks)
//   shell       ibi(new) is set and differs from ibi(old)
//   allowed     oWe(new["allowed-tools"]) holds an entry oWe(old) does not
//   deny        qUe(old) holds an entry qUe(new) does not
//   dmi         Msr(old) and not Msr(new)
//   agent mode adds (a rule's or workflow's copy may be read as either):
//   tools       spt(old.tools) is a list, and spt(new.tools) is every tool
//               (undefined) or holds an entry the old list does not
//   agentDeny   spt(old.disallowedTools) holds an entry spt(new) does not
//   mcpServers  gains() on mcpServers, and on Gemini's mcp_servers
//
// gains(old, new): new is not null, and it is a mapping with a key old lacks
// or a key whose value gains; or a list holding an item (compared whole, as
// canonical JSON) that no item of old equals; or a scalar that differs.
// Removing something is never a gain, and nor is reordering a list.
//
// Not modelled, and named so: hook validation (bqi's zod schema and its
// unloadable guard, which empties allowed-tools), the top-level PreToolUse
// guard, and the untrusted (plugin) path's anchor refusal. Each can only
// narrow what a block grants, so leaving it out can only report MORE grants.
// The `mcp` key is boost's own (it offers to register what a skill names);
// its raw value is passed back and judged in Python by mcpdecl.

const fs = require("fs");

const VERSION = "2.1.337";

function fail(msg) {
  console.error("host_replay: " + msg);
  process.exit(2);
}

function cutFunction(src, signature) {
  const at = src.indexOf(signature);
  if (at < 0) fail("signature not found in the binary: " + signature);
  if (src.indexOf(signature, at + 1) >= 0) fail("signature is not unique: " + signature);
  let depth = 0;
  for (let i = src.indexOf("{", at); i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}" && --depth === 0) return src.slice(at, i + 1);
  }
  fail("unbalanced function: " + signature);
}

function cutModule(src, signature) {
  const at = src.indexOf(signature);
  if (at < 0) fail("signature not found in the binary: " + signature);
  const start = src.lastIndexOf("// Version: " + VERSION + "\n", at);
  const end = src.indexOf("// @bun @bytecode", at);
  if (start < 0 || end < 0) fail("module bounds not found around " + signature);
  // The binary is read as latin1, one character per byte; the module itself
  // is UTF-8 (it holds a few escapes and an em dash), so decode just it.
  let body = Buffer.from(src.slice(start, end), "latin1").toString("utf8")
    .replace(/\0+$/, "").replace(/^\/\/ Version:.*\n/, "");
  body = body.replace(/import\{[^}]*\}from"[^"]*";/g, "");
  const exp = body.match(/export\{([^}]*)\};?\s*$/);
  if (!exp) fail("module export list not found around " + signature);
  return { body: body.slice(0, exp.index), names: exp[1].split(",") };
}

function loadHost(binary) {
  const src = fs.readFileSync(binary).toString("latin1");
  if (!src.includes("// Version: " + VERSION + "\n")) fail("not Claude Code " + VERSION + ": " + binary);
  // latin1 keeps byte offsets; the small functions cut here are pure ASCII.
  const small = [
    "function Ie(n){if(!n)return!1;if(typeof n===\"boolean\")return n;",
    "function Ws(n){if(n===void 0)return!1;",
    "function EC(e){return e.charCodeAt(0)===65279?e.slice(1):e}",
    "function Bf(e){if(e.length===0)return[];let t=[];for(let n of e){if(!n)continue;",
    "function Q(e){if(e===void 0||e===null)return null;",
    "function spt(e){let r=Q(e);",
    "function oWe(e){let r=Q(e);",
    "function qUe(e){return oWe(e[\"disallowed-tools\"]??e.disallowedTools)}",
  ].map((sig) => cutFunction(src, sig));
  const mod = cutModule(src, "function Dd(n,e,r){");
  const stubs = {
    bI: undefined, Ey() {}, Ckn() {}, oe() {}, Q1() {}, v() {}, t() {},
    Wl: class { get() { return undefined; } set() {} },
    ad: (s) => s.toWellFormed(),
    wee: (x) => x, // codespell:ignore
    b: (x) => x !== null && typeof x === "object" && !Array.isArray(x),
  };
  const shared = small.join("\n");
  const names = ["Ie", "Ws", "EC", "Bf", "Q", "spt", "oWe", "qUe"];
  const make = new Function(...Object.keys(stubs).filter((k) => !names.includes(k)),
    shared + "\n" + mod.body + "\nreturn {" + [...names, ...mod.names].join(",") + "};");
  return make(...Object.entries(stubs).filter(([k]) => !names.includes(k)).map(([, v]) => v));
}

function canon(v) {
  return JSON.stringify(v, (k, x) => (x && typeof x === "object" && !Array.isArray(x))
    ? Object.fromEntries(Object.keys(x).sort().map((kk) => [kk, x[kk]])) : x);
}

function gains(o, n) {
  if (n === undefined || n === null) return false;
  if (Array.isArray(n)) {
    const had = new Set(Array.isArray(o) ? o.map(canon) : []);
    return n.some((x) => !had.has(canon(x)));
  }
  if (typeof n === "object") {
    const od = o && typeof o === "object" && !Array.isArray(o) ? o : {};
    return Object.keys(n).some((k) => !(k in od) || gains(od[k], n[k]));
  }
  return canon(n) !== canon(o);
}

function side(H, text) {
  if (text === null) return null;
  const cut = H.efs(H.EC(text));
  const block = cut ? cut[1] || "" : null;
  let direct = block === null;
  if (block !== null) {
    try { Bun.YAML.parse(block); direct = true; } catch { direct = false; }
  }
  const fm = H.Dd(text, "fuzz").frontmatter;
  const tools = H.spt(fm.tools);
  const agentDeny = fm.disallowedTools !== undefined ? H.spt(fm.disallowedTools) : undefined;
  return {
    block, direct,
    dmi: H.Msr(fm["disable-model-invocation"]),
    allowed: H.oWe(fm["allowed-tools"]),
    deny: H.qUe(fm),
    shell: H.ibi(fm.shell, "fuzz") ?? null,
    tools: tools === undefined ? null : tools,
    agentDeny: agentDeny === undefined ? null : agentDeny,
    hooks: fm.hooks ?? null,
    mcpServers: fm.mcpServers ?? null,
    mcp_servers: fm.mcp_servers ?? null,
    mcp: "mcp" in fm ? { v: fm.mcp } : null,
    requires: fm.requires ?? null,
  };
}

function grants(mode, a, b) {
  const out = [];
  if (a === null || b === null) return out;
  const newer = (x, y) => x.some((t) => !y.includes(t));
  if (gains(a.hooks, b.hooks)) out.push("hooks");
  if (b.shell !== null && b.shell !== a.shell) out.push("shell");
  if (newer(b.allowed, a.allowed)) out.push("allowed");
  if (newer(a.deny, b.deny)) out.push("deny");
  if (a.dmi && !b.dmi) out.push("dmi");
  if (mode === "agent") {
    if (a.tools !== null && (b.tools === null || newer(b.tools, a.tools))) out.push("tools");
    if (a.agentDeny !== null && newer(a.agentDeny, b.agentDeny ?? [])) out.push("agentDeny");
    if (gains(a.mcpServers, b.mcpServers) || gains(a.mcp_servers, b.mcp_servers)) out.push("mcpServers");
  }
  return out;
}

const [binary, inPath, outPath] = process.argv.slice(2);
if (!binary || !inPath || !outPath) fail("usage: host_replay.js <claude-binary> <cases.jsonl> <out.jsonl>");
const H = loadHost(binary);
const lines = fs.readFileSync(inPath, "utf8").split("\n").filter(Boolean);
const out = [];
for (const line of lines) {
  const c = JSON.parse(line);
  const a = side(H, c.old), b = side(H, c.new);
  out.push(JSON.stringify({ id: c.id, grant: grants(c.mode, a, b), old: a, new: b }));
}
fs.writeFileSync(outPath, out.join("\n") + "\n");
