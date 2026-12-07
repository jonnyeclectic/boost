# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.usage: which boost skills Claude Code has not used lately.

Claude Code keeps per-skill use under ``skillUsage`` in each profile's
global config, an undocumented key, so every shape the reader does not
expect must come back as "no usage data" — never an error, and never a
half-read mapping that turns a used skill into "never used". The selection's
edges are pinned to the millisecond, because a report that is off by one
boundary reads exactly as plausibly as one that is right.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from boost_cli.core import agents, config, foreign, paths, usage, util
from boost_cli.errors import BoostError

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"),
                                reason="no named pipes on this platform")

DAY = 86_400_000
#: 2026-12-06T00:00:00Z, a whole second, so ISO stamps land on it exactly.
NOW = 1_796_515_200_000
A, B = Path("/profile-a/skills"), Path("/profile-b/skills")


@pytest.fixture(autouse=True)
def _hermetic(sandbox):
    """Every test under a fake HOME: a mutant that drops an explicit path
    falls back to :func:`usage.config_path`, which must never be the real
    ``~/.claude.json``."""


def _iso(ms: int) -> str:
    return usage._iso(ms)


def _rec(count=1, last=NOW):
    return {"usageCount": count, "lastUsedAt": last}


def _row(name: str, row: dict) -> None:
    cfg = config.load()
    cfg["agents"][name] = row
    config.save(cfg)


class TestConstants:
    def test_values(self):
        assert usage.DAY_MS == 86_400_000
        assert usage.DEFAULT_DAYS == 30
        assert usage.MIN_MS == 1_000_000_000_000
        assert usage.MAX_MS == 253_402_300_799_999
        assert usage.MAX_BYTES == 64 * 1024 * 1024
        assert usage.KEY == "skillUsage"
        assert usage.SOURCE == "Claude Code's undocumented `skillUsage` record"

    def test_the_bounds_render(self):
        assert _iso(usage.MAX_MS) == "9999-12-31T23:59:59Z"
        assert _iso(usage.MIN_MS) == "2001-09-09T01:46:40Z"
        assert _iso(NOW) == "2026-12-06T00:00:00Z"

    def test_the_bounds_render_without_the_platform_clock(self, monkeypatch):
        # Windows' fromtimestamp raises OSError past year 3000, and
        # MAX_MS accepts year 9999: a far-future lastUsedAt must render,
        # not crash `decay --unused`.
        def windows(_when):
            raise OSError(22, "Invalid argument")
        monkeypatch.setattr(util, "iso_from_epoch", windows)
        assert usage._iso(usage.MAX_MS) == "9999-12-31T23:59:59Z"
        assert usage._iso(32_536_850_000_000) == "3001-01-19T21:53:20Z"
        assert usage._iso(NOW + 999) == "2026-12-06T00:00:00Z"


class TestConfigPath:
    def test_the_default_home_keeps_it_beside_the_dir(self, sandbox):
        assert usage.config_path() == paths.home() / ".claude.json"

    def test_a_relocated_home_keeps_it_inside(self, sandbox, monkeypatch,
                                              tmp_path):
        monkeypatch.setattr(foreign, "claude_home", lambda: tmp_path / "cc")
        assert usage.config_path() == tmp_path / "cc" / ".claude.json"

    def test_the_shells_other_profile_is_not_read(self, sandbox, monkeypatch,
                                                  tmp_path):
        # The profile that launched this shell is not the one reading
        # boost's links in ~/.claude/skills.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
        assert usage.config_path() == paths.home() / ".claude.json"

    @pytest.mark.parametrize("named", [".claude", ".claude/skills/..",
                                       ".claude/"])
    def test_naming_the_default_dir_explicitly_moves_it_inside(
            self, sandbox, monkeypatch, named):
        # Claude Code: join(CLAUDE_CONFIG_DIR || homedir(), ".claude.json").
        (sandbox / ".claude" / "skills").mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(sandbox) + "/" + named)
        assert usage.config_path() == sandbox / ".claude" / ".claude.json"

    def test_a_relative_value_is_not_honoured(self, sandbox, monkeypatch):
        monkeypatch.chdir(sandbox)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", ".claude")
        assert usage.config_path() == paths.home() / ".claude.json"


class TestProfiles:
    def test_the_claude_code_row(self, sandbox):
        assert usage.profiles() == [usage.Profile(
            sandbox / ".claude" / "skills", sandbox / ".claude.json")]

    def test_a_row_beside_a_claude_json_is_a_profile(self, sandbox):
        # Named to sort before claude-code: that row still comes first.
        for name in ("aaa", "zzz"):
            (sandbox / name / "skills").mkdir(parents=True)
            (sandbox / name / ".claude.json").write_text("{}", encoding="utf-8")
            _row(name, {"dir": str(sandbox / name / "skills"), "enabled": True})
        assert usage.profiles() == [
            usage.Profile(sandbox / ".claude" / "skills",
                          sandbox / ".claude.json"),
            usage.Profile(sandbox / "aaa" / "skills",
                          sandbox / "aaa" / ".claude.json"),
            usage.Profile(sandbox / "zzz" / "skills",
                          sandbox / "zzz" / ".claude.json")]

    def test_an_unreadable_claude_json_still_marks_one(self, sandbox):
        (sandbox / "p" / "skills").mkdir(parents=True)
        (sandbox / "p" / ".claude.json").symlink_to(sandbox / "nowhere")
        _row("p", {"dir": str(sandbox / "p" / "skills"), "enabled": True})
        assert usage.profiles()[1] == usage.Profile(
            sandbox / "p" / "skills", sandbox / "p" / ".claude.json")

    def test_rows_that_are_not_profiles(self, sandbox):
        (sandbox / "bare" / "skills").mkdir(parents=True)
        _row("bare", {"dir": str(sandbox / "bare" / "skills"), "enabled": True})
        (sandbox / "odd" / "things").mkdir(parents=True)
        (sandbox / "odd" / ".claude.json").write_text("{}", encoding="utf-8")
        _row("odd", {"dir": str(sandbox / "odd" / "things"), "enabled": True})
        (sandbox / "off" / "skills").mkdir(parents=True)
        (sandbox / "off" / ".claude.json").write_text("{}", encoding="utf-8")
        _row("off", {"dir": str(sandbox / "off" / "skills"), "enabled": False})
        # A second row on claude-code's own dir: one profile, read as
        # claude-code's, which keeps its config beside the dir.
        (sandbox / ".claude" / "skills").mkdir(parents=True)
        (sandbox / ".claude" / ".claude.json").write_text("{}",
                                                          encoding="utf-8")
        _row("twin", {"dir": str(sandbox / ".claude" / "skills"),
                      "enabled": True})
        assert usage.profiles() == [usage.Profile(
            sandbox / ".claude" / "skills", sandbox / ".claude.json")]

    def test_none_when_claude_code_is_off_and_nothing_else(self, sandbox):
        _row("claude-code", {"dir": "~/.claude/skills", "enabled": False})
        assert usage.profiles() == []

    def test_none_when_the_table_cannot_be_read(self, sandbox, monkeypatch):
        def boom():
            raise BoostError("bad table")
        monkeypatch.setattr(agents, "linking_agents", boom)
        assert usage.profiles() == []


class TestParse:
    def test_a_valid_mapping(self):
        raw = {"alpha": _rec(3, NOW), "beta": _rec(1, usage.MIN_MS)}
        assert usage.parse(raw) == {"alpha": (3, NOW),
                                    "beta": (1, usage.MIN_MS)}

    def test_an_empty_mapping_is_no_data(self):
        # Claude Code adds a key only on a real dispatch, so an empty map is
        # no evidence that tracking ever ran.
        assert usage.parse({}) is None

    def test_colon_keys_are_dropped_after_the_check(self):
        raw = {"alpha": _rec(), "plug:alpha": _rec(9, NOW - 5)}
        assert usage.parse(raw) == {"alpha": (1, NOW)}
        assert usage.parse({"plug:alpha": _rec()}) == {}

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
    def _write(self, tmp_path, data) -> Path:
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

    def test_a_file_past_the_size_bound_is_no_data(self, tmp_path, monkeypatch):
        p = self._write(tmp_path, {"skillUsage": {"alpha": _rec(4, NOW)}})
        size = p.stat().st_size
        monkeypatch.setattr(usage, "MAX_BYTES", size)
        assert usage.read(p) == {"alpha": (4, NOW)}
        monkeypatch.setattr(usage, "MAX_BYTES", size - 1)
        assert usage.read(p) is None


def _store_skill(name: str, text: str = "---\nname: %s\ndescription: dd\n---\n"):
    d = paths.store_dir() / name
    d.mkdir(parents=True, exist_ok=True)
    if text:
        (d / "SKILL.md").write_text(
            text % name if "%s" in text else text, encoding="utf-8")
    return d


def _link_time(link: Path, ms: int) -> None:
    """Set the link's own mtime; skip where the platform cannot (Windows)."""
    if os.utime not in os.supports_follow_symlinks:
        pytest.skip("cannot set a symlink's own mtime on this platform")
    os.utime(link, ns=(ms * 1_000_000, ms * 1_000_000), follow_symlinks=False)


def _link(where: Path, name: str, ms: int, text: str | None = None) -> Path:
    """A boost link ``where/name`` into the store, made at epoch ``ms``."""
    link = where / name
    link.symlink_to(_store_skill(name) if text is None
                    else _store_skill(name, text))
    _link_time(link, ms)
    return link


OLD = _iso(NOW - 60 * DAY)
OLD_MS = NOW - 60 * DAY


class TestLinked:
    @pytest.fixture
    def where(self, sandbox):
        d = sandbox / ".claude" / "skills"
        d.mkdir(parents=True)
        return d

    @pytest.fixture
    def other(self, sandbox):
        d = sandbox / ".claude-personal" / "skills"
        d.mkdir(parents=True)
        return d

    def test_boosts_links_with_a_skill_md(self, where):
        _link(where, "beta", OLD_MS)
        _link(where, "alpha", OLD_MS - 5)
        skills = {"beta": {"installed_at": _iso(OLD_MS - 9000)},
                  "alpha": {"installed_at": _iso(OLD_MS - 9000)}}
        assert usage.linked(skills, [where]) == [
            usage.Linked("alpha", _iso(OLD_MS - 9000), OLD_MS - 5, 5 + 2,
                         (where,)),
            usage.Linked("beta", _iso(OLD_MS - 9000), OLD_MS, 4 + 2,
                         (where,))]

    def test_since_is_the_later_of_install_and_link(self, where):
        _link(where, "alpha", OLD_MS)
        later = _iso(OLD_MS + 7000)
        got = usage.linked({"alpha": {"installed_at": later}}, [where])
        assert got[0].since == OLD_MS + 7000

    @pytest.mark.parametrize("entry", [None, [], {"installed_at": 5},
                                       {"installed_at": "2026-12-06T10:17:29.1Z"}])
    def test_an_unusable_stamp_leaves_the_link_time(self, where, entry):
        _link(where, "alpha", OLD_MS)
        stamp = entry.get("installed_at") if isinstance(entry, dict) else None
        assert usage.linked({"alpha": entry}, [where]) == [
            usage.Linked("alpha", stamp if isinstance(stamp, str) else None,
                         OLD_MS, 7, (where,))]

    def test_every_profile_holding_the_link_is_named(self, where, other):
        _link(where, "alpha", OLD_MS)
        (other / "alpha").symlink_to(paths.store_dir() / "alpha")
        _link_time(other / "alpha", OLD_MS + 3)
        got = usage.linked({"alpha": {"installed_at": OLD}}, [where, other])
        assert got == [usage.Linked("alpha", OLD, OLD_MS + 3, 7,
                                    (where, other))]
        # The first profile without it is not named.
        assert usage.linked({"alpha": {}}, [other.parent, where]) == [
            usage.Linked("alpha", None, OLD_MS, 7, (where,))]
        # The cost is the first holding dir's.
        got = usage.linked({"alpha": {}}, [where, other],
                           costs={where: {"alpha": 99}})
        assert got[0].chars == 99
        # A dir whose measurement lacks it does not hold it.
        got = usage.linked({"alpha": {}}, [where, other], costs={where: {}})
        assert got == [usage.Linked("alpha", None, OLD_MS + 3, 7, (other,))]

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
        assert usage.linked(skills, [where]) == []

    def test_a_link_with_no_skill_md_is_left_out(self, where):
        (where / "bare").symlink_to(_store_skill("bare", text=""))
        (where / "gone").symlink_to(paths.store_dir() / "gone")
        assert usage.linked({"bare": {}, "gone": {}}, [where]) == []

    def test_measured_costs_are_used_as_given(self, where, other):
        # alpha, missing from the costs, sorts first: one skipped name must
        # not end the walk.
        _link(where, "alpha", OLD_MS)
        _link(where, "beta", OLD_MS)
        got = usage.linked({"alpha": {}, "beta": {}}, [where],
                           costs={where: {"beta": 99}})
        assert got == [usage.Linked("beta", None, OLD_MS, 99, (where,))]
        # A profile the costs do not cover is measured.
        (other / "beta").symlink_to(paths.store_dir() / "beta")
        got = usage.linked({"beta": {}}, [other], costs={where: {"beta": 99}})
        assert got[0].chars == 6

    def test_a_skipped_entry_does_not_end_the_walk(self, where):
        own = where / "aaa"
        own.mkdir()
        (own / "SKILL.md").write_text("---\nname: aaa\n---\n", encoding="utf-8")
        _link(where, "zeta", OLD_MS)
        got = usage.linked({"aaa": {}, "zeta": {}}, [where])
        assert got == [usage.Linked("zeta", None, OLD_MS, 4 + 2, (where,))]

    def test_no_dirs_link_nothing(self, sandbox):
        assert usage.linked({"alpha": {}}, []) == []

    def test_the_link_time_is_its_own_not_its_targets(self, where):
        link = _link(where, "alpha", OLD_MS + 1)
        assert usage._link_ms(link) == OLD_MS + 1
        assert usage._link_ms(where / "gone") is None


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


def _skill(name="a", since=OLD_MS, chars=10, dirs=(A,), stamp=OLD):
    return usage.Linked(name, stamp, since, chars, dirs)


class TestWindow:
    def test_cutoff(self):
        assert usage.cutoff(30, NOW) == NOW - 30 * DAY
        assert usage.cutoff(1, NOW) == NOW - DAY

    def test_is_new_at_the_edge(self):
        cut = usage.cutoff(30, NOW)
        assert usage.is_new(_skill(since=cut), cut) is False
        assert usage.is_new(_skill(since=cut + 1), cut) is True
        assert usage.is_new(_skill(since=cut - 1), cut) is False

    def test_no_time_at_all_is_judged(self):
        assert usage.is_new(_skill(since=None), NOW) is False

    def test_age_days(self):
        assert usage.age_days(NOW - 3 * DAY, NOW) == 3
        assert usage.age_days(NOW - 3 * DAY + 1, NOW) == 2
        assert usage.age_days(NOW, NOW) == 0
        assert usage.age_days(None, NOW) is None

    def test_now_ms_is_milliseconds(self, monkeypatch):
        monkeypatch.setattr(usage.time, "time", lambda: 1_796_515_200.5)
        assert usage.now_ms() == 1_796_515_200_500


def _never(link):
    raise AssertionError("read the frontmatter of %s" % link)


def _row_of(s: usage.Linked, last=None, uses=0) -> usage.Row:
    return usage.Row(s.name, s.installed_at, s.since, last, uses, s.chars)


class TestReport:
    cut = NOW - 30 * DAY

    def test_never_used_is_listed(self):
        s = _skill()
        rep = usage.report({A: {}}, [s], self.cut, lambda p: "")
        assert rep == usage.Report([_row_of(s)], 0, 0)
        assert rep.chars == 10

    def test_used_before_the_window_is_listed(self):
        # An old use by directory name asks the frontmatter name too, of the
        # link in the first profile holding it.
        asked = []
        s = _skill(dirs=(A, B))
        rep = usage.report({A: {"a": (4, self.cut - 1)}, B: {}}, [s],
                           self.cut, lambda p: asked.append(p) or "")
        assert rep.rows == [_row_of(s, self.cut - 1, 4)]
        assert asked == [A / "a"]

    def test_used_at_the_edge_or_later_is_not(self):
        for last in (self.cut, self.cut + 1, NOW, NOW + DAY):
            rep = usage.report({A: {"a": (1, last)}}, [_skill()], self.cut,
                               _never)
            assert rep == usage.Report([], 0, 0), last

    def test_too_new_is_counted_and_never_looked_up(self):
        fresh = _skill("b", since=self.cut + 1, chars=50)
        rep = usage.report({A: {}}, [fresh, _skill()], self.cut,
                           lambda p: "" if p == A / "a" else _never(p))
        assert rep == usage.Report([_row_of(_skill())], 1, 0)
        assert rep.chars == 10

    def test_each_too_new_skill_counts(self):
        fresh = [_skill(n, since=self.cut + 1000) for n in "xyz"]
        assert usage.report({}, fresh, self.cut, _never) == usage.Report(
            [], 3, 0)

    def test_a_profile_without_data_leaves_the_skill_out(self):
        skills = [_skill("a", dirs=(A, B)), _skill("b", dirs=(B,)),
                  _skill("c", dirs=(A,)), _skill("d", dirs=(B, A))]
        rep = usage.report({A: {}, B: None}, skills, self.cut,
                           lambda p: "")
        assert rep == usage.Report([_row_of(skills[2])], 0, 3)

    def test_a_profile_never_read_is_no_data(self):
        rep = usage.report({}, [_skill()], self.cut, _never)
        assert rep == usage.Report([], 0, 1)

    def test_a_use_in_any_profile_counts(self):
        rep = usage.report({A: {}, B: {"a": (2, NOW)}},
                           [_skill(dirs=(A, B))], self.cut, _never)
        assert rep.rows == []

    def test_profiles_merge_and_the_newest_use_wins(self):
        s = _skill(dirs=(A, B))
        found = {A: {"a": (2, self.cut - 5)}, B: {"a": (3, self.cut - 9)}}
        rep = usage.report(found, [s], self.cut, lambda p: "")
        assert rep.rows == [_row_of(s, self.cut - 5, 5)]
        found = {A: {"a": (2, self.cut - 9)}, B: {"a": (3, self.cut - 5)}}
        rep = usage.report(found, [s], self.cut, lambda p: "")
        assert rep.rows == [_row_of(s, self.cut - 5, 5)]

    def test_a_recent_use_by_directory_name_reads_no_frontmatter(self):
        rep = usage.report({A: {"a": (1, NOW)}}, [_skill()], self.cut, _never)
        assert rep.rows == []

    def test_the_frontmatter_name_answers_too(self):
        rep = usage.report({A: {"Fancy": (2, NOW)}}, [_skill()], self.cut,
                           lambda p: "Fancy")
        assert rep.rows == []

    def test_both_names_merge_and_the_newest_use_wins(self):
        s = _skill()
        found = {A: {"a": (2, self.cut - 5), "Fancy": (3, self.cut - 9)}}
        rep = usage.report(found, [s], self.cut, lambda p: "Fancy")
        assert rep.rows == [_row_of(s, self.cut - 5, 5)]
        found = {A: {"a": (2, self.cut - 9), "Fancy": (3, self.cut - 5)}}
        rep = usage.report(found, [s], self.cut, lambda p: "Fancy")
        assert rep.rows == [_row_of(s, self.cut - 5, 5)]

    def test_one_name_twice_counts_once(self):
        s = _skill()
        rep = usage.report({A: {"a": (2, self.cut - 5)}}, [s], self.cut,
                           lambda p: "a")
        assert rep.rows == [_row_of(s, self.cut - 5, 2)]

    def test_no_frontmatter_name_never_matches_an_empty_key(self):
        s = _skill()
        rep = usage.report({A: {"": (1, NOW)}}, [s], self.cut, lambda p: "")
        assert rep.rows == [_row_of(s)]

    def test_a_colon_key_never_matches(self):
        s = _skill()
        rep = usage.report({A: {"plug:a": (1, NOW)}}, [s], self.cut,
                           lambda p: "")
        assert rep.rows == [_row_of(s)]

    def test_costliest_first_then_by_name(self):
        skills = [_skill("c", chars=5), _skill("b", chars=30),
                  _skill("a", chars=5), _skill("d", chars=7, stamp=None)]
        rep = usage.report({A: {}}, skills, self.cut, lambda p: "")
        assert [r.name for r in rep.rows] == ["b", "d", "a", "c"]
        assert rep.chars == 47
        assert rep.rows[1] == _row_of(skills[3])

    def test_the_default_name_reader_is_the_frontmatter(self, sandbox):
        where = sandbox / ".claude" / "skills"
        where.mkdir(parents=True)
        _link(where, "a", OLD_MS, text="---\nname: Fancy\n---\n")
        rep = usage.report({where: {"Fancy": (1, NOW)}},
                           [_skill(dirs=(where,))], self.cut)
        assert rep.rows == []


def _report(*chars, too_new=0, unknown=0):
    return usage.Report([usage.Row("s%d" % i, OLD, OLD_MS, None, 0, c)
                         for i, c in enumerate(chars)], too_new, unknown)


class TestLines:
    def test_summary(self):
        assert usage.summary_line(_report(1000, 234), 30) == (
            "2 skills linked into Claude Code have no use in 30 days in "
            "Claude Code's undocumented `skillUsage` record: 1,234 chars of "
            "its always-loaded skill listing")
        assert usage.summary_line(_report(7), 1) == (
            "1 skill linked into Claude Code has no use in 1 day in Claude "
            "Code's undocumented `skillUsage` record: 7 chars of its "
            "always-loaded skill listing")

    def test_counts_take_a_separator(self):
        assert usage._skills(1000) == "1,000 skills"
        assert usage._skills(1) == "1 skill"

    def test_too_new(self):
        assert usage.too_new_line(1, 30) == (
            "1 skill installed or relinked in the last 30 days left out: "
            "too new to judge")
        assert usage.too_new_line(2, 1) == (
            "2 skills installed or relinked in the last 1 day left out: "
            "too new to judge")

    def test_unknown(self):
        assert usage.unknown_line(1) == (
            "1 skill left out: linked into a Claude Code profile with no "
            "readable `skillUsage`")
        assert usage.unknown_line(3) == (
            "3 skills left out: linked into a Claude Code profile with no "
            "readable `skillUsage`")

    def test_doctor(self):
        assert usage.doctor_line(_report(1000, 234, 5), 30) == (
            "3 skills linked into Claude Code have no recorded use in 30 days "
            "(1,239 chars of listing) · `boost decay --unused`")
        assert usage.doctor_line(_report(5), 30) == (
            "1 skill linked into Claude Code has no recorded use in 30 days "
            "(5 chars of listing) · `boost decay --unused`")

    def test_no_data(self):
        assert usage.no_data_line(["~/.claude.json"]) == (
            "no skill usage data: no readable `skillUsage` in ~/.claude.json, "
            "so no skill can be called unused")
        assert usage.no_data_line(["~/.claude.json", "~/p/.claude.json"]) == (
            "no skill usage data: no readable `skillUsage` in ~/.claude.json, "
            "~/p/.claude.json, so no skill can be called unused")

    def test_none_unused(self):
        assert usage.none_line(30) == (
            "no boost skill linked into Claude Code has gone 30 days unused")
        assert usage.none_line(1) == (
            "no boost skill linked into Claude Code has gone 1 day unused")

    def test_not_linked(self):
        assert usage.NOT_LINKED == "no boost skill is linked into Claude Code"

    def test_hint(self):
        assert usage.HINT == (
            "`boost uninstall NAME` removes one from every agent and from the "
            "listing")


class TestCells:
    def test_age(self):
        assert usage.age_cell(NOW - 45 * DAY, NOW) == "45d ago"
        assert usage.age_cell(None, NOW) == "?"

    def test_last_use(self, monkeypatch):
        seen = []
        monkeypatch.setattr(usage.util, "rel_time",
                            lambda iso: seen.append(iso) or "5w ago")
        assert usage.last_cell(None) == "none recorded"
        assert seen == []
        assert usage.last_cell(NOW - 40 * DAY) == "5w ago"
        assert seen == ["2026-10-27T00:00:00Z"]

    def test_last_use_counts_from_the_age_cells_clock(self):
        # The AGE cell beside it reads usage.now_ms(); this one counted from
        # datetime.now(), so a clock read twice could put the two cells on
        # different instants (the clock canary moves only datetime).
        assert usage.last_cell(NOW - 40 * DAY, NOW) == "5w ago"
        assert usage.last_cell(NOW - 40 * DAY, NOW + 14 * DAY) == "7w ago"
        assert usage.last_cell(NOW - DAY, NOW) == "1d ago"
        assert usage.last_cell(None, NOW) == "none recorded"


class TestDoctorNote:
    @pytest.fixture
    def where(self, sandbox):
        d = sandbox / ".claude" / "skills"
        d.mkdir(parents=True)
        for name in ("alpha", "beta"):
            _link(d, name, OLD_MS)
        return d

    def _profs(self, where):
        return [usage.Profile(where, where.parent.parent / ".claude.json")]

    def test_names_what_qualifies(self, where):
        skills = {"alpha": {"installed_at": OLD}, "beta": {"installed_at": OLD}}
        note = usage.doctor_note(skills, self._profs(where),
                                 {where: {"alpha": 40, "beta": 2}}, NOW,
                                 load=lambda p: {"beta": (1, NOW)})
        assert note == ("1 skill linked into Claude Code has no recorded use "
                        "in 30 days (40 chars of listing) · `boost decay "
                        "--unused`")

    def test_judges_a_skill_exactly_the_window_old(self, sandbox):
        where = sandbox / ".claude" / "skills"
        where.mkdir(parents=True)
        edge = NOW - usage.DEFAULT_DAYS * DAY
        _link(where, "alpha", edge)
        note = usage.doctor_note({"alpha": {"installed_at": _iso(edge)}},
                                 self._profs(where), {}, NOW,
                                 load=lambda p: {"other": (1, NOW)})
        assert note == ("1 skill linked into Claude Code has no recorded use "
                        "in 30 days (7 chars of listing) · `boost decay "
                        "--unused`")

    def test_reads_the_frontmatter_name_from_the_link(self, where):
        (paths.store_dir() / "alpha" / "SKILL.md").write_text(
            "---\nname: Fancy\n---\n", encoding="utf-8")
        note = usage.doctor_note({"alpha": {"installed_at": OLD}},
                                 self._profs(where), {where: {"alpha": 40}},
                                 NOW, load=lambda p: {"Fancy": (1, NOW)})
        assert note is None

    def test_silent_when_all_are_used(self, where):
        note = usage.doctor_note({"alpha": {"installed_at": OLD}},
                                 self._profs(where), {where: {"alpha": 40}},
                                 NOW, load=lambda p: {"alpha": (1, NOW)})
        assert note is None

    def test_silent_without_data(self, where):
        note = usage.doctor_note({"alpha": {"installed_at": OLD}},
                                 self._profs(where), {where: {"alpha": 40}},
                                 NOW, load=lambda p: None)
        assert note is None

    def test_reads_only_the_profiles_that_hold_a_judged_skill(self, where,
                                                              sandbox):
        other = sandbox / "p" / "skills"
        other.mkdir(parents=True)
        profs = [*self._profs(where), usage.Profile(other, sandbox / "p.json")]
        read = []
        note = usage.doctor_note({"alpha": {"installed_at": OLD}}, profs,
                                 {}, NOW,
                                 load=lambda p: read.append(p) or {"x": (1, NOW)})
        assert read == [sandbox / ".claude.json"]
        assert note is not None

    def test_reads_no_config_with_nothing_to_judge(self, sandbox):
        where = sandbox / ".claude" / "skills"
        where.mkdir(parents=True)
        _link(where, "alpha", NOW - DAY)

        def load(path):
            raise AssertionError("read the config")
        assert usage.doctor_note({"alpha": {"installed_at": OLD}},
                                 self._profs(where), {}, NOW,
                                 load=load) is None
        assert usage.doctor_note({}, self._profs(where), {}, NOW,
                                 load=load) is None

    def test_the_default_loader_is_the_config(self, where, sandbox):
        (sandbox / ".claude.json").write_text(
            json.dumps({"skillUsage": {"other": _rec()}}), encoding="utf-8")
        note = usage.doctor_note({"alpha": {"installed_at": OLD}},
                                 self._profs(where), {where: {"alpha": 40}},
                                 NOW)
        assert note == ("1 skill linked into Claude Code has no recorded use "
                        "in 30 days (40 chars of listing) · `boost decay "
                        "--unused`")


class TestListingNotes:
    """Doctor's two listing notes, shared by CLI and MCP doctor."""

    LISTING = ("Claude Code's always-loaded skill listing: 7 chars across 1 "
               "skill in ~/.claude/skills. Claude Code keeps the listing "
               "within 1% of the model's context window and drops the "
               "least-used skills' descriptions past it")
    UNUSED = ("1 skill linked into Claude Code has no recorded use in 30 days "
              "(7 chars of listing) · `boost decay --unused`")

    @pytest.fixture
    def where(self, sandbox, monkeypatch):
        monkeypatch.setattr(usage, "now_ms", lambda: NOW)
        d = sandbox / ".claude" / "skills"
        d.mkdir(parents=True)
        return d

    def _usage(self, sandbox, records):
        (sandbox / ".claude.json").write_text(
            json.dumps({"skillUsage": records}), encoding="utf-8")

    def test_the_size_then_the_unused(self, where, sandbox):
        _link(where, "alpha", OLD_MS)
        self._usage(sandbox, {"other": _rec()})
        assert usage.listing_notes({"alpha": {"installed_at": OLD}}) == [
            ("skill-listing", self.LISTING), ("unused-skills", self.UNUSED)]

    def test_the_size_alone_when_every_skill_is_used(self, where, sandbox):
        _link(where, "alpha", OLD_MS)
        self._usage(sandbox, {"alpha": _rec()})
        assert usage.listing_notes({"alpha": {"installed_at": OLD}}) == [
            ("skill-listing", self.LISTING)]

    def test_an_empty_dir_says_nothing(self, where, sandbox):
        self._usage(sandbox, {"other": _rec()})
        assert usage.listing_notes({}) == []

    def test_the_listing_read_is_handed_to_the_unused_note(self, where,
                                                           sandbox,
                                                           monkeypatch):
        # One read of alpha's SKILL.md, by the size note; the unused note
        # takes its cost from that read rather than opening the file again.
        _link(where, "alpha", OLD_MS)
        self._usage(sandbox, {"other": _rec()})
        real, read = usage.listing.skill_cost, []

        def counted(skill_dir):
            read.append(skill_dir.name)
            return real(skill_dir)
        monkeypatch.setattr(usage.listing, "skill_cost", counted)
        assert len(usage.listing_notes({"alpha": {"installed_at": OLD}})) == 2
        assert read == ["alpha"]

    def test_with_claude_code_disabled_nothing_is_said(self, where, sandbox):
        _link(where, "alpha", OLD_MS)
        self._usage(sandbox, {"other": _rec()})
        _row("claude-code", {"dir": "~/.claude/skills", "enabled": False})
        assert usage.listing_notes({"alpha": {"installed_at": OLD}}) == []

    def test_an_unmeasured_dir_still_asks_the_profiles(self, where, sandbox,
                                                       monkeypatch):
        _link(where, "alpha", OLD_MS)
        self._usage(sandbox, {"other": _rec()})
        monkeypatch.setattr(usage.listing, "claude_skills_dir", lambda: None)

        def measure(path):
            raise AssertionError("measured %s" % path)
        monkeypatch.setattr(usage.listing, "measure", measure)
        # The unused note still asks every profile, at the link's own cost.
        assert usage.listing_notes({"alpha": {"installed_at": OLD}}) == [
            ("unused-skills", self.UNUSED)]


class TestJson:
    def test_the_shape(self):
        rep = usage.Report([usage.Row("a", OLD, OLD_MS, NOW - 40 * DAY, 3, 12),
                            usage.Row("b", None, None, None, 0, 5)], 2, 4)
        assert usage.as_json(True, ["~/.claude.json", "~/p/.claude.json"], 30,
                             rep) == {
            "usage_data": True,
            "sources": ["~/.claude.json", "~/p/.claude.json"], "days": 30,
            "skills": [
                {"name": "a", "installed_at": OLD,
                 "since": "2026-10-07T00:00:00Z",
                 "last_used": "2026-10-27T00:00:00Z", "uses": 3, "chars": 12},
                {"name": "b", "installed_at": None, "since": None,
                 "last_used": None, "uses": 0, "chars": 5}],
            "total_chars": 17, "too_new": 2, "no_usage_data": 4}

    def test_without_data(self):
        assert usage.as_json(False, [], 7, usage.Report([], 0, 0)) == {
            "usage_data": False, "sources": [], "days": 7,
            "skills": [], "total_chars": 0, "too_new": 0, "no_usage_data": 0}
