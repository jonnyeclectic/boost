# Agent hooks and the BMAD Method

Two related features: `boost hooks`, which manages agent hooks for you, and
`boost bmad`, which uses them to put the [BMAD Method](https://bmadcode.com/)'s
personas in charge of every task.

## boost hooks

`boost hooks` manages hooks in `settings.json` at either scope: `--scope
project` writes `./.claude/settings.json`, `--scope global` writes
`~/.claude/settings.json`. boost only touches hooks it created, tagged with a
`# boost:<name>` marker in the command, and snapshots the prior file before
each write.

```bash
boost hooks add SessionStart -c 'echo hello' -n greet --scope project
boost hooks list
boost hooks remove -n greet --scope project
```

### Gemini CLI

Gemini has hooks too, behind `--host gemini` (`~/.gemini/settings.json`). The
file shape is the same, but two details differ, and boost handles both:

Its `timeout` is in milliseconds where Claude's is in seconds. `--timeout 10`
means ten seconds on either host.

Most event names differ. Pass whichever vocabulary you know and boost
translates, telling you which name it wrote:

```bash
boost hooks add PreToolUse --host gemini -c 'boost check' -n guard
#   Claude's 'PreToolUse' is Gemini's 'BeforeTool' — using that
boost hooks list          # both hosts, with a host column
```

`SubagentStop` and `SubagentStart` have no Gemini counterpart, because it has no
sub-agents. boost refuses those rather than writing a hook that could never
fire.

## BMAD autopilot

`boost bmad on` is a one-time global switch. No Node, no network, one command:

```bash
boost bmad on
```

It writes seven BMAD persona subagents into `~/.claude/agents/` and installs two
hooks on every host it finds. A `SessionStart` hook briefs the session on the
roster. A `UserPromptSubmit` hook classifies each incoming prompt and prefixes
it with a short routing banner:

```text
[BMAD autopilot] track: build
Lead: `bmad-dev` subagent — Amelia, Senior Software Engineer. Ship it complete and verified.
Support: `bmad-tea` (Murat), `bmad-scribe` (Paige) — spawn them with the Agent tool…
BMAD skill: `bmad-build` — invoke it if it is installed; otherwise the persona's own playbook stands.
Done means: tests: add or update coverage under `tests/`, and run them · docs: update
`README.md` / `docs/` wherever the change shows · roadmap: create or claim the item under
`docs/roadmap/items/` · gate: `make check` green, with real output · `CLAUDE.md` is binding
Finish the change and verify it; stop only for a choice that changes what gets delivered,
or an approval step a repo guide or a loaded skill requires.
```

Nine tracks (`build`, `quality`, `docs`, `planning`, `product`, `architecture`,
`ux`, `discovery`, `review`) each name a lead persona, the support personas to
spawn alongside it, and — where one fits — the canonical BMAD v6 skill for that
kind of work. `docs` deliberately names none: BMAD 6.12.0 stopped installing
`bmad-document-project`, and its replacement manages one block in `AGENTS.md`
rather than documentation at large.

That last line is the point. The definition of done is read off the repository
in front of you: your test directory, your docs, your roadmap items, your gate
command. Documentation, testing and roadmap bookkeeping travel with the task
instead of being remembered afterwards.

What "done" means depends on what the track delivers. `build`, `quality`,
`docs` and `ux` deliver a **change**, and get the contract above. `review` and
`discovery` deliver **findings**: each with its evidence, and no edits unless
the prompt asks for them. `product`, `planning` and `architecture` deliver an
**artifact**: a written document with the roadmap item kept in step, and no
code unless the prompt asked for a change. Both escapes matter: the tie-break
puts real change requests on both kinds.
Only a change gets the closing "finish and verify" line, and that line defers
to any approval step your repo guide or a loaded skill requires.

The router leaves questions alone. Acknowledgements, slash commands, short
questions ("what does `scan_dir` do?", "are there tests for the parser?"),
"read X and tell me Y" asks and anything containing `no bmad` produce no banner
at all. Pasted output is scored on the lines you typed around it, and needs two
keyword hits there. Within one Claude Code session a banner is sent once per
track and repo, and a short reply ("ok, update both and rerun") keeps the lead
it answers; `/clear` and compaction reset that. A short prompt routes on a single keyword, so
only intent is scored: code spans, URLs, `--flags`, tracker IDs such as
`story ABC-123` and the name of the repo you are in never count, and the `build`
track also ignores paths and verbs aimed at you ("update me when CI finishes").
Because a `UserPromptSubmit` hook that exits
non-zero would erase your prompt, it degrades every failure to silence and
always exits 0. The hook also speaks only while the autopilot is on for its
scope, so a copy `boost bmad off` could not reach (a committed project
`.claude/settings.json` in another checkout, a restored settings snapshot) stays
silent, and a banner never names a persona whose file is gone.

That silence governs the banner, and the personas are written to follow it.
Claude Code decides delegation from the `description` line of a subagent, so
each persona says it applies when a routing banner names it, or when you ask for
it by name; a silent or `no bmad` prompt has nothing pointing at a persona
except the session briefing's roster. The final call is Claude Code's, not boost's.
Personas written by earlier releases said "Use PROACTIVELY" instead: run
`boost bmad on` again to rewrite the ones you have not edited.

```bash
boost bmad personas                            # the roster, and whether it's installed
boost bmad route "add tests for the scanner" --plain   # what would this route to?
boost bmad doctor                              # autopilot + workflow state, both scopes
boost bmad off                                 # remove the hooks and the personas
boost bmad on --scope project                  # or keep it to one repo
```

Every persona file carries an ownership stamp containing a digest of its own
contents, so the moment you edit one it stops being boost's. `boost bmad on`
reports it as kept rather than overwriting it, and `boost bmad off` leaves it
alone. Delete the file if you want the stock version back.

`boost bmad personas` and `boost bmad doctor` report each persona as one of
three states: **installed** (boost's stock file, unedited), **installed
(edited)** (still on disk, still loaded by Claude Code, but no longer boost's
to overwrite or delete once you have changed it), or **not installed** (no
file at all). Persona *counts* — the number `bmad on` and `doctor` report —
include edited files too: they are real, working subagents either way.

### Which hosts get the hooks

`boost bmad on` writes its two hooks into every host it has evidence you use,
and re-running it changes nothing that is already correct.

- **Claude always.** It is boost's primary host, and the check deliberately is
  not "is the `claude` binary on `PATH`" — `bmad on` only writes a
  settings.json, so someone running inside Claude Code whose launcher is not on
  boost's `PATH` would otherwise silently get no hooks. (`boost mcp register`
  does gate on the binary, because it shells out to `claude mcp add` and
  genuinely cannot work without it.)
- **Any other host on evidence of use** — its CLI on `PATH`, or its dotdir
  already there. Writing into `~/.gemini/settings.json` for someone who has
  never run Gemini is litter in a file boost does not own. Install that agent
  later and the next `boost bmad on` picks it up.

A host whose settings file boost cannot rewrite (a Gemini file with comments, a
read-only one) is left out, not fatal. `on`, `off`, `startup`, `disable` and
`uninstall` name the file and the fix, finish everything else, and exit 1. If
the file is Claude's, or the one `--host` named, `on` and `startup on` stop
before writing anything.

boost translates on the way in. `UserPromptSubmit` is written as Gemini's
`BeforeAgent`, and `--timeout 10` means ten seconds on both hosts even though
Gemini's field is milliseconds. Matchers are **not** translated — they pass
through host-native — so Claude's `startup|resume|clear` source matcher is
applied only on Claude, where that vocabulary exists.

**The personas stay Claude-only.** A subagent definition is a Claude Code
contract, and Gemini's `agents/` slot validates its input, so a Claude-dialect
persona would be rejected. What a second host gets is prompt shaping. Gemini's
hooks run `bmad route --host gemini` and `bmad orient --host gemini`, which
answer in the JSON Gemini adds to the model's context (plain stdout on Gemini is
shown to you instead, and never reaches the model), and name the lead persona as
a role to take on rather than a subagent to spawn.

Pass `--host claude`, `--host gemini` or `--host auto` (the default, the rule
above) to `boost bmad on` or `boost bmad startup on` to choose for yourself:

```bash
boost bmad on --host claude     # never touch ~/.gemini/settings.json
```

## The full BMAD method

The method itself is a separate, heavier install. `boost bmad install` delegates
to the canonical `npx bmad-method install` (needs Node.js 20.12+) for the
`bmad-*` workflow skills and the per-project `_bmad/` runtime they read on
activation. It installs the release boost's routing tables were checked
against (currently `bmad-method@6.12.0`) rather than `@latest`, so a skill the
banner names is one that install contains:

```bash
boost bmad install --scope project   # skills + per-project _bmad/ runtime
boost bmad install --scope global    # skills into ~/.claude/skills for every session
boost bmad init                      # add the _bmad/ runtime to the current repo
boost bmad startup on|off            # just the SessionStart briefing
boost bmad disable / enable          # quarantine / restore skills (recoverable)
boost bmad uninstall                 # delete skills (quarantined ones too) + _bmad/ for a
                                      # scope; confirms
                                      # unless you pass -y/--yes or set BOOST_ASSUME_YES=1
```

`disable` and `enable` never replace a copy that differs. If you disable,
reinstall and then enable, the reinstalled skill stays in use and the older one
stays in quarantine. If you disable twice, `enable` restores the newer copy.
Both name each copy they keep, `boost bmad status` counts them, and
`boost bmad uninstall` deletes them.

A global install records the release and the skills it copied. Reinstalling
removes the recorded skills the new release no longer ships, and leaves any
other `bmad-*` directory alone, since it may be yours. `bmad-build` and
`bmad-build-auto` halt without a per-repo `_bmad/` runtime, so the global
install names them: run `boost bmad init` in each repo that uses them.

The two compose. The autopilot routes at `bmad-build`, `bmad-prd` and friends
whether or not they are installed, and says which case you are in. With the
skills present you get BMAD's full workflow; without them, the persona's own
playbook. Global installs stage the installer in a temp directory and copy only
the `bmad-*` skills, so `$HOME` never gets a stray `_bmad/`. The workflow runtime
stays per-project.
