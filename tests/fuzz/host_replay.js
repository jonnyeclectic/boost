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
//   bqi       the skill loader's hook guard (i7e calls it for a skill and
//             for a custom command): hye/E$i/Gwt/BYe over the top level,
//             then ZEe/C$i/fc over hooks, then the hooks record schema cJ.
//             When it trips, the loader keeps no hooks and no allowed-tools.
//             The schema is the bundle's own: the zod chunk it imports is
//             linked out of the binary by its export list (linkModule).
//   ce        the agent loader's twin of bqi, cut from its own module and run
//             over the same functions. When it trips, the loader does not
//             load the agent at all (`if(de)return null`, checked here).
//
// A missing signature, a signature that is not unique where it is cut (or
// that starts inside a longer name), an import that is renamed or comes from
// a module other than the one cut, an import form the linker does not know,
// or a binary that is not the pinned version, is a hard error: an oracle
// that silently fell back to a guess would make a passing fuzz run mean
// nothing.
//
// GRANT, per case, on the values those readers return (never on text):
//
//   hooks       gains(old.hooks, new.hooks), on the raw value or on what
//               bqi loads (either counts)
//   shell       ibi(new) is set and differs from ibi(old)
//   allowed     what the loader keeps of oWe(new["allowed-tools"]) (none
//               when bqi trips) holds an entry the old one does not
//   deny        qUe(old) holds an entry qUe(new) does not
//   dmi         Msr(old) and not Msr(new)
//   agent mode adds (a workflow's copy may be read as a command or as an
//   agent), each only when ce lets the new agent load, but for Gemini's
//   mcp_servers, which never pass through ce:
//   agentLoads  ce trips on old and not on new: the agent arrives whole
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
// The guards run on both sides. On the new side they narrow (a tripped
// guard keeps nothing); on the old side they widen: what a tripped guard
// held off is new when the update lifts it. Round 3 left bqi out, claiming
// that could only report MORE grants; that was wrong for the old side, and
// a review found two fail-opens it hid.
//
// Not modelled, and which way each errs:
//   - the untrusted (plugin) path's refusal of anchors: a block holding an
//     anchor is never plain to boost and always asks, so nothing is hidden.
//   - every other reason a loader refuses an item (an agent with no name or
//     description, an invalid name, a skill or command it skips): on the
//     old side such a refusal widens like the guard does, so leaving it out
//     can UNDER-report a grant (an update that makes a refused agent load).
//   - Claude Code 2.1.337 embeds Bun 1.4.6 (1ed812db0, not published); this
//     replay runs on whichever bun runs it (1.4.5 in the recorded runs), so
//     Bun.YAML.parse may differ from the host's in a way neither side sees.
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

// `src` is the binary read as latin1, for a caller that cuts more out of it.
function loadHost(binary, src = fs.readFileSync(binary).toString("latin1")) {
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
  const host = make(...Object.entries(stubs).filter(([k]) => !names.includes(k)).map(([, v]) => v));
  Object.assign(host, loadGuard(src));
  return host;
}

// ── the skill loader's guard (bqi), with the bundle's own hooks schema ──

function utf8(s) {
  return Buffer.from(s, "latin1").toString("utf8");
}

// The index one past the bracket that closes the one at `from`, skipping
// string and template literals (the schema's descriptions hold brackets).
function closeOf(src, from) {
  const open = "([{", close = ")]}";
  const stack = [];
  for (let i = from; i < src.length; i++) {
    const ch = src[i], top = stack[stack.length - 1];
    if (top === "`") {
      if (ch === "\\") i++;
      else if (ch === "`") stack.pop();
      else if (ch === "$" && src[i + 1] === "{") { stack.push("${"); i++; }
    } else if (ch === "'" || ch === '"') {
      for (i++; i < src.length && src[i] !== ch; i++) if (src[i] === "\\") i++;
    } else if (ch === "`" || open.includes(ch)) {
      stack.push(ch);
    } else if (close.includes(ch)) {
      if (ch !== (top === "${" ? "}" : close[open.indexOf(top)])) fail("unbalanced bracket at " + i);
      stack.pop();
      if (stack.length === 0) return i + 1;
    }
  }
  fail("no closing bracket from " + from);
}

// The modules of the binary, each from its version line to its bytecode.
function modulesOf(src) {
  const head = "// Version: " + VERSION + "\n", mods = [];
  for (let at = src.indexOf(head); at >= 0; at = src.indexOf(head, at)) {
    const end = src.indexOf("// @bun @bytecode", at);
    if (end < 0) break;
    mods.push({ start: at, end });
    at = end;
  }
  return mods;
}

function bodyOf(src, m) {
  if (m.body === undefined) {
    m.body = utf8(src.slice(m.start, m.end)).replace(/\0+$/, "").replace(/^\/\/ Version:.*\n/, "");
  }
  return m.body;
}

const EXPORT = /export\{([^}]*)\};?\s*$/;

function exportsOf(src, m) {
  const e = bodyOf(src, m).match(EXPORT);
  return e ? e[1].split(",").map((x) => { const p = x.trim().split(/\s+as\s+/); return { local: p[0], name: p[1] || p[0] }; }) : [];
}

// The one module whose export list names all of `names`.
function moduleExporting(src, mods, names) {
  const hits = mods.filter((m) => { const ex = exportsOf(src, m).map((e) => e.name); return names.every((n) => ex.includes(n)); });
  if (hits.length !== 1) fail(hits.length + " modules export " + names.join(","));
  return hits[0];
}

// Evaluate a module, its imports resolved the same way, depth first.
function linkModule(src, mods, m, depth = 0) {
  if (m.exports === null) fail("import cycle");
  if (m.exports) return m.exports;
  if (depth > 8) fail("import chain too deep");
  m.exports = null;
  let body = bodyOf(src, m);
  if (/import\s*\*|import\s*"/.test(body)) fail("an import form the linker does not read");
  const params = [], args = [];
  body = body.replace(/import\{([^}]*)\}from"[^"]*";/g, (_all, list) => {
    const pairs = list.split(",").map((x) => { const p = x.trim().split(/\s+as\s+/); return [p[0], p[1] || p[0]]; });
    const dep = linkModule(src, mods, moduleExporting(src, mods, pairs.map((p) => p[0])), depth + 1);
    for (const [name, local] of pairs) { params.push(local); args.push(dep[name]); }
    return "";
  });
  const ex = exportsOf(src, m);
  const fn = new Function(...params, body.slice(0, body.match(EXPORT).index)
    + "\nreturn {" + ex.map((e) => JSON.stringify(e.name) + ":" + e.local).join(",") + "};");
  m.exports = fn(...args);
  return m.exports;
}

function loadGuard(src) {
  const mods = modulesOf(src);
  const within = (sig) => {
    const at = src.indexOf(sig);
    if (at < 0 || src.indexOf(sig, at + 1) >= 0) fail("signature not unique in the binary: " + sig);
    const m = mods.find((x) => x.start <= at && at < x.end);
    if (!m) fail("signature outside every module: " + sig);
    return m;
  };
  // Minified names repeat across modules, so each cut is unique within its
  // own, and must start a name rather than end a longer one (`or=[` is not
  // `Xor=[`).
  const find = (m, sig) => {
    const at = src.indexOf(sig, m.start);
    if (at < 0 || at >= m.end) fail("signature not found: " + sig);
    if (/[\w$]/.test(src[at - 1])) fail("signature starts inside a longer name: " + sig);
    const again = src.indexOf(sig, at + 1);
    if (again >= 0 && again < m.end) fail("signature is not unique: " + sig);
    return at;
  };
  const defn = (m, sig) => { const at = find(m, sig); return "var " + utf8(src.slice(at, closeOf(src, src.slice(at, at + 200).search(/[(\[{]/) + at))) + ";"; };
  const func = (m, sig) => {
    const at = find(m, sig), body = closeOf(src, src.indexOf("(", at));
    if (src[body] !== "{") fail("no function body after " + sig);
    return utf8(src.slice(at, closeOf(src, body)));
  };
  // The module `m` takes `names` from, each under its own name: found by the
  // whole import list, so a renamed entry (`a as b`) names no export and fails.
  const importedFrom = (m, names) => {
    const list = [...bodyOf(src, m).matchAll(/import\{([^}]*)\}from"[^"]*";/g)]
      .map((x) => x[1].split(",")).find((l) => names.every((n) => l.includes(n)));
    if (!list) fail("no import of " + names.join(",") + " under its own names");
    return moduleExporting(src, mods, list);
  };
  const hooksMod = within("cJ=f(()=>fXe(B(zc),x(Fn())))");
  const loaderMod = within("function bqi(e,o){");
  const agentMod = within("function ce(r,a){if(hye(r,U5n))");
  // Both guards must call the functions cut here, not same-named others.
  const guardNames = ["ZEe", "hye", "U5n", "cJ"];
  if (importedFrom(loaderMod, guardNames) !== hooksMod) fail("bqi does not import ZEe/hye/U5n/cJ from the hooks module");
  if (importedFrom(agentMod, guardNames) !== hooksMod) fail("ce does not import ZEe/hye/U5n/cJ from the hooks module");
  // The agent loader drops the whole agent when ce trips.
  find(agentMod, "let{hooks:re,unloadableGuard:de}=ce(o,l);if(de)return null;");
  if (!bodyOf(src, hooksMod).includes("var rr=new Set,")) fail("rr is not the empty set");
  const ce = func(agentMod, "function ce(r,a){");
  const code = [
    "var rr=new Set;",
    ...["zc=[\"PreToolUse\"", "xq=new Set([", "U5n=new Set([", "or=[\"bash\",\"powershell\"]",
      "k$i=f(()=>B([\"continue\",\"block\"])", "Et=f(()=>n().optional()", "sr=f(()=>k$i()",
      "Aze=f(()=>{let{BashCommandHookSchema:e", "Fn=f(()=>u({matcher:", "cJ=f(()=>fXe(B(zc),x(Fn())))",
    ].map((sig) => defn(hooksMod, sig)),
    ...["function BYe(e){", "function Gwt(e,o=3,", "function hye(e,o){", "function E$i(e){",
      "function ZEe(e){", "function C$i(e,o){", "function A$i(){", "function fc(e,o){",
      "function Wn(e){", "function be(e){", "function mc(){",
    ].map((sig) => func(hooksMod, sig)),
    func(loaderMod, "function bqi(e,o){"),
    // Renamed: `ce` is also a zod builder the hooks schema calls.
    "function agentGuard(" + ce.slice("function ce(".length),
  ].join("\n");
  // The schema builders, from the zod chunk the hooks module imports them
  // from; the lazy-init helper f and vc likewise.
  const zod = ["n", "C", "P", "ce", "H", "B", "x", "Ce", "fXe", "u", "Vo", "lu"];
  const Z = linkModule(src, mods, importedFrom(hooksMod, zod));
  const lazy = linkModule(src, mods, importedFrom(hooksMod, ["f"])).f;
  const vc = linkModule(src, mods, importedFrom(hooksMod, ["vc"])).vc;
  const make = new Function(...zod, "f", "vc", "t", "gI", "kQe",
    code + "\nreturn { bqi, ce: agentGuard };");
  return make(...zod.map((k) => Z[k]), lazy, vc, () => {}, "fuzz", (x) => x);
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
  // The guards rewrite the hooks they read (ZEe deletes and splices), so
  // each runs on its own copy.
  const loaded = H.bqi(structuredClone(fm), "fuzz");
  const agentGuard = H.ce(structuredClone(fm), "fuzz").unloadableGuard;
  const allowed = H.oWe(fm["allowed-tools"]);
  return {
    block, direct,
    dmi: H.Msr(fm["disable-model-invocation"]),
    allowed,
    guard: loaded.unloadableGuard,
    agentGuard,
    allowedLoaded: loaded.unloadableGuard ? [] : allowed,
    hooksLoaded: loaded.hooks ?? null,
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
  if (gains(a.hooks, b.hooks) || gains(a.hooksLoaded, b.hooksLoaded)) out.push("hooks");
  if (b.shell !== null && b.shell !== a.shell) out.push("shell");
  if (newer(b.allowedLoaded, a.allowedLoaded)) out.push("allowed");
  if (newer(a.deny, b.deny)) out.push("deny");
  if (a.dmi && !b.dmi) out.push("dmi");
  if (mode === "agent") {
    // Claude Code's agent loader reads these only when ce lets it load;
    // Gemini's mcp_servers never pass through ce.
    const loads = !b.agentGuard;
    if (loads && a.agentGuard) out.push("agentLoads");
    if (loads && a.tools !== null && (b.tools === null || newer(b.tools, a.tools))) out.push("tools");
    if (loads && a.agentDeny !== null && newer(a.agentDeny, b.agentDeny ?? [])) out.push("agentDeny");
    if ((loads && gains(a.mcpServers, b.mcpServers)) || gains(a.mcp_servers, b.mcp_servers)) out.push("mcpServers");
  }
  return out;
}

// host_commands.js (diff_capabilities.py's oracle) loads the same readers
// and guards through these, so the two fuzzes cut the binary one way.
module.exports = { VERSION, fail, cutFunction, loadHost, modulesOf, bodyOf, exportsOf, moduleExporting };

if (require.main === module) {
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
}
