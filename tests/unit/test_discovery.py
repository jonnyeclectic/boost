# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/discovery.py — the pure logic behind
`boost index`'s gh-failure hints and zero-result write decision."""
from __future__ import annotations

from boost_cli.core import discovery


class TestGhFailureHint:
    def test_rate_limit_message_gets_the_friendly_hint(self):
        raw = ("gh: API rate limit exceeded for installation ID 12345.\n"
               '{"message": "API rate limit exceeded", "documentation_url": '
               '"https://docs.github.com/rest"}')
        hint = discovery.gh_failure_hint(raw)
        assert hint == ("GitHub rate limit hit — wait a minute or "
                         "authenticate: `gh auth login` / GH_TOKEN")

    def test_bare_http_403_gets_the_friendly_hint(self):
        # No "rate limit" wording at all — a bare 403 is still an auth/quota
        # failure `gh` itself would send the user to `gh auth login` for.
        raw = "gh: Forbidden (HTTP 403)"
        assert discovery.gh_failure_hint(raw) == (
            "GitHub rate limit hit — wait a minute or authenticate: "
            "`gh auth login` / GH_TOKEN")

    def test_gh_auth_login_suggestion_gets_the_friendly_hint(self):
        raw = "gh: To authenticate, please run `gh auth login`."
        assert discovery.gh_failure_hint(raw) == (
            "GitHub rate limit hit — wait a minute or authenticate: "
            "`gh auth login` / GH_TOKEN")

    def test_unrelated_failure_falls_back_to_the_raw_tail(self):
        # A 404 shares no marker with the rate-limit cluster, so the user
        # still sees gh's own specific complaint rather than a wrong hint.
        raw = "gh: Not Found (HTTP 404)"
        assert discovery.gh_failure_hint(raw) == "gh: Not Found (HTTP 404)"

    def test_fallback_keeps_only_the_last_three_lines(self):
        raw = "\n".join("line %d" % i for i in range(1, 8))
        assert discovery.gh_failure_hint(raw) == "line 5\nline 6\nline 7"

    def test_empty_input_falls_back_to_a_generic_hint(self):
        assert discovery.gh_failure_hint("") == "check `gh auth status`"

    def test_whitespace_only_input_falls_back_to_a_generic_hint(self):
        assert discovery.gh_failure_hint("   \n  ") == "check `gh auth status`"


class TestShouldWriteIndex:
    def test_writes_when_there_are_items(self):
        assert discovery.should_write_index(1, index_exists=True) is True
        assert discovery.should_write_index(1, index_exists=False) is True

    def test_writes_an_empty_index_when_none_exists_yet(self):
        assert discovery.should_write_index(0, index_exists=False) is True

    def test_keeps_a_previous_index_on_a_zero_result_run(self):
        assert discovery.should_write_index(0, index_exists=True) is False


def _hit(repo, path, desc="", url=None):
    """One code-search hit as `commands.discovery.github_skill_search` maps it."""
    return {"repo": repo, "path": path,
            "url": url if url is not None else "https://x/%s/%s" % (repo, path),
            "description": desc}


class TestIsSkillFile:
    def test_the_exact_basename_is_a_skill_file(self):
        assert discovery.is_skill_file("SKILL.md") is True
        assert discovery.is_skill_file("a/b/SKILL.md") is True
        # GitHub's `filename:` match returned this shape; its last
        # component is still exactly the file `catalog.scan_dir` indexes.
        assert discovery.is_skill_file("SKILL.md/SKILL.md") is True

    def test_lookalikes_are_not(self):
        # `filename:SKILL.md` matches loosely: the probe saw `flutter-skill.md`.
        for path in ("flutter-skill.md", "x/ros2-skill.md", "skill.md",
                     "SKILL.md.bak", "SKILL.mdx", "", "SKILL.md/notes.md",
                     "a/xSKILL.md"):
            assert discovery.is_skill_file(path) is False, path


class TestGroupByRepo:
    def test_one_row_per_repo_in_first_appearance_order(self):
        rows = discovery.group_by_repo([
            _hit("simota/agent-skills", "radar/SKILL.md", "agents"),
            _hit("mbj/mutant", "SKILL.md", "mutation testing for ruby"),
            _hit("simota/agent-skills", "siege/SKILL.md", "agents")])
        assert rows == [
            {"repo": "simota/agent-skills", "description": "agents",
             "paths": ["radar/SKILL.md", "siege/SKILL.md"],
             "url": "https://x/simota/agent-skills/radar/SKILL.md",
             "files": 2},
            {"repo": "mbj/mutant", "description": "mutation testing for ruby",
             "paths": ["SKILL.md"], "url": "https://x/mbj/mutant/SKILL.md",
             "files": 1}]

    def test_a_deeper_path_seen_first_moves_after_a_shallower_one(self):
        rows = discovery.group_by_repo([
            _hit("o/r", ".codex-plugin/skills/m/SKILL.md", url="deep"),
            _hit("o/r", ".claude-plugin/skills/m/SKILL.md", url="mid"),
            _hit("o/r", "skills/m/SKILL.md", url="shallow")])
        assert rows[0]["paths"] == ["skills/m/SKILL.md",
                                    ".codex-plugin/skills/m/SKILL.md",
                                    ".claude-plugin/skills/m/SKILL.md"]
        # The url belongs to the path that leads, not to the first hit.
        assert rows[0]["url"] == "shallow"
        assert rows[0]["files"] == 3

    def test_equal_depths_keep_hit_order(self):
        rows = discovery.group_by_repo([
            _hit("o/r", "b/SKILL.md", url="ub"),
            _hit("o/r", "a/SKILL.md", url="ua")])
        assert rows[0]["paths"] == ["b/SKILL.md", "a/SKILL.md"]
        assert rows[0]["url"] == "ub"

    def test_the_description_is_the_first_non_empty_one(self):
        rows = discovery.group_by_repo([
            _hit("o/r", "a/SKILL.md", ""),
            _hit("o/r", "b/SKILL.md", "first"),
            _hit("o/r", "c/SKILL.md", "second")])
        assert rows[0]["description"] == "first"

    def test_missing_fields_read_as_empty(self):
        # A stub or an older index row may lack fields; None is not text.
        rows = discovery.group_by_repo([{"repo": "o/r"},
                                        {"repo": "o/r", "description": None,
                                         "path": None, "url": None}])
        assert rows == [{"repo": "o/r", "description": "", "paths": ["", ""],
                         "url": "", "files": 2}]

    def test_a_non_string_path_is_text(self):
        # `boost discover --local` groups rows from a discovery.json that
        # `catalog --import` can supply; a number there must render, not crash.
        rows = discovery.group_by_repo([{"repo": "o/r", "path": 7},
                                        {"repo": "o/r", "path": "a/b/SKILL.md"}])
        assert rows[0]["paths"] == ["7", "a/b/SKILL.md"]

    def test_no_hits_no_rows(self):
        assert discovery.group_by_repo([]) == []


class TestShape:
    @staticmethod
    def _never(repo):
        return False

    def test_limit_counts_repositories_not_files(self):
        hits = [_hit("big/dump", "s%02d/SKILL.md" % i) for i in range(12)]
        hits += [_hit("r%d/pack" % i, "SKILL.md") for i in range(3)]
        rows, tapped, dropped = discovery.shape(hits, self._never, 2)
        assert [r["repo"] for r in rows] == ["big/dump", "r0/pack"]
        assert rows[0]["files"] == 12
        assert (tapped, dropped) == (0, 0)

    def test_a_tapped_repo_is_counted_once_and_shown_nowhere(self):
        hits = [_hit("tap/ped", "a/SKILL.md"), _hit("new/one", "SKILL.md"),
                _hit("tap/ped", "b/SKILL.md")]
        rows, tapped, dropped = discovery.shape(
            hits, lambda repo: repo == "tap/ped", 1)
        # The tapped repo came first; with limit 1 the slot still goes to an
        # untapped one, because the filter runs before the cut.
        assert [r["repo"] for r in rows] == ["new/one"]
        assert tapped == 1 and dropped == 0
        assert not any("tap/ped" in r["repo"] for r in rows)

    def test_a_non_skill_file_is_dropped_before_the_tapped_count(self):
        # Its only hit is not a SKILL.md, so it never reaches the tapped test:
        # counted as a dropped file, not as a tapped repository.
        hits = [_hit("tap/ped", "x/flutter-skill.md"), _hit("new/one", "SKILL.md")]
        rows, tapped, dropped = discovery.shape(
            hits, lambda repo: repo == "tap/ped", 20)
        assert [r["repo"] for r in rows] == ["new/one"]
        assert (tapped, dropped) == (0, 1)

    def test_a_non_skill_file_never_reaches_a_row(self):
        hits = [_hit("o/r", "SKILL.md"), _hit("o/r", "docs/flutter-skill.md")]
        rows, tapped, dropped = discovery.shape(hits, self._never, 20)
        assert rows[0]["paths"] == ["SKILL.md"] and rows[0]["files"] == 1
        assert (tapped, dropped) == (0, 1)

    def test_a_limit_above_the_repo_count_returns_them_all(self):
        hits = [_hit("a/a", "SKILL.md"), _hit("b/b", "SKILL.md"),
                _hit("c/c", "SKILL.md")]
        rows, tapped, dropped = discovery.shape(hits, self._never, 50)
        assert [r["repo"] for r in rows] == ["a/a", "b/b", "c/c"]
        assert (tapped, dropped) == (0, 0)

    def test_empty_input(self):
        assert discovery.shape([], self._never, 20) == ([], 0, 0)

    def test_everything_filtered_says_how(self):
        hits = [_hit("t/one", "SKILL.md"), _hit("t/two", "a/SKILL.md"),
                _hit("t/two", "b/SKILL.md"), _hit("n/x", "README.md"),
                _hit("n/y", "x/flutter-skill.md")]
        # Each dropped file counts, each tapped repository counts once.
        assert discovery.shape(hits, lambda r: r.startswith("t/"), 20) == (
            [], 2, 2)


class TestMcpRow:
    def test_one_path(self):
        row = {"repo": "octo/skills", "description": "great skills",
               "paths": ["a/SKILL.md"], "url": "u", "files": 1}
        assert discovery.mcp_row(row) == (
            "octo/skills — 1 matching SKILL.md: a/SKILL.md — great skills")

    def test_several_paths_in_order(self):
        row = {"repo": "simota/agent-skills", "description": "",
               "paths": ["radar/SKILL.md", "siege/SKILL.md"], "url": "u",
               "files": 2}
        assert discovery.mcp_row(row) == (
            "simota/agent-skills — 2 matching SKILL.md: radar/SKILL.md, "
            "siege/SKILL.md")

    def test_a_long_list_is_capped_with_a_remainder(self):
        paths = ["s%d/SKILL.md" % i for i in range(7)]
        row = {"repo": "big/dump", "description": "d", "paths": paths,
               "url": "u", "files": 7}
        assert discovery.mcp_row(row) == (
            "big/dump — 7 matching SKILL.md: s0/SKILL.md, s1/SKILL.md, "
            "s2/SKILL.md, s3/SKILL.md, s4/SKILL.md (+2 more) — d")

    def test_exactly_the_cap_has_no_remainder(self):
        assert discovery.MAX_PATHS_PER_ROW == 5
        paths = ["s%d/SKILL.md" % i for i in range(5)]
        text = discovery.mcp_row({"repo": "o/r", "description": "",
                                  "paths": paths, "url": "u", "files": 5})
        assert text == ("o/r — 5 matching SKILL.md: s0/SKILL.md, s1/SKILL.md, "
                        "s2/SKILL.md, s3/SKILL.md, s4/SKILL.md")

    def test_one_over_the_cap(self):
        paths = ["s%d/SKILL.md" % i for i in range(6)]
        text = discovery.mcp_row({"repo": "o/r", "description": "",
                                  "paths": paths, "url": "u", "files": 6})
        assert text.endswith("s4/SKILL.md (+1 more)")
        assert "s5/SKILL.md" not in text

    def test_an_empty_or_blank_description_adds_no_separator(self):
        for desc in ("", "  ", "\x07", None):
            text = discovery.mcp_row({"repo": "o/r", "description": desc,
                                      "paths": ["SKILL.md"], "url": "u",
                                      "files": 1})
            assert text == "o/r — 1 matching SKILL.md: SKILL.md", repr(desc)

    def test_third_party_text_cannot_break_the_line(self):
        evil = "\x1b]0;PWNED\x07line\nfake"
        text = discovery.mcp_row({"repo": "o/r" + evil, "description": evil,
                                  "paths": ["a" + evil + "/SKILL.md"],
                                  "url": "u", "files": 1})
        for byte in ("\x1b", "\x07", "\n", "\r"):
            assert byte not in text
        assert text == ("o/r]0;PWNEDline fake — 1 matching SKILL.md: "
                        "a]0;PWNEDline fake/SKILL.md — ]0;PWNEDline fake")

    def test_unicode_line_separators_cannot_forge_a_row(self):
        # output.plain folds only \t and \n; str.splitlines (and an agent
        # reading the reply) also breaks on U+2028 and U+2029, so a
        # description ending "\u2028evil/repo — 1 matching SKILL.md: ..."
        # would read as a second row. Each sits mid-field, because .strip()
        # would hide one at either end of the description.
        for sep in ("\u2028", "\u2029"):
            text = discovery.mcp_row({
                "repo": "o/r" + sep + "x", "paths": ["a" + sep + "b/SKILL.md"],
                "description": "ok" + sep + "evil/repo — 1 matching SKILL.md",
                "url": "u", "files": 1})
            assert "\u2028" not in text and "\u2029" not in text, repr(sep)
            assert len(text.splitlines()) == 1, repr(sep)
            assert text == ("o/r x — 1 matching SKILL.md: a b/SKILL.md — "
                            "ok evil/repo — 1 matching SKILL.md"), repr(sep)
