# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.listing: what a skill adds to Claude Code's always-loaded listing.

Claude Code lists every skill's name, plus its ``description`` and
``when_to_use`` joined and cut at 1,536 characters, in every session, and
leaves the description out for ``disable-model-invocation: true``. These pin
the arithmetic at each edge, because a gauge that is off by one field reads
exactly as plausibly as one that is right.
"""
from __future__ import annotations

import contextlib
import os
import sys
import threading

import pytest

from boost_cli.core import agents, listing
from boost_cli.errors import BoostError

GAUGE = "chars to Claude Code's always-loaded skill listing"

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"),
                                reason="no named pipes on this platform")


def _md(fields: str, body: str = "") -> str:
    return "---\n%s\n---\n\n%s" % (fields, body)


def _skill(root, dirname: str, text: str):
    d = root / dirname
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(text, encoding="utf-8")
    return d


def _open_writer(fifo) -> None:
    """Open and close ``fifo`` for writing: a reader blocked on it gets EOF."""
    os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))


def _within(seconds: float, release, fn, *args):
    """``fn(*args)`` on a daemon thread, failing rather than hanging the run.

    A read that blocks on a FIFO blocks for good, and there is no
    pytest-timeout here, so a regression would stall the suite instead of
    failing it. ``release`` unblocks the thread before the failure, so it
    does not outlive the test.
    """
    box: dict = {}
    thread = threading.Thread(target=lambda: box.update(v=fn(*args)),
                              daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        release()
        thread.join(seconds)
        pytest.fail("%s blocked" % fn.__name__)
    return box["v"]


# ── cost: one skill's frontmatter ───────────────────────────────────────

class TestCost:
    def test_name_plus_description(self):
        assert listing.cost({"name": "abc", "description": "x" * 10}, "", "dir") == 13

    @pytest.mark.parametrize(("chars", "counted"), [
        (1535, 1535), (1536, 1536), (1537, 1536), (5000, 1536)])
    def test_description_is_cut_at_the_cap(self, chars, counted):
        meta = {"name": "n", "description": "d" * chars}
        assert listing.cost(meta, "", "dir") == 1 + counted

    def test_the_cap_is_the_documented_figure(self):
        assert listing.CAP == 1536

    def test_when_to_use_is_appended_with_one_space(self):
        meta = {"name": "n", "description": "a", "when_to_use": "b"}
        assert listing.cost(meta, "", "dir") == 1 + 3

    def test_when_to_use_pushes_the_combined_text_over_the_cap(self):
        # 1000 + 1 + 1000 is over the cap, though each field alone is under
        # it: the cap is on the joined text, not per field.
        meta = {"name": "n", "description": "a" * 1000, "when_to_use": "b" * 1000}
        assert listing.cost(meta, "", "dir") == 1 + 1536

    def test_when_to_use_that_lands_exactly_on_the_cap(self):
        meta = {"name": "n", "description": "a" * 1000, "when_to_use": "b" * 535}
        assert listing.cost(meta, "", "dir") == 1 + 1536
        meta["when_to_use"] = "b" * 534
        assert listing.cost(meta, "", "dir") == 1 + 1535

    def test_description_alone_has_no_trailing_space(self):
        assert listing.cost({"name": "n", "description": "a"}, "", "dir") == 2

    def test_when_to_use_alone_has_no_leading_space(self):
        meta = {"name": "n", "description": "a", "when_to_use": ""}
        assert listing.cost(meta, "", "dir") == 2
        assert listing.cost({"name": "n", "when_to_use": "b"}, "", "dir") == 2

    def test_disabled_model_invocation_lists_the_name_only(self):
        meta = {"name": "abc", "description": "x" * 50, "when_to_use": "y" * 9,
                "disable-model-invocation": True}
        assert listing.cost(meta, "Body line.", "dir") == 3

    def test_model_invocation_left_on_lists_the_description(self):
        meta = {"name": "abc", "description": "x" * 50,
                "disable-model-invocation": False}
        assert listing.cost(meta, "", "dir") == 53

    @pytest.mark.parametrize("value", ["true", "yes", 1, "True"])
    def test_only_a_real_true_disables(self, value):
        meta = {"name": "abc", "description": "x" * 50,
                "disable-model-invocation": value}
        assert listing.cost(meta, "", "dir") == 53

    def test_missing_description_falls_back_to_the_first_body_line(self):
        # Claude Code's documented fallback: "If omitted, uses the first
        # non-empty line of the markdown content."
        body = "\n\n   \n# Twelve chars\nsecond line\n"
        assert listing.cost({"name": "abc"}, body, "dir") == 3 + 14

    def test_missing_description_and_empty_body_costs_the_name(self):
        assert listing.cost({"name": "abc"}, "", "dir") == 3
        assert listing.cost({"name": "abc"}, "\n  \n", "dir") == 3

    def test_blank_description_also_falls_back(self):
        assert listing.cost({"name": "abc", "description": "  "}, "Body.", "d") == 8

    def test_body_fallback_is_capped_and_joined_with_when_to_use(self):
        meta = {"name": "n", "when_to_use": "b"}
        assert listing.cost(meta, "a" * 2000, "dir") == 1 + 1536
        assert listing.cost(meta, "aa", "dir") == 1 + 4

    def test_non_string_description_is_read_as_missing(self):
        assert listing.cost({"name": "n", "description": ["a", "b"]}, "xyz",
                            "dir") == 4

    def test_name_falls_back_to_the_directory(self):
        assert listing.cost({"description": "abc"}, "", "dirname") == 7 + 3
        assert listing.cost({"name": "  ", "description": "abc"}, "", "dir") == 3 + 3
        assert listing.cost({"name": 42, "description": "abc"}, "", "dir") == 3 + 3

    def test_surrounding_whitespace_is_not_counted(self):
        meta = {"name": " ab ", "description": "  cd \n", "when_to_use": " e "}
        assert listing.cost(meta, "", "dir") == 2 + 4


class TestTextCost:
    def test_reads_the_frontmatter(self):
        text = _md("name: alpha\ndescription: %s\nwhen_to_use: %s"
                   % ("d" * 20, "w" * 4))
        assert listing.text_cost(text, "dir") == 5 + 25

    def test_disable_model_invocation_from_yaml(self):
        text = _md("name: alpha\ndescription: ddd\ndisable-model-invocation: true")
        assert listing.text_cost(text, "dir") == 5

    def test_unclosed_fence_counts_the_directory_name_only(self):
        text = "---\nname: alpha\ndescription: %s\n\nbody" % ("d" * 40)
        assert listing.text_cost(text, "mydir") == 5

    def test_no_frontmatter_lists_the_dir_and_first_line(self):
        assert listing.text_cost("# Title\n\nmore", "mydir") == 5 + 7


# ── reading a skills dir ────────────────────────────────────────────────

class TestSkillCost:
    def test_reads_skill_md(self, tmp_path):
        d = _skill(tmp_path, "x", _md("name: alpha\ndescription: %s" % ("d" * 9)))
        assert listing.skill_cost(d) == 14

    def test_a_dir_without_skill_md_is_not_a_skill(self, tmp_path):
        (tmp_path / "empty").mkdir()
        assert listing.skill_cost(tmp_path / "empty") is None
        assert listing.skill_cost(tmp_path / "missing") is None

    def test_a_skill_md_that_is_a_directory_is_not_a_skill(self, tmp_path):
        (tmp_path / "x" / "SKILL.md").mkdir(parents=True)
        assert listing.skill_cost(tmp_path / "x") is None

    def test_a_directory_is_decided_by_stat_and_never_opened(self, tmp_path,
                                                             monkeypatch):
        # Windows opens a directory with PermissionError, not
        # IsADirectoryError, so an open error cannot be the test: the stat
        # answers before any open, and a file that will not open still lists.
        (tmp_path / "x" / "SKILL.md").mkdir(parents=True)

        def refused(path):
            raise PermissionError(13, "Permission denied", str(path))
        monkeypatch.setattr(listing, "read_head", refused)
        assert listing.skill_cost(tmp_path / "x") is None
        (tmp_path / "y").mkdir()
        (tmp_path / "y" / "SKILL.md").write_bytes(b"")
        assert listing.skill_cost(tmp_path / "y") == 1

    @needs_fifo
    def test_a_fifo_is_not_a_skill_and_never_blocks(self, tmp_path):
        # Opened, a FIFO waits for a writer that never comes: `boost doctor`
        # and every install hung on one in ~/.claude/skills.
        _skill(tmp_path, "ok", _md("name: ok\ndescription: fine"))
        (tmp_path / "pipe").mkdir()
        fifo = tmp_path / "pipe" / "SKILL.md"
        os.mkfifo(fifo)
        assert _within(5, lambda: _open_writer(fifo),
                       listing.measure, tmp_path) == {"ok": 6}

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX device path")
    def test_a_skill_md_linked_to_a_device_is_not_a_skill(self, tmp_path):
        # /dev/zero takes the same path and never ends; /dev/null is the
        # same file type and safe to get wrong.
        d = tmp_path / "dev"
        d.mkdir()
        (d / "SKILL.md").symlink_to(os.devnull)
        assert listing.skill_cost(d) is None

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="a cycle stats as WinError 1921, not ELOOP")
    def test_a_symlink_loop_is_not_a_skill(self, tmp_path):
        # ELOOP is neither "missing" nor "unreadable": there is no file at
        # the end of the chain for Claude Code to list.
        _skill(tmp_path, "ok", _md("name: ok\ndescription: fine"))
        (tmp_path / "loop").symlink_to(tmp_path / "loop")
        (tmp_path / "a").symlink_to(tmp_path / "b")
        (tmp_path / "b").symlink_to(tmp_path / "a")
        (tmp_path / "self").mkdir()
        (tmp_path / "self" / "SKILL.md").symlink_to(tmp_path / "self" / "SKILL.md")
        assert listing.measure(tmp_path) == {"ok": 6}

    def test_the_head_is_64_kib(self):
        assert listing.HEAD == 64 * 1024

    def test_the_read_stops_at_the_head(self, tmp_path):
        # Only the first HEAD bytes are read: a fence that closes on the last
        # of them is read, and one byte later it is not, so the skill counts
        # as an unclosed fence (its directory name). A file of any size, or
        # a link to one, costs one bounded read.
        fields = b"---\nname: n\ndescription: d\npad: "

        def skill(dirname, extra):
            # Bytes, not text: `write_text` writes \r\n on Windows, which
            # would move the fence four bytes past where this puts it.
            pad = b"p" * (listing.HEAD - len(fields) - len(b"\n---") + extra)
            d = tmp_path / dirname
            d.mkdir()
            (d / "SKILL.md").write_bytes(fields + pad + b"\n---\nbody\n")
            return d
        assert listing.skill_cost(skill("wide", 0)) == 1 + 1
        assert listing.skill_cost(skill("wider", 1)) == 5

    @pytest.mark.parametrize(("fields", "body", "want"), [
        ("name: win\ndescription: crlf desc\nwhen_to_use: later", "body",
         3 + 9 + 1 + 5),
        ("name: win", "  First line  \nsecond", 3 + 10)])
    def test_crlf_and_a_bom_cost_what_lf_does(self, tmp_path, fields, body,
                                              want):
        lf = _md(fields, body)
        d = tmp_path / "win"
        d.mkdir()
        (d / "SKILL.md").write_bytes(
            b"\xef\xbb\xbf" + lf.replace("\n", "\r\n").encode("utf-8"))
        assert listing.skill_cost(d) == listing.text_cost(lf, "win") == want

    def test_a_file_where_a_skill_dir_would_be_is_not_a_skill(self, tmp_path):
        (tmp_path / "x").write_text("not a dir", encoding="utf-8")
        assert listing.skill_cost(tmp_path / "x") is None

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
    def test_unreadable_skill_counts_its_directory_name(self, tmp_path):
        d = _skill(tmp_path, "locked", _md("name: alpha\ndescription: %s"
                                           % ("d" * 90)))
        (d / "SKILL.md").chmod(0)
        try:
            if os.access(d / "SKILL.md", os.R_OK):
                pytest.skip("running as a user who reads mode-000 files")
            assert listing.skill_cost(d) == len("locked")
        finally:
            (d / "SKILL.md").chmod(0o644)

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
    def test_a_skill_dir_that_cannot_be_searched_counts_its_name(self, tmp_path):
        d = _skill(tmp_path, "shut", _md("name: alpha\ndescription: %s"
                                         % ("d" * 90)))
        d.chmod(0)
        try:
            if os.access(d, os.X_OK):
                pytest.skip("running as a user who searches mode-000 dirs")
            assert listing.skill_cost(d) == len("shut")
            assert listing.measure(tmp_path) == {"shut": 4}
        finally:
            d.chmod(0o755)

    def test_undecodable_bytes_never_raise(self, tmp_path):
        d = tmp_path / "bin"
        d.mkdir()
        (d / "SKILL.md").write_bytes(b"---\nname: ab\ndescription: c\xff\n---\n")
        assert listing.skill_cost(d) == 2 + 2


class TestReadHead:
    def test_reads_at_most_the_head(self, tmp_path):
        f = tmp_path / "big.md"
        f.write_bytes(b"x" * (listing.HEAD + 100))
        assert listing.read_head(f) == "x" * listing.HEAD

    @needs_fifo
    def test_a_fifo_with_no_writer_reads_empty_at_once(self, tmp_path):
        # A FIFO swapped in between the stat and the open: opened
        # non-blocking, it reads as empty instead of waiting for a writer.
        fifo = tmp_path / "p"
        os.mkfifo(fifo)
        assert _within(5, lambda: _open_writer(fifo),
                       listing.read_head, fifo) == ""

    @needs_fifo
    def test_a_fifo_whose_writer_sent_nothing_reads_empty(self, tmp_path):
        fifo = tmp_path / "p"
        os.mkfifo(fifo)
        # The writer is open and silent: a blocking read waits on it.
        held = [os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)]
        held.append(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        try:
            assert _within(5, lambda: os.close(held.pop()),
                           listing.read_head, fifo) == ""
        finally:
            for fd in held:
                with contextlib.suppress(OSError):
                    os.close(fd)


class TestEntryCost:
    """A catalog entry's cost before it is installed: its file in the clone."""

    def test_reads_the_defining_file(self, tmp_path):
        md = _skill(tmp_path, "in-tap", _md("description: %s" % ("d" * 8))) / "SKILL.md"
        # The link is named for the entry, so that is the fallback name.
        assert listing.entry_cost({"name": "linked-as", "description": "x"},
                                  md) == 9 + 8

    def test_falls_back_to_the_catalog_row(self, tmp_path):
        entry = {"name": "abc", "description": "x" * 12}
        assert listing.entry_cost(entry, None) == 15
        assert listing.entry_cost(entry, tmp_path / "gone" / "SKILL.md") == 15

    def test_catalog_row_without_a_description(self):
        assert listing.entry_cost({"name": "abc"}, None) == 3

    def test_catalog_row_without_a_name(self):
        assert listing.entry_cost({"description": "abcd"}, None) == 4


class TestMeasure:
    def test_every_skill_in_the_dir_counts(self, tmp_path):
        _skill(tmp_path, "one", _md("name: one\ndescription: %s" % ("a" * 10)))
        _skill(tmp_path, "two", _md("description: %s" % ("b" * 20)))
        assert listing.measure(tmp_path) == {"one": 13, "two": 23}

    def test_dot_entries_and_non_skills_are_skipped(self, tmp_path):
        _skill(tmp_path, ".trash", _md("name: gone\ndescription: x"))
        _skill(tmp_path, "real", _md("name: real\ndescription: x"))
        (tmp_path / "notes").mkdir()
        (tmp_path / "README.md").write_text("hi", encoding="utf-8")
        assert listing.measure(tmp_path) == {"real": 5}

    def test_a_symlinked_skill_counts_like_a_real_one(self, tmp_path):
        store = tmp_path / "store"
        _skill(store, "linked", _md("name: linked\ndescription: abc"))
        skills = tmp_path / "skills"
        skills.mkdir()
        (skills / "linked").symlink_to(store / "linked", target_is_directory=True)
        (skills / "dangling").symlink_to(store / "nowhere",
                                         target_is_directory=True)
        assert listing.measure(skills) == {"linked": 9}

    def test_a_missing_dir_measures_empty(self, tmp_path):
        assert listing.measure(tmp_path / "nope") == {}


class TestTotals:
    def test_total(self):
        assert listing.total({"a": 3, "b": 40}) == listing.Listing(2, 43)
        assert listing.total({}) == listing.Listing(0, 0)

    def test_projected_adds_new_names(self):
        delta, now = listing.projected({"a": 10}, {"b": 5, "c": 7})
        assert (delta, now) == (12, listing.Listing(3, 22))

    def test_projected_replaces_a_name_already_listed(self):
        delta, now = listing.projected({"a": 10, "b": 4}, {"a": 3})
        assert (delta, now) == (-7, listing.Listing(2, 7))


# ── the lines boost prints ──────────────────────────────────────────────

class TestLines:
    def test_install_line(self):
        assert listing.install_line(45, listing.Listing(2, 45)) == (
            "+45 chars to Claude Code's always-loaded skill listing "
            "(now 45 across 2 skills)")

    def test_install_line_one_skill_and_thousands(self):
        assert listing.install_line(1234, listing.Listing(1, 12345)) == (
            "+1,234 chars to Claude Code's always-loaded skill listing "
            "(now 12,345 across 1 skill)")

    def test_a_count_in_the_thousands_is_separated_like_the_chars(self):
        assert listing.install_line(66, listing.Listing(6001, 2100066)) == (
            "+66 chars to Claude Code's always-loaded skill listing "
            "(now 2,100,066 across 6,001 skills)")
        assert "then 9 across 1,000 skills)" in listing.prompt_line(
            9, listing.Listing(1000, 9))
        assert "across 1,234 skills in d." in listing.doctor_line(
            listing.Listing(1234, 9), "d")

    def test_install_line_shrink_and_zero(self):
        assert listing.install_line(-7, listing.Listing(0, 0)) == (
            "-7 chars to Claude Code's always-loaded skill listing "
            "(now 0 across 0 skills)")
        assert listing.install_line(0, listing.Listing(3, 9)).startswith("+0 ")

    def test_prompt_line(self):
        assert listing.prompt_line(1500, listing.Listing(3, 2000)) == (
            "+1,500 chars to Claude Code's always-loaded skill listing if "
            "installed (then 2,000 across 3 skills)")
        assert listing.prompt_line(-2, listing.Listing(1, 8)) == (
            "-2 chars to Claude Code's always-loaded skill listing if "
            "installed (then 8 across 1 skill)")

    def test_install_report_says_the_change(self):
        assert listing.install_report({"a": 10}, {"a": 10, "b": 35}, True) == (
            "+35 chars to Claude Code's always-loaded skill listing "
            "(now 45 across 2 skills)")

    def test_install_report_counts_a_change_it_did_not_link(self):
        # A refused link reaches nothing, but a changed figure is still news.
        assert listing.install_report({}, {"b": 4}, False).startswith("+4 chars")

    def test_install_report_says_an_unchanged_figure_it_reached(self):
        assert listing.install_report({"a": 10}, {"a": 10}, True) == (
            "+0 chars to Claude Code's always-loaded skill listing "
            "(now 10 across 1 skill)")

    def test_install_report_silent_when_nothing_reached_claude_code(self):
        assert listing.install_report({"a": 10}, {"a": 10}, False) is None

    def test_install_report_silent_without_claude_code(self):
        assert listing.install_report(None, None, True) is None
        assert listing.install_report(None, {"a": 1}, True) is None
        assert listing.install_report({"a": 1}, None, True) is None

    def test_doctor_line(self):
        assert listing.doctor_line(listing.Listing(2, 1500), "~/.claude/skills") == (
            "Claude Code's always-loaded skill listing: 1,500 chars across "
            "2 skills in ~/.claude/skills. Claude Code keeps the listing "
            "within 1% of the model's context window and drops the "
            "least-used skills' descriptions past it")

    def test_doctor_line_one_skill(self):
        assert "across 1 skill in d." in listing.doctor_line(
            listing.Listing(1, 9), "d")


# ── which dir Claude Code reads ─────────────────────────────────────────

class TestClaudeSkillsDir:
    def test_the_claude_code_agent_dir(self, sandbox):
        assert listing.claude_skills_dir() == sandbox / ".claude" / "skills"

    def test_none_when_claude_code_is_not_a_linking_agent(self, monkeypatch):
        monkeypatch.setattr(agents, "linking_agents",
                            lambda: {"cursor": "/x/.cursor/skills"})
        assert listing.claude_skills_dir() is None

    def test_none_when_the_agent_table_is_unusable(self, monkeypatch):
        def boom():
            raise BoostError("agents.x.dir names an unset ${VAR}")
        monkeypatch.setattr(agents, "linking_agents", boom)
        assert listing.claude_skills_dir() is None

    def test_current_measures_that_dir(self, sandbox):
        _skill(sandbox / ".claude" / "skills", "mine",
               _md("name: mine\ndescription: %s" % ("m" * 6)))
        assert listing.current() == {"mine": 10}

    def test_current_is_none_without_claude_code(self, monkeypatch):
        monkeypatch.setattr(listing, "claude_skills_dir", lambda: None)
        assert listing.current() is None


# ── what an install reads ───────────────────────────────────────────────

class TestSnapshot:
    """The whole dir is read only for an install that can change it."""

    @pytest.fixture
    def scans(self, monkeypatch):
        calls: list[int] = []

        def counted():
            calls.append(1)
            return {"a": 1}
        monkeypatch.setattr(listing, "current", counted)
        return calls

    def test_a_skill_for_every_agent_is_measured(self, scans):
        assert listing.snapshot(None, {"skill"}) == {"a": 1}
        assert scans == [1]

    def test_an_agent_list_naming_claude_code_is_measured(self, scans):
        assert listing.snapshot(["cursor", "claude-code"],
                                {"rule", "skill"}) == {"a": 1}
        assert listing.snapshot([], {"skill"}) == {"a": 1}
        assert scans == [1, 1]

    def test_agents_without_claude_code_read_nothing(self, scans):
        assert listing.snapshot(["cursor", "windsurf"], {"skill"}) is None
        assert scans == []

    def test_rules_and_workflows_read_nothing(self, scans):
        # A workflow's skill copy goes to the canonical store, never to
        # ~/.claude/skills, so neither kind changes the listing.
        assert listing.snapshot(None, {"rule", "workflow"}) is None
        assert listing.snapshot(None, set()) is None
        assert scans == []


class TestReportAfter:
    """The install line from the listing before and the names linked."""

    def test_the_named_skills_are_read_into_the_figure(self, sandbox):
        _skill(sandbox / ".claude" / "skills", "new",
               _md("name: new\ndescription: %s" % ("n" * 7)))
        assert listing.report_after({"kept": 5}, ["new"], True) == (
            "+10 %s (now 15 across 2 skills)" % GAUGE)

    def test_an_unchanged_figure_is_said_only_when_reached(self, sandbox):
        assert listing.report_after({"a": 3}, ["never-linked"], True) == (
            "+0 %s (now 3 across 1 skill)" % GAUGE)
        assert listing.report_after({"a": 3}, ["never-linked"], False) is None

    def test_no_listing_before_reads_nothing(self, monkeypatch):
        def remeasure(before, names):
            raise AssertionError("read the dir")
        monkeypatch.setattr(listing, "remeasure", remeasure)
        assert listing.report_after(None, ["a"], True) is None

    def test_none_when_claude_code_is_gone_after(self, monkeypatch):
        monkeypatch.setattr(listing, "claude_skills_dir", lambda: None)
        assert listing.report_after({"a": 1}, ["a"], True) is None


class TestRemeasure:
    """After an install, only the names it touched are read again."""

    def test_only_the_named_skills_are_read_again(self, sandbox):
        skills = sandbox / ".claude" / "skills"
        _skill(skills, "kept", _md("name: kept\ndescription: x"))
        _skill(skills, "new", _md("name: new\ndescription: %s" % ("n" * 7)))
        _skill(skills, "redone", _md("name: redone\ndescription: rr"))
        before = {"kept": 99, "redone": 1, "gone": 4}
        # "kept" is not named, so its stale 99 stands: proof that nothing
        # outside the run is opened. A name with no link now drops out.
        assert listing.remeasure(before, ["new", "redone", "gone"]) == {
            "kept": 99, "new": 10, "redone": 8}
        assert before == {"kept": 99, "redone": 1, "gone": 4}

    def test_a_refused_link_adds_nothing(self, sandbox):
        assert listing.remeasure({"a": 3}, ["never-linked"]) == {"a": 3}

    def test_a_dot_name_is_not_listed(self, sandbox):
        _skill(sandbox / ".claude" / "skills", ".hidden",
               _md("name: h\ndescription: x"))
        assert listing.remeasure({}, [".hidden"]) == {}

    def test_none_without_claude_code(self, monkeypatch):
        monkeypatch.setattr(listing, "claude_skills_dir", lambda: None)
        assert listing.remeasure({"a": 1}, ["a"]) is None
