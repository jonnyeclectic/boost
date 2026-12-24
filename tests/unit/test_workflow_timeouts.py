# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
r"""Unit tests: every CI job declares a usable timeout-minutes.

Without one a hung step — a stalled tap clone, a wedged smoke-test subprocess —
burns GitHub's default job timeout instead of failing fast, and the bill lands
hardest on the macOS and Windows cells of `tests` and `tests-extended`. This is
a guard, not a one-time cleanup: the point is that a job added next month
cannot quietly arrive without one.

The value is the other half, and it is the half that bit. `timeout-minutes`
takes an expression, so `tests` now sets a per-OS cap; the bound check read
`^    timeout-minutes: (\d+)\s*$` and `continue`d when it did not match, which
is how a job could carry a number nobody was checking while both tests stayed
green.

Reading the expression is not a matter of finding digits in it, either. The
condition has digits too — `matrix.os == 'windows-2025' && 45 || 30` is three
numbers to a regex and one cap to GitHub — so `job_timeouts` matches the two
*branch operands* structurally and refuses, loudly, any shape it was not
taught. And matching the source text of the condition proves nothing about
which cells get which cap: `caps_by_os` evaluates it once per entry in the
job's real `os:` list, so a condition that has stopped firing fails the test
instead of silently giving every cell the default.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"

# A job that delegates to a reusable workflow (`uses:` at job level) cannot
# carry timeout-minutes — GitHub rejects the key outright, so the timeout has
# to live inside the called workflow, which is not ours.
REUSABLE = re.compile(r"^    uses: ", re.M)

# The values themselves were chosen from observed job durations rather than
# guessed — over the last 40 ci runs (every attempt, 2026-09-28) the slowest
# *successful* job of each kind was mutation-shard 55.7m against a cap of 75,
# tests 24.6m on windows against 45 (raised to 60 on 2026-10-21, when a
# 15k-test suite passed at 44.9m, and to 80 on 2026-10-23, when a 17.5k one
# finished at 58) and 10.3m on macOS against 30 (raised to 80 with
# Windows on 2026-10-23, when a macOS cell was cancelled at 30.0),
# patch-coverage 6.0m against 15 (raised to 30 on 2026-10-22, when a
# train's suite was still running at 93% of 15m), and everything else under 3m — but the
# assertion here is only that nobody sets a number so large it defeats the
# point. A timeout that trips on a normal run is worse than none, so
# individual jobs stay free to justify their own headroom.
MAX_REASONABLE = 90

# GitHub-hosted runners are killed at 360 minutes whatever the workflow says,
# so a timeout at or above that is not a bound, it is decoration. (Self-hosted
# runners have no such ceiling; this repo uses none.) Nothing may reach it.
GITHUB_CEILING = 360

# Two jobs legitimately exceed MAX_REASONABLE, and they are named here rather than
# waved through by loosening the bound for everyone. `shards.yml` / `build`
# embeds a whole bin-packed group of registries per matrix entry; the worst
# single tap measured ~75 minutes, and 330 is what fits several of those under
# the 6-hour ceiling. Its line carries a trailing comment, and that is exactly
# how it escaped: the old parser anchored on `(\d+)\s*$`, did not match, and
# `continue`d — so the one timeout in the repo over the bound was the one
# timeout the bound never saw.
#
# `ci.yml` / `mutation-shard` is the second. One function is a unit that
# cannot be split, and its slow-runner tail alone is past 90: it was
# `store._copy_tree` at 75.1 minutes under a 120 cap (2026-10-20). On
# 2026-10-22 it is `store._copy_skill`, imputed at 12.3M ms, so
# (52.4 mutating + 10.0 fixed) x 1.91 = 119.2, 99% of 120. At twenty-four
# shards `mutation_shards.py plan --explain` puts that at 75% of 160. Main
# run 39729763526 lost shard 7 at 120 on three attempts. On 2026-11-04 the
# weights from nightly 41682296301 put the floor shard (store.install alone)
# at a 134.4-minute tail. The cap went to 200 for the job and 190 for its
# mutate step, which fires first, and the tail is 71% of 190. On 2026-12-01
# the full set went from 26 shards to 18, one wave on GitHub Free's free
# slots, and its slowest tail of 175.0 minutes, with room for a weights
# refresh's swing, took the caps to 275 / 265. On 2026-12-02 the next
# refresh's re-pack (#1432) grew that tail to 193.3, and the same fifth of
# swing took them to 310 / 300. On 2026-12-24 #1510's refresh, on 22% more
# mutants than 300 was sized for, put the re-packed tail at 213.6, and the
# same fifth of swing took them to 340 / 330.
# `tests/unit/test_mutation_shard_count.py` fails the build if the pack ever
# needs more than 80% of the step's cap, and if that cap is not under this one.
#
# `ci.yml` / `mutation-advisory-shard` is the same job: a full nightly's
# advisory diff legs, run with `mutation-shard`'s steps (pinned equal in
# tests/unit/test_mutation_plan.py) and so its caps, job and mutate step
# alike, because a diff shard can hold the same unsplittable function.
JUSTIFIED_LONGER = {("shards.yml", "build"): 330,
                    ("ci.yml", "mutation-shard"): 340,
                    ("ci.yml", "mutation-advisory-shard"): 340}

CI = WORKFLOWS / "ci.yml"

# The `<cond> && <yes> || <no>` form reduced to its two branch operands.
# Anchored at the end so the condition — which may hold its own digits, in a
# runner label or a version string — is never mistaken for a cap.
TERNARY = re.compile(r"&&\s*(\d+)\s*\|\|\s*(\d+)\s*$")

# A whole expression that is one context lookup and nothing else — the only
# shape whose cap legitimately lives outside this repo's YAML.
CONTEXT_REF = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_-]+)*")

# The comparison forms a cap's condition is allowed to take, each paired with
# the predicate that evaluates it over one matrix value. Keeping this an
# explicit table is the point: an unlisted shape raises rather than being
# approximated, because a condition this file guesses at is a condition it is
# not really checking.
# GitHub's `==`, `startsWith` and `contains` fold case; these predicates do
# not. Every divergence therefore reads a cell as *not* matching when GitHub
# would match it, which can only turn a real cap into a reported miss — a
# false failure, never a false pass. Tighten it if a runner label ever varies
# in case; do not loosen it.
COMPARISONS = (
    (re.compile(r"^(\S+)\s*==\s*'([^']*)'$"), lambda value, lit: value == lit),
    (re.compile(r"^(\S+)\s*!=\s*'([^']*)'$"), lambda value, lit: value != lit),
    (re.compile(r"^startsWith\((\S+),\s*'([^']*)'\)$"),
     lambda value, lit: value.startswith(lit)),
    (re.compile(r"^!\s*startsWith\((\S+),\s*'([^']*)'\)$"),
     lambda value, lit: not value.startswith(lit)),
    (re.compile(r"^contains\((\S+),\s*'([^']*)'\)$"),
     lambda value, lit: lit in value),
)


def timeout_value(body: str) -> str | None:
    """The declared `timeout-minutes` of a job, comment and padding removed.

    Cutting the trailing YAML comment is not tidiness: reading the whole line
    turned `330        # under the 6 h ceiling, over the ~75 min worst tap`
    into three caps of 330, 6 and 75.
    """
    found = re.search(r"^    timeout-minutes:(.*)$", body, re.M)
    if not found:
        return None
    return re.split(r"\s+#", found.group(1))[0].strip()


def expression_of(value: str) -> str | None:
    """The inside of a `${{ ... }}` wrapper, or None if `value` is not one."""
    if value.startswith("${{") and value.endswith("}}"):
        return value[3:-2].strip()
    return None


def job_timeouts(body: str, where: str = "") -> list[int]:
    """Every integer minute count a job's `timeout-minutes` can take.

    A literal gives one; the `${{ <cond> && X || Y }}` form gives both
    branches, because both are caps that really apply to some matrix cell. A
    bare context reference (`${{ inputs.cap }}`) gives none — the number lives
    outside the file and there is nothing here to bound. That carve-out is
    deliberately narrow: `${{ cond && vars.WIN_CAP || vars.CAP }}` carries no
    digits either, but it is a decision this file *can* see the shape of, and
    letting it through unchecked is the same hole by another route.

    Anything else raises. Returning an empty list for an unparsed shape is how
    the trailing-comment bug hid a 330-minute cap from its own gate for
    months; a gate that skips what it cannot read reports the same "pass" as
    one that read it.
    """
    value = timeout_value(body)
    if value is None:
        return []
    if value.isdigit():
        return [int(value)]
    inner = expression_of(value)
    if inner is not None:
        branches = TERNARY.search(inner)
        if branches:
            return [int(n) for n in branches.groups()]
        if CONTEXT_REF.fullmatch(inner):
            return []
    raise AssertionError(
        "%s: timeout-minutes %r is neither an integer nor "
        "`${{ <cond> && N || M }}` — teach job_timeouts the shape rather than "
        "leaving the cap unchecked" % (where or "<job>", value))


def matrix_os_values(body: str) -> list[str]:
    """The runner labels a job's `os:` matrix axis actually produces."""
    assert not re.search(r"^ +include:\s*$", body, re.M), (
        "this job's matrix has an `include:`, which adds cells this function "
        "does not read — teach it the block before trusting the result")
    found = re.search(r"^ +os: \[([^\]]*)\]", body, re.M)
    assert found, "no `os:` matrix list in this job"
    return [v.strip().strip("'\"") for v in found.group(1).split(",") if v.strip()]


def caps_by_os(body: str) -> dict[str, int]:
    """Evaluate a job's timeout expression once per real matrix `os:` value.

    This is the whole point of the helper. `matrix.os == 'windows-latest'`
    reads correctly and yet fires for nothing at all once the matrix moves to
    `windows-2025`, and every assertion that matches the source text still
    passes while every cell quietly drops back to the default. Only
    evaluating the condition against the list that produces the cells can tell
    those two apart.
    """
    value = timeout_value(body)
    assert value is not None, "job declares no timeout-minutes"
    values = matrix_os_values(body)
    if value.isdigit():
        return {name: int(value) for name in values}
    inner = expression_of(value)
    assert inner is not None, value
    branches = TERNARY.search(inner)
    assert branches, "not a `<cond> && N || M` expression: %r" % value
    yes, no = (int(n) for n in branches.groups())
    condition = inner[:branches.start()].strip()
    for pattern, predicate in COMPARISONS:
        hit = pattern.match(condition)
        if hit:
            operand, literal = hit.groups()
            assert operand == "matrix.os", (
                "condition tests %r, not the os axis: %r" % (operand, condition))
            return {name: (yes if predicate(name, literal) else no)
                    for name in values}
    raise AssertionError("unrecognised condition %r — add it to COMPARISONS "
                         "so it is evaluated, not assumed" % condition)


def jobs_in(path: Path):
    """Yield (job_name, job_body) for each top-level job in a workflow file."""
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^jobs:\s*$", text, re.M)
    if not match:
        return
    body = text[match.end():]
    for job in re.finditer(r"^  ([A-Za-z][\w-]*):\s*$\n((?:(?!^  \S).*\n)*)",
                           body, re.M):
        yield job.group(1), job.group(2)


def workflow_files():
    # Both spellings: GitHub loads `.yaml` too, so globbing only `.yml` would
    # let a whole workflow arrive outside every guard in this file.
    return sorted(set(WORKFLOWS.glob("*.yml")) | set(WORKFLOWS.glob("*.yaml")))


def test_there_are_workflows_to_check():
    # A parser that silently matches nothing would make every assertion below
    # vacuously true — the failure mode a config gate must not have.
    assert len(workflow_files()) >= 20


@pytest.mark.parametrize("path", workflow_files(), ids=lambda p: p.name)
def test_every_job_declares_a_timeout(path):
    found = list(jobs_in(path))
    assert found, "%s: parsed no jobs — the parser is broken, not the file" % path.name
    for name, body in found:
        if REUSABLE.search(body):
            continue
        # `"timeout-minutes:" in body` was the old test, and it accepted a
        # *step*-level cap as though it capped the job: eight spaces of indent
        # satisfy the substring while `timeout_value`'s four-space anchor —
        # and so the bound in the next test — never see it. Both guards now
        # ask the same question, so a job cannot be declared capped by one and
        # skipped by the other.
        assert timeout_value(body) is not None, (
            "%s / %s has no job-level timeout-minutes (a step-level one does "
            "not cap the job)" % (path.name, name))


@pytest.mark.parametrize("path", workflow_files(), ids=lambda p: p.name)
def test_no_timeout_is_large_enough_to_be_pointless(path):
    for name, body in jobs_in(path):
        allowed = JUSTIFIED_LONGER.get((path.name, name), MAX_REASONABLE)
        for minutes in job_timeouts(body, "%s / %s" % (path.name, name)):
            assert minutes < GITHUB_CEILING, (
                "%s / %s: timeout-minutes %d is at or over the 360-minute kill "
                "GitHub-hosted runners apply anyway, so it never fires"
                % (path.name, name, minutes))
            assert 0 < minutes <= allowed, (
                "%s / %s: timeout-minutes %d is not a bound anyone would "
                "notice — justify it in JUSTIFIED_LONGER or lower it"
                % (path.name, name, minutes))


def test_every_justified_exception_is_still_needed():
    """An allowance outlives its reason silently; this is what notices.

    If `shards.yml` / `build` ever drops back under MAX_REASONABLE, the entry
    stops documenting anything and starts hiding a regression, so it has to go.
    """
    for (filename, job), minutes in JUSTIFIED_LONGER.items():
        path = WORKFLOWS / filename
        assert path.exists(), filename
        body = dict(jobs_in(path)).get(job)
        assert body is not None, "%s / %s is gone" % (filename, job)
        assert job_timeouts(body, filename) == [minutes], (
            "%s / %s no longer declares %d" % (filename, job, minutes))
        assert minutes > MAX_REASONABLE, (
            "%s / %s is back under the bound — drop the exception"
            % (filename, job))


def test_the_parser_reads_the_matrix_expression():
    """Non-vacuity: `job_timeouts` must see *both* numbers in the expression.

    `ci.yml` / `tests` is the repo's one expression-valued cap; if it ever
    goes back to a bare integer this test is the thing that says so, and the
    reader can delete it rather than discover the hole later.
    """
    body = dict(jobs_in(CI))["tests"]
    assert expression_of(timeout_value(body)) is not None, timeout_value(body)
    assert sorted(job_timeouts(body, "ci.yml / tests")) == [30, 80]


def test_the_extended_legs_get_the_cap_their_os_gets_in_tests():
    """`tests-extended` runs, on the same machines, cells `tests` used to run.

    Its cap is a literal 80, where `tests` evaluates a per-OS expression, so
    the two are related only by this test: raise the macOS/Windows cap in
    `tests` after a measured overrun and the same suite on the same runners
    keeps the old one here, and is cancelled on main where it would have
    passed -- which holds the release.
    """
    extended = caps_by_os(dict(jobs_in(CI))["tests-extended"])
    twin = caps_by_os(dict(jobs_in(CI))["tests"])
    assert extended and not any(n.startswith("ubuntu") for n in extended), extended
    assert extended == {name: twin.get(name) for name in extended}, (extended, twin)


@pytest.mark.parametrize("value, expected", [
    ("30", [30]),
    ("${{ matrix.os == 'windows-2025' && 45 || 30 }}", [45, 30]),
    ("${{ startsWith(matrix.os, 'windows') && 45 || 30 }}", [45, 30]),
    ("${{ matrix.python == '3.14' && 45 || 30 }}", [45, 30]),
    ("${{ inputs.cap }}", []),
])
def test_the_parser_reads_branches_not_digits(value, expected):
    """The condition's own numbers are not caps, and used to be read as caps.

    A runner label (`windows-2025`) or a version string (`3.14`) in the
    condition made the old digit scan report 2025, or 3 and 14, as timeouts —
    a red build with a wrong message, on a config that was fine.
    """
    assert job_timeouts("    timeout-minutes: %s\n" % value) == expected


@pytest.mark.parametrize("value", [
    "${{ fromJSON(inputs.caps)[3] }}",
    # Digit-free, so a "no numbers here" carve-out waves it through — but it
    # is a two-branch decision this file can see, and the branch it does not
    # take is exactly where an unbounded cap would hide.
    "${{ startsWith(matrix.os, 'windows') && vars.WIN_CAP || vars.CAP }}",
])
def test_the_parser_refuses_a_shape_it_cannot_read(value):
    """Silence is the dangerous answer here, so there must not be one."""
    with pytest.raises(AssertionError, match="teach job_timeouts"):
        job_timeouts("    timeout-minutes: %s\n" % value)


def test_linux_keeps_the_tight_cap_and_the_others_get_the_wider_one():
    """Measured, not guessed — see the comment above the line in ci.yml.

    Over 40 `ci` runs the Windows cells' medians were 19.3-20.7 min against
    4.0-8.8 for Linux and macOS, and on 2026-09-28 windows-3.14 ran out of a
    flat 30 twice in one morning, still printing test results when killed.
    By 2026-10-23 the suite had grown to 17.5k tests and macOS had caught up:
    macos-3.13 passed in 28.0 and macos-3.12 was cancelled at 30.0 (run
    40037733470), while Linux took 12.7-18.3.

    The assertion is on the *cap each real matrix cell gets*, not on how the
    condition is spelled: an equivalent rewrite passes, and a condition that
    has quietly stopped matching its own `os:` list fails. Widening Linux too
    would make a wedged Linux job — the case the timeout exists for — take
    far longer to be killed.
    """
    caps = caps_by_os(dict(jobs_in(CI))["tests"])
    linux = {name: cap for name, cap in caps.items()
             if name.startswith("ubuntu")}
    others = {name: cap for name, cap in caps.items()
              if not name.startswith("ubuntu")}
    assert linux, "no ubuntu runner in the os matrix: %r" % caps
    assert any(n.startswith("windows") for n in others), caps
    assert any(n.startswith("macos") for n in others), caps
    assert min(others.values()) > max(linux.values()), (
        "the wider cap must land on macOS and Windows, not Linux: %r" % caps)
    assert min(others.values()) >= 40, (
        "windows-3.12 printed its `100%%` row at 58 min on 2026-10-23 and "
        "macOS passed at 28.0 against 30; under 40 the cap is back inside "
        "the runs that already passed: %r" % caps)
    assert max(linux.values()) == 30, (
        "the Linux cells took 12.7-18.3 min on a 17.5k-test suite; 30 still "
        "leaves 1.6x headroom and does not need widening: %r" % caps)


PUBLISH = WORKFLOWS / "publish.yml"
PREFLIGHT = WORKFLOWS.parents[1] / "scripts" / "release_preflight.py"

# release_preflight.py's worst case past its deadline, from its own source
# (pinned below): one poll sleep, then one sweep of every gate, each GET up
# to 3 attempts at a 30 s urlopen timeout with 1 + 2 s of backoff between.
PREFLIGHT_POLL_S = 15
PREFLIGHT_GET_WORST_S = 3 * 30 + 1 + 2
# The release job's time outside the preflight step, measured: 55-77 s over
# eight releases between 2026-10-20 and 11-04 (77 s: run 39897213817).
RELEASE_REST_MEASURED_S = 77


def test_the_preflight_worst_case_is_the_one_this_file_assumes():
    source = PREFLIGHT.read_text(encoding="utf-8")
    assert "def api_get(path: str, token: str, attempts: int = 3):" in source
    assert "urlopen(req, timeout=30)" in source
    assert "time.sleep(2 ** attempt)" in source
    assert ('add_argument("--poll-seconds", type=float, default=%.1f)'
            % PREFLIGHT_POLL_S) in source


def test_the_release_job_outlives_its_preflight_wait():
    """A wait that runs long must fail in the preflight, not as a job timeout.

    The `release` job carried 45 minutes around a preflight told to wait 3600
    seconds for the shipped tip's own ci, so the job was killed first, and
    the red run ci-failure-issue.yml files carried a bare job timeout
    instead of the preflight's own "still not conclusive" line naming the
    gate it gave up on.
    """
    yaml = pytest.importorskip("yaml")
    job = yaml.safe_load(PUBLISH.read_text(encoding="utf-8"))["jobs"]["release"]
    steps = [s for s in job["steps"] if "release_preflight.py" in s.get("run", "")]
    assert len(steps) == 1, steps
    run = steps[0]["run"]
    wait = re.findall(r"--timeout-seconds\s+(\d+)", run)
    assert len(wait) == 1, run
    assert "--poll-seconds" not in run, "the poll default is what this assumes"
    gates = re.findall(r"--require\s+(\S+)", run)
    assert gates, run
    budget = (int(wait[0]) + PREFLIGHT_POLL_S + len(gates) * PREFLIGHT_GET_WORST_S
              + RELEASE_REST_MEASURED_S)
    cap = job["timeout-minutes"]
    assert isinstance(cap, int), cap
    assert cap * 60 > budget, (
        "release: timeout-minutes %d is %d s, under the %d s the preflight may "
        "wait plus the rest of the job" % (cap, cap * 60, budget))
