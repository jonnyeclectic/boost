# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""One command's lock writes never evict the lock as it was before it.

`lockfile.write` snapshots the lock before every write and prunes history to
the newest ``HISTORY_KEEP``. A command writes the lock once per item, so
`boost install <a 60-skill tap>` used to fill all 50 slots with its own
mid-install states and delete the one `boost replay rollback` exists to reach:
the lock from before the command. Measured: after that install, `replay list`
held counts 13..62 and the 3-skill state was gone.

Pruning now keeps the first snapshot the current invocation recorded, and gives
up the oldest of that invocation's later ones in its place, so history still
holds ``HISTORY_KEEP`` entries. An invocation is one CLI command
(`cli._dispatch`) or one MCP tool call (`mcp.Registry.call`).
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from boost_cli.core import lockfile, mcp, paths

KEEP = 5


@pytest.fixture()
def clock(monkeypatch):
    """A ticking ``now_iso`` so every write's snapshot gets its own stamp."""
    base = datetime(2026, 1, 1, tzinfo=UTC)
    tick = {"n": 0}

    def now_iso():
        tick["n"] += 1
        return (base + timedelta(seconds=tick["n"])).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr("boost_cli.core.util.now_iso", now_iso)
    return tick


@pytest.fixture()
def keep(monkeypatch):
    monkeypatch.setattr(lockfile, "HISTORY_KEEP", KEEP)
    return KEEP


def _skills(n_from: int, n_to: int) -> dict:
    return {"skills": {"s%02d" % i: {} for i in range(n_from, n_to)}}


def _history() -> list[dict]:
    """Every history entry, oldest first, with the skills it holds."""
    out = []
    for h in lockfile.history_list():
        data = json.loads(Path(h["path"]).read_text(encoding="utf-8"))
        out.append({"id": h["id"], "skills": sorted(data["skills"])})
    return out


def _run(first: int, writes: int) -> None:
    """One invocation that grows the lock one skill per write."""
    lockfile.begin_invocation()
    for i in range(writes):
        lockfile.write(_skills(0, first + i + 1))


def _seed(writes: int) -> None:
    """History from earlier commands: one invocation per write."""
    lockfile.begin_invocation()
    lockfile.write(_skills(0, 1))                 # creates the lock: no snapshot
    for i in range(writes):
        lockfile.begin_invocation()
        lockfile.write(_skills(0, i + 2))


class TestOneInvocation:
    def test_more_writes_than_history_keeps_its_first_snapshot(
            self, sandbox, clock, keep):
        _seed(3)                                  # lock holds s00..s03
        _run(4, 12)
        hist = _history()
        assert len(hist) == KEEP
        # the lock as it was before the run, which rollback restores
        assert hist[0]["skills"] == ["s00", "s01", "s02", "s03"]
        # and the run's newest states after it, not its oldest
        assert [len(h["skills"]) for h in hist[1:]] == [12, 13, 14, 15]

    def test_rollback_to_it_restores_the_pre_command_lock(
            self, sandbox, clock, keep):
        _seed(2)
        before = json.loads(paths.lockfile_path().read_text(encoding="utf-8"))
        _run(3, 9)
        lockfile.restore(_history()[0]["id"])
        after = json.loads(paths.lockfile_path().read_text(encoding="utf-8"))
        assert after["skills"] == before["skills"]

    def test_a_run_of_exactly_history_keep_writes_prunes_as_before(
            self, sandbox, clock, keep):
        _seed(3)
        _run(4, KEEP)
        hist = _history()
        # the run's first snapshot is the oldest of the newest KEEP anyway
        assert [len(h["skills"]) for h in hist] == [4, 5, 6, 7, 8]

    def test_one_write_past_it_keeps_the_first_and_drops_the_next(
            self, sandbox, clock, keep):
        _seed(3)
        _run(4, KEEP + 1)
        assert [len(h["skills"]) for h in _history()] == [4, 6, 7, 8, 9]

    def test_a_short_run_prunes_older_history_exactly_as_before(
            self, sandbox, clock, keep):
        _seed(6)                                  # 6 entries: 1 over KEEP
        assert [len(h["skills"]) for h in _history()] == [2, 3, 4, 5, 6]
        _run(7, 3)
        assert [len(h["skills"]) for h in _history()] == [5, 6, 7, 8, 9]

    def test_record_history_is_the_entry_kept(self, sandbox, clock, keep):
        # `snapshot restore` records the live lock before it swaps one in;
        # the writes after that (its sync adopting dirs) must not evict it.
        _seed(2)
        lockfile.begin_invocation()
        assert lockfile.record_history() is True
        for i in range(KEEP + 3):
            lockfile.write(_skills(0, 10 + i))
        hist = _history()
        assert len(hist) == KEEP
        assert hist[0]["skills"] == ["s00", "s01", "s02"]


class TestInvocationBoundary:
    def test_a_new_invocation_stops_protecting_the_last_one(
            self, sandbox, clock, keep):
        _seed(1)
        _run(2, 3)                                # first snapshot: 2 skills
        _run(5, KEEP + 2)                         # first snapshot: 5 skills
        sizes = [len(h["skills"]) for h in _history()]
        assert sizes[0] == 5
        assert 2 not in sizes
        assert len(sizes) == KEEP

    def test_without_a_new_invocation_the_first_stays_protected(
            self, sandbox, clock, keep):
        _seed(1)
        _run(2, 3)
        for i in range(KEEP + 2):                 # same invocation, more writes
            lockfile.write(_skills(0, 5 + i))
        sizes = [len(h["skills"]) for h in _history()]
        assert sizes[0] == 2
        assert len(sizes) == KEEP

    def test_each_mcp_tool_call_is_its_own_invocation(
            self, sandbox, clock, keep):
        # The MCP server is one long process: without a reset per call, the
        # first tool call's snapshot would be the only one ever protected.
        _seed(1)
        reg = mcp.Registry()
        grow = {"n": 1}

        def install_many(args):
            for _ in range(args["writes"]):
                grow["n"] += 1
                lockfile.write(_skills(0, grow["n"]))
            return "ok", False
        reg.register("many", "writes the lock", {"type": "object"},
                     install_many)
        lockfile.begin_invocation()
        reg.call("many", {"writes": 2})           # first snapshot: 1 skill
        reg.call("many", {"writes": KEEP + 2})    # first snapshot: 3 skills
        sizes = [len(h["skills"]) for h in _history()]
        assert sizes[0] == 3
        assert len(sizes) == KEEP
