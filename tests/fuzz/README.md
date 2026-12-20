# Fuzz targets

Coverage-guided fuzzing of boost's hand-rolled parsers, via
[atheris](https://github.com/google/atheris) (Python bindings for libFuzzer).

| Target | Covers |
|---|---|
| `fuzz_frontmatter.py` | `core/frontmatter.parse` — every skill, rule and workflow boost indexes |
| `fuzz_registry.py` | `core/registry.parse_spec`, plus `secretscan`/`injectscan`/`semver_gt` over untrusted text |

## Why these parsers

Both take input boost does not control. A tapped repository is a third party's
Markdown, and a tap spec is whatever the user types. Both parsers are hand-rolled
— `frontmatter` is a stdlib-only YAML *subset*, not PyYAML — so no upstream
project's fuzzing covers them.

## It has already paid for itself

The frontmatter harness found that numeric coercion was **lossy**:

```yaml
version: 1.10     # ten patch releases past 1.1
```

`float("1.10")` is `1.1`, and `str(1.1)` is `"1.1"`. So boost read a skill
published at 1.10 as 1.1, compared it as *older* than 1.9, and never offered the
update — `boost outdated` reported "everything up to date" while the tap was nine
releases ahead. Leading zeros (`007` → `7`) and exponents (`1e5` → `100000.0`)
corrupted identically.

Fixed in `frontmatter._scalar`: a number is coerced only when `str()` of the
result gives back exactly what the author wrote. The seed that found it is
committed as `corpus/frontmatter/02-lossy-version.md`.

Note which invariant caught it. Asserting "`parse` doesn't crash" would have
missed it entirely — the parser never crashed. So would round-tripping through
`dump`, because the wrong value is *stable* under a round trip. The property has
to compare the parsed value against the **source text**, and the first draft of
this harness got that wrong; `test_fuzz_targets.py` now pins that the invariant
fails on the old behavior.

## Running

```bash
make fuzz                     # 30s per target (default)
FUZZ_SECONDS=300 make fuzz    # longer

# directly, with libFuzzer flags
python3 tests/fuzz/fuzz_frontmatter.py tests/fuzz/corpus/frontmatter \
    -max_total_time=60 -artifact_prefix=/tmp/
```

Without atheris installed each target runs its seed corpus and exits 0 — atheris
publishes **manylinux wheels only** (cp312/cp313/cp314), so a real fuzzing run
needs Linux and Python ≥ 3.12. No clang or LLVM build is required.

## Where each layer runs

| Layer | Where | Blocking? |
|---|---|---|
| Seeds through every invariant | `tests/unit/test_fuzz_targets.py`, the normal suite | **yes** |
| Coverage-guided run | `.github/workflows/fuzz.yml` — weekly, or the `check-fuzz` PR label | no |

The fuzzing run is deliberately **not** a merge gate: a fuzzer is a search, and a
timed search is not reproducible enough to sit in front of a merge. The cheap
deterministic half is, which is what keeps a rotted harness from passing
silently between scheduled runs. A crash uploads the reproducing input as a
30-day artifact and fails the run, so the scheduled-failure alert fires.

## Adding a target

1. Write `fuzz_<name>.py` exporting `check(text)` and `fuzz_one_input(bytes)`,
   with the same no-atheris seed-corpus fallback.
2. Seed `corpus/<name>/` — include a regression seed for every bug it finds.
3. Add `<name>` to `TARGETS` in `tests/unit/test_fuzz_targets.py` and to the
   matrix in `.github/workflows/fuzz.yml`.

Assert **properties**, not just absence of crashes. "It didn't raise" is the
weakest possible invariant, and the bug above proves it: the parser never raised.

## The update gate, against Claude Code itself

`diff_update_gate.py` is a different kind of fuzz: **differential**, and a
script rather than a libFuzzer target. `boost update` asks before applying an
update that newly grants a skill or an agent something (a hook, a shell, MCP
servers, wider tool lists, a shorter deny list, model invocation). Twice, a
review found an update the host reads as a grant and boost read as nothing,
each time because boost split or parsed the text its own way. So the oracle
here is the host: `host_replay.js` cuts Claude Code's own frontmatter reader
and value functions (`Dd`, `Msr`, `ibi`, `Q`/`Bf`, `oWe`, `qUe`, `spt`) and
the two loader guards (`bqi` for a skill or a command, `ce` for an agent,
with the hooks schema they check, linked out of the bundle's zod chunk) out
of the installed binary by exact signature and runs them under Bun, whose
`Bun.YAML.parse` is the parser Claude Code calls.

```bash
python3 tests/fuzz/diff_update_gate.py --pairs 300000 --seed 18 \
    --bundle "$(npm root -g)/@anthropic-ai/claude-code/bin/claude.exe" \
    --bun "$(command -v bun)" --out "$TMPDIR/diff_update_gate"
```

It needs Bun and Claude Code 2.1.337 (the replay refuses any other version:
an oracle that silently guessed would make a green run mean nothing), so it
is not in `make check`. It exits 1 on either bar:

| Count | Meaning | Bar |
|---|---|---|
| `fail_open` | the host grants, boost gives no reason | **0** |
| `plain_but_different` | `hostview.plain_block` accepts a side the host reads otherwise | **0** |
| `fail_closed` | boost asks, the host grants nothing | reported |

The guards are read on both sides. When one trips, the loader drops what it
guards: a skill's hooks and allowed-tools (`bqi`), or the whole agent (`ce`).
On the new side that narrows what is granted; on the old side it widens,
because an update that lifts the guard turns everything it held off back on.
Round 3 left `bqi` out on the grounds that it "can only report MORE grants".
That holds for the new side and is wrong for the old one: a review found two
fail-opens (`hooks: []` dropped while `allowed-tools` stayed) that the
guard-less oracle could not see.

The oracle still leaves out every other reason a loader refuses an item, such
as an agent with no name or description. On the old side such a refusal
widens the same way the guard does, so the oracle can under-report a grant
there.

**Bun version.** Claude Code 2.1.337 embeds Bun 1.4.6 (revision `1ed812db0`,
not published), and its `Bun.YAML.parse` cannot be called from outside the
binary. The recorded runs used Bun 1.4.5. A round-3 rerun under Bun 1.4.2
gave the same verdicts (0 / 0), but host grants moved by one on a block that
is not plain, so Bun's YAML does drift between versions. A difference
between 1.4.5 and 1.4.6 is invisible to this harness, which only ever runs
one of them.

Each mismatch class it has found is a case in
`tests/unit/test_updatediff_hostview.py`, with the host's verdict recorded, so
the normal suite holds the line without Bun; `test_diff_update_gate_fuzz.py`
keeps the generator deterministic and wired to the gate.

## Detected `shell`, against Claude Code itself

`diff_capabilities.py` is the same kind of fuzz for the `shell` capability.
Under a strict policy (`denied_capabilities: [shell]`,
`enforce_detected_capabilities: true`) boost refuses a skill or a command
that Claude Code would run something from: a frontmatter hook, a `shell`, an
inline `` !`cmd` `` or a ```` ```! ```` block. Three reviews in a row found a
file the host runs and boost read as shell-free, each because boost cut or
parsed the text its own way. So the oracle is the host again:
`host_commands.js` loads `Dd` and the two loader guards through
`host_replay.js`, and cuts the command collector (`OLe`, with `rmt`, `awa`,
`KFr`, `VFr` and the `uu` it imports) out of the same binary.

```bash
python3 tests/fuzz/diff_capabilities.py --texts 300000 --seed 19 \
    --bundle "$(npm root -g)/@anthropic-ai/claude-code/bin/claude.exe" \
    --bun "$(command -v bun)" --out "$TMPDIR/diff_capabilities"
```

Each generated text is written to disk and read back through boost's real
paths, so the newline translation `read_text` does is in the test: install
(`store._capability_violation`, which sync adoption and `boost info` read
alike) and the installed copy (`store._recorded_capability_violations` for
a skill's store copy and for a workflow's quarantine stash, which release,
restore and `boost policy check` read). It exits 1 on any miss:

| Count | Meaning | Bar |
|---|---|---|
| `miss_<path>` | the host runs something, the path refuses nothing | **0** |
| `over_<path>` | the path refuses, the host runs nothing | reported |

Measured on Claude Code 2.1.337 (2026-12-20), with the 38 fixed seeds
first:

| Seed | Texts | Host runs something | Misses (each path) | Overs (each path) |
|---|---|---|---|---|
| 19 | 300,038 | 189,471 | **0** | 76,180 |
| 20 | 100,038 | 62,986 | **0** | 25,461 |
| 21 | 100,038 | 63,247 | **0** | 25,390 |
| 22 (holdout) | 100,038 | 63,278 | **0** | 25,389 |

Seed 22 was run once, after the last fix. Before round 3 the same seed-19 texts missed 2,660 on install, 40,271 on
the skill copy and 6,012 on the workflow stash. The three paths now agree on
every text. The overs come from the generator, which leans hard on hooks and
shell keys, and they are not a catalogue rate. In the every-211th sample at
seed 19, 65% are a `hooks` or `shell` key the host does not load (a `shell`
other than bash or powershell, a hooks value its guard drops), 26% a command
the host's scan drops (in a code span, blank once trimmed), 6% another shell
tell (a fenced bash block, `$(`, `subprocess`), and 4% a block boost fails
closed on (a flow-mapping root, or lines split where Bun does not split
them). `tests/unit/test_diff_capabilities_fuzz.py` replays 190 recorded
misses, each with the host's verdict, without Bun.

The host side runs on each body twice, as a custom command reads it and as
a skill does (after `Base directory for this skill: <dir>` and a blank line).
It leaves out `$ARGUMENTS` and the other substitutions, which run before the
collector and can make a command out of `` Run $ARGUMENTS!`id` `` when the
arguments are empty, unless the remote flag `bot_protected_tengu_resilient_duckling`
turns on the guard (`iRn`) that stops them; so the oracle can under-report
there, and boost does not model it either. The Bun version caveat above
applies.

## OSS-Fuzz

These targets follow the [OSS-Fuzz Python
contract](https://google.github.io/oss-fuzz/getting-started/new-project-guide/python-lang/)
— module-level `fuzz_one_input(data: bytes)` plus `atheris.Setup`/`atheris.Fuzz`
under `__main__` — so an OSS-Fuzz `build.sh` needs only
`compile_python_fuzzer tests/fuzz/fuzz_frontmatter.py`. boost has to be accepted
into OSS-Fuzz first (it needs a maintained, reasonably-used OSS project and a
security contact); until then the scheduled workflow provides the same coverage
guidance at a smaller scale.
