# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""One command's own lock writes do not crowd out the lock as it was before it.

`lockfile.write` snapshots the lock before every write and prunes history to
the newest ``HISTORY_KEEP``. A command writes the lock once per item, so
`boost install <a 60-skill tap>` used to fill all 50 slots with its own
mid-install states and delete the one `boost replay rollback` exists to reach:
the lock from before the command. Measured: after that install, `replay list`
held counts 13..62 and the 3-skill state was gone.

Once the current invocation's own later snapshots fill every slot pruning
keeps, pruning keeps its first snapshot and gives up the oldest of those in its
place, so history still holds ``HISTORY_KEEP`` entries. Until then it prunes as
it always did, so a command of ``HISTORY_KEEP`` writes or fewer leaves the same
history as before. An invocation is one CLI command (`cli._dispatch`) or one MCP
tool call (`mcp.Registry.call`).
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

    def test_a_first_snapshot_that_sorts_deep_prunes_as_before(
            self, sandbox, clock, keep):
        # `replay rollback` of the oldest entry: restore copies its bytes,
        # `updated` and all, so the command's first snapshot sorts second in
        # history. Protecting it from the second write on deleted entries
        # from earlier commands (E1, E2) where base deletes only its own.
        _seed(KEEP)
        ids = [h["id"] for h in lockfile.history_list()]
        assert [len(h["skills"]) for h in _history()] == [1, 2, 3, 4, 5]
        lockfile.restore(ids[0])
        _run(10, 3)
        hist = _history()
        assert [len(h["skills"]) for h in hist] == [3, 4, 5, 11, 12]
        assert [h["id"] for h in hist[:3]] == ids[2:]

    def test_a_deep_first_snapshot_pruned_early_stays_pruned(
            self, sandbox, clock, keep):
        # The first snapshot went at the second write, as in base; once the
        # command's own snapshots fill history there is nothing to protect,
        # and the newest KEEP stay.
        _seed(KEEP)
        ids = [h["id"] for h in lockfile.history_list()]
        lockfile.restore(ids[0])
        _run(10, KEEP + 2)
        assert [len(h["skills"]) for h in _history()] == [12, 13, 14, 15, 16]

    def test_one_foreign_entry_among_the_kept_prunes_as_before(
            self, sandbox, clock, keep):
        # Restored to the second-newest entry, then KEEP writes: when the
        # first snapshot comes up for pruning, one entry from an earlier
        # command is still among the KEEP kept, so it goes as in base.
        _seed(KEEP)
        ids = [h["id"] for h in lockfile.history_list()]
        lockfile.restore(ids[-2])
        _run(10, KEEP)
        hist = _history()
        assert [len(h["skills"]) for h in hist] == [5, 11, 12, 13, 14]
        assert hist[0]["id"] == ids[-1]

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
