# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.usage: which boost skills Claude Code has not used lately.

Claude Code keeps per-skill use under ``skillUsage`` in its global config,
an undocumented key, so every shape the reader does not expect must come
back as "no usage data" — never an error, and never a half-read mapping that
turns a used skill into "never used". The selection's edges are pinned to
the millisecond, because a report that is off by one boundary reads exactly
as plausibly as one that is right.
"""
from __future__ import annotations

import json
import os

import pytest

from boost_cli.core import foreign, paths, usage, util

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"),
                                reason="no named pipes on this platform")

DAY = 86_400_000
#: 2026-12-06T00:00:00Z, a whole second, so ISO stamps land on it exactly.
NOW = 1_796_515_200_000


@pytest.fixture(autouse=True)
def _hermetic(sandbox):
    """Every test under a fake HOME: a mutant that drops an explicit path
    falls back to :func:`usage.config_path`, which must never be the real
    ``~/.claude.json``."""


def _iso(ms: int) -> str:
    return util.iso_from_epoch(ms / 1000)


def _rec(count=1, last=NOW):
    return {"usageCount": count, "lastUsedAt": last}


class TestConstants:
    def test_values(self):
        assert usage.DAY_MS == 86_400_000
        assert usage.DEFAULT_DAYS == 30
        assert usage.MIN_MS == 1_000_000_000_000
        assert usage.MAX_MS == 253_402_300_799_999
        assert usage.KEY == "skillUsage"

    def test_the_bounds_render(self):
        assert _iso(usage.MAX_MS) == "9999-12-31T23:59:59Z"
        assert _iso(usage.MIN_MS) == "2001-09-09T01:46:40Z"
        assert _iso(NOW) == "2026-12-06T00:00:00Z"


class TestConfigPath:
    def test_the_default_home_keeps_it_beside_the_dir(self, sandbox):
        assert usage.config_path() == paths.home() / ".claude.json"

    def test_a_relocated_home_keeps_it_inside(self, sandbox, monkeypatch,
                                              tmp_path):
        monkeypatch.setattr(foreign, "claude_home", lambda: tmp_path / "cc")
        assert usage.config_path() == tmp_path / "cc" / ".claude.json"

    def test_the_shells_profile_is_not_read(self, sandbox, monkeypatch,
                                            tmp_path):
        # The profile that launched this shell is not the one reading
        # boost's links in ~/.claude/skills.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
        assert usage.config_path() == paths.home() / ".claude.json"


class TestParse:
    def test_a_valid_mapping(self):
        raw = {"alpha": _rec(3, NOW), "beta": _rec(1, usage.MIN_MS)}
        assert usage.parse(raw) == {"alpha": (3, NOW),
                                    "beta": (1, usage.MIN_MS)}

    def test_an_empty_mapping_is_data(self):
        assert usage.parse({}) == {}

    def test_plugin_keys_are_dropped(self):
        raw = {"alpha": _rec(), "plug:alpha": _rec(9, NOW - 5)}
        assert usage.parse(raw) == {"alpha": (1, NOW)}

    def test_extra_fields_are_ignored(self):
        raw = {"alpha": {**_rec(2, NOW), "firstUsedAt": 5, "x": "y"}}
        assert usage.parse(raw) == {"alpha": (2, NOW)}

    @pytest.mark.parametrize("raw", [None, [], "x", 3, [["a", 1]]])
    def test_anything_but_an_object_is_no_data(self, raw):
        assert usage.parse(raw) is None

    @pytest.mark.parametrize("rec", [None, [], "x", 3])
    def test_an_entry_that_is_not_an_object_is_no_data(self, rec):
        assert usage.parse({"alpha": _rec(), "beta": rec}) is None

    @pytest.mark.parametrize("count", [0, -1, True, False, 1.0, "3", None])
    def test_a_count_that_is_not_a_whole_number_from_one(self, count):
        assert usage.parse({"alpha": _rec(count, NOW)}) is None

    @pytest.mark.parametrize("last", [
        usage.MIN_MS - 1, usage.MAX_MS + 1, 1_796_515_200, -1, 0, True,
        float(NOW), str(NOW), None])
    def test_a_last_use_that_is_not_epoch_milliseconds(self, last):
        # 1_796_515_200 is NOW in seconds: read as milliseconds it is 1970,
        # and would call every skill unused since then.
        assert usage.parse({"alpha": _rec(1, last)}) is None

    def test_the_bounds_are_inclusive(self):
        raw = {"lo": _rec(1, usage.MIN_MS), "hi": _rec(1, usage.MAX_MS)}
        assert usage.parse(raw) == {"lo": (1, usage.MIN_MS),
                                    "hi": (1, usage.MAX_MS)}

    def test_a_missing_field_is_no_data(self):
        assert usage.parse({"alpha": {"usageCount": 1}}) is None
        assert usage.parse({"alpha": {"lastUsedAt": NOW}}) is None

    def test_one_bad_entry_spoils_the_lot(self):
        # Skipping it would report a skill that was used as never used.
        assert usage.parse({"alpha": _rec(), "plug:x": _rec(0)}) is None


class TestRead:
    def _write(self, tmp_path, data) -> object:
        p = tmp_path / ".claude.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        return p

    def test_only_skill_usage_comes_back(self, tmp_path):
        p = self._write(tmp_path, {"oauthAccount": {"emailAddress": "a@b"},
                                   "skillUsage": {"alpha": _rec(4, NOW)}})
        assert usage.read(p) == {"alpha": (4, NOW)}

    def test_the_default_path(self, sandbox):
        (sandbox / ".claude.json").write_text(
            json.dumps({"skillUsage": {"beta": _rec(2, NOW)}}),
            encoding="utf-8")
        assert usage.read() == {"beta": (2, NOW)}

    def test_a_missing_key_is_no_data(self, tmp_path):
        assert usage.read(self._write(tmp_path, {"numStartups": 3})) is None

    def test_a_malformed_value_is_no_data(self, tmp_path):
        p = self._write(tmp_path, {"skillUsage": {"alpha": _rec(0)}})
        assert usage.read(p) is None

    def test_a_missing_file_is_no_data(self, tmp_path):
        assert usage.read(tmp_path / "nope.json") is None

    @pytest.mark.parametrize("text", ["", "{", "[1, 2]", "null", "3",
                                      '"skillUsage"'])
    def test_not_a_json_object_is_no_data(self, tmp_path, text):
        p = tmp_path / ".claude.json"
        p.write_text(text, encoding="utf-8")
        assert usage.read(p) is None

    def test_undecodable_bytes_are_no_data(self, tmp_path):
        p = tmp_path / ".claude.json"
        p.write_bytes(b'{"skillUsage": "\xff\xfe\xfa"}')
        assert usage.read(p) is None

    def test_nesting_past_the_recursion_limit_is_no_data(self, tmp_path):
        p = tmp_path / ".claude.json"
        p.write_text("[" * 200_000, encoding="utf-8")
        assert usage.read(p) is None

    def test_a_directory_is_no_data(self, tmp_path):
        (tmp_path / ".claude.json").mkdir()
        assert usage.read(tmp_path / ".claude.json") is None

    @needs_fifo
    def test_a_fifo_is_not_waited_on(self, tmp_path):
        p = tmp_path / ".claude.json"
        os.mkfifo(p)
        assert usage.read(p) is None

    @pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="no /dev/zero")
    def test_a_device_is_not_read(self, tmp_path):
        p = tmp_path / ".claude.json"
        p.symlink_to("/dev/zero")
        assert usage.read(p) is None


def _store_skill(name: str, text: str = "---\nname: %s\ndescription: dd\n---\n"):
    d = paths.store_dir() / name
    d.mkdir(parents=True)
    if text:
        (d / "SKILL.md").write_text(
            text % name if "%s" in text else text, encoding="utf-8")
    return d


class TestLinked:
    @pytest.fixture
    def where(self, sandbox):
        d = sandbox / ".claude" / "skills"
        d.mkdir(parents=True)
        return d

    def test_boosts_links_with_a_skill_md(self, where):
        (where / "beta").symlink_to(_store_skill("beta"))
        (where / "alpha").symlink_to(_store_skill("alpha"))
        skills = {"beta": {"installed_at": "2026-01-02T03:04:05Z"},
                  "alpha": {"installed_at": "2026-02-03T04:05:06Z"}}
        assert usage.linked(skills, where) == [
            usage.Linked("alpha", "2026-02-03T04:05:06Z", 5 + 2),
            usage.Linked("beta", "2026-01-02T03:04:05Z", 4 + 2)]

    def test_what_is_not_boosts_link_is_left_out(self, where, tmp_path):
        own = where / "own"
        own.mkdir()
        (own / "SKILL.md").write_text("---\nname: own\n---\n", encoding="utf-8")
        elsewhere = tmp_path / "checkout" / "theirs"
        elsewhere.mkdir(parents=True)
        (elsewhere / "SKILL.md").write_text("---\nname: t\n---\n",
                                            encoding="utf-8")
        (where / "theirs").symlink_to(elsewhere)
        _store_skill("unlinked")
        skills = {n: {"installed_at": "2026-01-01T00:00:00Z"}
                  for n in ("own", "theirs", "unlinked")}
        assert usage.linked(skills, where) == []

    def test_a_link_with_no_skill_md_is_left_out(self, where):
        (where / "bare").symlink_to(_store_skill("bare", text=""))
        (where / "gone").symlink_to(paths.store_dir() / "gone")
        skills = {"bare": {}, "gone": {}}
        assert usage.linked(skills, where) == []

    def test_measured_costs_are_used_as_given(self, where):
        # alpha, missing from the costs, sorts first: one skipped name must
        # not end the walk.
        (where / "alpha").symlink_to(_store_skill("alpha"))
        (where / "beta").symlink_to(_store_skill("beta"))
        got = usage.linked({"alpha": {}, "beta": {}}, where, costs={"beta": 99})
        assert got == [usage.Linked("beta", None, 99)]

    def test_a_skipped_entry_does_not_end_the_walk(self, where):
        own = where / "aaa"
        own.mkdir()
        (own / "SKILL.md").write_text("---\nname: aaa\n---\n", encoding="utf-8")
        (where / "zeta").symlink_to(_store_skill("zeta"))
        got = usage.linked({"aaa": {}, "zeta": {}}, where)
        assert got == [usage.Linked("zeta", None, 4 + 2)]

    @pytest.mark.parametrize("entry", [None, [], {"installed_at": 5}])
    def test_an_unusable_stamp_is_none(self, where, entry):
        (where / "alpha").symlink_to(_store_skill("alpha"))
        assert usage.linked({"alpha": entry}, where) == [
            usage.Linked("alpha", None, 7)]

    def test_no_dir_links_nothing(self, sandbox):
        assert usage.linked({"alpha": {}}, None) == []


class TestDeclaredName:
    @pytest.mark.parametrize("value", ["Fancy Name", '"  Fancy Name  "'])
    def test_the_frontmatter_name(self, tmp_path, value):
        d = tmp_path / "dir-name"
        d.mkdir()
        (d / "SKILL.md").write_text("---\nname: %s\n---\n" % value,
                                    encoding="utf-8")
        assert usage.declared_name(d) == "Fancy Name"

    @pytest.mark.parametrize("text", [
        "no fence\n", "---\nname: open\n", "---\nname: [a, b]\n---\n",
        "---\ndescription: x\n---\n"])
    def test_none_to_be_had(self, tmp_path, text):
        d = tmp_path / "dir-name"
        d.mkdir()
        (d / "SKILL.md").write_text(text, encoding="utf-8")
        assert usage.declared_name(d) == ""

    def test_an_unreadable_file(self, tmp_path):
        assert usage.declared_name(tmp_path / "absent") == ""


class TestWindow:
    def test_cutoff(self):
        assert usage.cutoff(30, NOW) == NOW - 30 * DAY
        assert usage.cutoff(1, NOW) == NOW - DAY

    def test_is_new_at_the_edge(self):
        cut = usage.cutoff(30, NOW)
        assert usage.is_new(usage.Linked("a", _iso(cut), 1), cut) is False
        assert usage.is_new(usage.Linked("a", _iso(cut + 1000), 1), cut) is True
        assert usage.is_new(usage.Linked("a", _iso(cut - 1000), 1), cut) is False

    @pytest.mark.parametrize("stamp", [None, "", "yesterday", "2026-12-05"])
    def test_an_unreadable_stamp_is_judged(self, stamp):
        assert usage.is_new(usage.Linked("a", stamp, 1), NOW) is False

    def test_age_days(self):
        assert usage.age_days(_iso(NOW - 3 * DAY), NOW) == 3
        assert usage.age_days(_iso(NOW - 3 * DAY + 1000), NOW) == 2
        assert usage.age_days(_iso(NOW), NOW) == 0
        assert usage.age_days(None, NOW) is None
        assert usage.age_days("garbage", NOW) is None

    def test_now_ms_is_milliseconds(self, monkeypatch):
        monkeypatch.setattr(usage.time, "time", lambda: 1_796_515_200.5)
        assert usage.now_ms() == 1_796_515_200_500


OLD = _iso(NOW - 60 * DAY)


def _never(name):
    raise AssertionError("read the frontmatter of %s" % name)


class TestReport:
    cut = NOW - 30 * DAY

    def test_never_used_is_listed(self):
        rep = usage.report({}, [usage.Linked("a", OLD, 10)], self.cut,
                           lambda n: "")
        assert rep == usage.Report([usage.Row("a", OLD, None, 0, 10)], 0)
        assert rep.chars == 10

    def test_used_before_the_window_is_listed(self):
        # An old use by directory name asks the frontmatter name too.
        asked = []
        rep = usage.report({"a": (4, self.cut - 1)},
                           [usage.Linked("a", OLD, 10)], self.cut,
                           lambda n: asked.append(n) or "")
        assert rep.rows == [usage.Row("a", OLD, self.cut - 1, 4, 10)]
        assert asked == ["a"]

    def test_used_at_the_edge_or_later_is_not(self):
        for last in (self.cut, self.cut + 1, NOW, NOW + DAY):
            rep = usage.report({"a": (1, last)}, [usage.Linked("a", OLD, 10)],
                               self.cut, _never)
            assert rep == usage.Report([], 0), last

    def test_too_new_is_counted_and_never_looked_up(self):
        fresh = usage.Linked("b", _iso(self.cut + 1000), 50)
        rep = usage.report({}, [fresh, usage.Linked("a", OLD, 10)], self.cut,
                           lambda n: "" if n == "a" else _never(n))
        assert rep == usage.Report([usage.Row("a", OLD, None, 0, 10)], 1)
        assert rep.chars == 10

    def test_each_too_new_skill_counts(self):
        fresh = [usage.Linked(n, _iso(self.cut + 1000), 5) for n in "xyz"]
        rep = usage.report({}, fresh, self.cut, _never)
        assert rep == usage.Report([], 3)

    def test_a_recent_use_by_directory_name_reads_no_frontmatter(self):
        rep = usage.report({"a": (1, NOW)}, [usage.Linked("a", OLD, 10)],
                           self.cut, _never)
        assert rep.rows == []

    def test_the_frontmatter_name_answers_too(self):
        rep = usage.report({"Fancy": (2, NOW)}, [usage.Linked("a", OLD, 10)],
                           self.cut, lambda n: "Fancy")
        assert rep.rows == []

    def test_both_names_merge_and_the_newest_use_wins(self):
        found = {"a": (2, self.cut - 5), "Fancy": (3, self.cut - 9)}
        rep = usage.report(found, [usage.Linked("a", OLD, 10)], self.cut,
                           lambda n: "Fancy")
        assert rep.rows == [usage.Row("a", OLD, self.cut - 5, 5, 10)]
        found = {"a": (2, self.cut - 9), "Fancy": (3, self.cut - 5)}
        rep = usage.report(found, [usage.Linked("a", OLD, 10)], self.cut,
                           lambda n: "Fancy")
        assert rep.rows == [usage.Row("a", OLD, self.cut - 5, 5, 10)]

    def test_one_name_twice_counts_once(self):
        rep = usage.report({"a": (2, self.cut - 5)},
                           [usage.Linked("a", OLD, 10)], self.cut,
                           lambda n: "a")
        assert rep.rows == [usage.Row("a", OLD, self.cut - 5, 2, 10)]

    def test_no_frontmatter_name_never_matches_an_empty_key(self):
        rep = usage.report({"": (1, NOW)}, [usage.Linked("a", OLD, 10)],
                           self.cut, lambda n: "")
        assert rep.rows == [usage.Row("a", OLD, None, 0, 10)]

    def test_a_plugin_key_never_matches(self):
        rep = usage.report({"plug:a": (1, NOW)}, [usage.Linked("a", OLD, 10)],
                           self.cut, lambda n: "")
        assert rep.rows == [usage.Row("a", OLD, None, 0, 10)]

    def test_costliest_first_then_by_name(self):
        skills = [usage.Linked("c", OLD, 5), usage.Linked("b", OLD, 30),
                  usage.Linked("a", OLD, 5), usage.Linked("d", None, 7)]
        rep = usage.report({}, skills, self.cut, lambda n: "")
        assert [r.name for r in rep.rows] == ["b", "d", "a", "c"]
        assert rep.chars == 47
        assert rep.rows[1] == usage.Row("d", None, None, 0, 7)


def _report(*chars, too_new=0):
    return usage.Report([usage.Row("s%d" % i, OLD, None, 0, c)
                         for i, c in enumerate(chars)], too_new)


class TestLines:
    def test_summary(self):
        assert usage.summary_line(_report(1000, 234), 30) == (
            "2 skills linked into Claude Code have no recorded use in 30 days: "
            "1,234 chars of its always-loaded skill listing")
        assert usage.summary_line(_report(7), 1) == (
            "1 skill linked into Claude Code has no recorded use in 1 day: "
            "7 chars of its always-loaded skill listing")

    def test_too_new(self):
        assert usage.too_new_line(1, 30) == (
            "1 skill installed in the last 30 days left out: too new to judge")
        assert usage.too_new_line(2, 1) == (
            "2 skills installed in the last 1 day left out: too new to judge")

    def test_doctor(self):
        assert usage.doctor_line(_report(1000, 234, 5), 30) == (
            "3 skills linked into Claude Code have no recorded use in 30 days "
            "(1,239 chars of listing) · `boost decay --unused`")
        assert usage.doctor_line(_report(5), 30) == (
            "1 skill linked into Claude Code has no recorded use in 30 days "
            "(5 chars of listing) · `boost decay --unused`")

    def test_no_data(self):
        assert usage.no_data_line("~/.claude.json") == (
            "no skill usage data: ~/.claude.json has no readable "
            "`skillUsage`, so no skill can be called unused")

    def test_none_unused(self):
        assert usage.none_line(30) == (
            "no boost skill linked into Claude Code has gone 30 days unused")
        assert usage.none_line(1) == (
            "no boost skill linked into Claude Code has gone 1 day unused")

    def test_hint(self):
        assert usage.HINT == (
            "`boost uninstall NAME` removes one; `disable-model-invocation: "
            "true` in its SKILL.md keeps it and leaves its description out of "
            "the listing")


class TestCells:
    def test_age(self):
        assert usage.age_cell(_iso(NOW - 45 * DAY), NOW) == "45d ago"
        assert usage.age_cell(None, NOW) == "?"

    def test_last_use(self, monkeypatch):
        seen = []
        monkeypatch.setattr(usage.util, "rel_time",
                            lambda iso: seen.append(iso) or "5w ago")
        assert usage.last_cell(None) == "never"
        assert seen == []
        assert usage.last_cell(NOW - 40 * DAY) == "5w ago"
        assert seen == ["2026-10-27T00:00:00Z"]


class TestDoctorNote:
    @pytest.fixture
    def where(self, sandbox):
        d = sandbox / ".claude" / "skills"
        d.mkdir(parents=True)
        for name in ("alpha", "beta"):
            (d / name).symlink_to(_store_skill(name))
        return d

    def test_names_what_qualifies(self, where):
        skills = {"alpha": {"installed_at": OLD}, "beta": {"installed_at": OLD}}
        note = usage.doctor_note(skills, where, {"alpha": 40, "beta": 2}, NOW,
                                 load=lambda: {"beta": (1, NOW)})
        assert note == ("1 skill linked into Claude Code has no recorded use "
                        "in 30 days (40 chars of listing) · `boost decay "
                        "--unused`")

    def test_reads_the_frontmatter_name_from_the_dir(self, where):
        (paths.store_dir() / "alpha" / "SKILL.md").write_text(
            "---\nname: Fancy\n---\n", encoding="utf-8")
        note = usage.doctor_note({"alpha": {"installed_at": OLD}}, where,
                                 {"alpha": 40}, NOW,
                                 load=lambda: {"Fancy": (1, NOW)})
        assert note is None

    def test_silent_when_all_are_used(self, where):
        note = usage.doctor_note({"alpha": {"installed_at": OLD}}, where,
                                 {"alpha": 40}, NOW,
                                 load=lambda: {"alpha": (1, NOW)})
        assert note is None

    def test_silent_without_data(self, where):
        note = usage.doctor_note({"alpha": {"installed_at": OLD}}, where,
                                 {"alpha": 40}, NOW, load=lambda: None)
        assert note is None

    def test_reads_no_config_with_nothing_to_judge(self, where):
        fresh = {"alpha": {"installed_at": _iso(NOW - DAY)}}

        def load():
            raise AssertionError("read the config")
        assert usage.doctor_note(fresh, where, {"alpha": 4}, NOW,
                                 load=load) is None
        assert usage.doctor_note({}, where, {}, NOW, load=load) is None

    def test_the_default_loader_is_the_config(self, where, sandbox):
        (sandbox / ".claude.json").write_text(
            json.dumps({"skillUsage": {}}), encoding="utf-8")
        note = usage.doctor_note({"alpha": {"installed_at": OLD}}, where,
                                 {"alpha": 40}, NOW)
        assert note == ("1 skill linked into Claude Code has no recorded use "
                        "in 30 days (40 chars of listing) · `boost decay "
                        "--unused`")


class TestNameReader:
    def test_reads_from_the_dir(self, tmp_path):
        d = tmp_path / "x"
        d.mkdir()
        (d / "SKILL.md").write_text("---\nname: Fancy\n---\n", encoding="utf-8")
        assert usage.name_reader(tmp_path)("x") == "Fancy"

    def test_no_dir_no_name(self):
        assert usage.name_reader(None)("x") == ""


class TestJson:
    def test_the_shape(self):
        rep = usage.Report([usage.Row("a", OLD, NOW - 40 * DAY, 3, 12),
                            usage.Row("b", None, None, 0, 5)], 2)
        assert usage.as_json(True, "~/.claude.json", 30, rep) == {
            "usage_data": True, "source": "~/.claude.json", "days": 30,
            "skills": [
                {"name": "a", "installed_at": OLD,
                 "last_used": "2026-10-27T00:00:00Z", "uses": 3, "chars": 12},
                {"name": "b", "installed_at": None, "last_used": None,
                 "uses": 0, "chars": 5}],
            "total_chars": 17, "too_new": 2}

    def test_without_data(self):
        assert usage.as_json(False, "~/x.json", 7, usage.Report([], 0)) == {
            "usage_data": False, "source": "~/x.json", "days": 7,
            "skills": [], "total_chars": 0, "too_new": 0}
