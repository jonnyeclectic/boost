# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional: every row `boost search` prints can be read before installing.

Two gaps, both measured on a real 471-tap install:

* 1,744 (tap, name) keys ship one name as genuinely different items.
  `boost cat affaan-m/ECC:e2e-runner` answered "matches 9 different
  workflows", `cat`/`info`/`preview`/`deps` refused `--path` as an
  unrecognized argument, and the piped search's own next step printed that
  failing `boost cat tap:name`. MCP's boost_read already took a ``path``.
* `boost info` and `boost deps` on a namespaced workflow
  (`rohitg00/awesome-claude-code-toolkit:git/pr-review`) failed "invalid skill
  name 'git/pr-review'" before install and worked after: both asked the
  canonical store, whose safe-name guard rejects '/', about an item that can
  never be in it.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from boost_cli.commands import configuration
from boost_cli.core import catalog, lockfile, mcp

READERS = ("cat", "info", "preview", "deps")


def _git_tap(root, files: dict[str, str]):
    """A local tap: ``files`` maps a repo-relative path to its text."""
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def run(*a):
        subprocess.run(a, cwd=root, check=True, capture_output=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "t@boost.test")
    run("git", "config", "user.name", "T")
    run("git", "config", "maintenance.auto", "false")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "items")
    return root


def _md(name, desc, body):
    return ("---\nname: %s\ndescription: %s\nversion: 1.0.0\n---\n\n%s\n"
            % (name, desc, body))


def _cmd(desc, body):
    return "---\ndescription: %s\n---\n\n%s\n" % (desc, body)


@pytest.fixture()
def dup(boost, sandbox, tmp_path):
    """A tap shipping `twin` twice, `deploy` twice, and `git/pr-review`."""
    secret = tmp_path / "secret" / "twin"
    secret.mkdir(parents=True)
    (secret / "SKILL.md").write_text(_md("twin", "outside", "TOP SECRET"),
                                     encoding="utf-8")
    boost("tap", _git_tap(tmp_path / "dup", {
        "a/twin/SKILL.md": _md("twin", "first copy of twin", "Body of A."),
        "b/twin/SKILL.md": _md("twin", "second copy of twin", "Body of B."),
        "commands/deploy.md": _cmd("Deploy to staging", "Deploy body one."),
        "tools/commands/deploy.md": _cmd("Deploy to production",
                                         "Deploy body two."),
        "commands/git/pr-review.md": _cmd("Review a pull request by number",
                                          "Review the PR body."),
    }))
    return boost


class TestPathPicksTheCopy:
    @pytest.mark.parametrize("path,body,other", [
        ("a/twin", "Body of A.", "Body of B."),
        ("b/twin", "Body of B.", "Body of A."),
        ("twin", None, None)])
    def test_cat(self, dup, path, body, other):
        if body is None:
            # A trailing segment both copies end with picks neither.
            r = dup("cat", "twin", "--path", path, expect=1)
            assert "matches 2 different skills" in r.err
            return
        r = dup("cat", "twin", "--path", path)
        assert body in r.out
        assert other not in r.out

    def test_cat_a_workflow_twin(self, dup):
        # `commands` is exact for one copy and a suffix of the other: the
        # exact rel_dir wins, as it does for install.
        one = dup("cat", "deploy", "--path", "commands").out
        two = dup("cat", "deploy", "--path", "tools/commands").out
        assert "Deploy body one." in one and "body two" not in one
        assert "Deploy body two." in two and "body one" not in two

    def test_preview(self, dup):
        r = dup("preview", "dup:twin", "--path", "b/twin")
        assert "Body of B." in r.out
        assert "Body of A." not in r.out

    def test_info(self, dup):
        r = dup("info", "twin", "--path", "b/twin")
        assert "second copy of twin" in r.out
        assert "first copy" not in r.out
        assert "not installed" in r.out
        data = json.loads(dup("info", "twin", "--path", "a/twin",
                              "--json").out)
        assert (data["description"], data["kind"], data["installed"]) == (
            "first copy of twin", "skill", None)

    def test_info_names_a_workflow_copy_by_its_file(self, dup):
        r = dup("info", "deploy", "--path", "tools/commands")
        assert "Deploy to production" in r.out
        assert "tools/commands/deploy.md" in r.out

    def test_deps(self, dup):
        r = dup("deps", "twin", "--path", "a/twin")
        assert r.out.splitlines()[0].strip() == "twin"
        assert "requires: (none)" in r.out
        data = json.loads(dup("deps", "twin", "--path", "b/twin",
                              "--json").out)
        assert (data["name"], data["requires"], data["mcp"]) == (
            "twin", [], [])

    def test_deps_path_without_a_name_is_a_usage_error(self, dup):
        # Bare `deps` walks everything installed; a path picks a copy of
        # nothing there, so it is refused rather than silently ignored.
        r = dup("deps", "--path", "a/twin", expect=2)
        assert "--path picks a copy of NAME; pass the name too" in r.err


class TestABadPathIsRefused:
    @pytest.mark.parametrize("cmd", READERS)
    def test_the_valid_paths_are_named(self, dup, cmd):
        r = dup(cmd, "twin", "--path", "c/twin", expect=1)
        assert "no copy of 'twin' whose path ends with 'c/twin'" in r.err
        assert "a/twin, b/twin" in r.err

    @pytest.mark.parametrize("cmd", READERS)
    @pytest.mark.parametrize("path", ["../../secret/twin",
                                      "../../../secret/twin", "../b/twin"])
    def test_a_traversal_reads_nothing(self, dup, cmd, path):
        """`--path` filters catalog rows; it is never joined onto a disk
        path, so climbing out of the tap matches no row at all."""
        r = dup(cmd, "twin", "--path", path, expect=1)
        assert "TOP SECRET" not in r.out + r.err
        assert "outside" not in r.out + r.err
        assert "whose path ends with" in r.err


class TestTheAmbiguityHintCanBeFollowed:
    def test_the_hint_offers_the_read_form_and_it_works(self, dup):
        r = dup("cat", "twin", expect=1)
        assert "matches 2 different skills in dup: a/twin, b/twin" in r.err
        hint = " ".join(r.err.split())     # undo the pane wrap
        assert ("read one with `boost cat dup:twin --path <one of the "
                "above>`") in hint
        assert ("install one with `boost install dup:twin --path <one of "
                "the above>`") in hint
        assert "Body of B." in dup("cat", "dup:twin", "--path", "b/twin").out


class TestAnInstalledTwinDoesNotWin:
    """A path names one tap copy, so that copy is described — even when the
    other one is installed (boost_read's rule)."""

    def test_skill(self, dup):
        dup("install", "twin", "--path", "a/twin")
        assert lockfile.get_skill("twin")["source_dir"] == "a/twin"
        assert "Body of B." in dup("cat", "twin", "--path", "b/twin").out
        other = dup("info", "twin", "--path", "b/twin")
        assert "second copy of twin" in other.out
        assert "not installed" in other.out
        data = json.loads(dup("info", "twin", "--path", "a/twin",
                              "--json").out)
        assert data["installed"]["source_dir"] == "a/twin"
        assert data["description"] == "first copy of twin"

    def test_workflow(self, dup):
        dup("install", "deploy", "--path", "commands")
        other = dup("info", "deploy", "--path", "tools/commands")
        assert "Deploy to production" in other.out
        assert "not installed workflow" in other.out
        mine = dup("info", "deploy", "--path", "commands")
        assert "Deploy to staging" in mine.out
        assert "not installed" not in mine.out


class TestQuarantineHoldsUnderPath:
    """When ``--path`` names the installed copy, the installed route answers,
    so a quarantined item stays refused exactly as it is without the flag —
    the search footer prints this form, and an agent will run it."""

    @pytest.mark.parametrize("cmd", ("cat", "preview", "deps"))
    def test_the_installed_copy_stays_quarantined(self, dup, cmd):
        dup("install", "deploy", "--path", "commands")
        dup("quarantine", "deploy")
        assert "quarantined" in dup("cat", "deploy", expect=1).err
        r = dup(cmd, "deploy", "--path", "commands", expect=1)
        assert "quarantined" in r.err
        assert "Deploy body one." not in r.out

    def test_the_other_copy_still_reads(self, dup):
        dup("install", "deploy", "--path", "commands")
        dup("quarantine", "deploy")
        r = dup("cat", "deploy", "--path", "tools/commands")
        assert "Deploy body two." in r.out

    def test_boost_read_with_a_path_stays_quarantined(self, dup):
        dup("install", "deploy", "--path", "commands")
        dup("quarantine", "deploy")
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "boost_read",
                        "arguments": {"name": "deploy", "path": "commands"}}},
            version="test", registry=configuration.REGISTRY)
        text = resp["result"]["content"][0]["text"]
        assert resp["result"].get("isError") is True
        assert "quarantined" in text
        assert "Deploy body one." not in text

    def test_boost_read_says_installed_only_for_the_installed_workflow(
            self, dup):
        # A workflow's lock record carries `source_file`, not `source_dir`,
        # so comparing `source_dir` called every same-tap twin installed.
        dup("install", "deploy", "--path", "commands")
        mine, _ = configuration._mcp_tool(
            "boost_read", {"name": "deploy", "path": "commands"})
        other, _ = configuration._mcp_tool(
            "boost_read", {"name": "deploy", "path": "tools/commands"})
        assert "installed: yes" in mine
        assert "installed: no" in other
        assert "Deploy body two." in other


class TestTheSearchFooter:
    def _note(self, r):
        return next(ln.strip() for ln in r.err.splitlines()
                    if "read one: " in ln)

    def test_an_ambiguous_top_row_carries_its_path(self, dup):
        note = self._note(dup("search", "twin"))
        assert note in {
            "read one: boost cat dup:twin --path %s · install: boost install "
            "dup:twin --path %s (--local for this repository only)" % (p, p)
            for p in ("a/twin", "b/twin")}, note
        # And the command it printed runs.
        read = note.split("read one: boost ")[1].split(" · ")[0].split()
        assert dup(*read).rc == 0

    def test_a_unique_top_row_carries_none(self, dup):
        note = self._note(dup("search", "review a pull request"))
        assert note == ("read one: boost cat dup:git/pr-review · install: "
                        "boost install dup:git/pr-review (--local for this "
                        "repository only)")

    def test_identical_copies_carry_none(self, boost, sandbox, tmp_path):
        same = _md("mirror", "one mirrored skill", "Same body.")
        boost("tap", _git_tap(tmp_path / "mir", {
            "skills/mirror/SKILL.md": same,
            ".openclaw/skills/mirror/SKILL.md": same}))
        note = self._note(boost("search", "mirrored"))
        # Two rows really are catalogued, or "no --path" would hold vacuously.
        assert sorted(e["rel_dir"] for e in catalog.find("mir:mirror")) == [
            ".openclaw/skills/mirror", "skills/mirror"]
        assert "--path" not in note
        assert "Same body." in boost("cat", "mir:mirror").out


class TestANamespacedWorkflowBeforeInstall:
    def test_info(self, dup):
        r = dup("info", "dup:git/pr-review")
        assert "Review a pull request by number" in r.out
        assert "not installed workflow" in r.out
        assert "commands/git/pr-review.md" in r.out
        data = json.loads(dup("info", "git/pr-review", "--json").out)
        assert (data["kind"], data["installed"], data["store"]) == (
            "workflow", None, None)

    def test_deps(self, dup):
        r = dup("deps", "dup:git/pr-review")
        assert r.out.splitlines()[0].strip() == "dup:git/pr-review"
        assert "requires: (none)" in r.out
        assert json.loads(dup("deps", "git/pr-review", "--json").out)["mcp"] \
            == []

    def test_still_works_after_install(self, dup):
        dup("install", "git/pr-review")
        assert "Review a pull request by number" in dup(
            "info", "git/pr-review").out
        assert dup("deps", "git/pr-review").rc == 0
