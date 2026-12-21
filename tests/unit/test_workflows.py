# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: core.workflows — pure workflow-materialization logic.

workflows.py has no side effects: it decides which slot a workflow belongs in
(command vs subagent), where it lands per agent, and what text goes in the file.
The assertions pin the slot detection, the per-agent target path and extension,
and the Gemini TOML rendering so a workflow can't drop into the wrong directory
or land in a format its agent will silently never discover.
"""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest

from boost_cli.core import workflows
from boost_cli.errors import BoostError


def _toml_loads(text: str) -> dict:
    """Parse ``text`` as TOML. tomllib is stdlib from 3.11 and the floor is
    3.12, so it is always importable — no skip guard needed any more."""
    import tomllib
    return tomllib.loads(text)


class TestDetectSlot:
    def test_commands_dir_is_a_command(self):
        assert workflows.detect_slot("commands/ship.md") == workflows.SLOT_COMMANDS

    def test_agents_dir_is_a_subagent(self):
        assert workflows.detect_slot("agents/reviewer.md") == workflows.SLOT_AGENTS

    def test_subagents_dir_is_a_subagent(self):
        assert workflows.detect_slot("pack/subagents/x.md") == workflows.SLOT_AGENTS

    def test_workflows_dir_is_a_command(self):
        assert workflows.detect_slot("workflows/deploy.md") == workflows.SLOT_COMMANDS

    def test_bare_file_defaults_to_command(self):
        assert workflows.detect_slot("loose.md") == workflows.SLOT_COMMANDS

    def test_detection_is_case_insensitive(self):
        assert workflows.detect_slot("Agents/R.md") == workflows.SLOT_AGENTS

    def test_nested_agents_dir_detected(self):
        assert workflows.detect_slot("a/b/agents/c.md") == workflows.SLOT_AGENTS


class TestSlotFromFrontmatter:
    """A file under no workflow dir is decided by what its frontmatter is.

    VoltAgent/awesome-claude-code-subagents files every subagent under
    ``categories/<n>-<topic>/``, and msitarzewski/agency-agents under a
    department dir; both installed into ``commands/`` until the frontmatter
    was asked."""

    SUBAGENT: ClassVar[dict] = {
        "name": "api-designer", "description": "Use this agent when",
        "tools": "Read, Write, Edit, Bash", "model": "sonnet"}
    PERSONA: ClassVar[dict] = {
        "name": "Software Architect", "description": "d",
        "color": "indigo", "emoji": "x", "vibe": "y"}

    def test_a_loose_file_with_tools_is_a_subagent(self):
        assert workflows.detect_slot(
            "categories/01-core-development/api-designer.md",
            self.SUBAGENT) == workflows.SLOT_AGENTS

    def test_a_loose_file_with_color_alone_is_a_subagent(self):
        assert workflows.detect_slot(
            "engineering/engineering-software-architect.md",
            self.PERSONA) == workflows.SLOT_AGENTS

    @pytest.mark.parametrize("key", ["allowed-tools", "argument-hint"])
    def test_a_command_key_keeps_it_a_command(self, key):
        assert workflows.detect_slot(
            "loose.md", self.SUBAGENT | {key: "x"}) == workflows.SLOT_COMMANDS

    def test_model_alone_does_not_make_a_subagent(self):
        # A slash command takes `model:` too, so it decides nothing.
        assert workflows.detect_slot(
            "loose.md", {"name": "a", "description": "d", "model": "opus"}
        ) == workflows.SLOT_COMMANDS

    def test_a_command_dir_outranks_the_frontmatter(self):
        # qdhenry/Claude-Command-Suite's .claude/commands/boundary/*.md list
        # `tools` and are slash commands.
        for rel in (".claude/commands/boundary/x.md", "workflows/x.md"):
            assert workflows.detect_slot(rel, self.SUBAGENT) == \
                workflows.SLOT_COMMANDS

    def test_an_agents_dir_outranks_a_command_key(self):
        assert workflows.detect_slot(
            "agents/x.md", {"allowed-tools": "Bash"}) == workflows.SLOT_AGENTS

    def test_no_frontmatter_is_still_a_command(self):
        assert workflows.detect_slot("loose.md", {}) == workflows.SLOT_COMMANDS
        assert workflows.detect_slot("loose.md", None) == \
            workflows.SLOT_COMMANDS

    def test_a_dir_named_like_the_file_is_not_a_dir(self):
        # Only directories are read for the slot, never the file's own name.
        assert workflows.detect_slot("agents.md", {}) == \
            workflows.SLOT_COMMANDS

    def test_slot_of_parses_the_text(self):
        raw = "---\nname: a\ndescription: d\ncolor: blue\n---\nbody\n"
        assert workflows.slot_of("team/a.md", raw) == workflows.SLOT_AGENTS
        assert workflows.slot_of("team/a.md", "no frontmatter") == \
            workflows.SLOT_COMMANDS


class TestSlotFromCopilotSuffix:
    @pytest.mark.parametrize("rel,want", [
        ("prompts/a11y.prompt.md", "commands"),
        ("x/agents/plan.prompt.md", "commands"),
        ("loose/Analyst-subagent.agent.md", "agents"),
        ("commands/x.agent.md", "agents"),
        ("chatmodes/qa.chatmode.md", "agents"),
        ("chatmodes/QA.ChatMode.md", "agents"),
    ])
    def test_the_suffix_outranks_dir_and_frontmatter(self, rel, want):
        meta = {"name": "a", "description": "d", "tools": ["x"]}
        assert workflows.detect_slot(rel, meta) == want

    def test_the_suffix_is_matched_case_blind(self):
        # Under commands/ and with no frontmatter, only the suffix says agent.
        assert workflows.detect_slot("commands/QA.Agent.MD", {}) == \
            workflows.SLOT_AGENTS
        assert workflows.suffix_slot("Plan.Prompt.md") == \
            workflows.SLOT_COMMANDS

    def test_a_bare_suffix_names_nothing(self):
        assert workflows.suffix_slot(".agent.md") is None
        assert workflows.suffix_slot("agent.md") is None
        assert workflows.suffix_slot("x.agent.md") == workflows.SLOT_AGENTS


class TestTargetExt:
    """Only ONE (agent, slot) pair is special. The extension has to agree with
    :func:`workflows.render`, so both halves of that pair are pinned here."""

    def test_gemini_commands_are_toml(self):
        assert workflows.target_ext("gemini", "commands") == ".toml"

    def test_gemini_subagents_stay_markdown(self):
        # a Gemini subagent is Markdown+YAML like Claude's — only the slash
        # command format diverges.
        assert workflows.target_ext("gemini", "agents") == ".md"

    def test_claude_commands_stay_markdown(self):
        assert workflows.target_ext("claude-code", "commands") == ".md"

    def test_unknown_agent_falls_back_to_markdown(self):
        assert workflows.target_ext("aider", "commands") == ".md"
        assert workflows.target_ext("cursor", "commands") == ".md"

    def test_none_agent_keeps_the_historical_markdown_default(self):
        # the pre-Gemini callers pass no agent at all
        assert workflows.target_ext(None, "commands") == ".md"
        assert workflows.target_ext(None, "agents") == ".md"

    def test_unknown_slot_is_markdown_even_for_gemini(self):
        assert workflows.target_ext("gemini", "rules") == ".md"

    def test_constants(self):
        assert sorted(workflows.TOML_COMMAND_AGENTS) == ["gemini"]
        assert workflows.TOML_EXT == ".toml"
        assert workflows.DEFAULT_EXT == ".md"


class TestWorkflowTarget:
    def test_command_lands_in_commands_dir_at_agent_root(self):
        p = workflows.workflow_target(Path("/h/.claude/skills"), "commands", "ship")
        assert p == Path("/h/.claude/commands/ship.md")

    def test_subagent_lands_in_agents_dir(self):
        p = workflows.workflow_target(Path("/h/.claude/skills"), "agents", "rev")
        assert p == Path("/h/.claude/agents/rev.md")

    def test_uses_configured_skills_dir_parent(self):
        p = workflows.workflow_target(Path("/opt/cursor/skills"), "commands", "x")
        assert p == Path("/opt/cursor/commands/x.md")

    def test_project_scope_lands_under_repo_dotdir(self):
        p = workflows.workflow_target(Path("/h/.claude/skills"), "commands",
                                      "ship", base=Path("/repo"))
        assert p == Path("/repo/.claude/commands/ship.md")

    def test_a_declared_dotdir_overrides_the_derived_project_root(self):
        # Same contract as `rules.rule_target`: passed in, never looked up, so
        # this module needs no config read to stay correct for an agent whose
        # user dir moves with an env var.
        p = workflows.workflow_target(Path("/opt/moved/skills"), "commands",
                                      "ship", base=Path("/repo"),
                                      agent="claude-code", dotdir=".claude")
        assert p == Path("/repo/.claude/commands/ship.md")

    def test_a_declared_dotdir_is_ignored_in_user_scope(self):
        p = workflows.workflow_target(Path("/opt/moved/skills"), "commands",
                                      "ship", dotdir=".claude")
        assert p == Path("/opt/moved/commands/ship.md")

    def test_project_scope_subagent_under_repo(self):
        p = workflows.workflow_target(Path("/h/.claude/skills"), "agents",
                                      "rev", base=Path("/repo"))
        assert p == Path("/repo/.claude/agents/rev.md")

    # --- gemini: commands are .toml, subagents stay .md ---
    def test_gemini_command_is_toml_in_user_scope(self):
        p = workflows.workflow_target(Path("/h/.gemini/skills"), "commands",
                                      "ship", agent="gemini")
        assert p == Path("/h/.gemini/commands/ship.toml")

    def test_gemini_subagent_is_markdown_in_user_scope(self):
        p = workflows.workflow_target(Path("/h/.gemini/skills"), "agents",
                                      "rev", agent="gemini")
        assert p == Path("/h/.gemini/agents/rev.md")

    def test_gemini_command_is_toml_in_project_scope(self):
        p = workflows.workflow_target(Path("/h/.gemini/skills"), "commands",
                                      "ship", base=Path("/repo"), agent="gemini")
        assert p == Path("/repo/.gemini/commands/ship.toml")

    def test_gemini_subagent_is_markdown_in_project_scope(self):
        p = workflows.workflow_target(Path("/h/.gemini/skills"), "agents",
                                      "rev", base=Path("/repo"), agent="gemini")
        assert p == Path("/repo/.gemini/agents/rev.md")

    def test_named_agent_does_not_change_a_markdown_agents_path(self):
        p = workflows.workflow_target(Path("/h/.claude/skills"), "commands",
                                      "ship", agent="claude-code")
        assert p == Path("/h/.claude/commands/ship.md")

    def test_extension_comes_from_the_agent_not_the_skills_dir(self):
        # the dotdir is ".gemini" but no agent was passed — the historical
        # signature must still yield Markdown rather than sniffing the path.
        p = workflows.workflow_target(Path("/h/.gemini/skills"), "commands", "ship")
        assert p == Path("/h/.gemini/commands/ship.md")

    def test_agent_is_keyword_compatible_after_base(self):
        # `agent` trails `base`, so the pre-Gemini positional call still works
        assert workflows.workflow_target(
            Path("/h/.claude/skills"), "commands", "ship", Path("/repo"),
        ) == Path("/repo/.claude/commands/ship.md")


class TestNamespacedCommands:
    """``commands/frontend/test.md`` is ``/frontend:test`` in Claude Code and
    Gemini CLI, and Cursor's command loader recurses into subdirectories too
    (its ``loadCommandsFromDirectory``), so every agent keeps the subdir."""

    @pytest.mark.parametrize("agent, skills, want", [
        ("claude-code", "/h/.claude/skills", "/h/.claude/commands/frontend/test.md"),
        ("cursor", "/h/.cursor/skills", "/h/.cursor/commands/frontend/test.md"),
        ("gemini", "/h/.gemini/skills", "/h/.gemini/commands/frontend/test.toml"),
    ])
    def test_the_namespace_is_a_subdir(self, agent, skills, want):
        p = workflows.workflow_target(Path(skills), "commands", "frontend/test",
                                      agent=agent)
        assert p.as_posix() == want

    def test_project_scope_and_depth(self):
        p = workflows.workflow_target(Path("/h/.claude/skills"), "commands",
                                      "a/b/c", base=Path("/repo"))
        assert p.as_posix() == "/repo/.claude/commands/a/b/c.md"

    @pytest.mark.parametrize("rel, want", [
        ("commands/test.md", ()),
        ("commands/frontend/test.md", ("frontend",)),
        ("commands/a/b/t.md", ("a", "b")),
        ("x/commands/y/commands/z/t.md", ("z",)),
        ("WORKFLOWS/ci/t.md", ("ci",)),
        ("loose.md", ()),
        ("docs/t.md", ()),
    ])
    def test_command_namespace(self, rel, want):
        assert workflows.command_namespace(rel) == want

    def test_name_parts(self):
        assert workflows.name_parts("a/b", "commands") == ["a", "b"]
        assert workflows.name_parts("ship", "agents") == ["ship"]
        with pytest.raises(BoostError, match="invalid workflow name"):
            workflows.name_parts("a/b", "agents")
        with pytest.raises(BoostError, match="invalid workflow name"):
            workflows.name_parts("a/..", "commands")


class TestWorkflowNameTraversal:
    """Same tap-controlled-name exposure as rules: workflow_target joins the
    name straight onto the agent's commands/ or agents/ dir."""

    EVIL = "../../../../.ssh/authorized_keys"

    def test_user_scope_refuses_traversal(self):
        with pytest.raises(BoostError, match="invalid workflow name"):
            workflows.workflow_target(Path("/home/v/.claude/skills"), "commands", self.EVIL)

    def test_project_scope_refuses_traversal(self):
        with pytest.raises(BoostError, match="invalid workflow name"):
            workflows.workflow_target(Path("/x/.claude/skills"), "agents", self.EVIL,
                                      base=Path("/home/v/myrepo"))

    @pytest.mark.parametrize("name", ["..", ".", "with space", "", "a/../b",
                                      "a//b", "/a", "a/", "../a", "a/.."])
    def test_refuses_other_non_components(self, name):
        with pytest.raises(BoostError):
            workflows.workflow_target(Path("/home/v/.claude/skills"), "commands", name)

    def test_only_a_command_may_be_namespaced(self):
        # `a/b` is a namespaced command (`/a:b`); a subagent has no namespace.
        with pytest.raises(BoostError, match="invalid workflow name 'a/b'"):
            workflows.workflow_target(Path("/home/v/.claude/skills"), "agents", "a/b")

    def test_ordinary_name_still_lands_in_the_slot(self):
        p = workflows.workflow_target(Path("/home/v/.claude/skills"), "commands",
                                      "my_cmd-1.2")
        assert p.parent.name == "commands"
        assert p.name == "my_cmd-1.2.md"
        assert Path(p).resolve().is_relative_to(Path("/home/v/.claude").resolve())

    def test_toml_path_is_guarded_too(self):
        # the guard must precede the extension choice — the .toml branch is not
        # a second, unchecked way into the join.
        with pytest.raises(BoostError, match="invalid workflow name"):
            workflows.workflow_target(Path("/home/v/.gemini/skills"), "commands",
                                      self.EVIL, agent="gemini")

    def test_ordinary_name_still_lands_in_the_toml_slot(self):
        p = workflows.workflow_target(Path("/home/v/.gemini/skills"), "commands",
                                      "my_cmd-1.2", agent="gemini")
        assert p.name == "my_cmd-1.2.toml"
        assert Path(p).resolve().is_relative_to(Path("/home/v/.gemini").resolve())


MARKDOWN = "---\nname: ship\ndescription: Ship it\n---\n\nDo the thing.\n"


class TestRender:
    """`render` and `target_ext` must agree on exactly which (agent, slot) pair
    is special — a disagreement writes TOML into a .md file or vice versa."""

    def test_gemini_command_is_converted_to_toml(self):
        out = workflows.render("gemini", "commands", "ship", MARKDOWN)
        assert out != MARKDOWN
        assert _toml_loads(out) == {"description": "Ship it",
                                    "prompt": "Do the thing."}

    def test_gemini_subagent_is_verbatim(self):
        assert workflows.render("gemini", "agents", "rev", MARKDOWN) == MARKDOWN

    def test_claude_command_is_verbatim(self):
        assert workflows.render("claude-code", "commands", "ship", MARKDOWN) == MARKDOWN

    def test_unknown_and_none_agents_are_verbatim(self):
        assert workflows.render("cursor", "commands", "s", MARKDOWN) == MARKDOWN
        assert workflows.render(None, "commands", "s", MARKDOWN) == MARKDOWN
        assert workflows.render(None, "agents", "s", MARKDOWN) == MARKDOWN

    @pytest.mark.parametrize("agent", [None, "claude-code", "cursor", "gemini"])
    @pytest.mark.parametrize("slot", ["commands", "agents"])
    def test_conversion_happens_exactly_where_the_extension_is_toml(self, agent, slot):
        converted = workflows.render(agent, slot, "s", MARKDOWN) != MARKDOWN
        assert converted is (workflows.target_ext(agent, slot) == workflows.TOML_EXT)


class TestRenderGeminiCommand:
    def test_description_and_prompt_round_trip(self):
        data = _toml_loads(workflows.render_gemini_command("ship", MARKDOWN))
        assert data == {"description": "Ship it", "prompt": "Do the thing."}

    def test_frontmatter_is_dropped_not_carried(self):
        # Claude's metadata vocabulary is not Gemini's; only the two keys
        # Gemini's TOML v1 format defines are emitted.
        raw = "---\nname: ship\ndescription: D\ntags: [a, b]\nversion: 1.2\n---\n\nB\n"
        assert set(_toml_loads(workflows.render_gemini_command("ship", raw))) == {
            "description", "prompt"}

    def test_missing_description_omits_the_key_but_keeps_prompt(self):
        raw = "---\nname: ship\n---\n\nBody.\n"
        data = _toml_loads(workflows.render_gemini_command("ship", raw))
        assert "description" not in data     # optional key, so omit it
        assert data["prompt"] == "Body."     # required key, always present

    def test_no_frontmatter_at_all_still_emits_prompt(self):
        data = _toml_loads(workflows.render_gemini_command("ship", "Just prose.\n"))
        assert data == {"prompt": "Just prose."}

    def test_blank_description_is_omitted(self):
        raw = "---\nname: ship\ndescription: '   '\n---\n\nB\n"
        assert "description" not in _toml_loads(
            workflows.render_gemini_command("ship", raw))

    def test_empty_body_still_emits_an_empty_prompt(self):
        # Gemini rejects a command file with no `prompt` key outright, so an
        # empty body must become prompt = "" rather than a missing key.
        for raw in ("", "\n\n", "---\nname: ship\n---\n\n\n"):
            data = _toml_loads(workflows.render_gemini_command("ship", raw))
            assert data == {"prompt": ""}

    def test_ends_in_exactly_one_newline(self):
        out = workflows.render_gemini_command("ship", MARKDOWN)
        assert out.endswith("\n")
        assert not out.endswith("\n\n")

    def test_description_precedes_prompt(self):
        out = workflows.render_gemini_command("ship", MARKDOWN)
        assert out.index("description = ") < out.index("prompt = ")

    # --- hostile bodies: a tap controls this text verbatim ---
    HOSTILE = (
        'triple """ quotes\n'
        'a backslash \\ and a windows path C:\\temp\\new\n'
        'a tab\there and a CRLF\r\n'
        'unicode: caf\u00e9 \u2014 \u65e5\u672c\u8a9e \u2603\n'
        'ends with a quote "'
    )

    def test_hostile_body_parses_and_round_trips_byte_for_byte(self):
        out = workflows.render_gemini_command("h", self.HOSTILE)
        assert _toml_loads(out)["prompt"] == self.HOSTILE

    def test_hostile_body_stays_a_single_line_basic_string(self):
        # the multi-line \"\"\" form cannot hold a body containing \"\"\" or a
        # trailing quote — so newlines must be escaped, not embedded.
        out = workflows.render_gemini_command("h", self.HOSTILE)
        assert out.count("\n") == 1          # only the trailing newline
        assert '"""' not in out             # the body's triple quotes are escaped
        # the body's own trailing quote is escaped, then the string terminator
        assert out.rstrip("\n").endswith('\\""')

    def test_hostile_description_round_trips(self):
        raw = '---\ndescription: he said "hi" \\ and \u2014 caf\u00e9\n---\n\nB\n'
        data = _toml_loads(workflows.render_gemini_command("h", raw))
        assert data["description"] == 'he said "hi" \\ and \u2014 caf\u00e9'

    def test_unicode_is_not_escaped_into_ascii(self):
        # ensure_ascii=False keeps the file readable; \\uXXXX would also parse,
        # but the emitted TOML should carry the characters themselves.
        out = workflows.render_gemini_command("h", "caf\u00e9 \u2603\n")
        assert "caf\u00e9 \u2603" in out
        assert "\\u" not in out

    def test_del_is_escaped(self):
        out = workflows.render_gemini_command(
            "x", "---\ndescription: a\x7fb\n---\nbody\x7f")
        assert out == 'description = "a\\u007fb"\nprompt = "body\\u007f"\n'
        assert _toml_loads(out) == {"description": "a\x7fb",
                                    "prompt": "body\x7f"}

    def test_every_control_char_round_trips_through_toml_str(self):
        hostile = "".join(chr(c) for c in [*range(0x20), 0x7F]) + "zé"
        lit = workflows._toml_str(hostile)
        assert "\x7f" not in lit
        assert all(ord(ch) >= 0x20 for ch in lit)
        assert _toml_loads("k = %s\n" % lit) == {"k": hostile}

    def test_control_chars_in_a_body_round_trip(self):
        # The ones the frontmatter splitter leaves inside a line.
        ctl = "".join(chr(c) for c in [*range(0x09), 0x09,
                                       *range(0x0E, 0x1C), 0x1F, 0x7F])
        raw = "---\ndescription: d%s\n---\nb%sz\n" % (ctl.strip(), ctl)
        data = _toml_loads(workflows.render_gemini_command("x", raw))
        assert data == {"description": "d" + ctl.strip(),
                        "prompt": "b%sz" % ctl}

    def test_name_does_not_leak_into_the_output(self):
        # the filename carries the command name; the TOML body must not repeat
        # it (Gemini derives the slash command from the path).
        out = workflows.render_gemini_command("supersecretname", MARKDOWN)
        assert "supersecretname" not in out


# --------------------------------------------------------------------------
# The skill copy: a workflow reachable from the canonical store
# --------------------------------------------------------------------------
SUBAGENT = (
    "---\n"
    "name: source-name\n"
    "description: Reviews a diff for bugs\n"
    "tools: Read, Grep\n"
    "model: sonnet\n"
    "color: blue\n"
    "isolation: worktree\n"
    "---\n"
    "\n"
    "# Reviewer\n"
    "\n"
    "Read the diff.\r\n"
    "Then report.\n"
)


class TestSkillDescription:
    def test_a_subagent_with_a_description_qualifies(self):
        assert workflows.skill_description(
            "agents", {"description": "  Reviews code  "}) == "Reviews code"

    def test_a_command_with_a_description_qualifies(self):
        assert workflows.skill_description(
            "commands", {"description": "Ships it"}) == "Ships it"

    @pytest.mark.parametrize("slot", ["agents", "commands"])
    @pytest.mark.parametrize("meta", [{}, {"description": ""},
                                      {"description": "   "},
                                      {"description": None}])
    def test_no_description_means_no_copy(self, slot, meta):
        assert workflows.skill_description(slot, meta) is None

    def test_an_unknown_slot_never_qualifies(self):
        assert workflows.skill_description(
            "skill", {"description": "x"}) is None
        assert workflows.skill_description(
            "other", {"description": "x"}) is None


class TestRenderSkill:
    def test_exact_output(self):
        out = workflows.render_skill("reviewer", "Reviews a diff for bugs",
                                     SUBAGENT)
        assert out == ("---\nname: reviewer\n"
                       "description: Reviews a diff for bugs\n---\n\n"
                       "# Reviewer\n\nRead the diff.\r\nThen report.\n")

    def test_host_only_keys_are_dropped(self):
        out = workflows.render_skill("reviewer", "d", SUBAGENT)
        for key in ("tools:", "model:", "color:", "isolation:",
                    "source-name"):
            assert key not in out

    def test_the_body_is_byte_identical(self):
        out = workflows.render_skill("reviewer", "d", SUBAGENT)
        assert out.endswith(SUBAGENT.split("---\n", 2)[2].lstrip("\n"))

    def test_a_description_that_needs_quoting_is_quoted(self):
        out = workflows.render_skill("r", "Use when: a # b", "body\n")
        from boost_cli.core import frontmatter
        meta, body = frontmatter.parse(out)
        assert meta == {"name": "r", "description": "Use when: a # b"}
        assert body == "body"
        assert 'description: "Use when: a # b"' in out

    def test_no_frontmatter_keeps_the_whole_text(self):
        assert workflows.render_skill("r", "d", "just text\n") == (
            "---\nname: r\ndescription: d\n---\n\njust text\n")

    def test_an_unclosed_fence_is_body_not_metadata(self):
        raw = "---\nname: x\nno close\n"
        assert workflows.render_skill("r", "d", raw).endswith("\n\n" + raw)

    def test_a_dots_close_is_honoured(self):
        raw = "---\ndescription: d\n...\nBody\n"
        assert workflows.render_skill("r", "d", raw).endswith("---\n\nBody\n")

    def test_a_bom_is_dropped_before_the_fence(self):
        from boost_cli.core import frontmatter
        raw = "---\nname: x\ndescription: d\n---\nBody\n"
        assert (workflows.render_skill("r", "d", frontmatter.BOM + raw)
                == workflows.render_skill("r", "d", raw)
                == "---\nname: r\ndescription: d\n---\n\nBody\n")

    def test_a_bom_crlf_source_keeps_its_crlf_body_once(self):
        from boost_cli.core import frontmatter
        raw = frontmatter.BOM + "---\r\nname: x\r\n---\r\nBody\r\nTwo\r\n"
        out = workflows.render_skill("r", "d", raw)
        assert out == "---\nname: r\ndescription: d\n---\n\nBody\r\nTwo\r\n"
        assert frontmatter.BOM not in out

    def test_a_bom_without_frontmatter_is_not_kept(self):
        from boost_cli.core import frontmatter
        assert workflows.render_skill("r", "d", frontmatter.BOM + "text\n") == (
            "---\nname: r\ndescription: d\n---\n\ntext\n")

    def test_the_body_matches_frontmatter_split_modulo_line_endings(self):
        from boost_cli.core import frontmatter
        raw = frontmatter.BOM + "---\r\nname: x\r\n---\r\n\r\nBody\r\nTwo\r\n"
        body = workflows._skill_body(raw)
        assert body == "Body\r\nTwo\r\n"
        assert body.replace("\r\n", "\n").strip() == frontmatter.split(raw)[1].strip()

    def test_render_dispatches_the_skill_slot_for_any_agent(self):
        want = workflows.render_skill("reviewer", "Reviews a diff for bugs",
                                      SUBAGENT)
        assert workflows.render(None, workflows.SLOT_SKILL, "reviewer",
                                SUBAGENT) == want
        # Asked before the Gemini branches: a skill row is never TOML.
        assert workflows.render("gemini", workflows.SLOT_SKILL, "reviewer",
                                SUBAGENT) == want

    def test_a_user_invoked_only_source_keeps_the_key_as_a_literal_true(self):
        # A host that honours the key reads `true` whatever the source wrote:
        # `yes`, `On` and `1` are Claude Code's spellings, not every host's.
        for spelling in ("true", "yes", "On", "1", '" TRUE "'):
            raw = ("---\ndescription: d\ndisable-model-invocation: %s\n"
                   "tools: Bash\n---\nBody\n" % spelling)
            assert workflows.render_skill("r", "d", raw) == (
                "---\nname: r\ndescription: d\n"
                "disable-model-invocation: true\n---\n\nBody\n"), spelling
            assert workflows.render(None, workflows.SLOT_SKILL, "r", raw) == (
                workflows.render_skill("r", "d", raw))

    @pytest.mark.parametrize("spelling", ["false", "no", "0", "2", "y", "",
                                          "[true]"])
    def test_any_other_value_of_the_key_is_dropped_as_before(self, spelling):
        raw = ("---\ndescription: d\ndisable-model-invocation: %s\n---\nBody\n"
               % spelling)
        assert workflows.render_skill("r", "d", raw) == (
            "---\nname: r\ndescription: d\n---\n\nBody\n")


class TestSkillRenders:
    """Every text boost has written as a workflow's copy: the evidence a
    store dir is that copy when the lock that recorded it is gone."""

    def test_an_ordinary_source_has_one(self):
        assert workflows.skill_renders("reviewer", SUBAGENT) == (
            workflows.render_skill("reviewer", "Reviews a diff for bugs",
                                   SUBAGENT),)

    def test_a_user_invoked_only_source_has_the_copy_before_the_key_too(self):
        raw = ("---\ndescription: d\ndisable-model-invocation: yes\n---\n"
               "Body\n")
        assert workflows.skill_renders("r", raw) == (
            "---\nname: r\ndescription: d\ndisable-model-invocation: true\n"
            "---\n\nBody\n",
            "---\nname: r\ndescription: d\n---\n\nBody\n")
        assert workflows.skill_renders("r", raw)[0] == workflows.render(
            None, workflows.SLOT_SKILL, "r", raw)


class TestUserInvokedOnly:
    """``disable-model-invocation`` read as Claude Code reads it (``Ie``)."""

    @pytest.mark.parametrize("value", [True, "true", "TRUE", " yes ", "On",
                                       "on", 1, 1.0, "1", " 1\n"])
    def test_the_hosts_truthy_spellings(self, value):
        assert workflows.user_invoked_only(
            {"disable-model-invocation": value}) is True

    @pytest.mark.parametrize("value", [False, "false", "no", "off", 0, 2, "y",
                                       "2", "", None, [True], {"a": True},
                                       "true, really"])
    def test_anything_else_is_not(self, value):
        assert workflows.user_invoked_only(
            {"disable-model-invocation": value}) is False

    def test_absent_is_not(self):
        assert workflows.user_invoked_only({}) is False
        # The key exactly: another spelling is another key to the host.
        assert workflows.user_invoked_only(
            {"disable_model_invocation": True,
             "disableModelInvocation": True}) is False

    def test_the_key_is_the_hosts(self):
        assert workflows.NO_MODEL_KEY == "disable-model-invocation"
