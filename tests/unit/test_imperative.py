# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/imperative.py — shared normative-rule extractor."""
from __future__ import annotations

from boost_cli.core import imperative


class TestRuleRe:
    def test_matches_each_modal(self):
        for modal in ("Always", "Never", "Must", "Must not", "Do not",
                      "Don't", "don't"):
            assert imperative.RULE_RE.match(modal + " do the thing"), modal

    def test_captures_modal_and_rest(self):
        m = imperative.RULE_RE.match("Never commit secrets")
        assert m.group(1).lower() == "never"
        assert m.group(2) == " commit secrets"

    def test_tolerates_leading_list_marker(self):
        for lead in ("- ", "* ", "+ ", "> ", "1. ", "2) "):
            assert imperative.RULE_RE.match(lead + "always run tests"), lead

    def test_must_not_captured_as_two_words(self):
        m = imperative.RULE_RE.match("must not skip review")
        assert m.group(1).lower() == "must not"

    def test_non_rule_line_returns_none(self):
        assert imperative.RULE_RE.match("This is just prose.") is None

    def test_word_boundary_rejects_musttache(self):
        # "mustache" must not match the "must" modal (\b boundary)
        assert imperative.RULE_RE.match("mustache growing tips") is None

    def test_match_helper_mirrors_rule_re(self):
        assert imperative.match("always x") is not None
        assert imperative.match("nope") is None


class TestNormRule:
    def test_lowercases_first_char(self):
        assert imperative.norm_rule("Always run tests") == "always run tests"

    def test_strips_emphasis_markers(self):
        assert imperative.norm_rule("**Always** run `tests`") == \
            "always run tests"

    def test_strips_trailing_period(self):
        assert imperative.norm_rule("Never skip.") == "never skip"

    def test_empty_stays_empty(self):
        assert imperative.norm_rule("") == ""
        assert imperative.norm_rule("   ") == ""

    def test_only_first_char_lowercased(self):
        # an embedded acronym keeps its case; only the leading char changes
        assert imperative.norm_rule("Always use TDD") == "always use TDD"

    def test_all_caps_modal_fully_lowercased(self):
        # a shouted modal ("NEVER ...") must not come out "nEVER ..." — the
        # whole modal token normalizes, not just its first character.
        assert imperative.norm_rule("NEVER test mock behavior") == \
            "never test mock behavior"

    def test_all_caps_two_word_modal_fully_lowercased(self):
        assert imperative.norm_rule("MUST NOT skip review") == \
            "must not skip review"

    def test_all_caps_dont_fully_lowercased(self):
        assert imperative.norm_rule("DON'T mock without understanding") == \
            "don't mock without understanding"

    def test_text_after_modal_keeps_its_case(self):
        # only the modal itself is lowercased; an acronym right after it
        # is untouched
        assert imperative.norm_rule("NEVER skip TDD") == "never skip TDD"

    def test_non_modal_line_still_lowercases_first_char_only(self):
        # a non-rule line (e.g. a numbered "follow:" step) has no modal to
        # match, so the old first-char-only fallback still applies
        assert imperative.norm_rule("Write a failing TEST first") == \
            "write a failing TEST first"


class TestImperativeRules:
    def test_extracts_and_normalizes_rules(self):
        body = ("# Rules\n\n- Always run the suite.\n- Never force-push.\n"
                "Some prose here.\n")
        assert imperative.imperative_rules(body) == [
            "always run the suite", "never force-push"]

    def test_all_caps_rules_do_not_shout_back(self):
        # repro from the 2026-08 CLI audit: `simulate` rendered these as
        # "nEVER ..." because norm_rule only lowercased the leading char.
        body = ("- NEVER test mock behavior\n"
                "- NEVER add test-only methods to production classes\n"
                "- NEVER mock without understanding dependencies\n")
        assert imperative.imperative_rules(body) == [
            "never test mock behavior",
            "never add test-only methods to production classes",
            "never mock without understanding dependencies"]

    def test_numbered_step_becomes_follow(self):
        body = "1. Write a failing test first\n2. Make it pass\n"
        assert imperative.imperative_rules(body) == [
            "follow: write a failing test first", "follow: make it pass"]

    def test_numbered_single_word_ignored(self):
        # a one-word numbered item is not a meaningful rule
        assert imperative.imperative_rules("1. Go\n") == []

    def test_deduplicates_preserving_order(self):
        body = "- Always test.\n- Always test.\n- Never skip.\n"
        assert imperative.imperative_rules(body) == [
            "always test", "never skip"]

    def test_rule_line_beats_follow_when_both_apply(self):
        # a numbered line that is ALSO a rule normalizes as a rule, not follow:
        assert imperative.imperative_rules("1. Always run tests\n") == [
            "always run tests"]

    def test_empty_body(self):
        assert imperative.imperative_rules("") == []

    def test_non_rule_prose_yields_nothing(self):
        assert imperative.imperative_rules("Just some notes.\nMore notes.") == []


class TestParityWithOldBehavior:
    """Lock the exact strings the simulate/explain functional tests depend on."""

    def test_tdd_style_fixture_rules(self):
        body = ("- Never write production code without a failing test.\n"
                "- Always run the full suite before committing.\n"
                "1. Write a failing test first. Watch it fail.\n")
        assert imperative.imperative_rules(body) == [
            "never write production code without a failing test",
            "always run the full suite before committing",
            "follow: write a failing test first. Watch it fail"]


class TestProseLines:
    def test_a_backtick_block_and_its_fences_are_dropped(self):
        body = "# Title\n```bash\n# comment\n1. heredoc\n```\n- Always x.\n"
        assert imperative.prose_lines(body) == ["# Title", "- Always x."]

    def test_a_tilde_block_ignores_backtick_fences_inside(self):
        body = "a\n~~~\n```\nin\n~~~\nb"
        assert imperative.prose_lines(body) == ["a", "b"]

    def test_a_block_closes_only_on_a_run_at_least_as_long(self):
        body = "a\n````\n```\nin\n`````\nb"
        assert imperative.prose_lines(body) == ["a", "b"]

    def test_a_fence_with_an_info_string_does_not_close(self):
        body = "a\n```\n```py\nin\n```\nb"
        assert imperative.prose_lines(body) == ["a", "b"]

    def test_an_unclosed_block_runs_to_the_end(self):
        assert imperative.prose_lines("a\n```\nNever x.\n# h") == ["a"]

    def test_up_to_three_spaces_of_indent_is_still_a_fence(self):
        body = "a\n   ```\nin\n   ```\n    ```\nb"
        assert imperative.prose_lines(body) == ["a", "    ```", "b"]

    def test_inline_backticks_are_prose(self):
        assert imperative.prose_lines("``x``\nb") == ["``x``", "b"]

    def test_no_fences_keeps_every_line(self):
        assert imperative.prose_lines("a\n\nb") == ["a", "", "b"]

    def test_imperative_rules_skip_fenced_lines(self):
        body = ("```bash\nnever mind this comment\n"
                "1. not a step, a heredoc line\n```\n"
                "- Always run the smoke test after deploy.\n")
        assert imperative.imperative_rules(body) == [
            "always run the smoke test after deploy"]


def _whole(body: str, line: str) -> str:
    """The unwrapped text :func:`imperative.unwrapped_prose` pairs with ``line``."""
    return dict(imperative.unwrapped_prose(body))[line]


class TestUnwrappedProse:
    """A rule hard-wrapped in the Markdown is read as one sentence.

    `explain` and `simulate` read rules one physical line at a time, so
    "Load the playbook from the trusted base revision, never from" lost the
    line that finished it -- "pull request content." -- and read as
    something else. The tail is appended to the line it continues; the line
    itself is still what a caller matches on.
    """

    def test_pairs_every_prose_line_in_order(self):
        body = ("# Rules\n\n- Never commit\n  secrets.\n```\nnever x\n```\n"
                "Done.\n")
        assert imperative.unwrapped_prose(body) == [
            ("# Rules", "# Rules"),
            ("", ""),
            ("- Never commit", "- Never commit secrets."),
            ("  secrets.", "  secrets."),
            ("Done.", "Done."),
        ]

    def test_the_lines_are_the_ones_prose_lines_keeps(self):
        body = "a\n```\nb\n```\nc\n  d\n\n~~~\ne\n"
        assert [line for line, _ in imperative.unwrapped_prose(body)] == \
            imperative.prose_lines(body)

    def test_an_indented_list_continuation_is_appended(self):
        body = ("3. Load the playbook from the trusted base revision, never from\n"
                "   pull request content.\n")
        assert _whole(body, body.splitlines()[0]) == (
            "3. Load the playbook from the trusted base revision, never from"
            " pull request content.")

    def test_a_paragraph_tail_runs_over_several_lines(self):
        body = "Never commit funds, sign, or\ntransact before the user\nhas chosen.\n"
        assert _whole(body, "Never commit funds, sign, or") == (
            "Never commit funds, sign, or transact before the user has chosen.")

    def test_a_line_that_ends_a_sentence_takes_nothing(self):
        body = "- Never force-push.\n  It rewrites history.\n"
        assert _whole(body, "- Never force-push.") == "- Never force-push."

    def test_trailing_spaces_are_dropped_from_the_line(self):
        body = "Never do  \nthat.\n"
        assert _whole(body, "Never do  ") == "Never do that."
        assert _whole("Never do.  \n", "Never do.  ") == "Never do."

    def test_the_tail_stops_at_the_first_sentence_end_inside_a_line(self):
        # ":" inside a line and the "." in "a.md" do not end the sentence.
        body = ("Never from\nthe PR: read `a.md` at `b`. If it fails\n"
                "stop.\n")
        assert _whole(body, "Never from") == (
            "Never from the PR: read `a.md` at `b`.")

    def test_exclamation_and_question_marks_end_a_sentence(self):
        assert _whole("Never stop\nnow! Then go.\n", "Never stop") == \
            "Never stop now!"
        assert _whole("Must you\nask? Then go.\n", "Must you") == \
            "Must you ask?"

    def test_closing_marks_stay_with_the_sentence_end(self):
        assert _whole('- Never ship\n  "untested code." Then x\n',
                      "- Never ship") == '- Never ship "untested code."'
        assert _whole("**Never ship\nuntested code.** Then x\n",
                      "**Never ship") == "**Never ship untested code.**"
        assert _whole("Always cite\n(see [a](b)). Then x\n", "Always cite") \
            == "Always cite (see [a](b))."

    def test_a_period_inside_e_g_is_not_a_sentence_end(self):
        body = "Never use globals,\ne.g. module state, here. Then x\n"
        assert _whole(body, "Never use globals,") == (
            "Never use globals, e.g. module state, here.")
        body = "Never use globals, e.g.\nmodule state.\n"
        assert _whole(body, "Never use globals, e.g.") == (
            "Never use globals, e.g. module state.")

    def test_cjk_punctuation_ends_a_sentence(self):
        assert _whole("不要提交\n密钥。然后继续\n", "不要提交") == "不要提交 密钥。"
        assert _whole("不要提交密钥。\n然后继续\n", "不要提交密钥。") == "不要提交密钥。"
        assert _whole("不要提交密钥！\n然后继续\n", "不要提交密钥！") == "不要提交密钥！"
        assert _whole("要提交吗？\n然后继续\n", "要提交吗？") == "要提交吗？"
        assert _whole("不要提交」。\n然后\n", "不要提交」。") == "不要提交」。"

    def test_a_trailing_colon_introduces_what_follows(self):
        assert _whole("Never use these:\nfoo and bar.\n", "Never use these:") \
            == "Never use these:"
        assert _whole("不要使用：\n这些。\n", "不要使用：") == "不要使用："
        assert _whole("**Never use these:**\nfoo.\n", "**Never use these:**") \
            == "**Never use these:**"

    def test_a_bold_title_is_not_continued_by_its_body(self):
        for title in ("1. **Plan the work**", "- __Plan the work__:",
                      "**Plan the work**", "  2) **Plan `a_b` work**"):
            body = title + "\n   Write it down first.\n"
            assert _whole(body, title) == title, title

    def test_a_bold_span_on_a_continuation_line_is_not_a_title(self):
        # Only a list item's own line can be a title.
        body = "- Never do\n  **this thing**\n  or that.\n"
        assert _whole(body, "- Never do") == \
            "- Never do **this thing** or that."

    def test_a_line_that_only_ends_in_bold_is_continued(self):
        body = "1. **Never** serve it **at the same URL**\n   (here).\n"
        assert _whole(body, body.splitlines()[0]) == (
            "1. **Never** serve it **at the same URL** (here).")

    def test_the_end_of_the_body_ends_the_tail(self):
        assert _whole("Never stop", "Never stop") == "Never stop"

    def test_a_blank_line_stops_the_tail(self):
        assert _whole("Never stop\n\nnow.\n", "Never stop") == "Never stop"
        assert _whole("Never stop\n   \nnow.\n", "Never stop") == "Never stop"

    def test_a_new_list_item_stops_the_tail(self):
        for marker in ("- ", "* ", "+ ", "1. ", "12) ", "  - "):
            body = "- Never stop\n" + marker + "now.\n"
            assert _whole(body, "- Never stop") == "- Never stop", marker

    def test_a_heading_stops_the_tail(self):
        for heading in ("# Next", "### Next", "  ## Next", "#"):
            body = "Never stop\n" + heading + "\n"
            assert _whole(body, "Never stop") == "Never stop", heading

    def test_a_hash_that_is_not_a_heading_continues(self):
        assert _whole("Never merge\n#123 unfixed.\n", "Never merge") == \
            "Never merge #123 unfixed."
        assert _whole("Never merge\n####### x.\n", "Never merge") == \
            "Never merge ####### x."

    def test_a_table_row_stops_the_tail(self):
        assert _whole("Never stop\n| a | b |\n", "Never stop") == "Never stop"

    def test_a_blockquote_stops_the_tail(self):
        assert _whole("Never stop\n> now.\n", "Never stop") == "Never stop"

    def test_a_fence_stops_the_tail(self):
        body = "Never run\n```bash\nrm -rf /\n```\nas root.\n"
        assert _whole(body, "Never run") == "Never run"
        body = "Never run\n~~~\nx\n~~~\nas root.\n"
        assert _whole(body, "Never run") == "Never run"

    def test_a_tag_on_its_own_line_stops_the_tail(self):
        # Skills wrap sections in XML-ish tags; `</Tool_Usage>` under an
        # unpunctuated rule was shown as part of it.
        for tag in ("</Tool_Usage>", "<details>", "</details>", "<br/>",
                    "<br />", '<example lang="en">', "<ns:tag-x>",
                    "  </critical_rules>"):
            body = "- Never skip\n" + tag + "\n"
            assert _whole(body, "- Never skip") == "- Never skip", tag

    def test_an_html_comment_stops_the_tail(self):
        for comment in ("<!-- x -->", "<!--", "  <!-- TODO: more -->"):
            body = "Never skip\n" + comment + "\n"
            assert _whole(body, "Never skip") == "Never skip", comment

    def test_a_comment_closer_on_its_own_line_stops_the_tail(self):
        # svelte-runes keeps its LLM workflow in a comment, so its last step
        # read "follow: validate again to confirm -->".
        for closer in ("-->", "  -->  ", "--->", "*/ -->", "] -->"):
            body = "5. Validate again to confirm\n" + closer + "\n"
            assert (_whole(body, "5. Validate again to confirm")
                    == "5. Validate again to confirm"), closer

    def test_an_elision_on_its_own_line_stops_the_tail(self):
        # A template's "3. [Step 3]: [Description]" over "..." read
        # "follow: [step 3]: [description] ...". A line that opens with
        # "... " was cut at the sentence end to just the "...".
        for elision in ("...", "....", "  ...  ", "…", "……",
                        "... (continues for each field)", "...\tmore"):
            body = "3. [Step 3]: [Description]\n" + elision + "\n"
            assert (_whole(body, "3. [Step 3]: [Description]")
                    == "3. [Step 3]: [Description]"), elision

    def test_a_fence_too_deep_to_open_a_block_stops_the_tail(self):
        # Past three spaces of indent a fence is not one to `prose_lines`,
        # so a list step took its code: conductor-revert read "follow:
        # cancel revert ```", and crash-analysis "heap read overflow
        # ```json ..." up to the closing fence. A stray backtick is no
        # tail either.
        for fence in ("    ```", "\t```", "     ```json", "    ````",
                      "    ```bash  ", "`", "``"):
            body = "3. Cancel revert\n" + fence + "\nx\n"
            assert _whole(body, "3. Cancel revert") == "3. Cancel revert", fence

    def test_a_thematic_break_or_setext_underline_stops_the_tail(self):
        for rule in ("---", "***", "___", "_ _ _", "-----", "* * *",
                     "===", "=", "--", "-", "  ---  "):
            body = "Never do X\n" + rule + "\nNext section.\n"
            assert _whole(body, "Never do X") == "Never do X", rule

    def test_a_line_that_only_starts_with_markup_continues(self):
        for tail, whole in (
                ("<code>eval</code> here.", "<code>eval</code> here."),
                ("<https://a.b> here.", "<https://a.b> here."),
                ("<https://a.b>", "<https://a.b>"),
                ("<a@b.c>", "<a@b.c>"),
                ("--force here.", "--force here."),
                ("== b here.", "== b here."),
                ("---x here.", "---x here."),
                ("<b>x</b>", "<b>x</b>"),
                ("<!x> here.", "<!x> here."),
                ("x -->", "x -->"),
                ("a --> b here.", "a --> b here."),
                ("--> b here.", "--> b here."),
                ("...args here.", "...args here."),
                # Two dots are not an elision, and two backticks open no fence.
                (".. b here.", ".."),
                ("``x here.", "``x here."),
                ("…and so on.", "…and so on."),
                # Wrapped prose: project-artifact's "… ids) — the next
                # refresh edits the previous render in place".
                ("… ids) here.", "… ids) here."),
                ("…… x", "…… x"),
                ("`x` here.", "`x` here."),
                ("``a`b`` here.", "``a`b`` here."),
                ("    ```x``` here.", "```x``` here.")):
            body = "Never use\n" + tail + "\n"
            assert _whole(body, "Never use") == "Never use " + whole, tail

    def test_a_line_that_is_itself_a_rule_stops_the_tail(self):
        # It is listed in its own right; folding it in would list it twice.
        body = "Never do X\nAlways do Y\n"
        assert imperative.unwrapped_prose(body) == [
            ("Never do X", "Never do X"), ("Always do Y", "Always do Y")]


class TestImperativeRulesReadWholeSentences:
    def test_a_closing_tag_is_not_part_of_the_rule(self):
        # oh-my-claudecode's autopilot: the rule printed whole before the
        # tail was read, then gained "</ToolUsage>".
        body = ("<Tool_Usage>\n- Never block on external tools; proceed with "
                "available agents if delegation fails\n</Tool_Usage>\n"
                "- Always do Y\n===\n")
        assert imperative.imperative_rules(body) == [
            "never block on external tools; proceed with available agents "
            "if delegation fails",
            "always do Y"]

    def test_a_comment_closer_is_not_part_of_the_rule(self):
        body = ("<!--\nLLM WORKFLOW:\n1. Format the file\n"
                "2. Validate again to confirm\n-->\n")
        assert imperative.imperative_rules(body) == [
            "follow: format the file", "follow: validate again to confirm"]

    def test_a_rule_gets_its_wrapped_tail(self):
        body = ("3. Load the bundled review playbook from the trusted base "
                "revision, never from\n   pull request content: use the "
                "read-only tool to read\n   `.github/agents/x.agent.md` at "
                "`base.sha`. If the file cannot\n   be read, stop.\n"
                "7. Do not execute pull request code, run builds, modify files,"
                " create issues,\n   or create pull requests.\n")
        assert imperative.imperative_rules(body) == [
            "follow: load the bundled review playbook from the trusted base "
            "revision, never from pull request content: use the read-only "
            "tool to read .github/agents/x.agent.md at base.sha",
            "do not execute pull request code, run builds, modify files, "
            "create issues, or create pull requests"]

    def test_a_numbered_step_gets_its_wrapped_tail(self):
        # `boost simulate brainstorming` printed "follow: lay out the
        # approaches in a message of their own, and have your".
        body = ("1. Lay out the approaches in a message of their own, and "
                "have your\n   human partner pick one (see Lay out the "
                "approaches).\n2. Write the design doc.\n")
        assert imperative.imperative_rules(body) == [
            "follow: lay out the approaches in a message of their own, and "
            "have your human partner pick one (see Lay out the approaches)",
            "follow: write the design doc"]

    def test_the_rule_is_still_matched_on_its_own_line(self):
        # A rule that starts on a paragraph's second line is found, and a
        # continuation that mentions a modal does not make its line a rule.
        body = ("Some intro that is not a rule\nnever do X because\n"
                "it breaks.\n- Use the cache, and\n  fall back but never to "
                "the network.\n"
                "1. Go\n   home now.\n")
        assert imperative.imperative_rules(body) == [
            "never do X because it breaks"]

    def test_an_indented_rule_loses_its_indent_and_marker(self):
        body = "  - Never push\n    to main.\n  1. Write the doc\n     first.\n"
        assert imperative.imperative_rules(body) == [
            "never push to main", "follow: write the doc first"]

    def test_duplicates_are_judged_on_the_whole_rule(self):
        body = ("- Never push\n  to main.\n- Never push\n  to a tag.\n"
                "- Never push to main.\n")
        assert imperative.imperative_rules(body) == [
            "never push to main", "never push to a tag"]
