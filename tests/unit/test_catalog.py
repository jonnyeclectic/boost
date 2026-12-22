# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/catalog.py — scanning, tap caches, lookup, search."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from boost_cli.core import catalog, config, paths, rag, registry, util, workflows
from boost_cli.errors import BoostError

FIXTURE_NAMES = ["brainstorming", "commit-messages", "cowboy-coding",
                 "jira-integration", "tdd-workflow"]


def write_skill(dirpath, fm=None, body="Some body line\n"):
    dirpath.mkdir(parents=True, exist_ok=True)
    text = (fm + "\n" if fm else "") + body
    (dirpath / "SKILL.md").write_text(text, encoding="utf-8")


def _entry(name, tap, desc="", curated=False, version="1.0.0", meta=None,
           rel_dir="."):
    return {"name": name, "description": desc, "version": version, "tap": tap,
            "curated": curated, "rel_dir": rel_dir,
            "skill_md": rel_dir.rstrip("/") + "/SKILL.md", "meta": meta or {}}


def _fake_taps(*specs):
    """Configure taps + pre-baked caches with no git clone at all."""
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/" + n,
                    "curated": False} for n, _ in specs]
    config.save(cfg)
    for n, entries in specs:
        registry.Tap(name=n, url="").cache_file.write_text(
            json.dumps({"skills": entries}), encoding="utf-8")


class TestScanDir:
    def test_skill_md_at_repo_root_uses_root_dirname(self, tmp_path):
        root = tmp_path / "solo-tap"
        write_skill(root, "---\nversion: 2.0\n---", "# Solo\n\nRoot level body\n")
        entries = catalog.scan_dir(root)
        assert len(entries) == 1
        e = entries[0]
        assert e["name"] == "solo-tap"
        assert e["rel_dir"] == "."
        assert e["skill_md"] == "SKILL.md"
        assert e["version"] == "2.0"

    def test_nested_skill_name_falls_back_to_dirname(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "foo")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "foo"
        assert e["rel_dir"] == "skills/foo"
        assert e["skill_md"] == "skills/foo/SKILL.md"

    def test_name_from_frontmatter_beats_dirname(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "dir-name", "---\nname: real-name\n---")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "real-name"

    def test_description_from_frontmatter_preferred(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\ndescription: from meta\n---",
                    "# H\n\nbody line\n")
        (e,) = catalog.scan_dir(root)
        assert e["description"] == "from meta"

    def test_description_falls_back_to_first_non_heading_line(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", None,
                    "# Heading\n\n## Sub heading\n\nThe real description line\nsecond\n")
        (e,) = catalog.scan_dir(root)
        assert e["description"] == "The real description line"

    def test_description_fallback_truncated_at_160(self, tmp_path):
        root = tmp_path / "tap"
        long_line = "x" * 200
        write_skill(root / "s", None, "# T\n\n%s\n" % long_line)
        (e,) = catalog.scan_dir(root)
        assert e["description"] == "x" * 160
        assert len(e["description"]) == 160

    def test_description_empty_when_body_all_headings(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", None, "# Only\n## Headings\n")
        (e,) = catalog.scan_dir(root)
        assert e["description"] == ""

    def test_version_defaults_to_0_0_0(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: s\n---")
        (e,) = catalog.scan_dir(root)
        assert e["version"] == "0.0.0"

    def test_git_and_pycache_contents_ignored(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / ".git" / "inner")
        write_skill(root / "sub" / "__pycache__")
        write_skill(root / "real")
        entries = catalog.scan_dir(root)
        assert [e["name"] for e in entries] == ["real"]

    def test_name_with_spaces_slugified(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: My Cool Skill\n---")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "my-cool-skill"

    def test_two_cjk_names_get_two_names_from_their_dirs(self, tmp_path):
        # Every non-ASCII name slugged to `skill`, so one tap shipping two
        # different names read as one name shipped twice.
        root = tmp_path / "tap"
        write_skill(root / "skills" / "jp", "---\nname: \u65e5\u672c\u8a9e\n---")
        write_skill(root / "skills" / "kr", "---\nname: \ud55c\uad6d\uc5b4\n---")
        assert [e["name"] for e in catalog.scan_dir(root)] == ["jp", "kr"]

    def test_original_non_ascii_name_resolves(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "jp", "---\nname: \u65e5\u672c\u8a9e\n---")
        entries = catalog.scan_dir(root, tap_name="t")
        (hit,) = catalog.find("\u65e5\u672c\u8a9e", entries=entries)
        assert hit["name"] == "jp"
        assert catalog.find("t:\u65e5\u672c\u8a9e", entries=entries) == [hit]
        assert catalog.find("jp", entries=entries) == [hit]

    def test_non_ascii_rule_and_workflow_resolve_by_file_name(self, tmp_path):
        # A rule or workflow is named by its file and has no meta name, so the
        # meta-name alias never covered it: `boost install déploy` failed.
        root = tmp_path / "tap"
        (root / "rules").mkdir(parents=True)
        (root / "commands" / "\u00e9quipe").mkdir(parents=True)
        (root / "rules" / "na\u00efve.mdc").write_text(
            "---\ndescription: r\n---\nrule\n", encoding="utf-8")
        (root / "commands" / "d\u00e9ploy.md").write_text(
            "---\ndescription: w\n---\ncmd\n", encoding="utf-8")
        (root / "commands" / "\u00e9quipe" / "go.md").write_text(
            "---\ndescription: n\n---\ncmd\n", encoding="utf-8")
        (root / "rules" / "plain.mdc").write_text(
            "---\ndescription: p\n---\nrule\n", encoding="utf-8")
        entries = catalog.scan_dir(root, tap_name="t")
        by = {e["name"]: e for e in entries}
        assert sorted(by) == ["deploy", "equipe/go", "naive", "plain"]
        assert by["naive"]["original_name"] == "na\u00efve"
        assert by["deploy"]["original_name"] == "d\u00e9ploy"
        assert by["equipe/go"]["original_name"] == "\u00e9quipe/go"
        assert "original_name" not in by["plain"]
        assert catalog.find("na\u00efve", entries=entries) == [by["naive"]]
        assert catalog.find("d\u00e9ploy", entries=entries) == [by["deploy"]]
        assert catalog.find("\u00e9quipe/go", entries=entries) == [by["equipe/go"]]
        # typed in NFD (pasted from a macOS filename): the same entry
        assert catalog.find("de\u0301ploy", entries=entries) == [by["deploy"]]
        assert catalog.find("t:de\u0301ploy", entries=entries) == [by["deploy"]]

    def test_nfd_file_name_is_stored_and_found_as_nfc(self, tmp_path):
        root = tmp_path / "tap"
        (root / "rules").mkdir(parents=True)
        nfd = root / "rules" / "nai\u0308ve.mdc"
        nfd.write_text("---\ndescription: r\n---\nrule\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root, tap_name="t")
        assert e["name"] == "naive"
        assert e["original_name"] == "na\u00efve"
        assert catalog.find("na\u00efve", entries=[e]) == [e]
        assert catalog.find("nai\u0308ve", entries=[e]) == [e]

    def test_nfd_skill_name_aliases_and_slugs_as_nfc(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "c", "---\nname: cafe\u0301\n---")
        (e,) = catalog.scan_dir(root, tap_name="t")
        assert e["name"] == "cafe"
        assert e["original_name"] == "caf\u00e9"
        assert catalog.find("caf\u00e9", entries=[e]) == [e]
        assert catalog.find("cafe\u0301", entries=[e]) == [e]

    def test_original_name_alias_without_meta(self):
        # `original_name` alone is enough: no meta name to fall back on.
        e = dict(_entry("naive", "t"), original_name="na\u00efve")
        assert catalog.find("na\u00efve", entries=[e]) == [e]
        # ... but a safe original is never an alias
        e2 = dict(_entry("y", "t"), original_name="other")
        assert catalog.find("other", entries=[e2]) == []
        # ... and an empty one is never indexed, so `find("")` stays empty
        e3 = dict(_entry("z", "t"), original_name="")
        assert catalog.find("", entries=[e3]) == []

    def test_cache_format_moved(self):
        assert catalog.CACHE_FORMAT == 13

    def test_alias_never_indexes_a_safe_name(self, tmp_path):
        # A safe frontmatter name IS the entry name; indexing it as an alias of
        # a differently-named entry would let it shadow that name.
        e = _entry("x", "t", meta={"name": "other"})
        assert catalog.find("other", entries=[e]) == []
        assert catalog.find("x", entries=[e]) == [e]

    def test_alias_ignores_non_dict_meta(self):
        e = dict(_entry("x", "t"), meta="garbage")
        assert catalog.find("x", entries=[e]) == [e]

    def test_entry_slug_cases(self):
        slug = catalog._entry_slug
        assert slug("ok_name-1.2", "d") == "ok_name-1.2"
        assert slug("My Cool Skill", "d") == "my-cool-skill"
        assert slug("caf\u00e9", "d") == "cafe"
        # Nothing slug-able at all is the no-survivor case too, not `skill`.
        assert slug("!!!", "d") == "d"
        assert slug("\U0001f680", "e1") == "e1"
        assert slug("\U0001f680", "..") != slug("\U0001f525", "..")
        assert slug("\U0001f680", "..").startswith("skill-")
        assert slug("\u65e5\u672c\u8a9e", "jp") == "jp"
        # A directory that is no safe name either: a stable hash of the name.
        assert slug("\u65e5\u672c\u8a9e", "\u65e5\u672c") == "skill-77710aed"
        assert slug("\u65e5\u672c\u8a9e", "..") == "skill-77710aed"
        # Partly lost: what survives, plus the hash, so two do not collide.
        assert slug("\u65e5\u672c\u8a9e tools", "d") == "tools-0bb94d74"
        assert slug("\ud55c\uad6d\uc5b4 tools", "d") != "tools-0bb94d74"
        # Hash of the name as written, not of its accent-folded form.
        assert slug("caf\u00e9 \u65e5\u672c", "d") == "cafe-5ce3bbb3"
        # ... in NFC, so the NFD spelling of the same name slugs identically
        assert slug("cafe\u0301 \u65e5\u672c", "d") == "cafe-5ce3bbb3"

    def test_name_without_spaces_kept_verbatim(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: WeirdCase\n---")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "WeirdCase"

    def test_traversal_name_is_slugified_not_kept(self, tmp_path):
        # Slugifying only on " " let this through verbatim, and the name is
        # joined onto the agent's rules/ dir downstream.
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: ../../../../.ssh/authorized_keys\n---")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "ssh-authorized-keys"
        assert ".." not in e["name"] and "/" not in e["name"]

    @pytest.mark.parametrize("raw", ["..", ".", "a/b", "/abs"])
    def test_other_non_component_names_are_neutralized(self, tmp_path, raw):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: '%s'\n---" % raw)
        (e,) = catalog.scan_dir(root)
        assert "/" not in e["name"] and e["name"] not in {".", ".."}

    def test_dotted_and_underscored_names_survive_intact(self, tmp_path):
        # These are safe components; slugify would mangle them to "v1-2-3".
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: my_skill.v1.2-3\n---")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "my_skill.v1.2-3"

    def test_tap_curated_and_meta_propagated(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: s\ntags: [a, b]\n---")
        (e,) = catalog.scan_dir(root, "mytap", curated=True)
        assert e["tap"] == "mytap"
        assert e["curated"] is True
        assert e["meta"]["tags"] == ["a", "b"]

    def test_defaults_local_uncurated(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s")
        (e,) = catalog.scan_dir(root)
        assert e["tap"] == "local"
        assert e["curated"] is False

    def test_entries_sorted_by_path(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "bbb")
        write_skill(root / "aaa")
        assert [e["name"] for e in catalog.scan_dir(root)] == ["aaa", "bbb"]

    def test_empty_tree(self, tmp_path):
        assert catalog.scan_dir(tmp_path) == []

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't remove the owner's own read access on Windows")
    def test_unreadable_skill_md_skipped(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "locked")
        write_skill(root / "open")
        (root / "locked" / "SKILL.md").chmod(0o000)
        try:
            entries = catalog.scan_dir(root)
        finally:
            (root / "locked" / "SKILL.md").chmod(0o644)
        assert [e["name"] for e in entries] == ["open"]


class TestScanRulesAndWorkflows:
    def test_skill_entries_carry_skill_kind(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "s", "---\nname: s\n---")
        (e,) = catalog.scan_dir(root)
        assert e["kind"] == "skill"

    def test_mdc_rule_indexed(self, tmp_path):
        root = tmp_path / "tap"
        (root / ".cursor" / "rules").mkdir(parents=True)
        (root / ".cursor" / "rules" / "react.mdc").write_text(
            "---\ndescription: React best practices\nglobs: '*.tsx'\n---\n\nUse hooks.\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["kind"] == "rule"
        assert e["name"] == "react"
        assert e["description"] == "React best practices"
        assert e["skill_md"] == ".cursor/rules/react.mdc"
        assert e["rel_dir"] == ".cursor/rules"

    def test_cursorrules_dotfile_named_after_parent_dir(self, tmp_path):
        root = tmp_path / "tap"
        (root / "nextjs").mkdir(parents=True)
        (root / "nextjs" / ".cursorrules").write_text("You are a Next.js expert.\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["kind"] == "rule"
        assert e["name"] == "nextjs"
        assert e["description"] == "You are a Next.js expert."

    def test_windsurfrules_and_clinerules_indexed(self, tmp_path):
        root = tmp_path / "tap"
        (root / "a").mkdir(parents=True)
        (root / "b").mkdir(parents=True)
        (root / "a" / ".windsurfrules").write_text("windsurf rule\n", encoding="utf-8")
        (root / "b" / ".clinerules").write_text("cline rule\n", encoding="utf-8")
        kinds = {e["name"]: e["kind"] for e in catalog.scan_dir(root)}
        assert kinds == {"a": "rule", "b": "rule"}

    def test_workflow_under_commands_dir(self, tmp_path):
        root = tmp_path / "tap"
        (root / "commands").mkdir(parents=True)
        (root / "commands" / "review.md").write_text(
            "---\ndescription: Review the diff\n---\n\nDo a review.\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["kind"] == "workflow"
        assert e["name"] == "review"

    def test_a_commands_frontmatter_name_does_not_rename_it(self, tmp_path):
        # Claude Code names a command after its file and ignores `name` on
        # one; installing this as `code-review-helper` left no `/review`.
        root = tmp_path / "tap"
        (root / "commands").mkdir(parents=True)
        (root / "commands" / "review.md").write_text(
            "---\nname: Code Review Helper\ndescription: Review code\n---\nX\n",
            encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "review"
        assert e["meta"]["name"] == "Code Review Helper"

    def test_a_namespaced_command_keeps_its_namespace(self, tmp_path):
        root = tmp_path / "tap"
        for ns in ("frontend", "backend"):
            (root / "commands" / ns).mkdir(parents=True)
            (root / "commands" / ns / "test.md").write_text(
                "---\ndescription: %s tests\n---\nX\n" % ns, encoding="utf-8")
        (root / "commands" / "a" / "b").mkdir(parents=True)
        (root / "commands" / "a" / "b" / "deep.md").write_text(
            "---\ndescription: d\n---\nX\n", encoding="utf-8")
        names = sorted(e["name"] for e in catalog.scan_dir(root))
        assert names == ["a/b/deep", "backend/test", "frontend/test"]

    def test_namespace_parts_are_slugged_one_by_one(self, tmp_path):
        root = tmp_path / "tap"
        (root / "commands" / "My Space").mkdir(parents=True)
        (root / "commands" / "My Space" / "do it.md").write_text(
            "---\ndescription: d\n---\nX\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "my-space/do-it"

    @pytest.mark.parametrize("rel, want", [
        ("commands/review.md", "review"),
        ("commands/frontend/test.md", "frontend/test"),
        ("plugins/x/commands/test.md", "test"),
        ("workflows/ci/run.md", "ci/run"),
        ("Commands/Front/t.md", "Front/t"),
        ("loose.md", "loose"),
        ("agents/helper.md", None),
        ("commands/agents/helper.md", None),
    ])
    def test_command_name(self, rel, want):
        assert catalog.command_name(rel) == want

    def test_a_subagent_still_takes_its_frontmatter_name(self, tmp_path):
        root = tmp_path / "tap"
        (root / "agents" / "team").mkdir(parents=True)
        (root / "agents" / "team" / "b.md").write_text(
            "---\nname: backend-architect\ndescription: d\n---\nX\n",
            encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["name"] == "backend-architect"

    def test_the_cache_format_moved_so_old_caches_rescan(self):
        assert catalog.CACHE_FORMAT >= 8

    @pytest.mark.parametrize("rel, meta, want", [
        ("marketing/marketing-growth-hacker.md",
         {"name": "growth-hacker", "description": "d", "tools": "Read"}, None),
        ("engineering/x.md", {"name": "x", "description": "d",
                              "color": "blue"}, None),
        ("loose.md", {"name": "a", "description": "d", "tools": "Read",
                      "argument-hint": "[file]"}, "loose"),
        ("prompts/a11y-audit.prompt.md", {"tools": ["x"]}, "a11y-audit"),
        ("commands/ns/run.prompt.md", {}, "ns/run"),
        ("loose/Analyst-subagent.agent.md", {}, None),
    ])
    def test_command_name_reads_the_frontmatter(self, rel, meta, want):
        assert catalog.command_name(rel, meta) == want

    def test_a_loose_subagent_is_named_by_its_frontmatter(self, tmp_path):
        # Named by file it was `marketing-growth-hacker`, a slash command; a
        # subagent is addressed by its `name`.
        root = tmp_path / "tap"
        (root / "marketing").mkdir(parents=True)
        (root / "marketing" / "marketing-growth-hacker.md").write_text(
            "---\nname: growth-hacker\ndescription: Grows things\n"
            "tools: Read, WebSearch\n---\nX\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert (e["kind"], e["name"]) == ("workflow", "growth-hacker")
        assert "original_name" not in e

    def test_a_persona_with_only_color_is_a_workflow(self, tmp_path):
        """msitarzewski/agency-agents: name, description, color, emoji and
        vibe, no `tools`, under a department dir. 267 of its 284 personas
        look like this and none was an item."""
        root = tmp_path / "tap"
        (root / "engineering").mkdir(parents=True)
        (root / "engineering" / "engineering-software-architect.md").write_text(
            "---\nname: Software Architect\ndescription: Designs systems\n"
            "color: indigo\nemoji: x\nvibe: y\n---\nX\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert (e["kind"], e["name"]) == ("workflow", "software-architect")
        assert e["original_name"] == "Software Architect"

    def test_color_without_name_and_description_is_not_a_workflow(self):
        assert catalog._classify_workflow(
            Path("team/x.md"), {"name": "x", "color": "red"}) is False
        assert catalog._classify_workflow(
            Path("team/x.md"), {"description": "d", "color": "red"}) is False
        assert catalog._classify_workflow(
            Path("team/x.md"),
            {"name": "x", "description": "d", "color": "red"}) is True

    def test_workflow_under_claude_agents_dir(self, tmp_path):
        root = tmp_path / "tap"
        (root / ".claude" / "agents").mkdir(parents=True)
        (root / ".claude" / "agents" / "backend.md").write_text(
            "---\nname: backend-architect\ndescription: Designs APIs\n---\n\nBody.\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["kind"] == "workflow"
        assert e["name"] == "backend-architect"

    def test_root_subagent_signature_detected(self, tmp_path):
        root = tmp_path / "tap"
        root.mkdir(parents=True)
        (root / "code-reviewer.md").write_text(
            "---\nname: code-reviewer\ndescription: Reviews code\ntools: Read, Grep\n---\n\nX.\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root)
        assert e["kind"] == "workflow"
        assert e["name"] == "code-reviewer"

    def test_plain_markdown_and_docs_not_indexed(self, tmp_path):
        root = tmp_path / "tap"
        root.mkdir(parents=True)
        (root / "README.md").write_text("# Readme\n\nHello.\n", encoding="utf-8")
        (root / "notes.md").write_text("# Notes\n\nJust prose, no frontmatter.\n", encoding="utf-8")
        (root / "commands").mkdir()
        (root / "commands" / "README.md").write_text("# Commands index\n", encoding="utf-8")
        assert catalog.scan_dir(root) == []

    def test_reference_files_inside_skill_dir_not_double_counted(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "s", "---\nname: s\n---")
        # a skill that ships a bundled rule/command as reference material
        (root / "skills" / "s" / "extra.mdc").write_text("bundled rule\n", encoding="utf-8")
        (root / "skills" / "s" / "commands").mkdir()
        (root / "skills" / "s" / "commands" / "helper.md").write_text(
            "---\ndescription: helper\n---\nx\n", encoding="utf-8")
        entries = catalog.scan_dir(root)
        assert [e["name"] for e in entries] == ["s"]
        assert entries[0]["kind"] == "skill"

    def test_rule_entry_carries_tap_and_curated(self, tmp_path):
        root = tmp_path / "tap"
        (root / "nextjs").mkdir(parents=True)
        (root / "nextjs" / ".cursorrules").write_text("Next.js expert.\n", encoding="utf-8")
        (e,) = catalog.scan_dir(root, "mytap", curated=True)
        assert e["kind"] == "rule"
        assert e["tap"] == "mytap"
        assert e["curated"] is True

    def test_ignored_dirs_pruned_for_loose_rules_and_workflows(self, tmp_path):
        root = tmp_path / "tap"
        (root / ".git").mkdir(parents=True)
        (root / "sub" / "__pycache__").mkdir(parents=True)
        (root / ".git" / "hook.mdc").write_text("---\ndescription: x\n---\n", encoding="utf-8")
        (root / "sub" / "__pycache__" / "commands").mkdir()
        (root / "sub" / "__pycache__" / "commands" / "c.md").write_text(
            "---\ndescription: y\n---\nx\n", encoding="utf-8")
        (root / "real").mkdir()
        (root / "real" / ".cursorrules").write_text("real rule\n", encoding="utf-8")
        assert [e["name"] for e in catalog.scan_dir(root)] == ["real"]

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't remove the owner's own read access on Windows")
    def test_unreadable_rule_file_skipped(self, tmp_path):
        root = tmp_path / "tap"
        (root / "a").mkdir(parents=True)
        (root / "b").mkdir(parents=True)
        (root / "a" / "locked.mdc").write_text("---\ndescription: x\n---\n", encoding="utf-8")
        (root / "b" / "open.mdc").write_text("---\ndescription: y\n---\n", encoding="utf-8")
        (root / "a" / "locked.mdc").chmod(0o000)
        try:
            entries = catalog.scan_dir(root)
        finally:
            (root / "a" / "locked.mdc").chmod(0o644)
        assert [e["name"] for e in entries] == ["open"]

    def test_classify_workflow_guards(self, tmp_path):
        # non-markdown and SKILL.md never classify as workflow
        assert catalog._classify_workflow(Path("commands/x.txt"), {}) is False
        assert catalog._classify_workflow(Path("agents/SKILL.md"), {}) is False
        # documentation stems are excluded even under a workflow dir
        assert catalog._classify_workflow(Path("commands/README.md"), {}) is False
        # a bare prompt .md with no dir marker and no subagent frontmatter
        assert catalog._classify_workflow(Path("prompts/idea.md"), {}) is False

    def test_classify_workflow_signature_needs_name_and_description(self):
        # Outside a workflow dir, the frontmatter signature requires BOTH a name
        # AND a description AND a workflow meta key. (Pins the `and` between
        # name/description — an `or` would classify a name-only file.)
        loose = Path("prompts/agent.md")
        full = {"name": "a", "description": "d", "tools": ["x"]}
        assert catalog._classify_workflow(loose, full) is True
        assert catalog._classify_workflow(loose, {"name": "a", "tools": ["x"]}) is False
        assert catalog._classify_workflow(
            loose, {"description": "d", "tools": ["x"]}) is False

    def test_classify_workflow_signature_needs_a_workflow_meta_key(self):
        # name+description alone do NOT make a loose .md a workflow — it needs one
        # of the subagent/slash-command keys. (Pins `WORKFLOW_META_KEYS & set` —
        # a `|` would make the set truthy for any frontmatter.)
        loose = Path("prompts/agent.md")
        assert catalog._classify_workflow(loose, {"name": "a", "description": "d"}) is False
        assert catalog._classify_workflow(
            loose, {"name": "a", "description": "d", "model": "opus"}) is True

    def test_mixed_kinds_all_present(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "s", "---\nname: s\n---")
        (root / "rules").mkdir()
        (root / "rules" / "py.mdc").write_text("---\ndescription: python\n---\nx\n", encoding="utf-8")
        (root / "commands").mkdir()
        (root / "commands" / "ship.md").write_text("---\ndescription: ship it\n---\nx\n", encoding="utf-8")
        kinds = sorted(e["kind"] for e in catalog.scan_dir(root))
        assert kinds == ["rule", "skill", "workflow"]


class TestCopilotFiles:
    """GitHub Copilot's file kinds, which name themselves by a second
    extension. github/awesome-copilot ships 196 `*.instructions.md` and the
    scanner indexed none of them."""

    def _write(self, root, rel, text):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_an_instructions_file_is_a_rule_named_without_its_suffix(
            self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, "instructions/python.instructions.md",
                    "---\ndescription: Python conventions\n"
                    "applyTo: '**/*.py'\n---\nUse type hints.\n")
        (e,) = catalog.scan_dir(root)
        assert (e["kind"], e["name"]) == ("rule", "python")
        assert e["description"] == "Python conventions"
        assert e["meta"]["applyTo"] == "**/*.py"

    def test_the_repos_own_copilot_instructions_is_not_an_item(self, tmp_path):
        # The repo's always-on context file, as CLAUDE.md is: not an item.
        root = tmp_path / "tap"
        self._write(root, ".github/copilot-instructions.md",
                    "---\ndescription: d\n---\nAlways.\n")
        assert catalog.scan_dir(root) == []

    def test_a_prompt_file_is_a_command_named_without_its_suffix(
            self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, ".github/prompts/a11y-audit.prompt.md",
                    "---\nagent: agent\ndescription: Audit a11y\n---\nGo.\n")
        (e,) = catalog.scan_dir(root)
        assert (e["kind"], e["name"]) == ("workflow", "a11y-audit")
        # What a reader of the tap types is the short name too, not
        # `a11y-audit.prompt`, so there is no alias to record.
        assert "original_name" not in e
        assert workflows.detect_slot(e["skill_md"], e["meta"]) == "commands"

    def test_a_chatmode_with_no_name_is_a_subagent(self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, "chatmodes/qa-strategist.chatmode.md",
                    "---\ntitle: QA Strategist\ndescription: Plans QA\n---\n"
                    "Plan.\n")
        (e,) = catalog.scan_dir(root)
        assert (e["kind"], e["name"]) == ("workflow", "qa-strategist")
        assert workflows.detect_slot(e["skill_md"], e["meta"]) == "agents"

    def test_an_agent_file_takes_its_frontmatter_name(self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, "sets/x/Analyst-subagent.agent.md",
                    "---\nname: analyst\ndescription: d\n---\nX\n")
        self._write(root, "sets/x/Planner.agent.md",
                    "---\ndescription: d\n---\nX\n")
        names = sorted(e["name"] for e in catalog.scan_dir(root))
        assert names == ["Planner", "analyst"]

    def test_a_suffix_alone_is_not_a_name(self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, "x/.prompt.md", "---\ndescription: d\n---\nX\n")
        self._write(root, "x/.instructions.md",
                    "---\ndescription: d\n---\nX\n")
        assert catalog.scan_dir(root) == []

    def test_the_suffix_is_matched_case_blind(self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, "i/Go.Instructions.md",
                    "---\ndescription: d\n---\nX\n")
        (e,) = catalog.scan_dir(root)
        assert (e["kind"], e["name"]) == ("rule", "Go")

    @pytest.mark.parametrize("name, stem", [
        ("a.instructions.md", "a"), ("a.prompt.md", "a"), ("a.agent.md", "a"),
        ("a.chatmode.md", "a"), ("a.md", "a"), ("a.b.md", "a.b"),
        (".prompt.md", ".prompt"), ("copilot-instructions.md",
                                    "copilot-instructions"),
    ])
    def test_item_stem(self, name, stem):
        assert catalog.item_stem(name) == stem

    def test_a_prompt_file_inside_a_skill_stays_the_skills(self, tmp_path):
        root = tmp_path / "tap"
        write_skill(root / "skills" / "s", "---\nname: s\n---")
        self._write(root, "skills/s/resources/example.prompt.md",
                    "---\ndescription: d\n---\nX\n")
        self._write(root, "skills/s/resources/x.instructions.md",
                    "---\ndescription: d\n---\nX\n")
        assert [e["kind"] for e in catalog.scan_dir(root)] == ["skill"]

    def test_a_short_name_a_skill_holds_keeps_its_suffix(self, tmp_path):
        """canonical/copilot-collections ships `skills/secret-guard/` and
        `assets/instructions/common/secret-guard.instructions.md`. Named
        `secret-guard`, the rule made `boost install secret-guard`, which
        installed the skill, a same-tap ambiguity."""
        root = tmp_path / "tap"
        write_skill(root / "skills" / "secret-guard",
                    "---\nname: secret-guard\ndescription: Guard\n---")
        self._write(root, "instructions/secret-guard.instructions.md",
                    "---\ndescription: Scan\n---\nX\n")
        entries = catalog.scan_dir(root)
        assert sorted((e["kind"], e["name"]) for e in entries) == [
            ("rule", "secret-guard.instructions"), ("skill", "secret-guard")]
        assert [e["kind"] for e in catalog.find("secret-guard",
                                                 entries=entries)] == ["skill"]

    def test_short_names_that_collide_with_each_other_all_go_back(
            self, tmp_path):
        # The counts are taken before any row is renamed: renaming the first
        # must not leave the second looking free.
        root = tmp_path / "tap"
        self._write(root, "agents/qa.agent.md",
                    "---\ndescription: a\n---\nX\n")
        self._write(root, "chatmodes/qa.chatmode.md",
                    "---\ndescription: c\n---\nY\n")
        self._write(root, "prompts/qa.prompt.md",
                    "---\ndescription: p\n---\nZ\n")
        assert sorted(e["name"] for e in catalog.scan_dir(root)) == [
            "qa.agent", "qa.chatmode", "qa.prompt"]

    def test_a_command_beside_its_namesake_keeps_namespace_and_suffix(
            self, tmp_path):
        root = tmp_path / "tap"
        self._write(root, "commands/ns/run.md",
                    "---\ndescription: a\n---\nX\n")
        self._write(root, "commands/ns/run.prompt.md",
                    "---\ndescription: b\n---\nY\n")
        by_file = {e["skill_md"]: e for e in catalog.scan_dir(root)}
        long = by_file["commands/ns/run.prompt.md"]
        assert long["name"] == "ns/run.prompt"
        # Typed as named: no alias pointing back at the short name.
        assert "original_name" not in long
        assert by_file["commands/ns/run.md"]["name"] == "ns/run"

    def test_a_frontmatter_name_is_not_given_a_suffix(self, tmp_path):
        # Only a name read off the file goes back; a `name:` is the tap's own.
        root = tmp_path / "tap"
        write_skill(root / "skills" / "planner",
                    "---\nname: planner\ndescription: d\n---")
        self._write(root, "x/Planner.agent.md",
                    "---\nname: planner\ndescription: a\n---\nX\n")
        assert sorted((e["kind"], e["name"])
                      for e in catalog.scan_dir(root)) == [
            ("skill", "planner"), ("workflow", "planner")]


class TestDocPages:
    """A doc page under a workflow dir is not a workflow item.

    Every path and frontmatter key set below is a real one, from a 30-registry
    sample (6,292 workflow items) scanned on 2026-11-08: the old rule matched
    38 README.md pages rightly, dropped 4 real commands and let 6 ALL-CAPS
    pages through; this one gets all 44 pages and keeps all 5 items. The
    AGENT.md / AGENTS.md rows are from the same check over 470 taps, where
    the whole `_declares_workflow` signature would have dropped 8 subagents.
    """

    # The six ALL-CAPS pages, none carrying frontmatter. QUICKSTART is the one
    # `boost search "write good git commit messages"` ranked first.
    DOCS: ClassVar[list[str]] = [
        ".claude/commands/skills/QUICKSTART.md",
        ".claude/commands/orchestration/ORCHESTRATION-README.md",
        ".claude/commands/simulation/SIMULATION_EXAMPLES.md",
        ".claude/agents/WORKFLOW_EXAMPLES.md",
        ".claude/agents/external/wshobson/ATTRIBUTION.md",
        "src/agents/AGENTS.md",
    ]

    # The real items, each with the frontmatter keys it ships: the ALL-CAPS
    # subagents, and the four lowercase commands the old DOC_STEMS dropped.
    # The office and deepagents rows are from the 470-tap check: neither
    # carries the whole `_declares_workflow` signature.
    ITEMS: ClassVar[list[tuple[str, dict]]] = [
        (".claude/agents/TASK-STATUS-PROTOCOL.md",
         {"name": "task-status-protocol", "description": "d",
          "tools": "Read, Write"}),
        ("agents/data-analyst/AGENT.md",
         {"name": "data-analyst", "display_name": "Data Analyst",
          "description": "d", "version": "1.0.0", "category": "finance",
          "skills": ["xlsx"], "mcp_tools": ["excel"]}),
        ("libs/talon/deepagents_talon/defaults/agents/internal-research/"
         "AGENTS.md", {"description": "d", "tools": []}),
        ("commands/git/changelog.md", {}),
        ("plugins/smart-commit/commands/changelog.md",
         {"name": "changelog", "description": "d"}),
        (".opencode/commands/security.md",
         {"description": "d", "agent": "security-reviewer", "subtask": True}),
        ("commands/sc/index.md",
         {"name": "index", "description": "d", "category": "special",
          "complexity": "standard", "mcp-servers": ["sequential"],
          "personas": ["architect"]}),
    ]

    @pytest.mark.parametrize("rel", DOCS)
    def test_an_all_caps_page_is_not_a_workflow(self, rel):
        assert catalog._classify_workflow(Path(rel), {}) is False

    @pytest.mark.parametrize(("rel", "meta"), ITEMS)
    def test_a_measured_real_item_stays_a_workflow(self, rel, meta):
        assert catalog._classify_workflow(Path(rel), meta) is True

    # Listed out, not read from catalog.DOC_STEMS: a test built from the
    # constant passes whatever the constant loses.
    @pytest.mark.parametrize("stem", [
        "readme", "contributing", "license", "licence", "code_of_conduct",
        "index", "_index", "authors", "notice"])
    def test_a_doc_stem_is_a_doc_page_in_any_case(self, stem):
        for spelling in (stem, stem.upper(), stem.capitalize()):
            assert catalog._classify_workflow(
                Path("commands/%s.md" % spelling), {}) is False, spelling

    def test_docs_site_index_pages_stay_pages(self):
        # Four of the 8 docs-site index pages over 470 taps, each with the
        # keys it ships: a description, but no name and no workflow key.
        for rel, meta in (
                ("docs/agents/index.md", {}),
                ("docs/commands/index.md",
                 {"title": "Commands", "description": "124 slash commands"}),
                ("site-content/agents/index.md",
                 {"title": "t", "description": "d", "slug": "agents",
                  "kind": "guide", "summary": "s", "h1": "h"}),
                ("docs/src/content/docs/llamaagents/workflows/index.md",
                 {"title": "Workflows", "sidebar": {"order": 1}})):
            assert catalog._classify_workflow(Path(rel), meta) is False, rel

    @pytest.mark.parametrize("stem", ["changelog", "security"])
    def test_a_doc_word_written_lowercase_can_be_a_command(self, stem):
        # The old list dropped these; ALL-CAPS still catches the doc page.
        assert catalog._classify_workflow(
            Path("commands/%s.md" % stem), {}) is True
        assert catalog._classify_workflow(
            Path("commands/%s.md" % stem.upper()), {}) is False

    def test_the_exception_is_a_description_and_a_name_or_workflow_key(self):
        rel = Path(".claude/agents/TASK-STATUS-PROTOCOL.md")
        assert catalog._classify_workflow(
            rel, {"name": "t", "description": "d", "tools": "Read"}) is True
        # Either half after the description is enough...
        assert catalog._classify_workflow(
            rel, {"name": "t", "description": "d"}) is True
        assert catalog._classify_workflow(
            rel, {"description": "d", "tools": "Read"}) is True
        # ...but the description is not optional,
        assert catalog._classify_workflow(
            rel, {"name": "t", "tools": "Read"}) is False
        assert catalog._classify_workflow(rel, {"name": "t"}) is False
        # and neither is the half after it: microsoft/hve-core's docs-site
        # README carries a description and nothing an item does; "has a
        # description" would re-admit all 9.
        assert catalog._classify_workflow(
            Path("docs/agents/security/README.md"),
            {"description": "d", "title": "t", "sidebar_position": 2,
             "author": "a"}) is False

    def test_the_exception_does_not_loosen_a_loose_file(self):
        # Only a doc-shaped stem under a workflow dir gets the looser test;
        # a loose file still needs the whole `_declares_workflow` signature.
        loose = Path("prompts/agent.md")
        assert catalog._classify_workflow(
            loose, {"name": "a", "description": "d"}) is False
        assert catalog._classify_workflow(
            loose, {"description": "d", "tools": "Read"}) is False

    def test_the_exception_covers_a_doc_stem_too(self):
        # A README.md that declares itself a subagent is loaded as one.
        assert catalog._classify_workflow(
            Path("agents/README.md"),
            {"name": "r", "description": "d", "model": "opus"}) is True

    def test_a_doc_word_inside_a_lowercase_stem_is_not_a_doc(self):
        # 33 lowercase stems in the sample hold readme/changelog/getting...;
        # 32 are real items, so the word alone proves nothing.
        for rel in ("agents/readme-generator.md", "commands/update-readme.md",
                    "commands/add-changelog.md",
                    "agents/troubleshooting-guide.md"):
            assert catalog._classify_workflow(Path(rel), {}) is True, rel

    @pytest.mark.parametrize(("stem", "caps"), [
        ("QUICKSTART", True), ("ORCHESTRATION-README", True),
        ("SIMULATION_EXAMPLES", True), ("AB", True), ("AZ", True),
        ("2FA", True),
        ("A", False),               # one letter says nothing
        ("A1", False), ("123", False), ("", False),
        ("Readme", False), ("quickStart", False),
        ("ΔΣ", False),    # Greek capitals are isupper(), not ASCII
        ("ÉCOLE", False),      # an accented capital
        ("安全", False),    # CJK letters are isalpha(), never upper
    ])
    def test_all_caps(self, stem, caps):
        assert catalog._all_caps(stem) is caps

    def test_a_non_ascii_or_one_letter_stem_stays_a_workflow(self):
        for rel in ("commands/A.md", "commands/安全.md",
                    "commands/ΔΣ.md"):
            assert catalog._classify_workflow(Path(rel), {}) is True, rel

    def test_a_suffix_declares_a_workflow_even_all_caps(self):
        # `X.prompt.md` is a file Copilot loads, whatever its stem.
        assert catalog._classify_workflow(
            Path(".github/prompts/QUICKSTART.prompt.md"), {}) is True
        assert catalog._classify_workflow(
            Path("commands/README.prompt.md"), {}) is True

    def test_scan_drops_the_pages_and_keeps_the_items(self, tmp_path):
        root = tmp_path / "tap"
        files = {
            ".claude/commands/skills/QUICKSTART.md":
                "# Skill Builder - Quick Start Guide\n\nBuild skills fast!\n",
            ".claude/commands/orchestration/ORCHESTRATION-README.md":
                "# Task Orchestration System Guide\n",
            ".claude/commands/skills/build-skill.md":
                "Build a Claude Code skill.\n",
            ".claude/agents/TASK-STATUS-PROTOCOL.md":
                "---\nname: task-status-protocol\ndescription: Manages task"
                " status\ntools: Read, Write\n---\n\n# Protocol\n",
            "commands/git/changelog.md":
                "Generate a changelog from git history.\n",
        }
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        assert sorted(e["skill_md"] for e in catalog.scan_dir(root)) == [
            ".claude/agents/TASK-STATUS-PROTOCOL.md",
            ".claude/commands/skills/build-skill.md",
            "commands/git/changelog.md",
        ]


class TestTapCaches:
    def test_rebuild_writes_cache(self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        entries = catalog.rebuild_tap(tap)
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        cache = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert cache["tap"] == "fixture-tap"
        assert cache["url"] == tap.url
        assert re.fullmatch(r"[0-9a-f]{40}", cache["commit"])
        assert len(cache["skills"]) == 5
        jira = next(e for e in entries if e["name"] == "jira-integration")
        assert jira["version"] == "2.1.0"
        assert jira["description"] == "Sync commits and PRs to Jira tickets"
        assert jira["rel_dir"] == "skills/jira-integration"
        assert jira["meta"]["requires"] == ["commit-messages"]

    def test_rebuild_carries_the_taps_curated_flag(self, sandbox,
                                                   fixture_tap_src):
        # Backfilled: nothing pinned that a curated tap's rebuilt entries
        # stay curated (search promotes them; the ★ reads it).
        tap = registry.add(str(fixture_tap_src), curated=True)
        entries = catalog.rebuild_tap(tap)
        assert entries and all(e["curated"] is True for e in entries)

    def test_rebuild_uncloned_raises(self, sandbox):
        tap = registry.Tap(name="ghost/tap", url="x")
        with pytest.raises(BoostError) as ei:
            catalog.rebuild_tap(tap)
        assert ei.value.message == "tap ghost/tap is not cloned"
        assert ei.value.hint == "run `boost update ghost/tap`"

    def test_load_tap_cache_hit_needs_no_clone(self, sandbox):
        paths.ensure_dirs()
        tap = registry.Tap(name="fake", url="")
        tap.cache_file.write_text(json.dumps({"skills": [{"name": "cached-skill"}]}), encoding="utf-8")
        assert catalog.load_tap(tap) == [{"name": "cached-skill"}]

    def test_load_tap_rebuild_flag_bypasses_cache(self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        tap.cache_file.write_text(json.dumps({"skills": [{"name": "stale"}]}), encoding="utf-8")
        entries = catalog.load_tap(tap, rebuild=True)
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        assert "brainstorming" in tap.cache_file.read_text(encoding="utf-8")  # cache rewritten

    def test_load_tap_corrupt_cache_rebuilds_when_cloned(self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        tap.cache_file.write_text("{not json", encoding="utf-8")
        entries = catalog.load_tap(tap)
        assert [e["name"] for e in entries] == FIXTURE_NAMES

    def test_load_tap_corrupt_cache_uncloned_empty(self, sandbox):
        paths.ensure_dirs()
        tap = registry.Tap(name="fake", url="")
        tap.cache_file.write_text("{not json", encoding="utf-8")
        assert catalog.load_tap(tap) == []

    def test_load_tap_no_cache_uncloned_empty(self, sandbox):
        assert catalog.load_tap(registry.Tap(name="fake", url="")) == []


class TestACacheBoostCannotWrite:
    """One `sudo boost` run leaves a cache file the user cannot write, and the
    next CACHE_FORMAT bump used to be exit 70 on search, info, update and heal
    (unreadable-tap-cache-healthy-doctor-crashing-heal). A cache is a
    speed-up: failing to keep one must never be an error."""

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="Windows refuses to replace a read-only file, so "
                               "the on-disk cache stays stale (the fresh scan "
                               "is still returned, with a warning)")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_a_read_only_stale_cache_file_is_replaced_not_refused(
            self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        catalog.rebuild_tap(tap)
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        data["format"] = 0                                   # stale scanner
        tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
        tap.cache_file.chmod(0o400)
        try:
            entries = catalog.load_tap(tap)
        finally:
            tap.cache_file.chmod(0o600)
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        fresh = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert fresh["format"] == catalog.CACHE_FORMAT

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't remove the owner's own read access "
                               "on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_an_unreadable_cache_file_is_replaced_not_refused(
            self, sandbox, fixture_tap_src):
        # The card's own repro (unreadable-tap-cache-healthy-doctor-crashing-
        # heal): a cache left at mode 000 by one `sudo boost` run was exit 70
        # on search, browse, info, update and heal. A read that fails is a
        # cache miss, and the rescan replaces the file with one boost owns.
        tap = registry.add(str(fixture_tap_src))
        catalog.rebuild_tap(tap)
        tap.cache_file.chmod(0o000)
        try:
            entries = catalog.load_tap(tap)
        finally:
            if not os.access(tap.cache_file, os.R_OK):
                tap.cache_file.chmod(0o600)
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        assert os.access(tap.cache_file, os.R_OK | os.W_OK)
        fresh = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert fresh["format"] == catalog.CACHE_FORMAT

    def test_a_read_only_dir_falls_back_to_the_in_place_write(
            self, sandbox, fixture_tap_src, monkeypatch, capsys):
        # A replace needs the directory writable; the old in-place write did
        # not, so a writable file in a read-only dir must still be kept.
        tap = registry.add(str(fixture_tap_src))
        catalog.rebuild_tap(tap)
        tap.cache_file.write_text("{}", encoding="utf-8")
        capsys.readouterr()

        def refuse(path, text, encoding="utf-8"):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(catalog.util, "atomic_write_text", refuse)
        catalog.rebuild_tap(tap)
        cache = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert cache["format"] == catalog.CACHE_FORMAT
        assert cache["generated"]          # `taps`' UPDATED reads this key
        assert capsys.readouterr().err == ""

    def test_a_write_that_fails_still_serves_the_scan(
            self, sandbox, fixture_tap_src, monkeypatch, capsys):
        tap = registry.add(str(fixture_tap_src))
        capsys.readouterr()
        monkeypatch.setenv("COLUMNS", "60")

        def refuse(path, text, encoding="utf-8"):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(catalog.util, "atomic_write_text", refuse)
        monkeypatch.setattr(catalog.Path, "write_text",
                            lambda self, *a, **k: refuse(self, ""))
        monkeypatch.setattr(catalog, "_UNSAVED", set())
        entries = catalog.rebuild_tap(tap)
        catalog.rebuild_tap(tap)                 # a second load, same command
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        cap = capsys.readouterr()
        assert cap.out == ""                     # stdout may be --json
        err = " ".join(cap.err.split())
        assert "! could not save the catalog cache for fixture-tap" in err
        assert "— this command uses a fresh scan; make" in err
        # Folded to the pane, not one long line (wrap=True).
        assert len(cap.err.strip().splitlines()) > 1
        assert "(Permission denied)" in err
        assert "make %s writable" % paths.tilde(tap.cache_file.parent) in err
        assert err.count("could not save") == 1            # once, not per load

    def test_a_cache_dir_it_cannot_create_still_serves_the_scan(
            self, sandbox, fixture_tap_src, monkeypatch, capsys):
        # ~/.boost read-only and no cache dir: creating the dir is refused
        # too. That was exit 70 from `search`, `info` and `reindex`, the last
        # before rag._save could name ~/.boost as the directory to fix.
        tap = registry.add(str(fixture_tap_src))
        for f in paths.cache_dir().iterdir():
            f.unlink()
        paths.cache_dir().rmdir()
        capsys.readouterr()

        def refuse():
            raise PermissionError(13, "Permission denied",
                                  str(paths.cache_dir()))

        monkeypatch.setattr(catalog.paths, "ensure_dirs", refuse)
        entries = catalog.rebuild_tap(tap)
        catalog.rebuild_tap(tap)                 # a second load, same command
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        assert not paths.cache_dir().exists()
        err = " ".join(capsys.readouterr().err.split())
        assert "! could not save the catalog cache for fixture-tap" in err
        assert err.count("could not save") == 1
        # The cache dir does not exist, so the directory to fix is the
        # nearest one that does: ~/.boost, as rag._unsaved names it.
        assert "make %s writable" % paths.tilde(paths.boost_home()) in err


class TestEntrySetCache:
    """load_tap memoizes parsed skills on the cache file's (mtime_ns, size)
    stamp, so repeated searches don't re-parse every tap cache."""

    def test_unchanged_cache_returns_memoized_object(self, sandbox):
        paths.ensure_dirs()
        tap = registry.Tap(name="fake", url="")
        tap.cache_file.write_text(json.dumps({"skills": [{"name": "s1"}]}), encoding="utf-8")
        first = catalog.load_tap(tap)
        second = catalog.load_tap(tap)
        # A cache hit returns the memoized list itself; a re-parse would build a
        # fresh list, so identity proves the second call did not touch disk.
        assert first == [{"name": "s1"}]
        assert second is first

    def test_content_change_invalidates_cache(self, sandbox):
        paths.ensure_dirs()
        tap = registry.Tap(name="fake", url="")
        tap.cache_file.write_text(json.dumps({"skills": [{"name": "s1"}]}), encoding="utf-8")
        assert catalog.load_tap(tap) == [{"name": "s1"}]
        # New content ⇒ different size ⇒ new stamp ⇒ the cache must re-read.
        tap.cache_file.write_text(
            json.dumps({"skills": [{"name": "s1"}, {"name": "s2"}]}), encoding="utf-8")
        assert catalog.load_tap(tap) == [{"name": "s1"}, {"name": "s2"}]

    def test_rebuild_pops_stale_memo(self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        catalog.rebuild_tap(tap)          # write the cache file
        catalog.load_tap(tap)             # read + memoize it
        assert str(tap.cache_file) in catalog._ENTRY_CACHE
        catalog.rebuild_tap(tap)          # must evict the now-stale memo
        assert str(tap.cache_file) not in catalog._ENTRY_CACHE

    def test_missing_cache_file_evicts_stamp(self, sandbox):
        paths.ensure_dirs()
        tap = registry.Tap(name="fake", url="")
        tap.cache_file.write_text(json.dumps({"skills": [{"name": "s1"}]}), encoding="utf-8")
        assert catalog.load_tap(tap) == [{"name": "s1"}]
        assert str(tap.cache_file) in catalog._ENTRY_CACHE
        tap.cache_file.unlink()
        assert catalog.load_tap(tap) == []  # no file, uncloned
        assert str(tap.cache_file) not in catalog._ENTRY_CACHE


class TestSplitName:
    """The `tap:skill` grammar, factored out of find() so the lock file and the
    canonical store — both keyed by the *bare* name — split it identically."""

    def test_unqualified_name_has_no_tap(self):
        assert catalog.split_name("differential-review") == (None, "differential-review")

    def test_owner_repo_qualifier(self):
        assert catalog.split_name("trailofbits/skills:differential-review") \
            == ("trailofbits/skills", "differential-review")

    def test_bare_repo_qualifier(self):
        assert catalog.split_name("skills:differential-review") \
            == ("skills", "differential-review")

    def test_splits_on_the_last_colon(self):
        # rsplit, not split: the skill name is always the final segment.
        assert catalog.split_name("a:b:c") == ("a:b", "c")

    def test_empty_qualifier_is_not_none(self):
        # ":x" must stay distinguishable from "x" — find() overrides its `tap`
        # kwarg only when a qualifier was actually present, and "" is falsy.
        assert catalog.split_name(":x") == ("", "x")



class TestAddressableQualified:
    """`boost cat`, boost_info and boost_read map what was typed to the name
    its install is locked under: the alias looked up with its qualifier, and
    mapped only when the slug names nothing else."""

    ROWS: ClassVar[list[dict]] = [
        {"tap": "cpp-tap", "skill_md": "skills/c++/SKILL.md",
         "name": "c--helper", "alias": "c++-helper"},
        {"tap": "t", "skill_md": "a/SKILL.md", "name": "two-ways",
         "alias": "two+ways"},
        {"tap": "t", "skill_md": "b/SKILL.md", "name": "two--ways",
         "alias": "two+ways"},
        {"tap": "rev-a", "skill_md": "skills/code-review/SKILL.md",
         "name": "code-review"},
        {"tap": "rev-b", "skill_md": "skills/code-review/SKILL.md",
         "name": "code-review", "alias": "Code Review"},
        {"tap": "wf", "skill_md": "commands/frontend/c++.md",
         "name": "frontend/c--", "alias": "frontend/c++"},
    ]

    @pytest.fixture()
    def finds(self, monkeypatch):
        calls: list[str] = []

        def find(name, *_a, **_k):
            calls.append(name)
            qualifier, bare = catalog.split_name(name)
            return [r for r in self.ROWS
                    if bare in (r["name"], r.get("alias"))
                    and (not qualifier or r["tap"] == qualifier)]
        monkeypatch.setattr(catalog, "find", find)
        return calls

    @pytest.mark.parametrize(("typed", "want"), [
        ("c++-helper", "c--helper"),
        ("cpp-tap:c++-helper", "cpp-tap:c--helper"),
        # An empty qualifier is still a qualifier (split_name keeps "").
        (":c++-helper", ":c--helper"),
        # Within rev-b the slug names only rev-b's row.
        ("rev-b:Code Review", "rev-b:code-review"),
        # One unsafe path part is enough to look the name up.
        ("frontend/c++", "frontend/c--"),
    ])
    def test_an_alias_naming_one_item_is_slugged(self, finds, typed, want):
        assert catalog.addressable_qualified(typed) == want

    def test_the_alias_is_looked_up_with_its_qualifier(self, finds):
        catalog.addressable_qualified("cpp-tap:c++-helper")
        assert finds == ["cpp-tap:c++-helper", "cpp-tap:c--helper"]

    @pytest.mark.parametrize("typed", ["plain", "cpp-tap:plain",
                                       "frontend/test", "tap:frontend/test"])
    def test_a_safe_name_is_returned_without_a_lookup(self, finds, typed):
        assert catalog.addressable_qualified(typed) == typed
        assert finds == []

    @pytest.mark.parametrize("typed", [
        "two+ways", "t:two+ways",          # the alias names two slugs
        "nowhere+", "tap:nowhere+",        # it names none
        "rival:c++-helper",                # not in the tap it qualifies
        "Code Review",                     # its slug is rev-a's own name
    ])
    def test_an_alias_naming_no_single_item_is_kept(self, finds, typed,
                                                     capsys):
        assert catalog.addressable_qualified(typed) == typed
        assert capsys.readouterr().err == ""

    def test_the_swap_is_noted_once_on_stderr(self, finds, capsys):
        catalog.addressable_qualified("cpp-tap:c++-helper")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.count(
            "using name 'c--helper' (from 'c++-helper')") == 1


class TestTapMatches:
    def test_exact_owner_repo(self):
        assert catalog.tap_matches("trailofbits/skills", "trailofbits/skills") is True

    def test_bare_repo_tail(self):
        assert catalog.tap_matches("trailofbits/skills", "skills") is True

    def test_owner_alone_does_not_select(self):
        assert catalog.tap_matches("trailofbits/skills", "trailofbits") is False

    def test_different_owner_same_tail_needs_the_tail(self):
        assert catalog.tap_matches("vibeeval/vibecosystem", "trailofbits/skills") is False

    def test_empty_tap_name_never_matches(self):
        assert catalog.tap_matches("", "skills") is False

    def test_two_empties_do_not_match_each_other(self):
        # Pins the `bool(tap_name)` guard: without it a tap-less lock entry
        # ("" tap) would satisfy an empty qualifier by string equality.
        assert catalog.tap_matches("", "") is False

    def test_case_folded_spelling_selects_the_tap(self):
        # `boost update Beta` acts on tap `beta` (registry.get's last tier),
        # so `Beta:x` must select it too.
        assert catalog.tap_matches("beta", "Beta") is True
        assert catalog.tap_matches("Obra/Superpowers", "obra/superpowers") \
            is True

    def test_safe_name_selects_the_tap(self):
        assert catalog.tap_matches("acme/fix", "acme__fix") is True

    def test_case_fold_does_not_widen_the_tail(self):
        # registry.get folds the full name only; `Skills` is not a tail tier.
        assert catalog.tap_matches("trailofbits/skills", "Skills") is False


class TestFindTapTiers:
    def test_case_variant_qualifier_finds_the_tap(self, sandbox):
        _fake_taps(("beta", [_entry("x", "beta", desc="b")]))
        assert [e["tap"] for e in catalog.find("Beta:x")] == ["beta"]
        assert catalog.resolve_one("Beta:x")["tap"] == "beta"

    # A corpus passed in directly: two taps that differ only by case or by
    # `/` vs `__` share one cache file on disk, so they cannot both be faked.
    def test_exact_spelling_beats_a_case_variant(self):
        pool = [_entry("x", "beta", desc="lower"),
                _entry("x", "Beta", desc="upper")]
        assert [e["description"] for e in catalog.find("Beta:x", entries=pool)] \
            == ["upper"]
        assert [e["description"] for e in catalog.find("beta:x", entries=pool)] \
            == ["lower"]

    def test_safe_name_beats_a_tail_and_a_fold(self):
        pool = [_entry("x", "other/acme__fix", desc="tail"),
                _entry("x", "acme/fix", desc="safe"),
                _entry("x", "ACME__FIX", desc="fold")]
        assert [e["description"]
                for e in catalog.find("acme__fix:x", entries=pool)] == ["safe"]

    def test_tail_beats_a_fold(self):
        pool = [_entry("x", "Fix", desc="fold"),
                _entry("x", "acme/fix", desc="tail")]
        assert [e["description"] for e in catalog.find("fix:x", entries=pool)] \
            == ["tail"]

    def test_unmatched_qualifier_finds_nothing(self, sandbox):
        _fake_taps(("beta", [_entry("x", "beta", desc="b")]))
        assert catalog.find("gamma:x") == []


_A = {"name": "x", "tap": "acme/fix", "version": "1.0.2"}
_B = {"name": "x", "tap": "other", "version": "9.0.0"}
_FIX = {"action": "install", "tap": "acme/fix"}
_OTHER = {"action": "install", "tap": "other"}
_UNTAPPED = {"action": "uninstall"}
_EVENTS = [_FIX, _OTHER, _UNTAPPED]


class TestForLock:

    def test_the_lock_tap_row_wins_over_the_first_match(self):
        assert catalog.for_lock([_A, _B], {"tap": "other"}) is _B

    def test_no_row_from_the_lock_tap_is_none_not_another_tap(self):
        assert catalog.for_lock([_A], {"tap": "other"}) is None

    def test_a_tapless_lock_keeps_the_first_match(self):
        assert catalog.for_lock([_A, _B], {"version": "1"}) is _A

    def test_no_lock_keeps_the_first_match(self):
        assert catalog.for_lock([_B, _A], None) is _B

    def test_no_matches_is_none(self):
        assert catalog.for_lock([], {"tap": "other"}) is None


class TestEventsForTap:
    def test_no_qualifier_counts_every_event(self):
        assert catalog.events_for_tap(_EVENTS, None, None) == _EVENTS

    def test_a_qualifier_keeps_only_its_taps_events(self):
        assert catalog.events_for_tap(_EVENTS, "fix", None) == [_FIX]

    def test_untapped_events_count_when_the_qualifier_is_the_installed_tap(
            self):
        lock = {"tap": "other"}
        assert catalog.events_for_tap(_EVENTS, "other", lock) == [
            _OTHER, _UNTAPPED]


class TestAllEntriesAndFind:
    def test_all_entries_config_order(self, sandbox):
        _fake_taps(
            ("zeta", [_entry("z1", "zeta"), _entry("z2", "zeta")]),
            ("alpha", [_entry("a1", "alpha")]),
        )
        assert [e["name"] for e in catalog.all_entries()] == ["z1", "z2", "a1"]

    def test_kind_counts_splits_the_corpus_by_kind(self, sandbox):
        _fake_taps(("t", [dict(_entry("s", "t"), kind="skill"),
                          dict(_entry("r", "t"), kind="rule"),
                          dict(_entry("w", "t"), kind="workflow"),
                          dict(_entry("r2", "t"), kind="rule")]))
        assert catalog.kind_counts() == {"skill": 1, "rule": 2, "workflow": 1}

    def test_kind_counts_names_all_three_kinds_even_at_zero(self, sandbox):
        # `boost_doctor` and boost_list's footer both report a kind sitting at
        # zero as a fact about the machine — "nothing here could have loaded a
        # rule" is the inference. A dict that omits empty kinds would make the
        # caller invent the zero, or quietly drop the line.
        _fake_taps(("t", [dict(_entry("s", "t"), kind="skill")]))
        assert catalog.kind_counts() == {"skill": 1, "rule": 0, "workflow": 0}

    def test_kind_counts_with_no_taps_is_three_zeros(self, sandbox):
        assert catalog.kind_counts() == {"skill": 0, "rule": 0, "workflow": 0}

    def test_an_entry_with_no_kind_counts_as_a_skill(self, sandbox):
        # Caches written before the kind field existed, and any tap whose
        # scanner output is thin. Everything else in the catalog reads a
        # missing kind as a skill; this must not be the one place it vanishes.
        _fake_taps(("t", [_entry("old", "t")]))
        assert catalog.kind_counts()["skill"] == 1

    def test_the_total_still_equals_the_full_scan(self, sandbox):
        # The whole point of this function is that a caller wanting the size of
        # the corpus never materialises it: `boost_doctor` took
        # `len(all_entries())`, building 71,655 dicts to produce one integer.
        # An unrecognised kind therefore gets its own key rather than being
        # dropped — a silently smaller total would be a worse bug than the
        # allocation it replaced.
        _fake_taps(("t", [dict(_entry("s", "t"), kind="skill"),
                          dict(_entry("x", "t"), kind="mcp-server")]))
        counts = catalog.kind_counts()
        assert counts["mcp-server"] == 1
        assert sum(counts.values()) == len(catalog.all_entries())

    def test_cached_entries_reads_the_same_corpus_in_the_same_order(self,
                                                                    sandbox):
        _fake_taps(
            ("zeta", [_entry("z1", "zeta"), _entry("z2", "zeta")]),
            ("alpha", [_entry("a1", "alpha")]),
        )
        assert catalog.cached_entries() == catalog.all_entries()

    def test_cached_entries_never_writes_a_cache(self, sandbox):
        # `boost doctor`'s prerequisite check runs on a machine doctor is
        # about to call "no catalog cache", and `boost heal` is what rebuilds
        # it. A read that rebuilt first turned heal's "rebuilt catalog cache"
        # into "nothing to heal" — doctor curing its own diagnosis.
        _fake_taps(("t", [_entry("a", "t")]))
        cache = registry.Tap(name="t", url="").cache_file
        cache.unlink()
        assert catalog.cached_entries() == []
        assert not cache.exists()

    def test_cached_entries_skips_the_uncached_tap_and_keeps_the_rest(self,
                                                                      sandbox):
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        registry.Tap(name="t1", url="").cache_file.unlink()
        assert [e["name"] for e in catalog.cached_entries()] == ["b"]

    def test_find_searches_the_corpus_it_is_handed(self, sandbox):
        # A caller resolving one name per installed item would otherwise pay a
        # full corpus read per name.
        _fake_taps(("t", [_entry("ondisk", "t")]))
        pool = [_entry("given", "other")]
        assert [e["name"] for e in catalog.find("given", None, pool)] == [
            "given"]
        assert catalog.find("ondisk", None, pool) == []

    def test_a_handed_corpus_still_honours_the_tap_tiering(self, sandbox):
        pool = [_entry("dup", "owner/alpha"), _entry("dup", "beta")]
        assert [e["tap"] for e in catalog.find("dup", "alpha", pool)] == [
            "owner/alpha"]
        assert [e["tap"] for e in catalog.find("owner/alpha:dup", None,
                                               pool)] == ["owner/alpha"]

    def test_an_empty_handed_corpus_is_not_a_missing_one(self, sandbox):
        # `[]` must mean "search nothing", not "fall back to every tap" — the
        # caller that passes it has already decided what is visible.
        _fake_taps(("t", [_entry("aaa", "t")]))
        assert catalog.find("aaa", None, []) == []

    def test_find_exact_name(self, sandbox):
        _fake_taps(("t", [_entry("aaa", "t"), _entry("aab", "t")]))
        matches = catalog.find("aaa")
        assert len(matches) == 1
        assert matches[0]["name"] == "aaa"

    def test_find_no_partial_match(self, sandbox):
        _fake_taps(("t", [_entry("aaa", "t")]))
        assert catalog.find("aa") == []
        assert catalog.find("nope") == []

    def test_find_qualified_form(self, sandbox):
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha")]),
                   ("beta", [_entry("dup", "beta")]))
        assert len(catalog.find("dup")) == 2
        full = catalog.find("owner/alpha:dup")
        assert [e["tap"] for e in full] == ["owner/alpha"]
        tail = catalog.find("alpha:dup")
        assert [e["tap"] for e in tail] == ["owner/alpha"]
        assert [e["tap"] for e in catalog.find("beta:dup")] == ["beta"]

    def test_find_tap_kwarg(self, sandbox):
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha")]),
                   ("beta", [_entry("dup", "beta")]))
        assert [e["tap"] for e in catalog.find("dup", tap="beta")] == ["beta"]
        assert [e["tap"] for e in catalog.find("dup", tap="alpha")] == ["owner/alpha"]

    def test_qualified_tap_beats_another_taps_tail(self, sandbox):
        # angular/skills and microsoft/skills both end in "skills". The
        # qualified form must select exactly one; the untiered `tap in (...)`
        # membership test used to let the tail match leak the other tap in.
        _fake_taps(("angular/skills", [_entry("brainstorming", "angular/skills")]),
                   ("microsoft/skills", [_entry("brainstorming", "microsoft/skills")]))
        got = catalog.find("brainstorming", tap="angular/skills")
        assert [e["tap"] for e in got] == ["angular/skills"]
        got = catalog.find("angular/skills:brainstorming")
        assert [e["tap"] for e in got] == ["angular/skills"]

    def test_ambiguous_tail_returns_every_candidate(self, sandbox):
        # find() reports rather than guesses; the caller decides. `bundle apply`
        # refuses, which is what stops it installing from the wrong tap.
        _fake_taps(("angular/skills", [_entry("brainstorming", "angular/skills")]),
                   ("microsoft/skills", [_entry("brainstorming", "microsoft/skills")]))
        got = catalog.find("brainstorming", tap="skills")
        assert sorted(e["tap"] for e in got) == ["angular/skills", "microsoft/skills"]

    def test_exact_tap_name_wins_over_a_tail(self, sandbox):
        _fake_taps(("owner/skills", [_entry("dup", "owner/skills")]),
                   ("skills", [_entry("dup", "skills")]))
        assert [e["tap"] for e in catalog.find("dup", tap="skills")] == ["skills"]


class TestDistinctCandidates:
    """The count `prereq.name_index` needs: what `resolve_one` would still ask about."""

    def test_nothing_and_one_pass_straight_through(self):
        assert catalog.distinct_candidates([]) == []
        one = [_entry("a", "t1")]
        assert catalog.distinct_candidates(one) == one

    def test_a_vendored_copy_inside_one_tap_collapses(self):
        # Same rendered metadata, two paths: `resolve_one` installs the
        # shallowest rather than asking, so this name IS installable by name.
        rows = [_entry("a", "t1", rel_dir="plugins/pack/skills/a"),
                _entry("a", "t1", rel_dir="skills/a")]
        got = catalog.distinct_candidates(rows)
        assert [e["rel_dir"] for e in got] == ["skills/a"]

    def test_two_different_skills_in_one_tap_stay_two(self):
        # The case a set-of-taps index cannot see: one registry, one name,
        # two genuinely different items, so `boost install a` exits 1.
        rows = [_entry("a", "t1", desc="one", rel_dir="skills/a"),
                _entry("a", "t1", desc="two", rel_dir="other/a")]
        assert len(catalog.distinct_candidates(rows)) == 2

    def test_a_mirror_across_taps_collapses_to_one(self):
        rows = [dict(_entry("a", "t1"), content="deadbeef"),
                dict(_entry("a", "t2"), content="deadbeef")]
        assert len(catalog.distinct_candidates(rows)) == 1

    def test_different_content_across_taps_stays_ambiguous(self):
        rows = [dict(_entry("a", "t1"), content="dead"),
                dict(_entry("a", "t2"), content="beef")]
        assert len(catalog.distinct_candidates(rows)) == 2

    def test_a_missing_digest_is_never_a_match(self):
        # `_same_thing` treats an absent digest as unknown, and two unknowns
        # are not equal — so the pair stays ambiguous rather than collapsing.
        rows = [_entry("a", "t1"), _entry("a", "t2")]
        assert len(catalog.distinct_candidates(rows)) == 2

    def test_a_row_with_no_tap_does_not_raise(self):
        # Advisory path: a synthesised entry must cost a hint, not a crash.
        rows = [{"name": "a"}, {"name": "a", "tap": "t1"}]
        assert len(catalog.distinct_candidates(rows)) == 2

    def test_it_does_not_mutate_what_it_is_handed(self):
        rows = [_entry("a", "t1"), _entry("a", "t1")]
        catalog.distinct_candidates(rows)
        assert len(rows) == 2


class TestOneContent:
    """`one_content`: every row is one item by content identity."""

    def test_one_digest_and_one_kind_is_one_item(self):
        rows = [dict(_entry("a", "t", meta={"color": "red"}), content="d1"),
                dict(_entry("a", "t", rel_dir="x/a"), content="d1")]
        assert catalog.one_content(rows) is True

    def test_two_digests_are_two_items(self):
        rows = [dict(_entry("a", "t"), content="d1"),
                dict(_entry("a", "t", rel_dir="x/a"), content="d2")]
        assert catalog.one_content(rows) is False

    def test_a_missing_digest_never_matches(self):
        rows = [_entry("a", "t"), _entry("a", "t", rel_dir="x/a")]
        assert catalog.one_content(rows) is False
        rows = [dict(_entry("a", "t"), content=""),
                dict(_entry("a", "t", rel_dir="x/a"), content="")]
        assert catalog.one_content(rows) is False

    def test_one_digest_across_two_kinds_is_two_items(self):
        # A skill and a command that say the same thing still install as
        # different kinds into different places.
        rows = [dict(_entry("a", "t"), content="d1"),
                dict(_entry("a", "t", rel_dir="commands"), content="d1",
                     kind="workflow")]
        assert catalog.one_content(rows) is False

    def test_a_missing_kind_reads_as_skill(self):
        rows = [dict(_entry("a", "t"), content="d1"),
                dict(_entry("a", "t", rel_dir="x/a"), content="d1",
                     kind="skill")]
        assert catalog.one_content(rows) is True


class TestMustChoose:
    """`must_choose`: one tap's rows for a name are different items, so a
    caller with no way to pick a copy must refuse rather than take one."""

    @staticmethod
    def _wf(row, **kw):
        return dict(row, kind="workflow", **kw)

    def test_one_row_is_nothing_to_choose(self):
        assert catalog.must_choose([dict(_entry("a", "t"), content="d1")]) \
            is False

    def test_rows_that_render_alike_are_one_item(self):
        rows = [dict(_entry("a", "t"), content="d1"),
                dict(_entry("a", "t", rel_dir="x/a"), content="d2")]
        assert catalog.must_choose(rows) is False

    def test_rows_that_render_differently_are_two_items(self):
        rows = [dict(_entry("a", "t", desc="one"), content="d1"),
                dict(_entry("a", "t", desc="two", rel_dir="x/a"),
                     content="d2")]
        assert catalog.must_choose(rows) is True

    def test_one_digest_under_two_frontmatters_is_one_item(self):
        rows = [dict(_entry("a", "t"), content="d1"),
                dict(_entry("a", "t", meta={"color": "red"}, rel_dir="x/a"),
                     content="d1")]
        assert catalog.must_choose(rows) is False

    def test_two_kinds_that_render_alike_are_two_items(self):
        # A skill and an agent sharing frontmatter: `_identity` cannot tell
        # them apart, and they still install as two kinds in two places.
        rows = [dict(_entry("a", "t"), content="d1"),
                self._wf(_entry("a", "t", rel_dir="agents"), content="d2")]
        assert len(catalog.distinct_candidates(rows)) == 1
        assert catalog.must_choose(rows) is True

    def test_two_kinds_of_one_digest_are_two_items(self):
        rows = [dict(_entry("a", "t"), content="d1"),
                self._wf(_entry("a", "t", rel_dir="agents"), content="d1")]
        assert catalog.must_choose(rows) is True

    def test_two_workflows_that_render_alike_are_one_item(self):
        rows = [self._wf(_entry("a", "t", rel_dir="agents"), content="d1"),
                self._wf(_entry("a", "t", rel_dir="x/agents"), content="d2")]
        assert catalog.must_choose(rows) is False

    def test_a_missing_kind_reads_as_skill(self):
        rows = [_entry("a", "t"),
                dict(_entry("a", "t", rel_dir="x/a"), kind="skill")]
        assert catalog.must_choose(rows) is False


class TestSameTapAmbiguityError:
    """`same_tap_ambiguity` builds install's refusal for a caller that warns
    instead of raising — `bundle install`, one Boostfile line at a time."""

    def test_it_names_every_row_it_is_handed_and_their_tap(self):
        sk = _entry("dual", "t", desc="a", rel_dir="skills/dual")
        wf = dict(_entry("dual", "t", desc="b", rel_dir="commands"),
                  kind="workflow")
        err = catalog.same_tap_ambiguity([sk, wf], "dual")
        assert isinstance(err, catalog.SameTapAmbiguity)
        assert err.message == ("'dual' matches 2 different items in t: "
                               "commands (workflow), skills/dual (skill)")
        assert (err.bare, err.qualified) == ("dual", "t:dual")
        assert err.paths == ["commands", "skills/dual"]

    def test_one_kind_is_named_once(self):
        rows = [_entry("dbg", "t", rel_dir="b/dbg"),
                _entry("dbg", "t", rel_dir="a/dbg")]
        err = catalog.same_tap_ambiguity(rows, "dbg")
        assert err.message == "'dbg' matches 2 different skills in t: a/dbg, b/dbg"
        assert err.hint == (
            "that registry ships one name twice — read one with `boost cat "
            "t:dbg --path <one of the above>`, or install one with `boost "
            "install t:dbg --path <one of the above>` and retry; raise it "
            "with the tap")

    def test_it_does_not_collapse_what_it_is_handed(self):
        # Deciding the rows differ is `distinct_candidates`' job: two that
        # render alike are still counted and listed here.
        rows = [_entry("a", "t"), _entry("a", "t", rel_dir="x/a")]
        assert catalog.same_tap_ambiguity(rows, "a").message.startswith(
            "'a' matches 2 different skills in t: ")


class TestResolveOne:
    def test_single_hit(self, sandbox):
        _fake_taps(("t", [_entry("only", "t", desc="d")]))
        e = catalog.resolve_one("only")
        assert e["name"] == "only"
        assert e["tap"] == "t"

    def test_miss_with_closest_match_hint(self, sandbox):
        _fake_taps(("t", [_entry("brainstorming", "t", desc="ideation"),
                          _entry("tdd-workflow", "t", desc="testing loop")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("brainstorm")
        assert ei.value.message == "no skill named 'brainstorm' in any tap"
        assert ei.value.hint == "closest matches: brainstorming"

    def test_miss_hint_caps_at_three_joined_by_comma(self, sandbox):
        # Five near-matches, but the hint lists exactly the top THREE, comma-
        # joined. (Pins `search(name)[:3]` and the `", "` join separator.)
        _fake_taps(("t", [_entry("planner-%d" % i, "t") for i in range(5)]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("planner")
        listed = ei.value.hint.replace("closest matches: ", "").split(", ")
        assert len(listed) == 3
        assert all(n.startswith("planner-") for n in listed)

    def test_miss_hint_dedups_mirrored_copies(self, sandbox):
        # A registry that mirrors one skill per agent scores every copy, and the
        # old hint rendered them by bare name — "mempalace, mempalace,
        # mempalace", three of nothing. One tap, so no qualifier is needed.
        _fake_taps(("MemPalace/mempalace", [
            _entry("mempalace", "MemPalace/mempalace", rel_dir="skills/mempalace"),
            _entry("mempalace", "MemPalace/mempalace",
                   rel_dir=".claude-plugin/skills/mempalace"),
            _entry("mempalace", "MemPalace/mempalace",
                   rel_dir=".codex-plugin/skills/mempalace")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("mempal")
        assert ei.value.hint == "closest matches: mempalace"

    def test_miss_hint_qualifies_a_name_spanning_taps(self, sandbox):
        # Here the bare name would not resolve either, so the tap earns its keep.
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha")]),
                   ("beta", [_entry("dup", "beta")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("du")
        listed = ei.value.hint.replace("closest matches: ", "").split(", ")
        assert sorted(listed) == ["beta:dup", "owner/alpha:dup"]

    def test_path_shaped_qualifier_names_the_grammar_error(self, sandbox):
        # `boost install MemPalace/mempalace:skills/mempalace` — the tail is a
        # path, so the fuzzy hint could only ever guess. Say what went wrong.
        _fake_taps(("MemPalace/mempalace", [
            _entry("mempalace", "MemPalace/mempalace", rel_dir="skills/mempalace")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("MemPalace/mempalace:skills/mempalace")
        assert ei.value.message == (
            "no skill named 'skills/mempalace' — after ':' boost expects a "
            "skill name, not a path")
        assert "--path" in ei.value.hint
        assert ("boost install MemPalace/mempalace:mempalace --path "
                "skills/mempalace") in ei.value.hint

    def test_a_namespaced_typo_is_a_miss_not_the_path_grammar(self, sandbox):
        # `frontend/test` is a real name now (a namespaced command), so a
        # slash in the tail is only the grammar misread when its leaf exists.
        _fake_taps(("t", [_entry("frontend/test", "t", rel_dir="commands/frontend")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("t:frontend/tset")
        assert "not a path" not in ei.value.message
        assert catalog.resolve_one("t:frontend/test")["name"] == "frontend/test"

    def test_the_suggested_command_actually_resolves(self, sandbox):
        """Run the hint, do not just match its text.

        A hint is a promise that a command will work, and asserting the string
        only proves it was formatted. This lifts the arguments back out and
        feeds them to resolve_one — which is what caught the qualifier being
        dropped: the bare leaf name is ambiguous the moment a second tap ships
        a skill by that name, so the "fix" failed for the user who most needed
        the tap they had already typed correctly.
        """
        _fake_taps(("MemPalace/mempalace", [
            _entry("mempalace", "MemPalace/mempalace", rel_dir="skills/mempalace")]),
            ("other/pack", [_entry("mempalace", "other/pack",
                                   rel_dir="skills/mempalace")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("MemPalace/mempalace:skills/mempalace")
        cmd = re.search(r"`boost install (\S+) --path (\S+)`", ei.value.hint)
        assert cmd, ei.value.hint
        entry = catalog.resolve_one(cmd.group(1), path=cmd.group(2))
        assert entry["tap"] == "MemPalace/mempalace"

    def test_an_entry_with_no_tap_is_labelled_and_counted_as_untapped(self):
        """Pin the defensive defaults on the two `e.get("tap", …)` reads.

        A catalog row always carries a tap, so this exercises the branch that
        exists for a malformed one. Both defaults matter and differ: the
        collision count treats a missing tap as the empty string (so a row with
        `tap: ""` and a row with no tap are one registry, not two), while the
        label falls back to `?` — a rendered `None:` would read as a real
        registry named None.
        """
        assert catalog._suggestions([({"name": "a"}, 1.0)]) == ["a"]
        assert catalog._suggestions(
            [({"name": "a", "tap": ""}, 1.0), ({"name": "a"}, 0.9)]) == ["a"]
        assert catalog._suggestions(
            [({"name": "a", "tap": "t"}, 1.0), ({"name": "a"}, 0.9)]) == [
                "t:a", "?:a"]

    def test_suggestions_are_deduped_before_the_top_three_are_taken(self, sandbox):
        """Three distinct suggestions, not three slots eaten by one mirror.

        Slicing to three and *then* collapsing is the trap: the mirrored copies
        score adjacently, so the pre-slice holds one name three times and the
        hint shrinks to a single suggestion — in exactly the case the dedupe was
        written for.
        """
        _fake_taps(("reg/pack", [
            _entry("planner", "reg/pack", rel_dir="skills/planner"),
            _entry("planner", "reg/pack", rel_dir=".claude-plugin/skills/planner"),
            _entry("planner", "reg/pack", rel_dir=".codex-plugin/skills/planner"),
            _entry("planner-pro", "reg/pack", rel_dir="skills/planner-pro"),
            _entry("planner-lite", "reg/pack", rel_dir="skills/planner-lite")]))
        # `plan`, not `planne`: this pins the BM25 tier, and `planne` is now a
        # typo of `planner` close enough (0.92) for the difflib tier to answer
        # first. `plan` is 0.73 from it, under the typo cutoff, so it still
        # reaches the scored list whose mirrors this test is about.
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("plan")
        listed = ei.value.hint.replace("closest matches: ", "").split(", ")
        assert len(listed) == 3, listed
        assert len(set(listed)) == 3, listed

    def test_unqualified_slash_name_is_still_a_plain_miss(self, sandbox):
        # No ':' means no grammar to misread — the ordinary miss still applies.
        _fake_taps(("t", [_entry("brainstorming", "t")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("some/thing")
        assert ei.value.message == "no skill named 'some/thing' in any tap"

    def test_miss_no_close_match_points_at_search(self, sandbox):
        _fake_taps(("t", [_entry("brainstorming", "t")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("qqqq")
        assert ei.value.hint == "try `boost search qqqq`"

    def test_miss_no_taps_hint(self, sandbox):
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("anything")
        assert ei.value.message == "no skill named 'anything' in any tap"
        assert ei.value.hint == "no taps configured — start with `boost quickstart`"

    def test_only_the_builtin_tap_still_reads_as_no_taps(self, sandbox):
        # boost's own tap is not a registry the user configured: a machine
        # holding it alone still needs `boost quickstart`, and the hint
        # was silent there because it counted with `registry.list_taps()`.
        from boost_cli.core import builtin
        builtin.ensure_tap()
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("anything")
        assert ei.value.hint == "no taps configured — start with `boost quickstart`"

    def test_typo_gets_fuzzy_hint_scored_search_misses(self, sandbox):
        # 'brainstormng' shares no aligned substring or token with
        # 'brainstorming', so `search()` scores it zero — the exact gap the
        # difflib fallback exists to close.
        _fake_taps(("t", [_entry("brainstorming", "t")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("brainstormng")
        assert ei.value.hint == "closest matches: brainstorming"

    def test_a_loose_near_miss_still_reaches_the_fallback(self, sandbox):
        # 'brainstormxyz' is 0.77 from 'brainstorming': under the typo
        # cutoff, so the first tier passes, and `search()` scores it zero. The
        # default-cutoff difflib fallback is the only tier that can answer.
        _fake_taps(("t", [_entry("brainstorming", "t")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("brainstormxyz")
        assert ei.value.hint == "closest matches: brainstorming"

    # -- a typo against a real-sized catalogue -------------------------------
    # At 52k entries some name always shares a token with the query, so
    # `search()` never scores nothing and the difflib fallback never fired:
    # `boost info pr-reveiw` suggested "0-preflight, 000-project-conventions,
    # agent-platform-prompt-management". These three rows reproduce that shape.
    _SHARES_PR = (
        _entry("pr-review", "t", desc="review a pull request",
               rel_dir="skills/pr-review"),
        _entry("pr-merge-helper", "t", desc="merge a pr",
               rel_dir="skills/pr-merge-helper"),
        _entry("0-preflight", "t", desc="preflight checks before a pr",
               rel_dir="skills/0-preflight"))

    def test_a_one_letter_typo_suggests_the_name_it_misspells(self, sandbox):
        _fake_taps(("t", list(self._SHARES_PR)))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("pr-reveiw")
        assert ei.value.message == "no skill named 'pr-reveiw' in any tap"
        assert ei.value.hint == "closest matches: pr-review"

    def test_typo_suggestions_keep_difflibs_order(self, sandbox):
        # Catalogue order puts `code-reviewer` first; difflib ranks
        # `code-review` (0.91) above it (0.83), and that is the order shown.
        _fake_taps(("t", [_entry("code-reviewer", "t", rel_dir="a"),
                          _entry("code-review", "t", rel_dir="b"),
                          _entry("code-search", "t", rel_dir="c")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("code-reveiw")
        assert ei.value.hint == "closest matches: code-review, code-reviewer"

    def test_a_typo_names_the_trusted_copy_first_within_a_name(self, sandbox):
        # Difflib order between names, `rag.source_rank` between the copies
        # of one: the ★ tap's `code-reviewer` is labelled before the plain
        # tap's, and neither jumps ahead of the closer `code-review`.
        _fake_taps(("plain", [_entry("code-review", "plain", rel_dir="a"),
                              _entry("code-reviewer", "plain", rel_dir="b")]),
                   ("starred", [_entry("code-reviewer", "starred",
                                       curated=True)]))
        self._star("starred")
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("code-reveiw")
        assert ei.value.hint == ("closest matches: code-review, "
                                 "starred:code-reviewer, plain:code-reviewer")

    @staticmethod
    def _star(tap):
        """Mark ``tap`` curated in config too: `_fake_taps` writes False."""
        cfg = config.load()
        for t in cfg["taps"]:
            t["curated"] = t["name"] == tap
        config.save(cfg)

    def test_nonsense_with_no_close_name_falls_back_to_search(self, sandbox):
        # Nothing within the typo cutoff, so the scored list answers as before.
        _fake_taps(("t", list(self._SHARES_PR)))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("definitely-not-a-skill-xyz")
        assert ei.value.hint == (
            "closest matches: 0-preflight, pr-merge-helper, pr-review")

    def test_the_typo_tier_uses_the_strict_cutoff(self, sandbox):
        # 'pr-reveiw-xyz' is 0.73 from 'pr-review': a match at difflib's
        # default 0.6, not at the 0.8 the typo tier uses. Leading with it
        # would put a loose guess ahead of every scored hit, so the scored
        # list still answers here.
        _fake_taps(("t", list(self._SHARES_PR)))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("pr-reveiw-xyz")
        assert ei.value.hint == (
            "closest matches: 0-preflight, pr-merge-helper, pr-review")

    def test_a_real_word_inside_names_is_not_read_as_a_typo(self, sandbox):
        # `oauth` is one edit from `auth` (0.89), but it is also inside real
        # names that `search()` ranks for it. Leading with `auth, auth0` put a
        # sibling ahead of every `oauth-*` skill on the real catalogue.
        _fake_taps(("t", [_entry("auth", "t", rel_dir="a"),
                          _entry("auth0", "t", rel_dir="b"),
                          _entry("oauth-client-setup", "t", rel_dir="c"),
                          _entry("oauth-callback-handler", "t", rel_dir="d")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("oauth")
        listed = ei.value.hint.replace("closest matches: ", "").split(", ")
        assert listed[:2] == ["oauth-callback-handler", "oauth-client-setup"] \
            or listed[:2] == ["oauth-client-setup", "oauth-callback-handler"], listed
        assert "auth" not in listed[:2] and "auth0" not in listed[:2], listed

    def test_a_truncated_name_still_leads_with_the_name_it_cuts(self, sandbox):
        # The containment filter keeps difflib's names that contain the query,
        # so a truncation still answers from the typo tier, closest first.
        _fake_taps(("t", [_entry("pr-reviewer-bot", "t", rel_dir="a"),
                          _entry("pr-review", "t", rel_dir="b"),
                          _entry("0-preflight", "t", desc="a pr check",
                                 rel_dir="c")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("pr-revie")
        assert ei.value.hint == "closest matches: pr-review"

    def test_a_qualified_typo_only_suggests_names_in_that_tap(self, sandbox):
        # The close name lives in another tap: suggesting it under `a:` would
        # be a name that qualifier can never resolve.
        _fake_taps(("a", [_entry("pr-merge-helper", "a", desc="merge a pr")]),
                   ("b", [_entry("pr-review", "b", desc="review a pr")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("a:pr-reveiw")
        assert ei.value.message == "no skill named 'pr-reveiw' in tap a"
        assert ei.value.hint == "closest matches: pr-merge-helper"

    def test_unknown_tap_qualifier_is_named_not_the_skill(self, sandbox):
        # The skill exists — the *tap* qualifier is what is wrong. The old
        # message blamed the skill and said nothing about the typo'd tap.
        _fake_taps(("owner/repo", [_entry("brainstorming", "owner/repo")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("nosuch/tap:brainstorming")
        assert ei.value.message == "no tap named 'nosuch/tap'"
        assert "owner/repo" in ei.value.hint

    def test_unknown_tap_qualifier_hint_lists_every_shipping_tap(self, sandbox):
        _fake_taps(("owner/alpha", [_entry("brainstorming", "owner/alpha")]),
                   ("beta", [_entry("brainstorming", "beta")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("nosuch/tap:brainstorming")
        shipped = ei.value.hint.split("; ")[0]
        listed = shipped.rsplit(": ", 1)[-1].split(", ")
        assert sorted(listed) == ["beta", "owner/alpha"]

    def test_unknown_tap_qualifier_unshipped_name_gets_only_the_tap_step(
            self, sandbox):
        # Nothing ships `ghost`, so there is no "shipped by" line; the
        # repo-shaped qualifier still gets the step that would fix it.
        _fake_taps(("owner/repo", [_entry("brainstorming", "owner/repo")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("nosuch/tap:ghost")
        assert ei.value.message == "no tap named 'nosuch/tap'"
        assert ei.value.hint == (
            "`boost tap nosuch/tap` first, then run this again (`boost "
            "install nosuch/tap:ghost` offers to tap it for you)")

    def test_unknown_tap_qualifier_no_hint_when_name_unshipped(self, sandbox):
        _fake_taps(("owner/repo", [_entry("brainstorming", "owner/repo")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("nosuch:ghost")
        assert ei.value.message == "no tap named 'nosuch'"
        assert ei.value.hint is None

    def test_known_tap_accepted_by_bare_repo_tail(self, sandbox):
        # `tap_matches` accepts the bare repo tail, not just `owner/repo` — a
        # qualifier resolving that way must not be treated as unknown.
        _fake_taps(("owner/repo", [_entry("brainstorming", "owner/repo")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("repo:ghost")
        assert ei.value.message == "no skill named 'ghost' in tap owner/repo"

    def test_qualified_miss_searches_bare_name_within_the_named_tap_only(
            self, sandbox):
        # Reproduces the audit repro: `NeoLabHQ/context-engineering-kit:brainstorming`
        # (a typo for the tap's own 'brainstorm') used to score against every
        # tap's entries on the qualified string's own tokens — 'context' and
        # 'engineering' — surfacing an unrelated tap's items and never the
        # near-miss the queried tap actually ships.
        _fake_taps(
            ("NeoLabHQ/context-engineering-kit",
             [_entry("brainstorm", "NeoLabHQ/context-engineering-kit")]),
            ("other/pack", [_entry("context-engineering-basics", "other/pack"),
                            _entry("context-engineering-advanced", "other/pack")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one(
                "NeoLabHQ/context-engineering-kit:brainstorming")
        assert ei.value.hint == "closest matches: brainstorm"

    def test_multi_tap_ambiguity(self, sandbox):
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha")]),
                   ("beta", [_entry("dup", "beta")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.message == "'dup' exists in multiple taps: owner/alpha, beta"
        assert ei.value.hint == "qualify it, e.g. `owner/alpha:dup`"

    def test_ambiguity_example_names_the_most_trusted_tap(self, sandbox):
        # The example is the copy the user is told to type, so it is the one
        # `rag.source_rank` prefers — the user's own ★ here — not whichever
        # tap happens to be listed first. The list itself keeps its order.
        _fake_taps(("first", [_entry("dup", "first", desc="one")]),
                   ("starred", [_entry("dup", "starred", desc="two",
                                       curated=True)]),
                   ("third", [_entry("dup", "third", desc="three")]))
        self._star("starred")
        assert [(e["tap"], e["curated"]) for e in catalog.find("dup")] == [
            ("first", False), ("starred", True), ("third", False)]
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.message == (
            "'dup' exists in multiple taps: first, starred, third")
        assert ei.value.hint == "qualify it, e.g. `starred:dup`"

    # The example is something the user runs, so it must resolve. A tap that
    # ships the name as two different items answers its own qualified name
    # with "matches 2 different …", the second dead end in a row.
    _NAMED_COPY = ("qualify it and name the copy, e.g. `boost install "
                   "owner/alpha:dup --path agents` — owner/alpha ships the "
                   "name more than once, and `boost cat` reads it with the "
                   "same arguments")

    def test_ambiguity_example_names_the_copy_its_tap_needs(self, sandbox):
        _fake_taps(("owner/alpha",
                    [_entry("dup", "owner/alpha", desc="es", rel_dir="a/es/agents"),
                     _entry("dup", "owner/alpha", desc="en", rel_dir="agents")]),
                   ("beta", [_entry("dup", "beta", desc="b")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.message == "'dup' exists in multiple taps: owner/alpha, beta"
        assert ei.value.hint == self._NAMED_COPY
        # The trusted tap is kept: the shallowest copy is the one named.
        assert catalog.resolve_one("owner/alpha:dup", path="agents")[
            "description"] == "en"
        assert (ei.value.qualified, ei.value.path) == ("owner/alpha:dup", "agents")

    def test_ambiguity_example_keeps_the_starred_tap_and_names_its_copy(
            self, sandbox):
        # The ★ tap is listed second and ships the name twice; the first tap
        # would resolve plainly, but the example stays with the user's ★.
        _fake_taps(("first", [_entry("dup", "first", desc="one")]),
                   ("starred", [_entry("dup", "starred", desc="s1",
                                       rel_dir="agents", curated=True),
                                _entry("dup", "starred", desc="s2",
                                       rel_dir="b/agents", curated=True)]))
        self._star("starred")
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.message == "'dup' exists in multiple taps: first, starred"
        assert ei.value.hint == self._NAMED_COPY.replace(
            "owner/alpha", "starred")
        assert (ei.value.qualified, ei.value.path) == ("starred:dup", "agents")

    def test_ambiguity_example_skips_a_path_that_does_not_settle_it(self, sandbox):
        # Two different items under one rel_dir: `--path agents` still
        # matches both, so the next path that does settle it is named.
        _fake_taps(("owner/alpha",
                    [_entry("dup", "owner/alpha", desc="one", rel_dir="agents"),
                     _entry("dup", "owner/alpha", desc="two", rel_dir="agents"),
                     _entry("dup", "owner/alpha", desc="three", rel_dir="x/agents2")]),
                   ("beta", [_entry("dup", "beta", desc="b")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.hint == self._NAMED_COPY.replace("--path agents",
                                                         "--path x/agents2")
        assert catalog.resolve_one("owner/alpha:dup", path="x/agents2")[
            "description"] == "three"

    def test_ambiguity_example_moves_on_when_no_path_settles_the_tap(
            self, sandbox):
        # Nothing in the trusted tap can be named, so the next tap whose
        # qualified name resolves is the example.
        _fake_taps(("owner/alpha",
                    [_entry("dup", "owner/alpha", desc="one", rel_dir="agents"),
                     _entry("dup", "owner/alpha", desc="two", rel_dir="agents")]),
                   ("beta", [_entry("dup", "beta", desc="b")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.hint == "qualify it, e.g. `beta:dup`"
        assert catalog.resolve_one("beta:dup")["description"] == "b"

    def test_ambiguity_example_falls_back_to_the_trusted_tap(self, sandbox):
        # No tap can be named at all: the old example, rather than none.
        two = [("one", "agents"), ("two", "agents")]
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha", desc=d, rel_dir=p)
                                    for d, p in two]),
                   ("beta", [_entry("dup", "beta", desc=d + "b", rel_dir=p)
                             for d, p in two]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        assert ei.value.hint == "qualify it, e.g. `owner/alpha:dup`"

    def test_ambiguity_example_under_a_path_keeps_the_plain_form(self, sandbox):
        # `--path agents` already picks alpha's copy; the user keeps it and
        # qualifies the name, so the example stays `tap:name`.
        _fake_taps(("owner/alpha",
                    [_entry("dup", "owner/alpha", desc="en", rel_dir="agents"),
                     _entry("dup", "owner/alpha", desc="es", rel_dir="docs/es/agents")]),
                   ("beta", [_entry("dup", "beta", desc="b", rel_dir="agents")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup", path="agents")
        assert ei.value.hint == "qualify it, e.g. `owner/alpha:dup`"
        assert (ei.value.qualified, ei.value.path) == ("owner/alpha:dup", None)

    def test_ambiguity_example_quotes_a_path_the_shell_would_split(self, sandbox):
        _fake_taps(("owner/alpha",
                    [_entry("dup", "owner/alpha", desc="a", rel_dir="my agents"),
                     _entry("dup", "owner/alpha", desc="b", rel_dir="z/other")]),
                   ("beta", [_entry("dup", "beta", desc="b")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dup")
        # Quoted the way this platform's shell reads it: 'my agents' on
        # POSIX, "my agents" on Windows (util.shell_arg).
        assert ("`boost install owner/alpha:dup --path %s`"
                % util.shell_arg("my agents")) in ei.value.hint


class TestResolveOneVendoredCopies:
    """One tap shipping the same skill at several paths must not dead-end.

    Registries commonly vendor their own skills into plugin bundles, so a repo
    holds `skills/x/SKILL.md` *and* `plugins/pack/skills/x/SKILL.md` with
    identical frontmatter. Found by dogfooding: installing
    `debugging-and-error-recovery` reported it in "multiple taps" while naming
    one tap three times, then hinted a qualification that re-raised the very
    same error.
    """

    def _vendored(self):
        # The real shape from lingxling/awesome-skills-cn: three paths, one
        # description, one version — nothing a user could choose between.
        return [_entry("dbg", "t", desc="same", rel_dir=d) for d in (
            "antigravity/plugins/pack-claude/skills/dbg",
            "antigravity/skills/dbg",
            "antigravity/plugins/pack/skills/dbg")]

    def test_indistinguishable_copies_in_one_tap_resolve(self, sandbox):
        # The disambiguation prompt was unanswerable: same name, description,
        # version and meta. Picking one is strictly better than refusing.
        _fake_taps(("t", self._vendored()))
        assert catalog.resolve_one("dbg")["name"] == "dbg"

    def test_the_shallowest_copy_wins_and_is_stable(self, sandbox):
        # Deterministic on purpose — a resolver that varied with dict order
        # would install a different directory run to run. Shallowest path is
        # the canonical copy; the vendored ones sit deeper by construction.
        _fake_taps(("t", self._vendored()))
        first = catalog.resolve_one("dbg")["rel_dir"]
        assert first == "antigravity/skills/dbg"
        _fake_taps(("t", list(reversed(self._vendored()))))
        assert catalog.resolve_one("dbg")["rel_dir"] == first

    def test_equal_depth_copies_break_the_tie_lexicographically(self, sandbox):
        # Without the second sort key the pick would fall back to dict order,
        # which is stable within a run and therefore looks fine in a test while
        # still varying across machines.
        _fake_taps(("t", [_entry("dbg", "t", desc="same", rel_dir=d)
                          for d in ("z/dbg", "m/dbg", "a/dbg")]))
        assert catalog.resolve_one("dbg")["rel_dir"] == "a/dbg"

    def test_same_tap_but_genuinely_different_still_asks(self, sandbox):
        # Differing descriptions mean the user CAN tell them apart, so the
        # choice is theirs to make. Collapsing here would silently install one
        # of two real alternatives.
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError):
            catalog.resolve_one("dbg")

    def test_the_ambiguity_hint_names_the_way_out(self, sandbox):
        """The error told the user to "inspect the paths above" and offered no
        syntax that could act on it — a dead end. It must name `--path`."""
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("dbg")
        assert "--path" in (excinfo.value.hint or "")

    def test_the_ambiguity_hint_names_a_command_that_actually_takes_path(self, sandbox):
        """Bare `--path <one of the above>` was only actionable for `install`
        (and, for an unrelated reason, `recommend`/`infer` — their `--path` is
        a project directory). Every other caller of `resolve_one` — `adapt`,
        `run`, `log`, `home`, `explain`, `cat`, … — has no such flag, so
        following the old hint there earned `unrecognized arguments: --path`.
        `install --path` works for any of them: those callers resolve an
        installed copy through the lock file before ever reaching the
        catalog, so installing one clears the ambiguity everywhere."""
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("dbg")
        hint = excinfo.value.hint or ""
        assert "boost install t:dbg --path" in hint

    def test_the_hinted_command_resolves_when_another_tap_ships_it(self, sandbox):
        """The hint dropped the qualifier, so with the name in a second tap
        the suggested `install dbg --path a/dbg` failed with the cross-tap
        error and pointed at the wrong tap. Following it now resolves."""
        _fake_taps(("alpha", [_entry("dbg", "alpha", desc="alpha's",
                                     rel_dir="a/dbg")]),
                   ("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(catalog.SameTapAmbiguity) as excinfo:
            catalog.resolve_one("t:dbg")
        assert excinfo.value.hint == (
            "that registry ships one name twice — read one with `boost cat "
            "t:dbg --path <one of the above>`, or install one with `boost "
            "install t:dbg --path <one of the above>` and retry; raise it "
            "with the tap")
        assert excinfo.value.qualified == "t:dbg"
        got = catalog.resolve_one(excinfo.value.qualified, path="a/dbg")
        assert (got["tap"], got["description"]) == ("t", "python")

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
    def test_the_ambiguity_hint_quotes_a_tap_name_with_an_apostrophe(
            self, sandbox):
        tap = "fix-ture's-\u00e9"
        _fake_taps((tap, [_entry("dbg", tap, desc="python", rel_dir="a/dbg"),
                          _entry("dbg", tap, desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(catalog.SameTapAmbiguity) as excinfo:
            catalog.resolve_one("dbg")
        spec = "'fix-ture'\"'\"'s-é:dbg'"
        assert excinfo.value.hint == (
            "that registry ships one name twice — read one with `boost cat "
            "%s --path <one of the above>`, or install one with `boost "
            "install %s --path <one of the above>` and retry; raise it with "
            "the tap" % (spec, spec))
        read, install = (excinfo.value.hint.split("`")[i].split(" --path")[0]
                         for i in (1, 3))
        assert shlex.split(read) == ["boost", "cat", "%s:dbg" % tap]
        assert shlex.split(install) == ["boost", "install", "%s:dbg" % tap]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
    def test_the_path_grammar_hint_quotes_tap_and_path(self, sandbox):
        # `tap:dir/skill` misreads the grammar; the suggested `--path` form
        # must paste as-is when the tap name carries an apostrophe.
        tap = "o'tap"
        _fake_taps((tap, [_entry("dbg", tap, rel_dir="a b/dbg")]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("%s:a b/dbg" % tap)
        hint = excinfo.value.hint or ""
        assert hint == (
            "`tap:skill` picks the registry; to pick a copy inside one, use "
            "--path: `boost install 'o'\"'\"'tap:dbg' --path 'a b/dbg'`")
        assert shlex.split(hint.split("`")[3]) == [
            "boost", "install", "o'tap:dbg", "--path", "a b/dbg"]

    def test_the_ambiguity_message_names_the_entry_s_own_kind(self, sandbox):
        """A workflow sharing a name inside one tap was still reported as
        `different skills` — the kind was hardcoded rather than read off the
        entry. Verified live: `csharp-reviewer` is a workflow."""
        wf = _entry("csharp-reviewer", "t", desc="a", rel_dir="a/csharp-reviewer")
        wf["kind"] = "workflow"
        wf2 = _entry("csharp-reviewer", "t", desc="b", rel_dir="b/csharp-reviewer")
        wf2["kind"] = "workflow"
        _fake_taps(("t", [wf, wf2]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("csharp-reviewer")
        assert "different workflows in" in excinfo.value.message
        assert "different skills in" not in excinfo.value.message

    def test_the_ambiguity_message_names_each_kind_when_they_differ(
            self, sandbox):
        """A skill, a command and a rule sharing a name were reported as
        "3 different workflows" — the first match's kind for all three."""
        sk = _entry("dual", "t", desc="a", rel_dir="skills/dual")
        wf = _entry("dual", "t", desc="b", rel_dir="commands")
        wf["kind"] = "workflow"
        ru = _entry("dual", "t", desc="c", rel_dir="rules")
        ru["kind"] = "rule"
        _fake_taps(("t", [wf, ru, sk]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("dual")
        assert excinfo.value.message == (
            "'dual' matches 3 different items in t: commands (workflow), "
            "rules (rule), skills/dual (skill)")

    def test_the_ambiguity_message_defaults_to_skill_when_kind_is_absent(self, sandbox):
        """A cache written before `kind` was recorded must not crash or claim
        an unknown kind — `skill` is what every entry was before kinds
        existed."""
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("dbg")
        assert "different skills in" in excinfo.value.message

    def test_path_picks_one_of_two_real_alternatives(self, sandbox):
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        assert catalog.resolve_one("dbg", path="b/dbg")["description"] == "rust"
        assert catalog.resolve_one("dbg", path="a/dbg")["description"] == "python"

    def test_path_may_be_a_trailing_segment(self, sandbox):
        """Users copy a path out of the error, but a deep vendored path is long;
        matching on a suffix keeps `--path skills/dbg` usable."""
        _fake_taps(("t", [_entry("dbg", "t", desc="py", rel_dir="deep/x/skills/dbg"),
                          _entry("dbg", "t", desc="rs", rel_dir="b/dbg")]))
        assert catalog.resolve_one("dbg", path="skills/dbg")["description"] == "py"

    def test_the_suffix_match_respects_segment_boundaries(self, sandbox):
        """`endswith(want)` without the leading slash would let `--path s/dbg`
        be satisfied by `not-s/dbg` — a different directory entirely."""
        _fake_taps(("t", [_entry("dbg", "t", desc="wrong", rel_dir="x/not-s/dbg"),
                          _entry("dbg", "t", desc="right", rel_dir="x/s/dbg")]))
        assert catalog.resolve_one("dbg", path="s/dbg")["description"] == "right"

    def test_path_that_matches_nothing_lists_the_real_ones(self, sandbox):
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("dbg", path="nope/dbg")
        hint = excinfo.value.hint or ""
        assert "a/dbg" in hint and "b/dbg" in hint

    def test_path_that_matches_nothing_says_a_path_ends_with_not_under(self, sandbox):
        """`--path plugins/tdd/skills` was refused as not "under" the very path
        the error's own hint listed (`plugins/tdd/skills/test-driven-development`)
        — matching is suffix-only by design, so the wording must say so instead
        of claiming a containment relation it doesn't check."""
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg")]))
        with pytest.raises(BoostError) as excinfo:
            catalog.resolve_one("dbg", path="nope/dbg")
        assert excinfo.value.message == "no copy of 'dbg' whose path ends with 'nope/dbg'"
        assert "under" not in excinfo.value.message
        assert excinfo.value.hint == "pass a trailing segment of one of: a/dbg"

    def test_an_exact_path_beats_a_suffix_match(self, sandbox):
        """The real shape from DietrichGebert/ponytail: a canonical
        `skills/ponytail` and an agent mirror `.openclaw/skills/ponytail`. The
        suffix rule alone matches both, so `--path skills/ponytail` — the exact
        rel_dir of one of them — must mean that one, not "still ambiguous"."""
        _fake_taps(("t", [_entry("dbg", "t", desc="canon", rel_dir="skills/dbg"),
                          _entry("dbg", "t", desc="mirror",
                                 rel_dir=".openclaw/skills/dbg")]))
        assert catalog.resolve_one("dbg", path="skills/dbg")["description"] == "canon"
        assert catalog.resolve_one(
            "dbg", path=".openclaw/skills/dbg")["description"] == "mirror"

    def test_path_still_ambiguous_is_still_an_error(self, sandbox):
        """A suffix loose enough to hit both candidates must not silently pick."""
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/skills/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/skills/dbg")]))
        with pytest.raises(BoostError):
            catalog.resolve_one("dbg", path="skills/dbg")

    def test_path_cannot_traverse_out_of_the_catalog(self, sandbox):
        """--path only *filters* rows the catalog already has; it never builds
        a filesystem path. Traversal therefore cannot select anything — it can
        only fail to match. Pinned so a future rewrite cannot quietly make this
        flag a path constructor.
        """
        _fake_taps(("t", [_entry("dbg", "t", desc="a", rel_dir="skills/dbg"),
                          _entry("dbg", "t", desc="b", rel_dir="other/dbg")]))
        for hostile in ("../../etc/passwd", "/etc/passwd", "../skills/dbg"):
            with pytest.raises(BoostError):
                catalog.resolve_one("dbg", path=hostile)

    def test_path_does_not_defeat_the_cross_tap_refusal(self, sandbox):
        """Provenance stays load-bearing: --path must never merge two taps."""
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha", rel_dir="s/dup")]),
                   ("owner/beta", [_entry("dup", "owner/beta", rel_dir="s/dup")]))
        with pytest.raises(BoostError):
            catalog.resolve_one("dup", path="s/dup")

    def test_path_is_honoured_when_the_name_is_already_unique(self, sandbox):
        _fake_taps(("t", [_entry("solo", "t", rel_dir="a/solo")]))
        assert catalog.resolve_one("solo", path="a/solo")["name"] == "solo"

    def test_a_wrong_path_is_an_error_even_when_the_name_is_unique(self, sandbox):
        """Ignoring an unmatched --path would install the very copy the user
        was trying to steer away from, and report success doing it."""
        _fake_taps(("t", [_entry("solo", "t", rel_dir="a/solo")]))
        with pytest.raises(BoostError):
            catalog.resolve_one("solo", path="typo/solo")

    def test_identical_across_taps_still_asks(self, sandbox):
        # Provenance is the whole point of a tap. Two registries shipping
        # byte-identical text are still two different supply chains, and
        # typosquatting makes that distinction load-bearing (see typosquat.py).
        _fake_taps(("owner/alpha", [_entry("dup", "owner/alpha", desc="same")]),
                   ("owner/beta", [_entry("dup", "owner/beta", desc="same")]))
        with pytest.raises(BoostError):
            catalog.resolve_one("dup")

    def test_a_tap_is_never_listed_twice(self, sandbox):
        # "exists in multiple taps: t, t, t" is simply false.
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dbg")
        assert ei.value.message.count("t,") == 0
        assert "multiple taps" not in ei.value.message

    def test_one_tap_error_names_the_paths_not_a_useless_qualifier(self, sandbox):
        # The old hint said "qualify by tap" when every candidate shared a tap,
        # so following it reproduced the error verbatim. What distinguishes
        # these rows is their path, so that is what the user must be shown.
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("dbg")
        shown = ei.value.message + " " + (ei.value.hint or "")
        assert "a/dbg" in shown and "b/dbg" in shown
        assert "qualify it" not in shown

    def test_an_already_qualified_name_is_not_qualified_twice(self, sandbox):
        # A bare tap TAIL can still be ambiguous across owners, so a qualified
        # input can reach the multi-tap branch — which is where the hint used
        # to emit `owner/skills:skills:dbg`, a string that can never resolve.
        _fake_taps(("owner/skills", [_entry("dbg", "owner/skills")]),
                   ("other/skills", [_entry("dbg", "other/skills")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("skills:dbg")
        assert ei.value.hint.endswith(":dbg`"), ei.value.hint
        assert "skills:skills" not in ei.value.hint

    def test_the_one_tap_error_names_the_bare_skill(self, sandbox):
        # Pins that the message reports the skill, not the tap prefix sliced
        # off the qualified input.
        _fake_taps(("t", [_entry("dbg", "t", desc="python", rel_dir="a/dbg"),
                          _entry("dbg", "t", desc="rust", rel_dir="b/dbg")]))
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("t:dbg")
        assert ei.value.message.startswith("'dbg' matches 2 ")


class TestSearchRanking:
    def test_tier_ordering_and_exact_scores(self):
        entries = [
            _entry("styler", "t", desc="code fmt utility"),
            _entry("auto-fmt-x", "t"),
            _entry("unrelated", "t", desc="nothing here"),
            _entry("fmt", "t"),
            _entry("fmt-check", "t"),
        ]
        res = catalog.search("fmt", entries=entries)
        assert [e["name"] for e, _ in res] == ["fmt", "fmt-check", "auto-fmt-x", "styler"]
        assert [s for _, s in res] == [114, 94, 74, 38]

    def test_no_match_excluded(self):
        res = catalog.search("fmt", entries=[_entry("unrelated", "t", desc="none")])
        assert res == []

    def test_curated_tiebreak_beats_name_order(self):
        entries = [_entry("az-fmt", "t"), _entry("zz-fmt", "t", curated=True)]
        res = catalog.search("fmt", entries=entries)
        assert [(e["name"], s) for e, s in res] == [("zz-fmt", 77), ("az-fmt", 74)]

    def test_equal_scores_sorted_by_name(self):
        entries = [_entry("beta-fmt", "t"), _entry("alpha-fmt", "t")]
        res = catalog.search("fmt", entries=entries)
        assert [(e["name"], s) for e, s in res] == [("alpha-fmt", 74), ("beta-fmt", 74)]

    def test_empty_query_is_prefix_of_everything(self):
        # "" is a prefix of every name, so an empty query ranks all entries
        # at the prefix tier (80), name-sorted — list-all semantics.
        entries = [_entry("bbb", "t", desc="x"), _entry("aaa", "t")]
        res = catalog.search("", entries=entries)
        assert [(e["name"], s) for e, s in res] == [("aaa", 80), ("bbb", 80)]

    def test_query_case_insensitive(self):
        res = catalog.search("FMT", entries=[_entry("fmt", "t")])
        assert [(e["name"], s) for e, s in res] == [("fmt", 114)]

    def test_multi_token_query_splits_on_separators(self):
        res = catalog.search("alpha beta", entries=[_entry("alpha-beta", "t")])
        assert [(e["name"], s) for e, s in res] == [("alpha-beta", 28)]

    def test_meta_only_match_scores_2(self):
        e = _entry("x", "t", meta={"tags": ["security"]})
        res = catalog.search("security", entries=[e])
        assert [(m["name"], s) for m, s in res] == [("x", 2)]

    def test_meta_key_still_matches(self):
        # keys are part of the search text, just as json.dumps(meta) included
        # them — a query for a frontmatter key name still scores.
        e = _entry("x", "t", meta={"framework": "react"})
        assert [(m["name"], s) for m, s in catalog.search("framework", entries=[e])] \
            == [("x", 2)]

    def test_meta_nested_value_matches(self):
        e = _entry("x", "t", meta={"requires": [{"skill": "planning"}]})
        assert [(m["name"], s) for m, s in catalog.search("planning", entries=[e])] \
            == [("x", 2)]

    def test_desc_bonus_adds_to_name_score_not_replaces(self):
        # An entry that matches BOTH the name and the description must accrue the
        # description bonus (+30) ON TOP of the name-tier score, never reset to
        # it. name "fmt-tool" starts-with "fmt" (+80) + token "fmt" in name (+12)
        # + desc "a fmt helper" contains "fmt" (+30) + token in desc (+6) + token
        # in blob (+2) = 130. (Pins `score += 30`, not `score = 30`.)
        e = _entry("fmt-tool", "t", desc="a fmt helper")
        assert [(m["name"], s) for m, s in catalog.search("fmt", entries=[e])] \
            == [("fmt-tool", 130)]


class TestMetaText:
    def test_flattens_keys_and_values_lowercased(self):
        assert catalog._meta_text({"Tags": ["AI", "ML"]}) == "tags ai ml"

    def test_nested_dicts_and_lists(self):
        out = catalog._meta_text({"a": {"b": [1, "Two"]}})
        assert out == "a b 1 two"

    def test_skips_none_and_empty(self):
        assert catalog._meta_text({}) == ""
        assert catalog._meta_text(None) == ""
        assert catalog._meta_text({"k": None}) == "k"

    def test_description_only_match(self):
        e = _entry("styler", "t", desc="handles jira tickets")
        res = catalog.search("jira", entries=[e])
        assert [(m["name"], s) for m, s in res] == [("styler", 38)]

    def test_curated_entry_with_no_match_is_excluded(self):
        res = catalog.search("xyzzy", entries=[_entry("unrelated", "t", curated=True)])
        assert res == []


class TestSearchBlobPrecompute:
    def test_search_blob_flattens_name_desc_meta_lowercased(self):
        blob = catalog._search_blob(
            "Foo-Bar", "Desc Here", {"tags": ["Alpha"], "x": "On"})
        assert blob == "foo-bar desc here tags alpha x on"

    def test_search_blob_tolerates_empty_description(self):
        assert catalog._search_blob("name", "", {}) == "name  "
        assert catalog._search_blob("name", None, {}) == "name  "

    def test_make_entry_precomputes_blob(self, tmp_path):
        f = tmp_path / "SKILL.md"
        f.write_text("body", encoding="utf-8")
        e = catalog._make_entry(
            tmp_path, f, "skill", "fallback-name", "tap", False,
            {"tags": ["Kubernetes"]}, "Handles clusters")
        assert e["search_blob"] == "fallback-name handles clusters tags kubernetes"

    def test_search_reads_precomputed_blob_not_live_meta(self):
        # Token lives only in search_blob, not in meta -> a match proves search
        # consumed the precomputed blob rather than re-walking meta.
        e = _entry("x", "t", meta={})
        e["search_blob"] = "x  zzsentinel"
        res = catalog.search("zzsentinel", entries=[e])
        assert [(m["name"], s) for m, s in res] == [("x", 2)]

    def test_search_falls_back_when_blob_absent(self):
        # Older caches / raw entries have no blob -> recompute from meta.
        e = _entry("x", "t", meta={"tags": ["fallbackword"]})
        assert "search_blob" not in e
        res = catalog.search("fallbackword", entries=[e])
        assert [(m["name"], s) for m, s in res] == [("x", 2)]


class TestCuratedEntries:
    def test_dedupes_by_name_keeping_first(self):
        # A registry that mirrors one skill into several locale copies must
        # count once, not once per mirror — the exact defect that made a
        # curated-fallback recommendation list show one name 6 of 8 rows.
        a = _entry("python-patterns", "tap-a", desc="original", curated=True)
        b = _entry("python-patterns", "tap-b", desc="mirror", curated=True)
        c = _entry("react-patterns", "tap-a", curated=True)
        assert catalog.curated_entries([a, b, c]) == [a, c]

    def test_excludes_non_curated_entries(self):
        curated = _entry("x", "t", curated=True)
        plain = _entry("y", "t", curated=False)
        assert catalog.curated_entries([plain, curated]) == [curated]

    def test_empty_when_nothing_curated(self):
        assert catalog.curated_entries([_entry("x", "t")]) == []


class TestPublicEntry:
    def test_strips_search_blob(self):
        e = _entry("x", "t")
        e["search_blob"] = "x t"
        pub = catalog.public_entry(e)
        assert "search_blob" not in pub
        assert pub["name"] == "x"

    def test_tolerates_a_missing_blob(self):
        e = _entry("x", "t")
        assert "search_blob" not in e
        assert catalog.public_entry(e) == e

    def test_does_not_mutate_the_original(self):
        e = _entry("x", "t")
        e["search_blob"] = "x t"
        catalog.public_entry(e)
        assert "search_blob" in e


class TestLintTargets:
    """`boost lint` scores a SKILL.md directory, so only skills are lintable.

    Rules and workflows are single files with no SKILL.md, so linting them
    scored every one a 0 with a bogus "missing SKILL.md" — the tap's score was
    a function of how many rules it shipped. They are now split out and
    reported as skipped rather than scored or silently dropped.
    """

    ROOT = Path("/taps/demo")

    def _e(self, name, kind=None, rel_dir="."):
        e = {"name": name, "rel_dir": rel_dir}
        if kind is not None:
            e["kind"] = kind
        return e

    def test_skills_become_targets_rules_and_workflows_are_skipped(self):
        entries = [self._e("brainstorm", "skill", "skills/brainstorm"),
                   self._e("py-style", "rule", "rules/py-style.mdc"),
                   self._e("ship-it", "workflow", "commands/ship-it.md")]
        targets, skipped = catalog.lint_targets(entries, self.ROOT)
        assert targets == [("brainstorm", self.ROOT / "skills/brainstorm")]
        # Exact dicts, not just a count: the kind is what the message prints,
        # so a mutant swapping it must fail here.
        assert skipped == [{"name": "py-style", "kind": "rule"},
                           {"name": "ship-it", "kind": "workflow"}]

    def test_a_kindless_entry_counts_as_a_skill(self):
        # Caches written before kinds existed have no `kind`. Treating those
        # as non-skills would make `lint` silently skip everything.
        targets, skipped = catalog.lint_targets([self._e("legacy")], self.ROOT)
        assert targets == [("legacy", self.ROOT)]
        assert skipped == []

    def test_rel_dir_dot_is_the_tap_root_itself(self):
        targets, _ = catalog.lint_targets([self._e("top", "skill", ".")],
                                          self.ROOT)
        assert targets == [("top", self.ROOT)]      # not ROOT/"."

    def test_nested_rel_dir_is_joined(self):
        targets, _ = catalog.lint_targets(
            [self._e("deep", "skill", "a/b/c")], self.ROOT)
        assert targets == [("deep", self.ROOT / "a" / "b" / "c")]

    def test_names_filter_selects_only_the_named_skill(self):
        entries = [self._e("one", "skill", "one"), self._e("two", "skill", "two")]
        targets, skipped = catalog.lint_targets(entries, self.ROOT, ["two"])
        assert targets == [("two", self.ROOT / "two")]
        assert skipped == []

    def test_an_explicitly_named_rule_is_reported_not_dropped(self):
        # The whole point of returning `skipped`: asking to lint a rule by name
        # must say why nothing happened, not exit silently having done nothing.
        entries = [self._e("one", "skill", "one"),
                   self._e("py-style", "rule", "rules/py-style.mdc")]
        targets, skipped = catalog.lint_targets(entries, self.ROOT, ["py-style"])
        assert targets == []
        assert skipped == [{"name": "py-style", "kind": "rule"}]

    def test_an_empty_names_list_does_not_filter_everything_out(self):
        # `args.names or None` yields None for [], but guard the falsy case
        # here too: a mutant turning `if wanted` into `if wanted is not None`
        # would filter every entry away and lint nothing.
        entries = [self._e("one", "skill", "one")]
        assert catalog.lint_targets(entries, self.ROOT, [])[0] == \
            [("one", self.ROOT / "one")]

    def test_order_is_preserved(self):
        entries = [self._e(n, "skill", n) for n in ("c", "a", "b")]
        targets, _ = catalog.lint_targets(entries, self.ROOT)
        assert [n for n, _p in targets] == ["c", "a", "b"]

    def test_no_entries_is_two_empty_lists(self):
        assert catalog.lint_targets([], self.ROOT) == ([], [])

    def test_a_string_tap_root_works_like_a_path(self):
        # cmd_lint passes tap.path (a Path), but the signature accepts str and
        # the join must not become string concatenation.
        targets, _ = catalog.lint_targets([self._e("s", "skill", "d")],
                                          "/taps/demo")
        assert targets == [("s", Path("/taps/demo/d"))]

    def _ec(self, name, content, rel_dir):
        """A skill entry carrying a content digest, for the dedup tests."""
        e = self._e(name, "skill", rel_dir)
        e["content"] = content
        return e

    def test_mirrors_sharing_a_content_digest_collapse_to_one_target(self):
        # A registry vendoring the same skill per agent (claude/, cursor/,
        # windsurf/, ...) used to print one row per mirror — 9 indistinguishable
        # rows for 2 real skills over a whole tap. Same content -> one target,
        # and the survivor is the first one scanned.
        entries = [self._ec("tdd", "abc123", "claude/tdd"),
                   self._ec("tdd", "abc123", "cursor/tdd"),
                   self._ec("tdd", "abc123", "windsurf/tdd")]
        targets, skipped = catalog.lint_targets(entries, self.ROOT)
        assert targets == [("tdd", self.ROOT / "claude/tdd")]
        assert skipped == []

    def test_entries_without_a_content_digest_never_collapse(self):
        # "absent digest never matches" — caches written before content-hashing
        # existed must keep listing every copy rather than silently merging
        # unrelated entries that all happen to have no digest.
        entries = [self._e("tdd", "skill", "one/tdd"),
                   self._e("tdd", "skill", "two/tdd")]
        targets, _ = catalog.lint_targets(entries, self.ROOT)
        assert [p for _n, p in targets] == [self.ROOT / "one/tdd",
                                            self.ROOT / "two/tdd"]

    def test_same_name_different_content_stays_two_rows_with_rel_dir(self):
        # Genuinely different skills that happen to share a name must not
        # collapse (their content differs) — but must stop printing identical
        # label text, so rel_dir is folded into the label to disambiguate.
        entries = [self._ec("tdd", "abc123", "one/tdd"),
                   self._ec("tdd", "xyz789", "two/tdd")]
        targets, _ = catalog.lint_targets(entries, self.ROOT)
        assert targets == [("tdd (one/tdd)", self.ROOT / "one/tdd"),
                           ("tdd (two/tdd)", self.ROOT / "two/tdd")]

    def test_a_name_with_no_collision_keeps_the_bare_label(self):
        entries = [self._ec("solo", "abc123", "solo")]
        targets, _ = catalog.lint_targets(entries, self.ROOT)
        assert targets == [("solo", self.ROOT / "solo")]

    def test_distinct_content_summary_count_reflects_collapsed_targets(self):
        # `cmd_lint` reports `len(results)`, built one-to-one from `targets` —
        # so the dedup above is what makes the summary say "distinct skills",
        # without any extra counting logic in the command layer.
        entries = [self._ec("tdd", "abc123", "claude/tdd"),
                   self._ec("tdd", "abc123", "cursor/tdd"),
                   self._ec("other", "def456", "other")]
        targets, _ = catalog.lint_targets(entries, self.ROOT)
        assert len(targets) == 2

    def test_unknown_name_raises_instead_of_silently_dropping(self):
        entries = [self._e("one", "skill", "one")]
        with pytest.raises(BoostError, match="nosuchskill"):
            catalog.lint_targets(entries, self.ROOT, ["nosuchskill"])

    def test_unknown_name_mixed_with_a_valid_one_still_raises(self):
        # A typo mixed with a real name must not vanish behind the real
        # name's success — that is exactly how a misspelling passed CI
        # silently before this fix.
        entries = [self._e("one", "skill", "one")]
        with pytest.raises(BoostError, match="nosuchskill"):
            catalog.lint_targets(entries, self.ROOT, ["one", "nosuchskill"])

    def test_unknown_name_matching_a_skipped_rule_does_not_raise(self):
        # A rule/workflow name is a legitimate (if non-lintable) match — it
        # belongs in `skipped`, not in the unknown-name error.
        entries = [self._e("py-style", "rule", "rules/py-style.mdc")]
        targets, skipped = catalog.lint_targets(entries, self.ROOT, ["py-style"])
        assert targets == []
        assert skipped == [{"name": "py-style", "kind": "rule"}]


class TestPathTarget:
    """`is_path_target` / `resolve_path_target` let `boost lint` score a
    skill directory on disk before it is ever installed."""

    def test_a_relative_path_with_a_separator_is_a_path_target(self):
        assert catalog.is_path_target("./my-skill") is True

    def test_a_windows_style_separator_is_a_path_target(self):
        assert catalog.is_path_target("some\\dir") is True

    def test_a_bare_name_that_does_not_exist_is_not_a_path_target(self):
        assert catalog.is_path_target("nonexistent-bare-name-xyz") is False

    def test_a_bare_name_that_exists_on_disk_is_a_path_target(self, tmp_path,
                                                               monkeypatch):
        (tmp_path / "my-skill").mkdir()
        monkeypatch.chdir(tmp_path)
        assert catalog.is_path_target("my-skill") is True

    def test_resolve_directory_returns_it_unchanged(self, tmp_path):
        d = tmp_path / "my-skill"
        d.mkdir()
        assert catalog.resolve_path_target(str(d)) == d

    def test_resolve_a_skill_md_file_returns_its_parent_directory(self, tmp_path):
        d = tmp_path / "my-skill"
        d.mkdir()
        md = d / "SKILL.md"
        md.write_text("---\nname: my-skill\n---\n", encoding="utf-8")
        assert catalog.resolve_path_target(str(md)) == d

    def test_resolve_a_missing_path_raises(self, tmp_path):
        with pytest.raises(BoostError, match="no such directory"):
            catalog.resolve_path_target(str(tmp_path / "nope"))


class TestEntryCategory:
    """`scan_dir` stamps a `category` on every entry: the item's own
    frontmatter wins, then its first tag, then its tap's registry category."""

    def test_own_frontmatter_category_wins(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "registry_categories",
                            lambda: {"acme/tap": "ai"})
        root = tmp_path / "tap"
        write_skill(root / "s", "---\ncategory: security\ntags: [ui]\n---")
        (e,) = catalog.scan_dir(root, tap_name="acme/tap")
        assert e["category"] == "security"

    def test_falls_back_to_first_tag_when_no_category(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "registry_categories",
                            lambda: {"acme/tap": "ai"})
        root = tmp_path / "tap"
        write_skill(root / "s", "---\ntags: [design, ui]\n---")
        (e,) = catalog.scan_dir(root, tap_name="acme/tap")
        assert e["category"] == "design"

    def test_falls_back_to_tap_category_when_item_declares_nothing(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "registry_categories",
                            lambda: {"acme/tap": "ai"})
        root = tmp_path / "tap"
        write_skill(root / "s")
        (e,) = catalog.scan_dir(root, tap_name="acme/tap")
        assert e["category"] == "ai"

    def test_empty_when_neither_item_nor_tap_declares_one(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "registry_categories", lambda: {})
        root = tmp_path / "tap"
        write_skill(root / "s")
        (e,) = catalog.scan_dir(root, tap_name="unbundled/tap")
        assert e["category"] == ""

    def test_blank_tags_entries_are_skipped_for_the_first_real_one(
            self, tmp_path, monkeypatch):
        # A mutant that used tags[0] unconditionally would return "" here
        # instead of falling through to the first non-blank tag.
        monkeypatch.setattr(config, "registry_categories", lambda: {})
        root = tmp_path / "tap"
        write_skill(root / "s", "---\ntags: ['', '  ', backend]\n---")
        (e,) = catalog.scan_dir(root, tap_name="acme/tap")
        assert e["category"] == "backend"

    def test_registry_categories_looked_up_once_per_scan_not_per_entry(
            self, tmp_path, monkeypatch):
        calls = []
        real = config.registry_categories

        def counting():
            calls.append(1)
            return real()

        monkeypatch.setattr(config, "registry_categories", counting)
        root = tmp_path / "tap"
        write_skill(root / "a")
        write_skill(root / "b")
        write_skill(root / "c")
        entries = catalog.scan_dir(root, tap_name="acme/tap")
        assert len(entries) == 3
        assert len(calls) == 1


class TestMatchesAndFilterByCategory:
    def test_empty_filter_matches_everything(self):
        assert catalog.matches_category(_entry("x", "t"), "")

    def test_empty_filter_never_excludes_even_a_categoryless_entry(self):
        e = _entry("x", "t")
        assert "category" not in e
        assert catalog.matches_category(e, "")

    def test_case_insensitive_match(self):
        e = _entry("x", "t") | {"category": "AI"}
        assert catalog.matches_category(e, "ai")
        assert catalog.matches_category(e, "Ai")

    def test_no_match_for_a_different_category(self):
        e = _entry("x", "t") | {"category": "ai"}
        assert not catalog.matches_category(e, "ui")

    def test_missing_category_only_matches_an_empty_filter(self):
        e = _entry("x", "t")
        assert not catalog.matches_category(e, "ai")

    def test_missing_category_is_filed_as_uncategorized(self):
        e = _entry("x", "t")
        assert catalog.matches_category(e, "uncategorized")
        assert catalog.matches_category(e | {"category": ""}, "Uncategorized")

    def test_a_categorised_entry_is_not_uncategorized(self):
        e = _entry("x", "t") | {"category": "ai"}
        assert not catalog.matches_category(e, "uncategorized")

    def test_tap_fallback_files_a_categoryless_entry(self):
        e = _entry("x", "acme/tap")
        cats = {"acme/tap": "Testing"}
        assert catalog.matches_category(e, "testing", cats)
        assert not catalog.matches_category(e, "uncategorized", cats)

    def test_filter_by_category_passes_the_tap_fallback(self):
        entries = [_entry("a", "acme/tap"), _entry("b", "other/tap")]
        got = catalog.filter_by_category(entries, "testing",
                                         {"acme/tap": "testing"})
        assert [e["name"] for e in got] == ["a"]

    def test_filter_by_category_narrows_the_list(self):
        entries = [_entry("a", "t") | {"category": "ai"},
                  _entry("b", "t") | {"category": "ui"},
                  _entry("c", "t") | {"category": "ai"}]
        assert [e["name"] for e in catalog.filter_by_category(entries, "ai")] \
            == ["a", "c"]

    def test_filter_by_category_empty_is_a_no_op(self):
        entries = [_entry("a", "t"), _entry("b", "t")]
        assert catalog.filter_by_category(entries, "") == entries


class TestInstalledRow:
    """One tap can ship a name as a skill and a workflow; the installed one's
    row is the one with its tap, its kind and its recorded source."""

    def _matches(self):
        return [{"name": "wf", "tap": "t", "kind": "skill", "rel_dir": "skills/wf",
                 "skill_md": "skills/wf/SKILL.md", "description": "skill"},
                {"name": "wf", "tap": "t", "kind": "workflow", "rel_dir": "a",
                 "skill_md": "a/wf.md", "description": "first workflow"},
                {"name": "wf", "tap": "t", "kind": "workflow", "rel_dir": "b",
                 "skill_md": "b/wf.md", "description": "second workflow"},
                {"name": "wf", "tap": "other", "kind": "workflow",
                 "rel_dir": "b", "skill_md": "b/wf.md",
                 "description": "other tap"}]

    def test_kind_and_source_file_pick_the_row(self):
        row = catalog.installed_row(self._matches(), "workflow",
                                    {"tap": "t", "source_file": "b/wf.md"})
        assert row is not None
        assert row["description"] == "second workflow"

    def test_a_skill_never_takes_a_workflow_row(self):
        row = catalog.installed_row(self._matches()[1:], "skill",
                                    {"tap": "t", "source_dir": "skills/wf"})
        assert row is None

    def test_a_kindless_row_counts_as_a_skill(self):
        matches = [{"name": "x", "tap": "t", "rel_dir": "x", "description": "d"}]
        assert catalog.installed_row(matches, "skill",
                                     {"tap": "t", "source_dir": "x"}) is matches[0]
        assert catalog.installed_row(matches, "workflow", {"tap": "t"}) is None

    def test_another_taps_row_is_not_this_items(self):
        row = catalog.installed_row(self._matches(), "workflow",
                                    {"tap": "other", "source_file": "b/wf.md"})
        assert row is not None
        assert row["description"] == "other tap"
        assert catalog.installed_row(self._matches(), "workflow",
                                     {"tap": "gone"}) is None


class TestRenamedRow:
    """An installed rule or workflow whose name no row carries any more is
    found again by the file the lock recorded, when that file is still
    catalogued (under another name)."""

    ROWS: ClassVar[list[dict]] = [
        {"name": "qa", "tap": "t", "kind": "workflow",
         "skill_md": "agents/qa.agent.md"},
        {"name": "qa", "tap": "t", "kind": "rule",
         "skill_md": "rules/qa.mdc"},
        {"name": "qa", "tap": "other", "kind": "workflow",
         "skill_md": "agents/x.agent.md"},
        {"name": "x", "tap": "other", "kind": "workflow",
         "skill_md": "agents/qa.agent.md"}]

    def test_the_recorded_file_names_the_row(self):
        row = catalog.renamed_row(
            {"tap": "t", "source_file": "agents/qa.agent.md"}, "workflow",
            iter(self.ROWS))
        assert row is self.ROWS[0]

    def test_only_this_taps_row_and_this_kind(self):
        assert catalog.renamed_row(
            {"tap": "t", "source_file": "rules/qa.mdc"}, "workflow",
            self.ROWS) is None
        assert catalog.renamed_row(
            {"tap": "gone", "source_file": "agents/qa.agent.md"},
            "workflow", self.ROWS) is None
        assert catalog.renamed_row(
            {"tap": "other", "source_file": "agents/qa.agent.md"},
            "workflow", self.ROWS) is self.ROWS[3]

    def test_a_kindless_row_counts_as_a_skill(self):
        rows = [{"name": "s", "tap": "t", "skill_md": "s/SKILL.md"}]
        assert catalog.renamed_row({"tap": "t", "source_file": "s/SKILL.md"},
                                   "skill", rows) is rows[0]

    def test_no_recorded_file_finds_nothing(self):
        rows = [{"name": "x", "tap": "t", "kind": "workflow", "skill_md": ""}]
        assert catalog.renamed_row({"tap": "t"}, "workflow", rows) is None
        assert catalog.renamed_row({"tap": "t", "source_file": ""},
                                   "workflow", rows) is None


class TestSelectLockSource:
    """A tap can vendor the same name into more than one directory — the lock
    records exactly which copy was installed, and select_lock_source must
    prefer it over matches[0]."""

    def _skill_matches(self):
        return [_entry("brainstorming", "t", rel_dir="mirror-a"),
                _entry("brainstorming", "t", rel_dir="mirror-b"),
                _entry("brainstorming", "t", rel_dir="mirror-c")]

    def test_no_matches_returns_nothing(self):
        entry, warning = catalog.select_lock_source([], {"source_dir": "mirror-b"})
        assert entry is None
        assert warning is None

    def test_skill_picks_the_lock_recorded_source_dir(self):
        matches = self._skill_matches()
        entry, warning = catalog.select_lock_source(matches, {"source_dir": "mirror-b"})
        assert entry["rel_dir"] == "mirror-b"
        assert warning is None

    def test_skill_falls_back_with_a_warning_when_source_dir_is_gone(self):
        matches = self._skill_matches()
        entry, warning = catalog.select_lock_source(matches, {"source_dir": "mirror-z"})
        assert entry is matches[0]
        assert warning is not None
        assert "mirror-z" in warning

    def test_skill_with_no_recorded_source_falls_back_silently(self):
        # An old lock predating source_dir, or a synthesised entry — never
        # this function's business to complain about.
        matches = self._skill_matches()
        entry, warning = catalog.select_lock_source(matches, {})
        assert entry is matches[0]
        assert warning is None

    def test_rule_picks_the_lock_recorded_source_file(self):
        matches = [{"name": "x", "skill_md": "one/x.mdc", "version": "1.0.0"},
                  {"name": "x", "skill_md": "two/x.mdc", "version": "2.0.0"}]
        entry, warning = catalog.select_lock_source(
            matches, {"source_file": "two/x.mdc"})
        assert entry["skill_md"] == "two/x.mdc"
        assert warning is None

    def test_rule_falls_back_with_a_warning_when_source_file_is_gone(self):
        matches = [{"name": "x", "skill_md": "one/x.mdc", "version": "1.0.0"}]
        entry, warning = catalog.select_lock_source(
            matches, {"source_file": "gone/x.mdc"})
        assert entry is matches[0]
        assert warning is not None
        assert "gone/x.mdc" in warning

    def test_source_file_takes_priority_over_source_dir(self):
        # A lock entry should carry exactly one of the two, but source_file
        # (rule/workflow) must never be misread as a skill's source_dir.
        matches = [{"name": "x", "skill_md": "one/x.mdc", "rel_dir": "one"},
                  {"name": "x", "skill_md": "two/x.mdc", "rel_dir": "two"}]
        entry, warning = catalog.select_lock_source(
            matches, {"source_file": "two/x.mdc", "source_dir": "one"})
        assert entry["skill_md"] == "two/x.mdc"
        assert warning is None


class TestCatalogueLookupIndex:
    """`find` resolves a name through a per-corpus index, not a scan of the
    whole catalogue per name — `boost outdated` over 308 installed skills spent
    1.2 s of 1.4 s in those scans. The answers must not change."""

    def test_unchanged_taps_return_the_same_concatenation(self, sandbox):
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        first = catalog.all_entries()
        assert [e["name"] for e in first] == ["a", "b"]
        assert catalog.all_entries() is first

    def test_an_empty_uncached_tap_does_not_defeat_the_memo(self, sandbox):
        # load_tap hands back a fresh [] for an uncloned tap with no cache;
        # compared by identity alone, one such tap would mean no hit ever.
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        registry.Tap(name="t2", url="").cache_file.unlink()
        first = catalog.all_entries()
        assert [e["name"] for e in first] == ["a"]
        assert catalog.all_entries() is first

    def test_a_rewritten_cache_is_seen_by_the_next_lookup(self, sandbox):
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        before = catalog.all_entries()
        assert catalog.find("c") == []
        registry.Tap(name="t2", url="").cache_file.write_text(
            json.dumps({"skills": [_entry("b", "t2"), _entry("c", "t2")]}),
            encoding="utf-8")
        after = catalog.all_entries()
        assert after is not before
        assert [e["name"] for e in after] == ["a", "b", "c"]
        assert [e["tap"] for e in catalog.find("c")] == ["t2"]

    def test_a_dropped_tap_is_not_served_from_the_memo(self, sandbox):
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        catalog.all_entries()
        _fake_taps(("t1", [_entry("a", "t1")]))
        assert [e["name"] for e in catalog.all_entries()] == ["a"]
        assert catalog.find("b") == []

    # An empty part matches an empty part (above), never a filled one. Until
    # these two existed, `not a or not b` there (catalog.x__same_part__mutmut_3)
    # was caught only through a memo an earlier test had left behind: with the
    # memo reset before each test, all 1,224 covering tests pass under it. So
    # it hung on test order, which mutmut takes from run-to-run durations: it
    # survived PR run 47041028659 and was killed by nightly 47100624482, same
    # tree, same bins.

    def test_a_tap_that_gains_entries_is_not_served_from_the_memo(self, sandbox):
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        cache = registry.Tap(name="t2", url="").cache_file
        cache.unlink()
        assert [e["name"] for e in catalog.all_entries()] == ["a"]
        cache.write_text(json.dumps({"skills": [_entry("b", "t2")]}),
                         encoding="utf-8")
        assert [e["name"] for e in catalog.all_entries()] == ["a", "b"]

    def test_a_tap_that_loses_its_entries_is_not_served_from_the_memo(
            self, sandbox):
        _fake_taps(("t1", [_entry("a", "t1")]), ("t2", [_entry("b", "t2")]))
        assert [e["name"] for e in catalog.all_entries()] == ["a", "b"]
        registry.Tap(name="t2", url="").cache_file.unlink()
        assert [e["name"] for e in catalog.all_entries()] == ["a"]

    def test_parts_match_by_identity_or_by_both_being_empty(self):
        rows = [_entry("a", "t")]
        assert catalog._same_part(rows, rows) is True
        assert catalog._same_part([], []) is True
        assert catalog._same_part(rows, [_entry("a", "t")]) is False
        assert catalog._same_part([], rows) is False
        assert catalog._same_part(rows, []) is False

    def test_many_lookups_read_each_tap_cache_once(self, sandbox, monkeypatch):
        _fake_taps(("t1", [_entry("a", "t1"), _entry("dup", "t1")]),
                   ("t2", [_entry("dup", "t2"), _entry("b", "t2")]))
        real = catalog.jsonstate.read_object
        reads = []
        monkeypatch.setattr(catalog.jsonstate, "read_object",
                            lambda p, *a, **k: reads.append(p) or real(p, *a, **k))
        for _ in range(5):
            assert [e["tap"] for e in catalog.find("dup")] == ["t1", "t2"]
            assert [e["tap"] for e in catalog.find("b")] == ["t2"]
        cache = paths.cache_dir()
        assert sorted(p.name for p in reads if p.parent == cache) == [
            "t1.json", "t2.json"]

    def test_the_index_is_built_once_per_corpus(self):
        pool = [_entry("a", "t"), _entry("b", "t")]
        index = catalog._name_index(pool)
        assert catalog._name_index(pool) is index
        assert {k: [e["tap"] for e in v] for k, v in index.items()} == {
            "a": ["t"], "b": ["t"]}

    def test_an_appended_corpus_is_reindexed(self):
        pool = [_entry("a", "t")]
        assert catalog.find("b", None, pool) == []
        pool.append(_entry("b", "u"))
        assert [e["tap"] for e in catalog.find("b", None, pool)] == ["u"]

    def test_matches_are_a_copy_the_caller_may_mutate(self):
        pool = [_entry("a", "t1"), _entry("a", "t2")]
        got = catalog.find("a", None, pool)
        got.clear()
        assert [e["tap"] for e in catalog.find("a", None, pool)] == ["t1", "t2"]

    def test_results_match_a_linear_scan_in_order(self):
        pool = [_entry("dup", "owner/alpha", rel_dir="x"),
                _entry("solo", "beta"),
                _entry("dup", "beta"),
                _entry("dup", "owner/alpha", rel_dir="y"),
                _entry("Dup", "beta"),
                _entry("dup", "gamma/alpha")]

        def linear(name, tap=None):
            q, bare = catalog.split_name(name)
            if q is not None:
                tap, name = q, bare
            m = [e for e in pool if e["name"] == name]
            if tap:
                m = ([e for e in m if e["tap"] == tap]
                     or [e for e in m if e["tap"].split("/")[-1] == tap])
            return m

        for name, tap in (("dup", None), ("Dup", None), ("solo", None),
                          ("dup", "alpha"), ("dup", "owner/alpha"),
                          ("beta:dup", None), ("alpha:dup", None),
                          ("dup", "nowhere"), ("missing", None)):
            got = catalog.find(name, tap, pool)
            assert got == linear(name, tap), (name, tap)
            assert [id(e) for e in got] == [id(e) for e in linear(name, tap)]
        assert [e["rel_dir"] for e in catalog.find("dup", "owner/alpha", pool)
                ] == ["x", "y"]

    def test_the_index_keeps_a_bounded_number_of_corpora(self, monkeypatch):
        monkeypatch.setattr(catalog, "_NAME_INDEX", {})
        pools = [[_entry("n%d" % i, "t")] for i in range(6)]
        for pool in pools:
            catalog._name_index(pool)
        assert len(catalog._NAME_INDEX) == catalog._NAME_INDEX_SLOTS == 4
        # Oldest out first; the most recent corpora stay indexed.
        assert [v[0] for v in catalog._NAME_INDEX.values()] == pools[2:]
        # A hit on a held corpus neither evicts nor grows anything.
        held = catalog._name_index(pools[5])
        assert catalog._name_index(pools[5]) is held
        assert len(catalog._NAME_INDEX) == 4

    def test_concurrent_eviction_does_not_raise(self, monkeypatch):
        # `boost serve` answers from a ThreadingHTTPServer, so two requests
        # can evict the same oldest slot at once; unlocked, one of them got a
        # KeyError instead of its skill.
        monkeypatch.setattr(catalog, "_NAME_INDEX", {})
        old = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        pools = [[_entry("n%d" % i, "t")] for i in range(12)]
        errors: list[str] = []

        def hammer():
            try:
                for _ in range(400):
                    for i, pool in enumerate(pools):
                        got = catalog._name_index(pool)
                        assert list(got) == ["n%d" % i]
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=hammer) for _ in range(8)]
        try:
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            sys.setswitchinterval(old)
        assert errors == []
        assert len(catalog._NAME_INDEX) == catalog._NAME_INDEX_SLOTS


class TestSearchHint:
    """The next step after a failed lookup must be one that can succeed."""

    def test_no_taps_points_at_tapping(self, sandbox, monkeypatch):
        from boost_cli.core import builtin
        monkeypatch.setattr(builtin, "configured_tap_count", lambda: 0)
        assert catalog.search_hint("brainstorming") == (
            "no taps configured — start with `boost quickstart`")
        assert catalog.search_hint("x") == catalog.NO_TAPS_HINT

    def test_with_a_tap_points_at_search(self, sandbox, monkeypatch):
        from boost_cli.core import builtin
        monkeypatch.setattr(builtin, "configured_tap_count", lambda: 1)
        assert catalog.search_hint("brainstorming") == \
            "try `boost search brainstorming`"


class TestResolveRecorded:
    """cohort apply / profile use / snapshot rollback took `find()[0]`: an
    ambiguous name installed whichever tap sorted first, and a profile whose
    tap was gone came back from another tap, blamed on "its tap has moved"."""

    def _two(self):
        _fake_taps(("alpha", [_entry("cm", "alpha", desc="a")]),
                   ("beta", [_entry("cm", "beta", desc="b"),
                             _entry("solo", "beta", desc="s")]))

    def test_no_tap_ships_it_is_none(self, sandbox):
        self._two()
        assert catalog.resolve_recorded("nope") is None
        assert catalog.resolve_recorded("nope", "alpha") is None

    def test_an_ambiguous_bare_name_is_refused(self, sandbox):
        self._two()
        with pytest.raises(BoostError) as e:
            catalog.resolve_recorded("cm")
        assert e.value.message == "'cm' exists in multiple taps: alpha, beta"
        assert e.value.hint == "qualify it, e.g. `alpha:cm`"

    def test_a_unique_or_qualified_name_resolves(self, sandbox):
        self._two()
        assert catalog.resolve_recorded("solo")["tap"] == "beta"
        assert catalog.resolve_recorded("beta:cm")["description"] == "b"

    def test_the_recorded_tap_wins_over_the_first(self, sandbox):
        self._two()
        assert catalog.resolve_recorded("cm", "beta")["description"] == "b"
        assert catalog.resolve_recorded("cm", "Beta")["description"] == "b"

    def test_an_untapped_recorded_tap_is_never_swapped(self, sandbox):
        _fake_taps(("alpha", [_entry("cm", "alpha", desc="a")]))
        with pytest.raises(BoostError) as e:
            catalog.resolve_recorded("cm", "beta")
        assert e.value.message == \
            "cm was recorded from tap beta, which is no longer tapped"
        assert e.value.hint == "`boost tap` it again, or install it from: alpha"

    def test_a_local_record_is_not_swapped_for_a_tap_copy(self, sandbox):
        _fake_taps(("alpha", [_entry("cm", "alpha", desc="a")]))
        with pytest.raises(BoostError) as e:
            catalog.resolve_recorded("cm", "local")
        assert e.value.message == "cm was installed from a local path, not a tap"
        assert e.value.hint == \
            "it is shipped by: alpha — install one by name to switch"

    def test_a_recorded_tap_that_dropped_it(self, sandbox):
        self._two()
        with pytest.raises(BoostError) as e:
            catalog.resolve_recorded("solo", "alpha")
        assert e.value.message == "solo is no longer in tap alpha"
        assert e.value.hint == "it is shipped by: beta"

    @staticmethod
    def _skill_and_workflow():
        wf = dict(_entry("tdd", "beta", desc="cmd", rel_dir="commands"),
                  kind="workflow")
        _fake_taps(("beta", [_entry("tdd", "beta", desc="skill",
                                    rel_dir="skills/tdd"), wf]))

    def test_a_skill_record_takes_the_skill_beside_a_workflow(self, sandbox):
        # A profile/snapshot keeps skills only; `find()[0]` restored the
        # tap's same-named workflow, and resolve_one alone refuses the pair.
        self._skill_and_workflow()
        for tap in ("beta", None):
            got = catalog.resolve_recorded("tdd", tap, kind="skill")
            assert (got["description"], got["rel_dir"]) == ("skill",
                                                            "skills/tdd")
            with pytest.raises(catalog.SameTapAmbiguity):
                catalog.resolve_recorded("tdd", tap)

    def test_a_skill_record_never_takes_another_kind(self, sandbox):
        wf = dict(_entry("tdd", "beta", desc="cmd", rel_dir="commands"),
                  kind="workflow")
        _fake_taps(("beta", [wf]))
        for tap in ("beta", None):
            with pytest.raises(BoostError) as e:
                catalog.resolve_recorded("tdd", tap, kind="skill")
            assert e.value.message == "tdd is no longer shipped as a skill"
            assert e.value.hint == "what answers to it now: beta (workflow)"
        assert catalog.resolve_recorded("tdd", "beta")["kind"] == "workflow"

    def test_two_skills_of_the_kind_still_go_through_resolve_one(self, sandbox):
        _fake_taps(("alpha", [_entry("cm", "alpha", desc="a")]),
                   ("beta", [_entry("cm", "beta", desc="b")]))
        with pytest.raises(BoostError) as e:
            catalog.resolve_recorded("cm", kind="skill")
        assert e.value.message == "'cm' exists in multiple taps: alpha, beta"


class TestDescriptionClamp:
    """A description is bounded at scan time, so every sink is bounded."""

    def test_short_description_is_untouched(self):
        d = "x" * catalog.DESCRIPTION_MAX
        assert catalog.clamp_description(d) == d

    def test_long_description_is_cut_at_a_word_with_an_ellipsis(self):
        out = catalog.clamp_description("testing " * 131072)
        assert len(out) <= catalog.DESCRIPTION_MAX
        assert out == ("testing " * 127).rstrip() + "…"
        assert len(out) == 1016

    def test_one_long_token_is_hard_cut(self):
        out = catalog.clamp_description("a " + "b" * 5000)
        assert out == "a " + "b" * (catalog.DESCRIPTION_MAX - 3) + "…"
        assert len(out) == catalog.DESCRIPTION_MAX

    def test_space_at_three_quarters_is_used(self):
        budget = catalog.DESCRIPTION_MAX - 1
        at = budget * 3 // 4
        d = "a" * at + " " + "b" * 2000
        assert catalog.clamp_description(d) == "a" * at + "…"
        d2 = "a" * (at - 1) + " " + "b" * 2000
        assert catalog.clamp_description(d2) == d2[:budget] + "…"

    def test_scan_clamps_entry_meta_and_blob(self, sandbox):
        root = sandbox / "tap"
        write_skill(root / "hugedesc",
                    "---\nname: hugedesc\ndescription: %s\n---" % ("testing " * 131072))
        (e,) = catalog.scan_dir(root)
        assert e["description"] == ("testing " * 127).rstrip() + "…"
        assert e["meta"]["description"] == e["description"]
        assert e["meta"]["name"] == "hugedesc"
        assert len(e["search_blob"]) < 3 * catalog.DESCRIPTION_MAX
        assert len(json.dumps(e)) < 6 * catalog.DESCRIPTION_MAX

    def test_scan_leaves_a_short_description_meta_alone(self, sandbox):
        root = sandbox / "tap"
        write_skill(root / "s", "---\nname: s\ndescription: short one\n---")
        (e,) = catalog.scan_dir(root)
        assert e["description"] == "short one"
        assert e["meta"] == {"name": "s", "description": "short one"}

    def test_describe_matches_the_scan(self):
        long = "word " * 1000
        assert catalog.describe({"description": long}, "") == (
            catalog.clamp_description(long.strip()))


class TestBinaryFilesAreNotItems:
    def test_is_binary(self):
        assert catalog.is_binary(b"a\0b")
        # Not UTF-8 is not binary: a Latin-1 file is still text.
        assert not catalog.is_binary(b"\xff\xfe plain")
        assert not catalog.is_binary("café — ok".encode())
        assert not catalog.is_binary(b"")
        # The NUL window is git's: one past it does not make the file binary.
        assert catalog.is_binary(b"x" * (catalog.util.BINARY_SNIFF - 1) + b"\0")
        assert not catalog.is_binary(b"x" * catalog.util.BINARY_SNIFF + b"\0")

    def test_binary_workflow_is_skipped_and_text_survives(self, sandbox):
        root = sandbox / "tap"
        (root / "commands").mkdir(parents=True)
        (root / "commands" / "binary.md").write_bytes(
            b"---\ndescription: x\n---\n\0" + os.urandom(2000))
        (root / "commands" / "latin.md").write_bytes(b"caf\xe9 means coffee\n")
        (root / "commands" / "ok.md").write_text(
            "---\ndescription: fine — really\n---\nbody\n", encoding="utf-8")
        got = {e["name"]: e for e in catalog.scan_dir(root)}
        assert sorted(got) == ["latin", "ok"]
        assert (got["ok"]["kind"], got["ok"]["description"]) == (
            "workflow", "fine — really")
        assert got["latin"]["description"] == "caf\ufffd means coffee"

    def test_binary_rule_is_skipped(self, sandbox):
        root = sandbox / "tap"
        (root / ".cursor" / "rules").mkdir(parents=True)
        (root / ".cursor" / "rules" / "bad.mdc").write_bytes(b"\0\x01\x02")
        assert catalog.scan_dir(root) == []

    def test_binary_skill_md_still_claims_its_dir(self, sandbox):
        root = sandbox / "tap"
        (root / "s").mkdir(parents=True)
        (root / "s" / "SKILL.md").write_bytes(b"\0binary")
        (root / "s" / "commands").mkdir()
        (root / "s" / "commands" / "x.md").write_text("x\n", encoding="utf-8")
        assert catalog.scan_dir(root) == []

    def test_crlf_body_digest_matches_the_index_text(self, sandbox):
        # Reading bytes must not drop read_text's universal newlines: a
        # frontmatter-less CRLF rule kept its \r in the body and hashed to a
        # digest rag.read_body (which reads text) never reproduces.
        root = sandbox / "tap"
        root.mkdir()
        (root / ".cursorrules").write_bytes(b"# Rules\r\nuse tabs\rno spaces\r\n")
        (e,) = catalog.scan_dir(root, "t")
        text = rag.read_body(e, {"t": root})
        assert text == "%s\n%s\n# Rules\nuse tabs\nno spaces" % (
            e["name"], e["description"])
        assert e["content"] == catalog._content_digest(
            e["name"], e["description"], "# Rules\nuse tabs\nno spaces\n")


class TestATapRecategorisedSinceItsCacheWasWritten:
    """`category` falls back to the tap's curated category at scan time, so a
    registry moved out of `general` in `registries.json` reached no machine
    that had tapped it. The cache records the category it was scanned under,
    and a different one today is a stale cache like an old format is."""

    def _cats(self, monkeypatch, tap, cat):
        monkeypatch.setattr(config, "registry_categories",
                            lambda: {tap.name: cat} if cat else {})

    def test_the_cache_records_the_category_it_was_scanned_under(
            self, sandbox, fixture_tap_src, monkeypatch):
        tap = registry.add(str(fixture_tap_src))
        self._cats(monkeypatch, tap, "backend")
        catalog.rebuild_tap(tap)
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert data["tap_category"] == "backend"

    def test_a_moved_category_rescans_a_cloned_tap(
            self, sandbox, fixture_tap_src, monkeypatch):
        tap = registry.add(str(fixture_tap_src))
        self._cats(monkeypatch, tap, "general")
        catalog.rebuild_tap(tap)
        self._cats(monkeypatch, tap, "backend")
        rescans = []
        real = catalog.rebuild_tap
        monkeypatch.setattr(catalog, "rebuild_tap",
                            lambda t: rescans.append(t.name) or real(t))
        entries = catalog.load_tap(tap)
        assert [e["name"] for e in entries] == FIXTURE_NAMES
        assert rescans == [tap.name]
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert data["tap_category"] == "backend"

    def test_an_unmoved_category_is_served_from_the_cache(
            self, sandbox, fixture_tap_src, monkeypatch):
        tap = registry.add(str(fixture_tap_src))
        self._cats(monkeypatch, tap, "backend")
        catalog.rebuild_tap(tap)
        monkeypatch.setattr(catalog, "rebuild_tap",
                            lambda t: pytest.fail("rescanned a current cache"))
        assert [e["name"] for e in catalog.load_tap(tap)] == FIXTURE_NAMES

    def test_a_cache_predating_the_field_is_current_for_an_uncategorised_tap(
            self, sandbox, fixture_tap_src, monkeypatch):
        # Absent reads as "": an unbundled tap has nothing to have missed, so
        # it must not pay a rescan on every load.
        tap = registry.add(str(fixture_tap_src))
        self._cats(monkeypatch, tap, "")
        catalog.rebuild_tap(tap)
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        del data["tap_category"]
        tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(catalog, "rebuild_tap",
                            lambda t: pytest.fail("rescanned a current cache"))
        assert [e["name"] for e in catalog.load_tap(tap)] == FIXTURE_NAMES

    def test_a_cache_predating_the_field_is_stale_for_a_categorised_tap(
            self, sandbox, fixture_tap_src, monkeypatch):
        tap = registry.add(str(fixture_tap_src))
        self._cats(monkeypatch, tap, "")
        catalog.rebuild_tap(tap)
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        del data["tap_category"]
        tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
        self._cats(monkeypatch, tap, "infra")
        catalog.load_tap(tap)
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        assert data["tap_category"] == "infra"

    def test_a_moved_category_without_a_clone_serves_the_stale_entries(
            self, sandbox, monkeypatch):
        paths.ensure_dirs()
        tap = registry.Tap(name="acme/gone", url="")
        tap.cache_file.write_text(json.dumps({
            "format": catalog.CACHE_FORMAT, "tap_category": "general",
            "skills": [{"name": "kept", "category": "general"}]}), encoding="utf-8")
        self._cats(monkeypatch, tap, "backend")
        assert catalog.load_tap(tap) == [{"name": "kept", "category": "general"}]
