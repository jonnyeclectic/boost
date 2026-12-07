# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/lockfile.py — v3 lock file + history snapshots."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys

import pytest

from boost_cli.core import lockfile, paths
from boost_cli.errors import BoostError

ISO = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"


def _make_snaps(n):
    paths.ensure_dirs()
    d = paths.lock_history_dir()
    names = ["lock-%04dfake.json" % i for i in range(n)]
    for nm in names:
        (d / nm).write_text("{}", encoding="utf-8")
    return names


class TestRead:
    def test_missing_file_returns_skeleton(self, sandbox):
        lock = lockfile.read()
        assert lock["version"] == 3
        assert lock["skills"] == {}
        assert re.fullmatch(ISO, lock["updated"])

    def test_corrupt_file_returns_skeleton(self, sandbox):
        paths.ensure_dirs()
        paths.lockfile_path().write_text("{definitely not json", encoding="utf-8")
        lock = lockfile.read()
        assert lock["version"] == 3
        assert lock["skills"] == {}

    def test_corrupt_file_preserved_as_sidecar(self, sandbox):
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_text("{definitely not json", encoding="utf-8")
        lockfile.read()
        backup = p.with_name(p.name + ".corrupt")
        assert backup.exists()
        assert backup.read_text(encoding="utf-8") == "{definitely not json"

    # Bytes that are not UTF-8, and JSON that is not an object: the first
    # escaped the JSONDecodeError guard as a UnicodeDecodeError, the second
    # reached `.setdefault` on a list. Either took down every command that
    # reads the lock (list, doctor, sync, heal, install, verify) at exit 70.
    @pytest.mark.parametrize("raw", [b"\xff\xfe", b"[]", b"null"])
    def test_an_unusable_file_is_preserved_and_read_as_empty(self, sandbox,
                                                              raw):
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_bytes(raw)
        lock = lockfile.read()
        assert lock["version"] == 3 and lock["skills"] == {}
        assert p.with_name(p.name + ".corrupt").read_bytes() == raw

    def test_missing_file_leaves_no_sidecar(self, sandbox):
        lockfile.read()
        p = paths.lockfile_path()
        assert not p.with_name(p.name + ".corrupt").exists()

    def test_corrupt_read_does_not_lose_prior_records(self, sandbox):
        # A corrupt lock followed by a new install must not erase the only
        # record of the earlier ones: the write refuses, and the bytes stay
        # both in place and in .corrupt.
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_text('{"skills": {"old": {"version": "1.0"}}, TRAILING GARBAGE', encoding="utf-8")
        raw = p.read_bytes()
        with pytest.raises(BoostError):
            lockfile.set_skill("new", {"version": "2.0"})
        assert p.read_bytes() == raw
        backup = p.with_name(p.name + ".corrupt")
        assert '"old"' in backup.read_text(encoding="utf-8")

    def test_missing_keys_defaulted(self, sandbox):
        paths.ensure_dirs()
        paths.lockfile_path().write_text('{"skills": {"a": {}}}', encoding="utf-8")
        lock = lockfile.read()
        assert lock["version"] == 3
        assert lock["skills"] == {"a": {}}
        paths.lockfile_path().write_text('{"version": 2}', encoding="utf-8")
        lock = lockfile.read()
        assert lock["version"] == 2      # preserved, only defaulted when absent
        assert lock["skills"] == {}


class TestCheck:
    """lockfile.check() — the lock file's own health, not its content.

    Unlike read(), which collapses missing/corrupt/wrong-schema into an empty
    skeleton for callers that only want the data, check() must report each
    state distinctly so `boost verify`/`drift`/`doctor` can tell "nothing
    installed yet" apart from "the record broke".
    """

    def test_missing_file(self, sandbox):
        integ = lockfile.check()
        assert integ == (False, "missing", None)
        assert not integ.ok

    def test_valid_file(self, sandbox):
        lockfile.set_skill("a", {"version": "1.0"})
        integ = lockfile.check()
        assert integ.ok
        assert integ.problem is None
        assert integ.version == 3

    def test_corrupt_file(self, sandbox):
        paths.ensure_dirs()
        paths.lockfile_path().write_text("{definitely not json", encoding="utf-8")
        integ = lockfile.check()
        assert not integ.ok
        assert integ.problem == "corrupt"

    @pytest.mark.parametrize("raw", [b"\xff\xfe", b"[]"])
    def test_an_unusable_file_is_corrupt(self, sandbox, raw):
        paths.ensure_dirs()
        paths.lockfile_path().write_bytes(raw)
        assert lockfile.check() == (False, "corrupt", None)

    @pytest.mark.parametrize("version", [4, "3", "2", True, 0, -1, 2.0])
    def test_a_schema_boost_never_wrote_is_refused(self, sandbox, version):
        paths.ensure_dirs()
        paths.lockfile_path().write_text(
            json.dumps({"version": version, "skills": {}}), encoding="utf-8")
        assert lockfile.check() == (False, "schema", version)

    @pytest.mark.parametrize("version", [1, 2])
    def test_an_earlier_schema_is_older_and_ok(self, sandbox, version):
        paths.ensure_dirs()
        paths.lockfile_path().write_text(
            json.dumps({"version": version, "skills": {}}), encoding="utf-8")
        assert lockfile.check() == (True, "older", version)

    def test_no_schema_version_is_older_and_ok(self, sandbox):
        paths.ensure_dirs()
        paths.lockfile_path().write_text('{"skills": {"a": {}}}',
                                         encoding="utf-8")
        assert lockfile.check() == (True, "older", None)

    @pytest.mark.parametrize("section", ["skills", "rules", "workflows"])
    def test_an_older_lock_whose_section_is_not_a_mapping_is_corrupt(
            self, sandbox, section):
        paths.ensure_dirs()
        paths.lockfile_path().write_text(json.dumps({section: []}),
                                         encoding="utf-8")
        assert lockfile.check() == (False, "corrupt", None)

    @pytest.mark.parametrize("raw", [
        {"version": 3, "rules": []},
        {"version": 3, "skills": {"a": "oops"}},
        {"version": 2, "workflows": {"w": [1]}},
        {"version": 3, "skills": {"a": {}}, "rules": {"r": None}}])
    def test_a_known_schema_whose_shape_is_wrong_is_corrupt(self, sandbox, raw):
        paths.ensure_dirs()
        paths.lockfile_path().write_text(json.dumps(raw), encoding="utf-8")
        assert lockfile.check() == (False, "corrupt", raw["version"])

    def test_a_newer_schema_is_not_shape_checked(self, sandbox):
        # Its shape is the newer boost's business: still "schema", never
        # "corrupt", so nothing offers to set it aside or roll it back.
        paths.ensure_dirs()
        paths.lockfile_path().write_text('{"version": 4, "skills": []}',
                                         encoding="utf-8")
        assert lockfile.check() == (False, "schema", 4)

    def test_the_fault_of_a_corrupt_lock(self):
        assert lockfile.fault(lockfile.Integrity(False, "corrupt")) == "is corrupt"

    @pytest.mark.parametrize("version", [2, "3", "4", True, 0])
    def test_the_fault_of_a_lock_in_another_schema(self, version):
        assert lockfile.fault(lockfile.Integrity(False, "schema", version)) == (
            "is schema v%s, not v%d" % (version, lockfile.SCHEMA_VERSION))
        assert lockfile.SCHEMA_VERSION == 3

    @pytest.mark.parametrize("version", [4, 17])
    def test_the_fault_of_a_newer_lock_says_newer(self, version):
        integ = lockfile.Integrity(False, "schema", version)
        assert lockfile.newer(integ) is True
        assert lockfile.fault(integ) == (
            "is schema v%d, newer than this boost's v3" % version)

    @pytest.mark.parametrize("integ", [
        lockfile.Integrity(False, "schema", 3),
        lockfile.Integrity(False, "schema", "4"),
        lockfile.Integrity(False, "schema", True),
        lockfile.Integrity(False, "corrupt", 4),
        lockfile.Integrity(True, "older", 2)])
    def test_only_a_newer_integer_schema_is_newer(self, integ):
        assert lockfile.newer(integ) is False

    def test_the_fault_of_a_lock_with_no_version_never_says_vNone(self):
        assert lockfile.fault(lockfile.Integrity(True, "older", None)) == (
            "has no schema version")
        assert lockfile.fault(lockfile.Integrity(False, "schema", None)) == (
            "is in no schema boost knows")


class TestMigrate:
    """An older lock is upgraded by being rewritten, keeping every key."""

    def test_a_versionless_lock_is_recorded_as_v3_keeping_unknown_keys(
            self, sandbox):
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_text(json.dumps({"skills": {"a": {"tap": "t", "extra": 1}},
                                 "someday": {"x": [1]}}), encoding="utf-8")
        assert lockfile.migrate() == ("recorded the lock file, which had no "
                                      "schema version, as schema v3")
        data = json.loads(p.read_text(encoding="utf-8"))
        assert data["version"] == 3
        assert data["skills"] == {"a": {"tap": "t", "extra": 1}}
        assert data["someday"] == {"x": [1]}
        assert lockfile.check() == (True, None, 3)
        assert lockfile.migrate() is None
        # The old bytes are history, like any other write.
        assert len(lockfile.history_list()) == 1

    def test_an_earlier_version_is_named_by_number(self, sandbox):
        paths.ensure_dirs()
        paths.lockfile_path().write_text('{"version": 2, "skills": {}}',
                                         encoding="utf-8")
        assert lockfile.older_line(lockfile.check(), dry=True) == (
            "would record the lock file, which was schema v2, as schema v3")
        assert lockfile.migrate() == ("recorded the lock file, which was "
                                      "schema v2, as schema v3")

    @pytest.mark.parametrize("raw", ['{"version": 4, "skills": {}}',
                                     "{not json"])
    def test_nothing_else_is_migrated(self, sandbox, raw):
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_text(raw, encoding="utf-8")
        assert lockfile.migrate() is None
        assert p.read_text(encoding="utf-8") == raw

    def test_a_missing_lock_is_not_written(self, sandbox):
        assert lockfile.migrate() is None
        assert not paths.lockfile_path().exists()

    def test_check_does_not_mutate_or_preserve_corrupt(self, sandbox):
        # check() only reports; it must not trigger the .corrupt sidecar that
        # read() writes as a side effect (that stays read()'s job on the
        # first real access).
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_text("{definitely not json", encoding="utf-8")
        lockfile.check()
        assert not p.with_name(p.name + ".corrupt").exists()


class TestWrite:
    def test_write_stamps_version_and_updated(self, sandbox):
        lockfile.write({"version": 99, "skills": {"a": {"version": "1.0"}}})
        data = json.loads(paths.lockfile_path().read_text(encoding="utf-8"))
        assert data["version"] == 3
        assert re.fullmatch(ISO, data["updated"])
        assert data["skills"] == {"a": {"version": "1.0"}}

    def test_first_write_no_snapshot_second_write_one(self, sandbox):
        lockfile.write({"skills": {"a": {}}})
        assert list(paths.lock_history_dir().glob("lock-*.json")) == []
        first_text = paths.lockfile_path().read_text(encoding="utf-8")
        lockfile.write({"skills": {"a": {}, "b": {}}})
        snaps = list(paths.lock_history_dir().glob("lock-*.json"))
        assert len(snaps) == 1
        assert snaps[0].read_text(encoding="utf-8") == first_text  # snapshot is the PREVIOUS lock
        assert re.fullmatch(r"lock-\d{8}T\d{6}Z\.json", snaps[0].name)

    def test_rapid_writes_each_get_a_snapshot(self, sandbox):
        lockfile.write({"skills": {"a": {}}})
        lockfile.write({"skills": {"b": {}}})
        lockfile.write({"skills": {"c": {}}})
        assert len(list(paths.lock_history_dir().glob("lock-*.json"))) == 2

    def test_history_stamp_is_the_archived_lock_s_own_updated_time(
            self, sandbox, monkeypatch):
        # Regression: the history filename used to be stamped with `now` — the
        # moment a lock became history, i.e. the NEXT write — rather than the
        # moment that lock was itself written. `replay list`'s ID (from the
        # filename) and WHEN (from the content) then named two different
        # instants, seconds apart, for what looked like one row.
        times = iter(["2026-01-01T00:00:00Z", "2026-01-01T00:00:04Z"])
        monkeypatch.setattr("boost_cli.core.util.now_iso", lambda: next(times))
        lockfile.write({"skills": {"a": {}}})            # updated = :00
        lockfile.write({"skills": {"a": {}, "b": {}}})    # archives it, "now" = :04
        snaps = list(paths.lock_history_dir().glob("lock-*.json"))
        assert [s.name for s in snaps] == ["lock-20260101T000000Z.json"]
        archived = json.loads(snaps[0].read_text(encoding="utf-8"))
        assert archived["updated"] == "2026-01-01T00:00:00Z"

    def test_history_stamp_falls_back_to_now_without_a_readable_updated(
            self, sandbox, monkeypatch):
        paths.ensure_dirs()
        paths.lockfile_path().write_text(
            json.dumps({"skills": {}}), encoding="utf-8")  # no "updated" key
        monkeypatch.setattr("boost_cli.core.util.now_iso",
                            lambda: "2026-05-05T05:05:05Z")
        lockfile.write({"skills": {"z": {}}})
        snaps = list(paths.lock_history_dir().glob("lock-*.json"))
        assert [s.name for s in snaps] == ["lock-20260505T050505Z.json"]


class TestPrune:
    def test_prune_55_keeps_50_newest(self, sandbox):
        names = _make_snaps(55)
        lockfile._prune_history()
        left = sorted(p.name for p in paths.lock_history_dir().glob("lock-*.json"))
        assert len(left) == 50
        assert left == names[5:]

    def test_prune_at_exactly_50_is_noop(self, sandbox):
        names = _make_snaps(50)
        lockfile._prune_history()
        left = sorted(p.name for p in paths.lock_history_dir().glob("lock-*.json"))
        assert left == names

    def test_write_prunes_history(self, sandbox):
        lockfile.write({"skills": {}})            # create the lock file
        names = _make_snaps(55)
        lockfile.write({"skills": {"x": {}}})     # snapshot (56 files) then prune
        left = sorted(p.name for p in paths.lock_history_dir().glob("lock-*.json"))
        assert len(left) == 50
        assert names[0] not in left
        assert names[5] not in left
        assert names[6] in left
        assert left[-1].startswith("lock-2")      # the fresh real snapshot survives


class TestSkillAccessors:
    def test_set_get_roundtrip(self, sandbox):
        lockfile.set_skill("a", {"version": "1.0", "tags": []})
        assert lockfile.get_skill("a") == {"version": "1.0", "tags": []}
        assert lockfile.installed() == {"a": {"version": "1.0", "tags": []}}

    def test_get_missing_none(self, sandbox):
        assert lockfile.get_skill("ghost") is None

    def test_remove_present_true(self, sandbox):
        lockfile.set_skill("a", {"version": "1.0"})
        assert lockfile.remove_skill("a") is True
        assert lockfile.get_skill("a") is None
        assert lockfile.installed() == {}

    def test_remove_absent_false(self, sandbox):
        assert lockfile.remove_skill("ghost") is False

    def test_installed_empty_by_default(self, sandbox):
        assert lockfile.installed() == {}


class TestApplyTagMods:
    """A pure function so `+x -x` and friends are testable without a lock
    file at all — see the CLI-level tests in test_cli_info.py::TestTag for
    the wiring through `boost tag`."""

    def test_add_new_tag(self):
        tags, changed = lockfile.apply_tag_mods([], ["+alpha"])
        assert tags == ["alpha"]
        assert changed is True

    def test_remove_present_tag(self):
        tags, changed = lockfile.apply_tag_mods(["alpha", "beta"], ["-alpha"])
        assert tags == ["beta"]
        assert changed is True

    def test_removing_an_absent_tag_is_a_noop(self):
        tags, changed = lockfile.apply_tag_mods(["beta"], ["-alpha"])
        assert tags == ["beta"]
        assert changed is False

    def test_adding_an_already_present_tag_is_a_noop(self):
        tags, changed = lockfile.apply_tag_mods(["alpha"], ["+alpha"])
        assert tags == ["alpha"]
        assert changed is False

    def test_add_then_remove_the_same_tag_nets_no_change(self):
        # The bug: a per-token flag saw both the add and the remove as
        # mutations, so this used to report changed=True for a no-op.
        tags, changed = lockfile.apply_tag_mods([], ["+x", "-x"])
        assert tags == []
        assert changed is False

    def test_remove_then_add_the_same_tag_is_a_real_change(self):
        tags, changed = lockfile.apply_tag_mods([], ["-x", "+x"])
        assert tags == ["x"]
        assert changed is True

    def test_no_mods_is_a_noop(self):
        tags, changed = lockfile.apply_tag_mods(["alpha"], [])
        assert tags == ["alpha"]
        assert changed is False

    def test_result_is_sorted(self):
        tags, _ = lockfile.apply_tag_mods([], ["+zeta", "+alpha"])
        assert tags == ["alpha", "zeta"]

    def test_hash_prefix_is_stripped(self):
        tags, _ = lockfile.apply_tag_mods([], ["+#alpha"])
        assert tags == ["alpha"]

    def test_bad_prefix_raises(self):
        with pytest.raises(BoostError) as ei:
            lockfile.apply_tag_mods([], ["alpha"])
        assert "cannot parse 'alpha'" in ei.value.message

    def test_empty_tag_raises(self):
        with pytest.raises(BoostError) as ei:
            lockfile.apply_tag_mods([], ["+"])
        assert "empty tag" in ei.value.message

    def test_whitespace_in_tag_raises(self):
        with pytest.raises(BoostError) as ei:
            lockfile.apply_tag_mods([], ["+with space"])
        assert "whitespace" in ei.value.message

    def test_a_bad_token_raises_before_committing_earlier_ones(self):
        # The caller only persists on a returned result, so a mid-list error
        # must not leave a caller believing the earlier tokens landed.
        with pytest.raises(BoostError):
            lockfile.apply_tag_mods([], ["+alpha", "oops"])


class TestHistory:
    def _seed_history(self):
        paths.ensure_dirs()
        d = paths.lock_history_dir()
        (d / "lock-20250101T000000Z.json").write_text(
            json.dumps({"updated": "u1", "skills": {"a": {}, "b": {}}}), encoding="utf-8")
        (d / "lock-20250102T000000Z.json").write_text(
            json.dumps({"skills": {"only": {}}}), encoding="utf-8")
        (d / "lock-19990101T000000Z.json").write_text("corrupt not json", encoding="utf-8")

    def test_history_list_shape_and_order(self, sandbox):
        self._seed_history()
        d = paths.lock_history_dir()
        assert lockfile.history_list() == [
            {"id": "20250101T000000Z",
             "path": str(d / "lock-20250101T000000Z.json"),
             "updated": "u1", "count": 2},
            {"id": "20250102T000000Z",
             "path": str(d / "lock-20250102T000000Z.json"),
             "updated": "?", "count": 1},
        ]

    def test_history_list_empty(self, sandbox):
        paths.ensure_dirs()
        assert lockfile.history_list() == []

    def test_history_read_hit(self, sandbox):
        self._seed_history()
        data = lockfile.history_read("20250101T000000Z")
        assert data == {"updated": "u1", "skills": {"a": {}, "b": {}}}

    def test_history_read_miss_raises(self, sandbox):
        paths.ensure_dirs()
        with pytest.raises(BoostError) as ei:
            lockfile.history_read("20990101T000000Z")
        assert ei.value.message == "no lock history entry 20990101T000000Z"
        assert ei.value.hint == "list entries with `boost replay`"

    def test_history_read_corrupt_entry_raises_boosterror_not_raw_jsonerror(self, sandbox):
        # The entry exists (unlike the miss case above) but fails to parse —
        # this used to escape as a raw JSONDecodeError, exit 70.
        self._seed_history()
        with pytest.raises(BoostError) as ei:
            lockfile.history_read("19990101T000000Z")
        assert "19990101T000000Z" in ei.value.message
        assert "unreadable" in ei.value.message

    def test_history_list_with_skipped_counts_unparseable_entries(self, sandbox):
        self._seed_history()  # one corrupt entry alongside two valid ones
        history, skipped = lockfile.history_list(with_skipped=True)
        assert len(history) == 2
        assert skipped == 1

    def test_history_list_default_return_is_unchanged_by_with_skipped(self, sandbox):
        self._seed_history()
        assert lockfile.history_list() == lockfile.history_list(with_skipped=False)

    @pytest.mark.parametrize("raw", [b"\xff\xfe", b"[]"])
    def test_an_unusable_snapshot_is_skipped_and_unreadable(self, sandbox, raw):
        paths.ensure_dirs()
        (paths.lock_history_dir() / "lock-20200101T000000Z.json").write_bytes(raw)
        assert lockfile.history_list(with_skipped=True) == ([], 1)
        with pytest.raises(BoostError) as ei:
            lockfile.history_read("20200101T000000Z")
        assert ei.value.message.startswith(
            "lock history entry 20200101T000000Z is unreadable: ")
        assert ei.value.hint == "list other entries with `boost replay`"

    @pytest.mark.parametrize("raw", [b"\xff\xfe", b"[]"])
    def test_writing_over_an_unusable_lock_refuses_cleanly(self, sandbox, raw):
        # Either shape once crashed write() while it parsed the outgoing lock
        # for its history stamp. It is now refused as a BoostError before any
        # snapshot, and the stamp still copes with the shape on its own.
        paths.ensure_dirs()
        p = paths.lockfile_path()
        p.write_bytes(raw)
        with pytest.raises(BoostError):
            lockfile.write({"skills": {}})
        assert p.read_bytes() == raw
        assert not paths.lock_history_dir().exists() or not list(
            paths.lock_history_dir().glob("lock-*.json"))
        assert re.fullmatch(r"\d{8}T\d{6}Z", lockfile._archive_stamp(p))

    @pytest.mark.parametrize("snap, why", [
        ({"skills": "x"}, "'skills' is a str, not an object"),
        ({"skills": {"a": "b"}}, "'skills' entry 'a' is a str, not an object"),
        ({"skills": {}, "rules": []}, "'rules' is a list, not an object"),
        ({"workflows": {"w": 1}},
         "'workflows' entry 'w' is a int, not an object"),
    ])
    def test_history_read_refuses_a_section_it_cannot_walk(
            self, sandbox, snap, why):
        # `replay rollback` called `.get` on each record and crashed at exit
        # 70; dropping the section instead would read as "no skills" and have
        # rollback uninstall everything installed now.
        paths.ensure_dirs()
        p = paths.lock_history_dir() / "lock-20200101T000000Z.json"
        p.write_text(json.dumps(snap), encoding="utf-8")
        with pytest.raises(BoostError) as ei:
            lockfile.history_read("20200101T000000Z")
        assert ei.value.message == (
            "lock history entry 20200101T000000Z is unreadable: %s: %s"
            % (p, why))
        assert ei.value.hint == "list other entries with `boost replay`"

    def test_history_list_skips_corrupt_without_stopping(self, sandbox):
        # a corrupt snapshot that sorts BEFORE a valid one must be skipped, not
        # halt the scan — pins the `continue` (a `break` would drop the later
        # valid entry). The seed in _seed_history can't catch this because its
        # corrupt file is newest, hence last.
        paths.ensure_dirs()
        d = paths.lock_history_dir()
        (d / "lock-20200101T000000Z.json").write_text("not json", encoding="utf-8")
        (d / "lock-20200102T000000Z.json").write_text(
            json.dumps({"updated": "v", "skills": {"x": {}}}), encoding="utf-8")
        assert [e["id"] for e in lockfile.history_list()] == ["20200102T000000Z"]


class TestRulesAndWorkflows:
    def test_rule_roundtrip_and_remove(self, sandbox):
        lockfile.set_rule("r", {"v": "1"})
        assert lockfile.get_rule("r") == {"v": "1"}
        assert lockfile.installed_rules() == {"r": {"v": "1"}}
        assert lockfile.remove_rule("r") is True       # present -> True
        assert lockfile.get_rule("r") is None
        assert lockfile.remove_rule("r") is False       # absent -> False

    def test_workflow_roundtrip_and_remove(self, sandbox):
        lockfile.set_workflow("w", {"v": "2"})
        assert lockfile.get_workflow("w") == {"v": "2"}
        assert lockfile.installed_workflows() == {"w": {"v": "2"}}
        assert lockfile.remove_workflow("w") is True    # present -> True
        assert lockfile.get_workflow("w") is None
        assert lockfile.remove_workflow("w") is False    # absent -> False


class TestKindAgnosticAccessors:
    """find_any / set_entry / all_installed — the accessors the command sweep
    migrates to, so a name resolves no matter which section it lives in."""

    def _seed(self):
        lockfile.set_skill("alpha", {"version": "1.0.0"})
        lockfile.set_rule("bravo", {"kind": "rule", "version": "2.0.0"})
        lockfile.set_workflow("charlie", {"kind": "workflow", "version": "3.0.0"})

    def test_find_any_resolves_each_kind(self, sandbox):
        self._seed()
        assert lockfile.find_any("alpha") == ("skill", {"version": "1.0.0"})
        kind, entry = lockfile.find_any("bravo")
        assert kind == "rule" and entry["version"] == "2.0.0"
        kind, entry = lockfile.find_any("charlie")
        assert kind == "workflow" and entry["version"] == "3.0.0"

    def test_find_any_misses_with_none(self, sandbox):
        self._seed()
        assert lockfile.find_any("delta") is None

    def test_find_any_prefers_a_skill_over_a_homonymous_rule(self, sandbox):
        # Same precedence store.uninstall established: skills shadow rules,
        # rules shadow workflows, so behavior cannot depend on dict order.
        lockfile.set_rule("twin", {"kind": "rule"})
        lockfile.set_skill("twin", {"version": "9"})
        kind, entry = lockfile.find_any("twin")
        assert kind == "skill" and entry == {"version": "9"}

    def test_set_entry_dispatches_by_kind(self, sandbox):
        lockfile.set_entry("rule", "echo", {"kind": "rule", "pinned": True})
        assert lockfile.get_rule("echo")["pinned"] is True
        lockfile.set_entry("workflow", "foxtrot", {"kind": "workflow"})
        assert lockfile.get_workflow("foxtrot") is not None
        lockfile.set_entry("skill", "golf", {"version": "1"})
        assert lockfile.get_skill("golf") == {"version": "1"}

    def test_set_entry_rejects_an_unknown_kind(self, sandbox):
        with pytest.raises(ValueError, match="unknown lock kind"):
            lockfile.set_entry("plugin", "hotel", {})

    def test_all_installed_returns_every_section(self, sandbox):
        self._seed()
        allofit = lockfile.all_installed()
        assert set(allofit) == {"skill", "rule", "workflow"}
        assert list(allofit["skill"]) == ["alpha"]
        assert list(allofit["rule"]) == ["bravo"]
        assert list(allofit["workflow"]) == ["charlie"]

    def test_history_count_includes_rules_and_workflows(self, sandbox):
        # One skill, one rule, one workflow, then one more write to snapshot
        # that state: the snapshot's count must say 3, not 1 — `boost replay`
        # reads it, and under-reporting made rule history invisible.
        self._seed()
        lockfile.set_skill("delta", {"version": "1"})
        hist = lockfile.history_list()
        assert hist, "the fourth write must have snapshotted the third state"
        assert hist[-1]["count"] == 3


class TestPortable:
    """lockfile.portable() — strip machine-specific paths before a lock
    snapshot leaves this machine (``boost onboard`` commits one into a repo).
    """

    def test_home_rooted_rule_path_is_tildified(self, sandbox):
        home_path = str(paths.home() / ".claude" / "CLAUDE.md")
        lock = {"version": 3, "skills": {}, "workflows": {}, "rules": {
            "house-style": {"kind": "rule", "materializations": [
                {"agent": "claude-code", "path": home_path, "sha256": "abc"}]}}}
        projected = lockfile.portable(lock)
        path = projected["rules"]["house-style"]["materializations"][0]["path"]
        assert path == "~/.claude/CLAUDE.md"
        assert "$HOME" not in path

    def test_workflow_materializations_are_also_projected(self, sandbox):
        home_path = str(paths.home() / ".gemini" / "commands" / "ship.toml")
        lock = {"version": 3, "skills": {}, "rules": {}, "workflows": {
            "ship-it": {"kind": "workflow", "materializations": [
                {"agent": "gemini", "slot": "commands", "path": home_path}]}}}
        projected = lockfile.portable(lock)
        path = projected["workflows"]["ship-it"]["materializations"][0]["path"]
        assert path == "~/.gemini/commands/ship.toml"

    def test_path_outside_home_is_left_alone(self, sandbox):
        # A project-scope base can sit anywhere; tilde() only contracts a real
        # $HOME boundary, so an unrelated absolute path passes through as-is.
        lock = {"version": 3, "skills": {}, "workflows": {}, "rules": {
            "r": {"kind": "rule", "materializations": [
                {"agent": "cursor", "path": "/srv/repo/.cursor/rules/r.mdc"}]}}}
        projected = lockfile.portable(lock)
        path = projected["rules"]["r"]["materializations"][0]["path"]
        assert path == "/srv/repo/.cursor/rules/r.mdc"

    def test_entry_without_materializations_passes_through_untouched(self, sandbox):
        lock = {"version": 3, "workflows": {}, "rules": {},
                "skills": {"brainstorming": {"version": "1.0.0", "agents": ["claude-code"]}}}
        projected = lockfile.portable(lock)
        assert projected["skills"]["brainstorming"] == {
            "version": "1.0.0", "agents": ["claude-code"]}

    def test_materialization_missing_path_key_is_tolerated(self, sandbox):
        lock = {"version": 3, "skills": {}, "workflows": {}, "rules": {
            "r": {"kind": "rule", "materializations": [{"agent": "cursor"}]}}}
        projected = lockfile.portable(lock)
        assert projected["rules"]["r"]["materializations"][0] == {"agent": "cursor"}

    def test_does_not_mutate_the_input(self, sandbox):
        home_path = str(paths.home() / ".claude" / "CLAUDE.md")
        lock = {"version": 3, "skills": {}, "workflows": {}, "rules": {
            "r": {"kind": "rule", "materializations": [
                {"agent": "claude-code", "path": home_path}]}}}
        lockfile.portable(lock)
        assert lock["rules"]["r"]["materializations"][0]["path"] == home_path

    def test_multiple_entries_and_sections_all_projected(self, sandbox):
        home = paths.home()
        lock = {"version": 3,
                "skills": {},
                "rules": {
                    "a": {"kind": "rule", "materializations": [
                        {"agent": "cursor", "path": str(home / ".cursor" / "rules" / "a.mdc")}]},
                    "b": {"kind": "rule", "materializations": [
                        {"agent": "claude-code", "path": str(home / ".claude" / "CLAUDE.md")}]},
                },
                "workflows": {
                    "c": {"kind": "workflow", "materializations": [
                        {"agent": "gemini", "path": str(home / ".gemini" / "commands" / "c.toml")}]},
                }}
        projected = lockfile.portable(lock)
        assert projected["rules"]["a"]["materializations"][0]["path"] == "~/.cursor/rules/a.mdc"
        assert projected["rules"]["b"]["materializations"][0]["path"] == "~/.claude/CLAUDE.md"
        assert projected["workflows"]["c"]["materializations"][0]["path"] == "~/.gemini/commands/c.toml"

class TestAgentNames:
    """agent_names() — one sorted agent list for a skill's flat ``agents``
    and a rule/workflow's per-agent ``materializations``, so `info`/`stats`
    stop rendering one order for a skill and a different one for a rule."""

    def test_skill_reads_the_flat_agents_list(self):
        entry = {"agents": ["windsurf", "claude-code", "cursor"]}
        assert lockfile.agent_names("skill", entry) == \
            ["claude-code", "cursor", "windsurf"]

    def test_rule_reads_agent_names_out_of_materializations(self):
        entry = {"materializations": [
            {"agent": "cursor", "mode": "file"},
            {"agent": "claude-code", "mode": "claude"}]}
        assert lockfile.agent_names("rule", entry) == ["claude-code", "cursor"]

    def test_workflow_dedupes_repeated_agent_names(self):
        # A workflow can materialize more than one file for the same agent
        # (e.g. a TOML command plus an agents/ doc) — the agent is still
        # counted once.
        entry = {"materializations": [
            {"agent": "gemini"}, {"agent": "gemini"}, {"agent": "cursor"}]}
        assert lockfile.agent_names("workflow", entry) == ["cursor", "gemini"]

    def test_missing_agent_key_in_a_materialization_is_a_placeholder(self):
        entry = {"materializations": [{"mode": "file"}]}
        assert lockfile.agent_names("rule", entry) == ["?"]

    def test_none_entry_is_an_empty_list_for_either_kind(self):
        assert lockfile.agent_names("skill", None) == []
        assert lockfile.agent_names("rule", None) == []

    def test_empty_agents_or_materializations_is_an_empty_list(self):
        assert lockfile.agent_names("skill", {"agents": []}) == []
        assert lockfile.agent_names("rule", {"materializations": []}) == []
        assert lockfile.agent_names("skill", {}) == []
        assert lockfile.agent_names("rule", {}) == []


_POSIX_MODES = [
    pytest.mark.skipif(sys.platform == "win32",
                       reason="chmod can't make a directory unwritable on Windows"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                       reason="root ignores mode bits"),
]


class TestHistoryIsARecordNotTheWork:
    """A refused history snapshot failed the lock write after an install had
    already copied, linked or written its files, so nothing recorded them."""

    pytestmark = _POSIX_MODES

    @pytest.fixture(autouse=True)
    def _fresh_warning(self, monkeypatch):
        # raising=False: the flag is new, so the old code fails on behaviour.
        monkeypatch.setattr(lockfile, "_WARNED_UNSAVED", False, raising=False)

    @staticmethod
    def _flat(text):
        return " ".join(text.split())

    def test_a_history_dir_it_cannot_create_still_writes_the_lock(
            self, sandbox, capsys):
        lockfile.set_skill("a", {"version": "1"})
        shutil.rmtree(paths.lock_history_dir(), ignore_errors=True)
        state = paths.state_dir()
        state.mkdir(parents=True, exist_ok=True)
        state.chmod(0o500)
        try:
            lockfile.set_skill("b", {"version": "1"})
            lockfile.set_skill("c", {"version": "1"})
        finally:
            state.chmod(0o700)
        assert sorted(lockfile.read()["skills"]) == ["a", "b", "c"]
        err = self._flat(capsys.readouterr().err)
        assert err.count("could not keep a history snapshot") == 1
        assert "make ~/.boost/state writable" in err
        assert not paths.lock_history_dir().exists()

    def test_a_read_only_history_dir_names_itself(self, sandbox, capsys):
        lockfile.set_skill("a", {"version": "1"})
        hist = paths.lock_history_dir()
        hist.mkdir(parents=True, exist_ok=True)
        kept = sorted(hist.iterdir())
        hist.chmod(0o500)
        try:
            lockfile.set_skill("b", {"version": "1"})
        finally:
            hist.chmod(0o700)
        assert sorted(lockfile.read()["skills"]) == ["a", "b"]
        assert sorted(hist.iterdir()) == kept
        err = self._flat(capsys.readouterr().err)
        assert "make ~/.boost/state/lock-history writable" in err

    def test_a_writable_history_takes_the_snapshot_silently(self, sandbox,
                                                            capsys):
        lockfile.set_skill("a", {"version": "1"})
        lockfile.set_skill("b", {"version": "1"})
        snaps = list(paths.lock_history_dir().glob("lock-*.json"))
        assert len(snaps) == 1
        assert "a" in json.loads(snaps[0].read_text(encoding="utf-8"))["skills"]
        assert capsys.readouterr().err == ""

    def test_the_lock_needs_only_its_own_dir(self, sandbox):
        # The first write on a fresh HOME: no ~/.boost at all, and the lock
        # still lands in the store.
        lockfile.set_skill("a", {"version": "1"})
        assert paths.lockfile_path().is_file()


class TestRecordHistory:
    def test_keeps_the_live_lock_under_its_own_updated(self, sandbox):
        lockfile.set_skill("rh-a", {"version": "1.0.0"})
        stamp = lockfile.read()["updated"]
        assert lockfile.history_list() == []
        assert lockfile.record_history() is True
        [h] = lockfile.history_list()
        assert h["updated"] == stamp and h["count"] == 1
        assert list(lockfile.history_read(h["id"])["skills"]) == ["rh-a"]

    def test_an_explicit_path(self, sandbox, tmp_path):
        p = tmp_path / "rh-lock.json"
        p.write_text('{"version": 3, "skills": {"rh-b": {}}, '
                     '"updated": "2026-01-02T03:04:05Z"}', encoding="utf-8")
        assert lockfile.record_history(p) is True
        assert [h["id"] for h in lockfile.history_list()] == [
            "20260102T030405Z"]

    def test_an_older_schema_lock_is_recorded(self, sandbox, tmp_path):
        # The lock a restore replaces may predate schema v3; it is still a
        # state `replay` can read, so it is kept.
        p = tmp_path / "rh-v2.json"
        p.write_text('{"version": 2, "skills": {"rh-c": {}}, '
                     '"updated": "2026-01-02T03:04:06Z"}', encoding="utf-8")
        assert lockfile.record_history(p) is True
        assert [h["id"] for h in lockfile.history_list()] == [
            "20260102T030406Z"]

    def test_a_missing_or_corrupt_lock_is_not_recorded(self, sandbox,
                                                       tmp_path):
        assert lockfile.record_history() is False
        p = tmp_path / "rh-bad.json"
        p.write_text("not json", encoding="utf-8")
        assert lockfile.record_history(p) is False
        assert not list(paths.lock_history_dir().glob("lock-*.json"))


_ROW = {"version": "1.0.0", "commit": "c1", "sha256": "s1"}


class TestRowDifferences:
    BASE = _ROW

    def test_identical_rows_and_absent_flags_match(self):
        assert lockfile.row_differences(self.BASE, dict(self.BASE)) == {}
        assert lockfile.row_differences(
            {**self.BASE, "pinned": False, "only_agents": [],
             "commit_pin": None}, self.BASE) == {}
        assert lockfile.row_differences(
            {**self.BASE, "only_agents": ["b", "a"]},
            {**self.BASE, "only_agents": ["a", "b"]}) == {}

    def test_every_field_is_compared(self):
        cur = {"version": "2.0.0", "commit": "c2", "sha256": "s2",
               "pinned": True, "commit_pin": "c2",
               "only_agents": ["cursor"]}
        assert lockfile.row_differences(self.BASE, cur) == {
            "version": ("1.0.0", "2.0.0"), "commit": ("c1", "c2"),
            "sha256": ("s1", "s2"), "pinned": (False, True),
            "commit_pin": (None, "c2"), "only_agents": (None, ["cursor"])}

    def test_a_digest_one_side_lacks_is_no_evidence(self):
        assert lockfile.row_differences(
            {"version": "1.0.0"}, self.BASE) == {}
        assert lockfile.row_differences(
            self.BASE, {"version": "1.0.0", "commit": "c1"}) == {}

    def test_version_compares_as_text(self):
        assert lockfile.row_differences({"version": 1}, {"version": "1"}) == {}
        assert lockfile.row_differences({}, {"version": "1"}) == {
            "version": ("None", "1")}

    def test_an_empty_commit_pin_is_no_pin(self):
        assert lockfile.row_differences(
            {**_ROW, "commit_pin": ""}, _ROW) == {}

    def test_a_commit_moved_under_identical_bytes_is_no_difference(self):
        # `commit` is the tap's HEAD at install, so a reinstall after an
        # unrelated upstream commit records a new one over the same bytes:
        # rollback called that "still differing" and exited 1 on every run.
        assert lockfile.row_differences(_ROW, {**_ROW, "commit": "c2"}) == {}

    def test_a_commit_move_with_new_bytes_still_differs(self):
        assert lockfile.row_differences(
            _ROW, {**_ROW, "commit": "c2", "sha256": "s2"}) == {
            "commit": ("c1", "c2"), "sha256": ("s1", "s2")}

    def test_without_a_digest_on_both_sides_the_commit_decides(self):
        moved = {"version": "1.0.0", "commit": "c2", "sha256": "s1"}
        assert lockfile.row_differences(
            {"version": "1.0.0", "commit": "c1"}, moved) == {
            "commit": ("c1", "c2")}
        assert lockfile.row_differences(
            _ROW, {"version": "1.0.0", "commit": "c2"}) == {
            "commit": ("c1", "c2")}

    @pytest.mark.parametrize("side", ["recorded", "current"])
    def test_a_commit_pin_keeps_the_commit_a_difference(self, side):
        # A commit pin is a hold on the commit itself: `boost verify` flags a
        # row that moved off it, whatever its bytes.
        pinned = {**_ROW, "commit_pin": "c1"}
        moved = {**_ROW, "commit": "c2"}
        if side == "recorded":
            d = lockfile.row_differences(pinned, moved)
        else:
            d = lockfile.row_differences(moved, pinned)
        assert d["commit"] in (("c1", "c2"), ("c2", "c1"))


class TestSameContent:
    def test_equal_digests_are_the_same_content(self):
        assert lockfile.same_content({"sha256": "s1"}, {"sha256": "s1"}) is True

    def test_different_digests_are_not(self):
        assert lockfile.same_content({"sha256": "s1"}, {"sha256": "s2"}) is False

    @pytest.mark.parametrize("a, b", [
        ({}, {"sha256": "s1"}), ({"sha256": "s1"}, {}),
        ({"sha256": ""}, {"sha256": ""}), ({}, {})])
    def test_a_side_without_one_is_no_evidence(self, a, b):
        # Two absences are never a match.
        assert lockfile.same_content(a, b) is None
