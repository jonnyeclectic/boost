// Copyright the boost contributors.
// SPDX-License-Identifier: Apache-2.0
//
// What Claude Code runs from one skill or command file, for
// diff_capabilities.py.
//
//     bun tests/fuzz/host_commands.js <claude-code-binary> <cases.jsonl> <out.jsonl>
//
// As in host_replay.js, nothing here re-types the host: every function is cut
// out of the installed Claude Code 2.1.337 binary by an exact signature and
// run under Bun, whose Bun.YAML.parse is the parser Claude Code calls. The
// frontmatter reader and both loader guards come through host_replay.js's
// own loadHost, so the two fuzzes read the binary one way.
//
//   Dd        EC (byte-order mark), efs (the cut), Psr (Bun.YAML.parse, then
//             the re-quoting and CRLF retries). Its `content` is the body the
//             loader keeps: the text after the cut, or with no cut the file as
//             written, BOM and all.
//   bqi, ce   the skill and agent loaders' hook guards; what they return as
//             `hooks` is what the loader registers.
//   ibi       shell.
//   OLe       the command collector: KFr (a ```! block) over the text, VFr
//             (the inline !`cmd`) over rmt's copy of it, each command
//             trimmed by awa and kept when something is left. rmt's `uu` is
//             linked from the module rmt imports it from.
//
// RUNS, per case: the loader registers a hook (bqi's or ce's `hooks` holds an
// event), ibi names a shell, or OLe finds a command in the body, either as a
// custom command reads it or as a skill does, after the line
// "Base directory for this skill: <dir>" and a blank line.
//
// Not modelled, and which way each errs:
//   - $ARGUMENTS and the other substitutions (DQe) run before OLe, and only
//     iRn, behind the remote flag bot_protected_tengu_resilient_duckling,
//     stops one from creating a command. Left out, the oracle can miss a
//     command a substitution makes ("Run $ARGUMENTS!`id`" with empty
//     arguments) and so UNDER-report.
//   - every reason a loader skips a file (an invalid name, a disabled
//     plugin, an untrusted folder, disableSkillShellExecution): those only
//     run less, so leaving them out can only OVER-report.
//   - Bun version: as in host_replay.js.

const fs = require("fs");
const R = require("./host_replay.js");

const PREFIX = "Base directory for this skill: /fuzz/skills/x\n\n";

// `sig` inside module `m`, once, and not the tail of a longer name.
function within(src, m, sig) {
  const at = src.indexOf(sig, m.start);
  if (at < 0 || at >= m.end) R.fail("signature not found in its module: " + sig);
  if (/[\w$]/.test(src[at - 1])) R.fail("signature starts inside a longer name: " + sig);
  const again = src.indexOf(sig, at + 1);
  if (again >= 0 && again < m.end) R.fail("signature is not unique in its module: " + sig);
  return at;
}

function loadCommands(src) {
  const mods = R.modulesOf(src);
  const sigs = ["function rmt(e){", "function awa(e){", "function OLe(e){"];
  const at = src.indexOf(sigs[2]);
  const m = mods.find((x) => x.start <= at && at < x.end);
  if (!m) R.fail("OLe outside every module");
  // cutFunction checks each is unique in the whole binary; all three must
  // also sit in OLe's own module, so they are the ones it calls.
  const fns = sigs.map((sig) => { within(src, m, sig); return R.cutFunction(src, sig); });
  const varAt = within(src, m, "var KFr=");
  const varEnd = src.indexOf("function awa(e){", varAt);
  const regexes = src.slice(varAt, varEnd);
  if (!/^var KFr=\/[^\n]*\/g,VFr=\/[^\n]*\/gm;$/.test(regexes)) R.fail("KFr/VFr not where expected: " + regexes.slice(0, 120));
  // rmt pads with `uu`, imported under its own name.
  const list = [...R.bodyOf(src, m).matchAll(/import\{([^}]*)\}from"[^"]*";/g)]
    .map((x) => x[1].split(",")).find((l) => l.includes("uu"));
  if (!list) R.fail("OLe's module imports no uu under its own name");
  const um = R.moduleExporting(src, mods, list);
  const ex = R.exportsOf(src, um).find((e) => e.name === "uu");
  if (!ex || ex.local !== "uu") R.fail("uu is exported under another local name");
  const uu = cutAt(src, within(src, um, "function uu("));
  return new Function([uu, regexes, ...fns].join("\n") + "\nreturn { OLe };")();
}

// The function whose `function` keyword is at `at`, to its closing brace.
// For a short ASCII helper with no braces in strings.
function cutAt(src, at) {
  let depth = 0;
  for (let i = src.indexOf("{", at); i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}" && --depth === 0) return src.slice(at, i + 1);
  }
  R.fail("unbalanced function at " + at);
}

function filled(hooks) {
  return hooks !== undefined && hooks !== null && typeof hooks === "object" && Object.keys(hooks).length > 0;
}

function judge(H, C, text) {
  const d = H.Dd(text, "fuzz");
  const fm = d.frontmatter;
  const body = d.content;
  // The guards rewrite the hooks they read, so each runs on its own copy.
  const hooks = filled(H.bqi(structuredClone(fm), "fuzz").hooks) || filled(H.ce(structuredClone(fm), "fuzz").hooks);
  const shell = H.ibi(fm.shell, "fuzz") ?? null;
  const commands = C.OLe(body).length + C.OLe(PREFIX + body).length;
  return { runs: hooks || shell !== null || commands > 0, hooks, shell, commands };
}

if (require.main === module) {
  const [binary, inPath, outPath] = process.argv.slice(2);
  if (!binary || !inPath || !outPath) R.fail("usage: host_commands.js <claude-binary> <cases.jsonl> <out.jsonl>");
  const src = fs.readFileSync(binary).toString("latin1");
  const H = R.loadHost(binary, src);
  const C = loadCommands(src);
  const out = [];
  for (const line of fs.readFileSync(inPath, "utf8").split("\n")) {
    if (!line) continue;
    const c = JSON.parse(line);
    out.push(JSON.stringify({ id: c.id, ...judge(H, C, c.text) }));
  }
  fs.writeFileSync(outPath, out.join("\n") + "\n");
}

module.exports = { loadCommands, judge, PREFIX };
