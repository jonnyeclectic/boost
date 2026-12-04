# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Tests for the mutation planner (scripts/mutation_plan.py) and its CI wiring.

The planner decides what every mutation shard runs, once, so the properties
worth pinning are the ones a shard cannot check for itself:

* the full plan is *exactly* the committed pack, because ``merge --shards N``
  re-derives that pack to know which shard owned which file;
* an empty plan yields an empty matrix, and an empty shard yields a failure
  rather than an empty argv (``mutmut run`` with no pattern runs everything);
* a diff shard names its mutants exactly, and its argv reaches mutmut one
  entry per argument, never word-split or globbed;
* the required ``mutation`` check goes red when the planner does, rather than
  reading a missing plan as "nothing to do".
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import ClassVar
from unittest import mock

import _tapped_support
import pytest

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mp = _load("mutation_plan", "mutation_plan.py")
ms = _load("mutation_shards_for_plan", "mutation_shards.py")


def _tree_is_mutated() -> bool:
    """Inside mutmut's rewritten copy, packing ROOT parses 16 MB of mutants.

    Same guard as ``test_mutation_shard_count.py``'s: the planner reads
    ``scripts/`` only, which is never mutated, so skipping the real-tree pack
    there kills no fewer mutants and saves every shard minutes of preamble.
    """
    store = ROOT / "boost_cli" / "core" / "store.py"
    try:
        return "__mutmut_" in store.read_text(encoding="utf-8")
    except OSError:
        return True


real_tree_only = pytest.mark.skipif(
    _tree_is_mutated(), reason="tree rewritten by mutmut; packing it is slow")

#: For a test that swaps mutmut's own process-global state or patches its
#: live trampoline. Inside mutants/ ``needs_mutmut`` finds mutmut, so without
#: this it also ran in mutmut's real passes, where that is the state mutmut
#: is using: in ``stats`` a trampolined call in the window goes uncredited,
#: in ``fail`` it raises mid-pass. Such a test pins mutmut for the planner,
#: which runs it under BOOST_REQUIRE_MUTMUT=1 with no pass around it. Read at
#: import, so it holds for the stats, forced-fail and mutant passes; the clean
#: pass sets ``""``, but it runs only tests credited to a function, and a test
#: the stats pass skipped is credited to none.
outside_mutmut_only = pytest.mark.skipif(
    _tapped_support.under_mutmut(),
    reason="swaps mutmut's own state, which a mutmut pass is using")


@pytest.fixture
def needs_mutmut():
    """Skip a test that reaches mutmut where mutmut is not installed.

    Per test, never per module: the `tests` cells install
    requirements/test-tools.txt (PyYAML, no mutmut), and the tests that need
    only the stdlib and PyYAML must keep running there. The mutmut-backed ones
    run in `mutation-plan`, whose venv is requirements/mutation-tools.txt,
    under BOOST_REQUIRE_MUTMUT=1: there a missing mutmut is an error, so the
    one place these tests run cannot quietly skip them all.
    """
    if os.environ.get("BOOST_REQUIRE_MUTMUT") == "1":
        import mutmut

        return mutmut
    return pytest.importorskip("mutmut")


def write_plan(tmp_path: Path, sets: dict, gate_set: str | None = "full") -> str:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"gate_set": gate_set, "reasons": ["test"],
                                "sets": sets}), encoding="utf-8")
    return str(path)


def run_cli(*argv: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert mp.main(list(argv)) == 0
    return out.getvalue()


# --------------------------------------------------------------------------
# full / none
# --------------------------------------------------------------------------

@real_tree_only
def test_full_plan_reuses_the_committed_pack(tmp_path):
    out = tmp_path / "plan.json"
    assert mp.main(["full", "--shards", "24", "--out", str(out)]) == 0
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert plan["gate_set"] == "full"
    shards = plan["sets"]["full"]["shards"]
    assert len(shards) == 24
    assert shards == [ms.patterns_for_bin(ROOT, b) for b in ms.pack(ROOT, 24)]
    assert plan["sets"]["full"]["mutants"] is None
    assert plan["reasons"], "a plan must say why it is the plan it is"


@outside_mutmut_only
@pytest.mark.usefixtures("needs_mutmut")
def test_mutmut_gives_a_per_function_shard_its_own_clean_run(tmp_path, monkeypatch):
    # mutation_shards.sentinel_for, against mutmut's own clean-run selection
    # (boxed/mutmut#594). A full shard of per-function units alone selects
    # no test with its real patterns, so mutmut runs all of tests/unit; with
    # the sentinels it runs exactly those functions' tests.
    from mutmut.__main__ import tests_for_mutant_names

    mutmut_state = importlib.import_module("mutmut.state")
    src = tmp_path / "boost_cli" / "core"
    src.mkdir(parents=True)
    (src / "store.py").write_text(
        "def install():\n    pass\n\n\ndef install_from_path():\n    pass\n",
        encoding="utf-8")
    pats = ms.patterns_for_bin(tmp_path, [ms.Unit(src / "store.py", "install")])
    fresh = mutmut_state.MutmutState()
    fresh.tests_by_mangled_function_name["boost_cli.core.store.x_install"] = {"t_install"}
    fresh.tests_by_mangled_function_name[
        "boost_cli.core.store.x_install_from_path"] = {"t_other"}
    monkeypatch.setattr(mutmut_state, "_state", fresh)
    real = [p for p in pats if p.endswith("__mutmut_*")]
    assert real and len(real) < len(pats)
    assert tests_for_mutant_names(real) == set()
    assert tests_for_mutant_names(pats) == {"t_install"}


@outside_mutmut_only
@real_tree_only
@pytest.mark.usefixtures("needs_mutmut")
def test_no_committed_shard_falls_back_to_the_whole_suite(monkeypatch):
    # The claim test_mutation_subfile_shards.py can only make about pattern
    # shape, checked against real stats: each committed shard selects some
    # test through mutmut's own clean-run selection, so none falls back to
    # all of tests/unit (boxed/mutmut#594). A sentinel whose function mutmut
    # never trampolines (a decorated one) has no key, and a shard of only
    # such units would fail here. The planner step runs this after its stats
    # run wrote the file, so there a missing file is an error, not a skip.
    stats = ROOT / "mutants" / "mutmut-stats.json"
    if not stats.is_file():
        if os.environ.get("BOOST_REQUIRE_MUTMUT") == "1":
            pytest.fail("no %s: the planner's stats run should have written it" % stats)
        pytest.skip("no mutmut stats in this checkout")
    from mutmut.__main__ import tests_for_mutant_names

    mutmut_state = importlib.import_module("mutmut.state")
    fresh = mutmut_state.MutmutState()
    by_function = json.loads(stats.read_text(encoding="utf-8"))[
        "tests_by_mangled_function_name"]
    for name, tests in by_function.items():
        fresh.tests_by_mangled_function_name[name] = set(tests)
    monkeypatch.setattr(mutmut_state, "_state", fresh)
    bins = ms.pack(ROOT, ms.SHARDS)
    fallbacks = [i for i, b in enumerate(bins)
                 if not tests_for_mutant_names(ms.patterns_for_bin(ROOT, b))]
    # A weights-only re-pack plans no mutation on its PR, so a whole-codebase
    # run can be the first to see its pack. There a fallback costs time, not
    # a verdict, and must not turn the refresher red (2026-11-13..23 showed
    # what a red nightly costs every push); a PR that changes the machinery
    # is still held to it.
    if fallbacks and os.environ.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch"):
        pytest.skip("shards %s clean-run the whole suite (boxed/mutmut#594): slower, "
                    "not wrong" % fallbacks)
    assert fallbacks == []


def test_the_mutmut_state_tests_stay_out_of_mutmut_passes():
    # The mark is all that keeps them out of a real pass inside mutants/.
    for test in (test_mutmut_gives_a_per_function_shard_its_own_clean_run,
                 test_no_committed_shard_falls_back_to_the_whole_suite):
        assert outside_mutmut_only.mark in getattr(test, "pytestmark", []), \
            test.__name__
    # Its condition is read once, at import, and mutmut imports this module
    # in one pass (`list_all_tests`) and can run this test in another (the
    # clean pass, ""), so it is compared with nothing then: that would fail
    # the clean run. Only the planner step, which runs these tests with no
    # pass around them, needs it not to fire, or they skip where they count.
    if os.environ.get("BOOST_REQUIRE_MUTMUT") == "1":
        assert outside_mutmut_only.mark.args == (False,)


def test_full_plan_on_a_small_tree(tmp_path):
    # The same contract on a tree this test controls, so it also runs inside
    # mutants/ where the real-tree test above is skipped.
    src = tmp_path / "boost_cli" / "core"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (src / "b.py").write_text("def g():\n    return 2\n", encoding="utf-8")
    out = tmp_path / "plan.json"
    assert mp.main(["full", "--shards", "2", "--root", str(tmp_path),
                    "--reason", "core changed", "--out", str(out)]) == 0
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert plan["gate_set"] == "full"
    assert plan["reasons"] == ["core changed"]
    assert plan["sets"]["full"]["mutants"] is None
    # One file per shard; which shard gets which is the packer's business.
    # __init__.py has no addressable pattern and must not leak a None/"" in.
    assert sorted(plan["sets"]["full"]["shards"]) == [["boost_cli.core.a.*"],
                                                      ["boost_cli.core.b.*"]]
    # Only the caller knows why it planned full, so a ledger may carry into
    # this plan only when it says so (a push does, with --ledger-eligible).
    assert plan["ledger_eligible"] is False
    assert mp.main(["full", "--shards", "2", "--root", str(tmp_path), "--ledger-eligible",
                    "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["ledger_eligible"] is True


def test_full_refuses_zero_shards(tmp_path):
    with pytest.raises(SystemExit):
        mp.main(["full", "--shards", "0", "--out", str(tmp_path / "p.json")])


def test_full_shards_is_the_committed_count():
    assert mp.FULL_SHARDS == ms.SHARDS == 18


def test_none_plan_has_an_empty_matrix(tmp_path):
    out = tmp_path / "plan.json"
    assert mp.main(["none", "--reason", "docs only", "--out", str(out)]) == 0
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert plan == {"gate_set": None, "reasons": ["docs only"], "sets": {}}
    assert run_cli("matrix", "--plan", str(out)) == "[]\n"


# --------------------------------------------------------------------------
# matrix / patterns
# --------------------------------------------------------------------------

def test_matrix_lists_every_set_and_index(tmp_path):
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"], ["b*"]]},
                                 "diff": {"shards": [["c*"]]}})
    assert json.loads(run_cli("matrix", "--plan", plan)) == [
        {"set": "full", "index": 0}, {"set": "full", "index": 1},
        {"set": "diff", "index": 0}]


def test_matrix_is_one_compact_line(tmp_path):
    # Written to $GITHUB_OUTPUT as `matrix=<json>`: a newline inside the value
    # would end it, so the whole matrix must be one line.
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"], ["b*"]]}})
    out = run_cli("matrix", "--plan", plan)
    assert out.count("\n") == 1
    assert " " not in out


def test_matrix_keeps_an_empty_shard(tmp_path):
    # Dropping it would make its slice nobody's job; keeping it makes that
    # shard's own `patterns` call fail at once.
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"], []]}})
    assert json.loads(run_cli("matrix", "--plan", plan)) == [
        {"set": "full", "index": 0}, {"set": "full", "index": 1}]


def _advisory_plan(tmp_path, advisory, gate_set="full"):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"gate_set": gate_set, "reasons": ["test"], "advisory": advisory,
                                "sets": {"full": {"shards": [["a*"], ["b*"]]},
                                         "diff": {"shards": [["c"]]}}}), encoding="utf-8")
    return str(path)


def test_an_advisory_set_leaves_the_gating_matrix_for_its_own(tmp_path):
    plan = _advisory_plan(tmp_path, ["diff"])
    assert json.loads(run_cli("matrix", "--plan", plan)) == [
        {"set": "full", "index": 0}, {"set": "full", "index": 1}]
    assert json.loads(run_cli("matrix", "--plan", plan, "--advisory")) == [
        {"set": "diff", "index": 0}]
    assert run_cli("matrix", "--plan", plan, "--advisory").count("\n") == 1


def test_a_plan_with_no_advisory_key_lists_every_set_and_no_advisory(tmp_path):
    # Every pull request's shadow plan: both sets in the one gating matrix.
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"]]}, "diff": {"shards": [["c"]]}})
    assert {e["set"] for e in json.loads(run_cli("matrix", "--plan", plan))} == {"full",
                                                                                "diff"}
    assert run_cli("matrix", "--plan", plan, "--advisory") == "[]\n"
    assert run_cli("matrix", "--plan", _advisory_plan(tmp_path, []), "--advisory") == "[]\n"


@pytest.mark.parametrize("advisory", [["full"], ["absent"], "diff", ["diff", "diff"], [1],
                                      None], ids=["gate-set", "unknown", "not-a-list",
                                                  "duplicate", "not-a-name", "null"])
@pytest.mark.parametrize("flag", [[], ["--advisory"]])
def test_an_advisory_list_that_could_take_the_verdict_is_refused(tmp_path, capsys,
                                                                 advisory, flag):
    # Both matrices refuse: the gating one too, so the planner fails and the
    # gate goes red rather than scoring a plan whose verdict moved.
    plan = _advisory_plan(tmp_path, advisory)
    assert mp.main(["matrix", "--plan", plan, *flag]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("mutation_plan matrix: ")


def test_patterns_writes_one_shard_nul_separated(tmp_path):
    # One entry per argument, each ended by a NUL: a name holding a space or
    # a newline (its module part is a file name a PR chose) stays one entry.
    odd = "boost_cli.core.a b\nc.x_f__mutmut_1"
    plan = write_plan(tmp_path, {"full": {"shards": [["a.*", odd], ["c.*"]]}})
    out = tmp_path / "args"
    printed = run_cli("patterns", "--plan", plan, "--set", "full", "--index", "0",
                      "--out", str(out))
    assert out.read_bytes() == b"a.*\0" + odd.encode() + b"\0"
    # The log line is JSON, so the newline cannot start a workflow command.
    assert printed == "2 arguments: %s\n" % json.dumps(["a.*", odd])
    run_cli("patterns", "--plan", plan, "--set", "full", "--index", "1", "--out", str(out))
    assert out.read_bytes() == b"c.*\0"


def test_patterns_has_no_space_joined_form(tmp_path):
    # Word-splitting stdout is how the step used to build mutmut's argv.
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"]]}})
    with pytest.raises(SystemExit):
        mp.main(["patterns", "--plan", plan, "--set", "full", "--index", "0"])


def test_patterns_refuse_an_empty_shard(tmp_path, capsys):
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"], []]}})
    out = tmp_path / "args"
    assert mp.main(["patterns", "--plan", plan, "--set", "full", "--index", "1",
                    "--out", str(out)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no patterns" in captured.err
    assert not out.exists()


@pytest.mark.parametrize("name, index", [("diff", 0), ("full", 2), ("full", -1)])
def test_patterns_refuse_an_unknown_set_or_index(tmp_path, capsys, name, index):
    plan = write_plan(tmp_path, {"full": {"shards": [["a*"], ["b*"]]}})
    out = tmp_path / "args"
    assert mp.main(["patterns", "--plan", plan, "--set", name,
                    "--index", str(index), "--out", str(out)]) == 1
    assert capsys.readouterr().out == ""
    assert not out.exists()


@pytest.mark.parametrize("entry", ["", "a\0b", 7, None])
def test_patterns_refuse_an_entry_that_is_not_one_argument(tmp_path, capsys, entry):
    plan = write_plan(tmp_path, {"full": {"shards": [["a*", entry]]}})
    out = tmp_path / "args"
    assert mp.main(["patterns", "--plan", plan, "--set", "full", "--index", "0",
                    "--out", str(out)]) == 1
    assert "not one argument each" in capsys.readouterr().err
    assert not out.exists()


def test_a_missing_plan_is_an_error_not_an_empty_matrix(tmp_path):
    # A missing plan must not read as `[]` — that is the "nothing to do" answer.
    with pytest.raises(FileNotFoundError):
        mp.main(["matrix", "--plan", str(tmp_path / "absent.json")])


# --------------------------------------------------------------------------
# diff
# --------------------------------------------------------------------------

_M_BASE = (
    "def a(x):\n    return x + 1\n\n\n"
    "def b(x):\n    return a(x) * 2\n\n\n"
    "def c(x):\n    return x - 1\n\n\n"
    "class K:\n    def m(self):\n        return 2 if self else 3\n"
)


def _git(repo: Path, *args: str) -> str:
    # Identity and config come from here, never from the machine's global or
    # system config, so the fixture behaves the same on any runner. The
    # GIT_CONFIG_COUNT injection conftest makes (maintenance.auto=false) is
    # inherited from os.environ untouched.
    env = dict(os.environ)
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
    })
    return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false",
                           *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class GitRepo:
    """A two-commit repo: ``base`` holds ``boost_cli/core/m.py``; ``head(files)``
    commits ``files`` on top of it and returns the new SHA."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir()
        _git(root, "init", "-q", "-b", "main")
        self.write({
            "setup.cfg": "[mutmut]\nsource_paths = boost_cli/core/\n",
            "boost_cli/__init__.py": "",
            "boost_cli/core/__init__.py": "",
            "boost_cli/core/m.py": _M_BASE,
        })
        self.base = self._commit("base")
        # mutmut's dependency map: callee -> callers, already qualified.
        self.stats = root.parent / "mutmut-stats.json"
        self.stats.write_text(json.dumps({"function_dependencies": {
            "boost_cli.core.m.x_a": ["boost_cli.core.m.x_b"]}}), encoding="utf-8")

    def write(self, files: dict) -> None:
        for rel, text in files.items():
            path = self.root / rel
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def _commit(self, msg: str) -> str:
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "--allow-empty", "-m", msg)
        return _git(self.root, "rev-parse", "HEAD")

    def head(self, files: dict) -> str:
        self.write(files)
        return self._commit("head")


@pytest.fixture
def git_repo(tmp_path):
    return GitRepo(tmp_path / "repo")


def plan_diff(tmp_path, repo: GitRepo, head: str, *extra: str) -> dict:
    out = tmp_path / "plan.json"
    assert mp.main(["diff", "--base", repo.base, "--head", head,
                    "--stats", str(repo.stats), "--root", str(repo.root),
                    "--shards", "2", "--out", str(out), *extra]) == 0
    return json.loads(out.read_text(encoding="utf-8"))


def test_diff_plan_with_a_trigger_is_full(tmp_path, git_repo):
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n",
                          "boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = plan_diff(tmp_path, git_repo, head)
    assert plan["gate_set"] == "full"
    assert plan["reasons"] == ["scripts/mutation_new.py changed"]
    assert list(plan["sets"]) == ["full"]
    # A full-run trigger never uses the survivor ledger (its design, risk 3).
    assert plan["ledger_eligible"] is False
    assert plan["sets"]["full"]["shards"] == [["boost_cli.core.m.*"], []]


@pytest.mark.usefixtures("needs_mutmut")
def test_a_binding_diff_plan_never_gates_on_an_empty_scope(tmp_path, git_repo):
    # The diff gate binds (plan Task 8): an empty scope is never a pass on
    # nothing. It plans what a shadow plan did -- none when every changed path
    # mutates nothing (`--exempt-unmutated`), else the full set.
    head = git_repo.head({"README.md": "docs\n",
                          "tests/unit/test_m.py": "def test(): pass\n",
                          # a comment is not a change to mutmut's AST hash
                          "boost_cli/core/m.py": "# note\n" + _M_BASE})
    plan = plan_diff(tmp_path, git_repo, head)
    assert plan["gate_set"] == "full" and list(plan["sets"]) == ["full"]
    assert plan["reasons"] == ["diff scope: no boost_cli/core function changed",
                               mp.EMPTY_SCOPE_REASON]
    assert plan["ledger_eligible"] is True
    assert run_cli("matrix", "--plan", str(tmp_path / "plan.json")) != "[]\n"


#: A second core module beside m.py, so deleting one still leaves a full pack.
_N = "def z(x):\n    return x + 1\n"


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("files, gate_set", [
    ({"tests/unit/test_m.py": "def test_a():\n    assert True\n", "tests/unit/data/case.json": "{}\n"}, None),
    ({"boost_cli/data/x.json": "{}\n", "README.md": "x\n"}, None),
    ({"tests/unit/_helper.py": "X = 1\n"}, "full"),
    ({"boost_cli/commands/x.py": "X = 1\n"}, None),
    ({"boost_cli/errors.py": "X = 1\n"}, "full"),
    ({"boost_cli/data/x.py": "X = 1\n"}, "full"),
    ({"boost_cli/core/m.py": "# note\n" + _M_BASE}, "full"),
    ({"boost_cli/core/m.py": _M_BASE.replace("def c(x):\n    return x - 1\n\n\n", "")}, "full"),
    ({"boost_cli/core/n.py": None}, "full"),
    ({"boost_cli/core/k.py": "LIMIT = 4\n"}, "full"),
], ids=["tests", "package-data", "test-helper", "cli-layer", "core-imported", "data-python", "core-comment",
        "core-deleted-function", "core-deleted-module", "core-module-with-no-functions"])
def test_an_empty_scope_plans_what_the_shadow_planned(tmp_path, git_repo, files, gate_set):
    git_repo.base = git_repo.head({"boost_cli/core/n.py": _N, "boost_cli/core/k.py": "LIMIT = 3\n"})
    head = git_repo.head(files)
    binding = plan_diff(tmp_path, git_repo, head, "--exempt-unmutated")
    shadow = plan_diff(tmp_path, git_repo, head, "--shadow", "--exempt-unmutated")
    assert binding["gate_set"] == shadow["gate_set"] == gate_set, binding["reasons"]
    assert list(binding["sets"]) == ([] if gate_set is None else ["full"])
    if gate_set is None:
        assert binding == shadow and binding["reasons"][-1] == mp.EXEMPT_REASON
    else:
        assert binding["reasons"][-1] == mp.EMPTY_SCOPE_REASON
    # Without the flag (the merge queue, a PR into another branch) an empty
    # scope never plans none.
    queue = plan_diff(tmp_path, git_repo, head)
    assert queue["gate_set"] == "full" and queue["reasons"][-1] == mp.EMPTY_SCOPE_REASON


@pytest.mark.usefixtures("needs_mutmut")
def test_a_binding_scope_ignores_the_paths_beside_it(tmp_path, git_repo):
    # Bound, a pull request is gated on its diff scope alone: a non-core edit
    # beside a core one is the nightly's to score (spec option B), never a
    # reason to widen.
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2"),
                          "boost_cli/commands/x.py": "X = 1\n",
                          "tests/unit/_helper.py": "X = 1\n"})
    plan = plan_diff(tmp_path, git_repo, head, "--exempt-unmutated")
    assert plan["gate_set"] == "diff" and list(plan["sets"]) == ["diff"]
    assert plan["sets"]["diff"]["functions"] == ["boost_cli.core.m.x_a",
                                                 "boost_cli.core.m.x_b"]
    assert plan["ledger_eligible"] is False


# -- owner decision D16 (2026-12-01): a module-level edit scopes its whole module

def _all_names(repo: GitRepo, path: str, src: str) -> dict:
    md = mp._load_diff()
    with md.mutmut_config(repo.root):
        per = md.mutant_names(path, src)
    return {md.qualify(path, k): v for k, v in per.items()}


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("extra", [(), ("--shadow",)], ids=["binding", "shadow"])
def test_a_module_level_edit_scopes_every_mutant_of_its_module(tmp_path, git_repo, extra):
    # `pass` has no mutants: the whole module is scoped without it, and it is
    # no "changed function with no mutants" either, since it did not change.
    git_repo.base = git_repo.head({"boost_cli/core/m.py": _M_BASE + "\n\ndef p():\n    pass\n"})
    src = "LIMIT = 3\n\n\n" + _M_BASE + "\n\ndef p():\n    pass\n"
    head = git_repo.head({"boost_cli/core/m.py": src})
    plan = plan_diff(tmp_path, git_repo, head, *extra)
    diff = plan["sets"]["diff"]
    at_head = _all_names(git_repo, "boost_cli/core/m.py", src)
    assert set(at_head) == {"boost_cli.core.m.x_a", "boost_cli.core.m.x_b",
                            "boost_cli.core.m.x_c", "boost_cli.core.m.xǁKǁm"}
    assert plan["gate_set"] == ("full" if extra else "diff")
    assert diff["functions"] == sorted(at_head)
    assert diff["counts"] == {q: len(n) for q, n in sorted(at_head.items())}
    assert sorted(n for leg in diff["shards"] for n in leg) == sorted(
        n for names in at_head.values() for n in names)
    assert ("every function of boost_cli/core/m.py, whose module-level code changed "
            "(owner decision D16)") in plan["reasons"][0]


@pytest.mark.usefixtures("needs_mutmut")
def test_a_whole_module_adds_its_own_mutants_and_no_outside_callers(tmp_path, git_repo):
    # m.c is called from n.z. A module-level edit to m scopes m alone (the
    # owner's words: "every mutant of that module"); an edit to c's body
    # brings its caller in, as any changed function does.
    git_repo.stats.write_text(json.dumps({"function_dependencies": {
        "boost_cli.core.m.x_a": ["boost_cli.core.m.x_b"],
        "boost_cli.core.m.x_c": ["boost_cli.core.n.x_z"]}}), encoding="utf-8")
    git_repo.base = git_repo.head({"boost_cli/core/n.py": _N})
    module = git_repo.head({"boost_cli/core/m.py": "LIMIT = 3\n\n\n" + _M_BASE})
    plan = plan_diff(tmp_path, git_repo, module)
    assert "boost_cli.core.n.x_z" not in plan["sets"]["diff"]["functions"]
    body = git_repo.head({"boost_cli/core/m.py": "LIMIT = 3\n\n\n"
                          + _M_BASE.replace("- 1", "- 2")})
    git_repo.base = module
    plan = plan_diff(tmp_path, git_repo, body)
    assert plan["sets"]["diff"]["functions"] == ["boost_cli.core.m.x_c",
                                                 "boost_cli.core.n.x_z"]


@pytest.mark.usefixtures("needs_mutmut")
def test_a_mixed_edit_scopes_the_whole_module_and_its_changed_functions_callers(
        tmp_path, git_repo):
    git_repo.stats.write_text(json.dumps({"function_dependencies": {
        "boost_cli.core.m.x_c": ["boost_cli.core.n.x_z"]}}), encoding="utf-8")
    git_repo.base = git_repo.head({"boost_cli/core/n.py": _N})
    src = "LIMIT = 3\n\n\n" + _M_BASE.replace("- 1", "- 2")
    plan = plan_diff(tmp_path, git_repo, git_repo.head({"boost_cli/core/m.py": src}))
    assert plan["sets"]["diff"]["functions"] == sorted(
        [*_all_names(git_repo, "boost_cli/core/m.py", src), "boost_cli.core.n.x_z"])


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_scopes_changed_functions_and_direct_callers(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = plan_diff(tmp_path, git_repo, head)
    diff = plan["sets"]["diff"]
    assert plan["gate_set"] == "diff"
    assert diff["functions"] == ["boost_cli.core.m.x_a", "boost_cli.core.m.x_b"]
    # Every mutant named exactly, as mutmut's own generator names it at head.
    md = mp._load_diff()
    with md.mutmut_config(git_repo.root):
        at_head = md.mutant_names("boost_cli/core/m.py", _M_BASE.replace("+ 1", "+ 2"))
    names = [n for shard in diff["shards"] for n in shard]
    assert sorted(names) == sorted(at_head["x_a"] + at_head["x_b"])
    assert len(names) == len(set(names)) == diff["mutants"] > 0
    assert all(diff["shards"]), "no empty shard may reach `patterns`"


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_method_names_survive_into_patterns(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("2 if", "4 if")})
    plan = plan_diff(tmp_path, git_repo, head)
    (shard,) = plan["sets"]["diff"]["shards"]
    q = "boost_cli.core.m.xǁKǁm"
    assert shard == ["%s__mutmut_%d" % (q, i) for i in range(1, len(shard) + 1)]
    # And the argv the shard gets keeps every name whole.
    out = tmp_path / "args"
    run_cli("patterns", "--plan", str(tmp_path / "plan.json"),
            "--set", "diff", "--index", "0", "--out", str(out))
    assert out.read_bytes() == b"".join(n.encode("utf-8") + b"\0" for n in shard)


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_new_file_and_deleted_function(tmp_path, git_repo):
    head = git_repo.head({
        "boost_cli/core/m.py": _M_BASE.replace("def c(x):\n    return x - 1\n", ""),
        "boost_cli/core/n.py": "def z(y):\n    return y == 1\n",
    })
    plan = plan_diff(tmp_path, git_repo, head)
    names = [n for shard in plan["sets"]["diff"]["shards"] for n in shard]
    # c is gone at head: nothing of it to mutate and no caller to find, so it
    # is out of scope, and not a reason to run everything either.
    assert plan["gate_set"] == "diff"
    assert plan["sets"]["diff"]["functions"] == ["boost_cli.core.n.x_z"]
    assert {n.rpartition("__mutmut_")[0] for n in names} == {"boost_cli.core.n.x_z"}


# A function mutmut makes no mutants of is never trampolined, so the stats'
# `function_dependencies` never names it: a scope of "the changed function,
# none with mutants" planned 0 shards and passed. Its callers are found by
# name instead (owner decision D18). Each shape below exists in
# boost_cli/core today.
_UNTRAMPOLINED = (
    "import contextlib\n\n\n"
    "class Tap:\n    @property\n    def path(self):\n        return 'a'\n\n\n"
    "@contextlib.contextmanager\ndef lock():\n    yield\n\n\n"
    "def bare():\n    pass\n\n\n"
    "def install(t):\n    with lock():\n        bare()\n        return t.path + 'x'\n"
)
_BLIND_EDITS = [
    (("return 'a'", "return 'b'"), "boost_cli.core.n.xǁTapǁpath"),
    (("    yield\n", "    yield None\n"), "boost_cli.core.n.x_lock"),
    (("    pass\n", "    return None\n"), "boost_cli.core.n.x_bare"),
]


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("binding", [True, False])
@pytest.mark.parametrize("edit, qualified", _BLIND_EDITS)
def test_a_changed_function_with_no_mutants_scopes_the_callers_that_name_it(
        tmp_path, git_repo, edit, qualified, binding):
    md = mp._load_diff()
    git_repo.base = git_repo.head({"boost_cli/core/n.py": _UNTRAMPOLINED})
    head = git_repo.head({"boost_cli/core/n.py": _UNTRAMPOLINED.replace(*edit)})
    with md.mutmut_config(git_repo.root):
        counts = md.mutant_counts("boost_cli/core/n.py", _UNTRAMPOLINED.replace(*edit))
    # The caller has mutants; the changed function has none, and the stats
    # (as a real run writes them) have no key for it.
    assert counts.get("x_install", 0) > 0
    assert qualified.rpartition(".")[2] not in counts
    plan = plan_diff(tmp_path, git_repo, head, *([] if binding else ["--shadow"]))
    diff = plan["sets"]["diff"]
    assert plan["gate_set"] == ("diff" if binding else "full")
    assert diff["counts"] == {"boost_cli.core.n.x_install": counts["x_install"]}
    assert diff["functions"] == sorted([qualified, "boost_cli.core.n.x_install"])
    assert ("; 1 found by name for %s, with no mutants (owner decision D18)" % qualified
            in plan["reasons"][0])


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("extra, why", [
    ({"boost_cli/commands/c.py": "def cmd_x(argv):\n    return T().path\n"},
     "boost_cli.commands.c.x_cmd_x: nothing names it, so whatever calls it uses another name"),
    ({"boost_cli/core/o.py": "from .n import Tap\n\n\nPATHS = {'a': Tap.path}\n"},
     "boost_cli.core.n.xǁTapǁpath: named outside any function in boost_cli/core/o.py"),
])
def test_a_caller_found_by_name_that_cannot_be_followed_plans_the_full_run(
        tmp_path, git_repo, extra, why):
    # `cmd_x` is called through `getattr(module, "cmd_" + name)`, which no
    # name finds; a table at module level is read by whoever indexes it.
    git_repo.base = git_repo.head({"boost_cli/core/n.py": _UNTRAMPOLINED, **extra})
    head = git_repo.head({"boost_cli/core/n.py": _UNTRAMPOLINED.replace("return 'a'",
                                                                        "return 'b'")})
    plan = plan_diff(tmp_path, git_repo, head)
    assert plan["gate_set"] == "full" and list(plan["sets"]) == ["full"]
    assert plan["reasons"] == [
        "changed function has no mutants (boost_cli.core.n.xǁTapǁpath), and its callers "
        "cannot all be found by name: " + why]
    assert plan["ledger_eligible"] is True


#: A getter its setter overwrites in mutmut's hash, beside a function with mutants.
_OVERWRITTEN = (
    "class K:\n    @property\n    def v(self):\n        return 'a'\n\n"
    "    @v.setter\n    def v(self, x):\n        self._v = x\n\n\n"
    "def f(x):\n    return x + 1\n\n\n"
    "def use(k):\n    return k.v * 2\n"
)


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("binding", [True, False])
def test_an_edit_mutmut_cannot_see_plans_the_full_run(tmp_path, git_repo, binding):
    # The getter's edit changes no hash (the setter's is the one mutmut keeps)
    # and no code outside functions; beside a scoped edit to `f`, a binding
    # diff over `f` alone would never score `use`, the getter's caller.
    base = git_repo.head({"boost_cli/core/n.py": _OVERWRITTEN})
    head = git_repo.head({"boost_cli/core/n.py": _OVERWRITTEN.replace(
        "return 'a'", "return 'b'").replace("x + 1", "x + 2")})
    out = tmp_path / "plan.json"
    assert mp.main(["diff", "--base", base, "--head", head,
                    "--stats", str(git_repo.stats), "--root", str(git_repo.root),
                    "--shards", "2", "--out", str(out),
                    *([] if binding else ["--shadow"])]) == 0
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert plan["gate_set"] == "full"
    assert list(plan["sets"]) == ["full"]
    assert plan["reasons"] == [
        "changed def is overwritten by a later def of the same name, so mutmut "
        "cannot see it and its callers are unknown: boost_cli.core.n.xǁKǁv"]
    assert plan["ledger_eligible"] is True

@pytest.mark.usefixtures("needs_mutmut")
def test_a_deleted_function_and_a_caller_with_no_mutants_need_nothing(
        tmp_path, git_repo):
    # `bare` deleted at head is no reason; nor is a caller of a changed
    # function that has no mutants of its own (`idle`, unchanged).
    idle = "def idle():\n    pass\n\n\n"
    base = git_repo.head({"boost_cli/core/n.py": "def bare():\n    pass\n\n\n"
                          + idle + "def wrap(x):\n    return x\n"})
    head = git_repo.head({"boost_cli/core/n.py": idle
                          + "def wrap(x):\n    return x + 1\n"})
    git_repo.stats.write_text(json.dumps({"function_dependencies": {
        "boost_cli.core.n.x_wrap": ["boost_cli.core.n.x_idle"]}}), encoding="utf-8")
    out = tmp_path / "plan.json"
    assert mp.main(["diff", "--base", base, "--head", head,
                    "--stats", str(git_repo.stats), "--root", str(git_repo.root),
                    "--out", str(out)]) == 0
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert plan["gate_set"] == "diff"
    assert plan["sets"]["diff"]["functions"] == ["boost_cli.core.n.x_idle",
                                                 "boost_cli.core.n.x_wrap"]
    assert list(plan["sets"]["diff"]["counts"]) == ["boost_cli.core.n.x_wrap"]


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_never_emits_an_empty_shard(tmp_path, git_repo):
    # One function, so packing at 1 mutant/shard asks for more shards than
    # there are functions; the extra bins must not reach the matrix.
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("- 1", "- 9")})
    md = mp._load_diff()
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats,
                        per_shard=1)
    assert plan["sets"]["diff"]["mutants"] > 1
    (shard,) = plan["sets"]["diff"]["shards"]
    assert shard == ["boost_cli.core.m.x_c__mutmut_%d" % i for i in range(1, len(shard) + 1)]
    assert len(shard) == plan["sets"]["diff"]["mutants"]
    assert md.validate_plan(plan)[1] == []


@pytest.mark.usefixtures("needs_mutmut")
def test_no_diff_shard_names_more_than_max_names(tmp_path, git_repo, monkeypatch):
    # The cap on one shard's argv. Lowered so a small fixture reaches it:
    # names split across legs (Task 4), so at one name per leg the scope
    # (a, b) still fits 16 legs, and goes full only once the legs are capped
    # below its count.
    md = mp._load_diff()
    monkeypatch.setattr(mp, "_load_diff", lambda: md)
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    counts = mp.diff_plan(git_repo.root, git_repo.base, head,
                          git_repo.stats)["sets"]["diff"]["counts"]
    total = sum(counts.values())
    assert 2 < total <= md.MAX_SHARDS, "the fixture must fit 16 one-name legs"

    monkeypatch.setattr(md, "MAX_NAMES", 1)
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats)
    assert plan["gate_set"] == "diff"
    assert sorted(len(s) for s in plan["sets"]["diff"]["shards"]) == [1] * total

    monkeypatch.setattr(md, "MAX_SHARDS", 2)
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats, shards=2)
    assert plan["gate_set"] == "full"
    assert plan["reasons"] == [
        "diff scope: %d mutants in 2 functions do not pack into 2 shards of at "
        "most 1 mutant names" % total]
    assert plan["ledger_eligible"] is True


def _timed(monkeypatch, ms_per_name):
    """Every scoped function measured at `ms_per_name`, and the global mean too."""
    md = mp._load_diff()
    monkeypatch.setattr(mp, "_load_diff", lambda: md)
    monkeypatch.setattr(md, "ms_per_mutant",
                        lambda root, functions: dict.fromkeys(functions, ms_per_name))
    monkeypatch.setattr(md, "global_ms_per_mutant", lambda root: ms_per_name)
    return md


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_says_how_long_its_slowest_leg_should_take(tmp_path, git_repo, monkeypatch):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    untimed = plan_diff(tmp_path, git_repo, head)
    assert untimed["reasons"][0].endswith("; slowest leg not predicted (no recorded times)")
    md = _timed(monkeypatch, 60000.0 * 4)
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats)
    total = plan["sets"]["diff"]["mutants"]
    slowest = max(md.ms.runner_minutes(60000.0 * 4 * len(leg))
                  for leg in plan["sets"]["diff"]["shards"])
    assert slowest <= md.LEG_BUDGET_MINUTES
    assert plan["reasons"] == [
        "diff scope: %d mutants in 2 functions (changed + direct callers), %d shards; "
        "slowest leg predicted %.0f min" % (total, len(plan["sets"]["diff"]["shards"]),
                                            slowest)]


@pytest.mark.usefixtures("needs_mutmut")
def test_a_scope_too_heavy_for_its_legs_names_the_overshoot(tmp_path, git_repo, monkeypatch):
    # Every name alone outlasts the budget: the plan stays diff, and says so.
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    md = _timed(monkeypatch, 10.0 ** 9)
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats)
    assert plan["gate_set"] == "diff"
    legs = plan["sets"]["diff"]["shards"]
    assert sorted(len(leg) for leg in legs) == [1] * plan["sets"]["diff"]["mutants"]
    # Fewer names than legs, so each is alone and still over: say that, not "the cap".
    assert plan["reasons"][0].endswith(
        "slowest leg predicted %.0f min, over the 26-min budget: one mutant alone is "
        "predicted that long" % md.ms.runner_minutes(10.0 ** 9))


def test_the_forecast_names_the_cap_when_every_leg_is_used():
    md = mp._load_diff()
    legs = [["m.x_%02d__mutmut_1" % i, "m.x_%02d__mutmut_2" % i] for i in range(16)]
    ms_per = dict.fromkeys(("m.x_%02d" % i for i in range(16)), 60000.0 * 4 * 20)
    assert mp._forecast(md, legs, ms_per, None) == (
        "slowest leg predicted %.0f min, over the 26-min budget at the 16-leg cap"
        % md.ms.runner_minutes(60000.0 * 4 * 40))
    # Every leg down to one name and still over: no cut is left to make.
    assert mp._forecast(md, [["m.x_00__mutmut_1"]], ms_per, None) == (
        "slowest leg predicted %.0f min, over the 26-min budget: one mutant alone is "
        "predicted that long" % md.ms.runner_minutes(60000.0 * 4 * 20))


@pytest.mark.usefixtures("needs_mutmut")
def test_shadow_plan_gates_on_full_and_runs_both(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert plan["gate_set"] == "full"
    assert set(plan["sets"]) == {"diff", "full"}
    assert plan["sets"]["full"]["shards"] == [["boost_cli.core.m.*"], []]
    assert plan["sets"]["diff"]["shards"]
    assert plan["ledger_eligible"] is True
    sets = {e["set"] for e in json.loads(run_cli("matrix", "--plan",
                                                 str(tmp_path / "plan.json")))}
    assert sets == {"diff", "full"}
    # A diff gate has no full set to carry into.
    assert plan_diff(tmp_path, git_repo, head)["ledger_eligible"] is False


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_runs_as_a_script(tmp_path, git_repo):
    # CI runs it as `python scripts/mutation_plan.py diff`, a fresh process
    # where nothing else has imported mutation_diff first.
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    out = tmp_path / "plan.json"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "mutation_plan.py"),
                    "diff", "--base", git_repo.base, "--head", head,
                    "--stats", str(git_repo.stats), "--root", str(git_repo.root),
                    "--out", str(out)], check=True, capture_output=True)
    assert json.loads(out.read_text(encoding="utf-8"))["gate_set"] == "diff"


@pytest.mark.usefixtures("needs_mutmut")
def test_diff_plan_records_per_function_counts(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    diff = plan_diff(tmp_path, git_repo, head)["sets"]["diff"]
    assert set(diff["counts"]) == {"boost_cli.core.m.x_a", "boost_cli.core.m.x_b"}
    assert sum(diff["counts"].values()) == diff["mutants"]
    assert all(n > 0 for n in diff["counts"].values())


# --------------------------------------------------------------------------
# nightly: tonight's full plan plus an advisory diff shadow (C4)
# --------------------------------------------------------------------------

_WHY = "whole-codebase run (schedule) — not idle"


def nightly(tmp_path, repo: GitRepo, base: str, head: str, **kw) -> dict:
    kw.setdefault("shards", 2)
    kw.setdefault("reason", _WHY)
    return mp.nightly_plan(repo.root, base, head, repo.stats, **kw)


def _alone(plan: dict, repo: GitRepo, why: str) -> None:
    assert plan == mp.full_plan(repo.root, 2, [_WHY, "no nightly shadow: " + why])
    assert "advisory" not in plan


@pytest.mark.parametrize("which", ["base", "head"])
@pytest.mark.parametrize("bad", ["main", "", None, "A" * 40, "a" * 39, "a" * 41])
def test_a_nightly_with_no_commit_id_plans_full_alone(tmp_path, git_repo, which, bad):
    head = git_repo.head({"README.md": "x\n"})
    args = {"base": git_repo.base, "head": head} | {which: bad}
    _alone(nightly(tmp_path, git_repo, args["base"], args["head"]), git_repo,
           "the base or head is not a full commit id")


def test_a_nightly_whose_base_is_its_own_commit_plans_full_alone(tmp_path, git_repo):
    _alone(nightly(tmp_path, git_repo, git_repo.base, git_repo.base), git_repo,
           "the base is tonight's own commit, so there is nothing to shadow")


def test_a_base_that_is_not_an_ancestor_plans_full_alone(tmp_path, git_repo):
    # A force-pushed main, or a base from another history: the diff since it
    # is not what was merged since main was last proven.
    head = git_repo.head({"README.md": "x\n"})
    _alone(nightly(tmp_path, git_repo, head, git_repo.base), git_repo,
           "%s is not an ancestor of %s (git said 1)" % (head[:12], git_repo.base[:12]))


def test_an_unknown_base_plans_full_alone(tmp_path, git_repo):
    head = git_repo.head({"README.md": "x\n"})
    plan = nightly(tmp_path, git_repo, "f" * 40, head)
    _alone(plan, git_repo, "%s is not an ancestor of %s (git said 128)" % ("f" * 12, head[:12]))


def test_git_that_cannot_run_plans_full_alone(tmp_path, git_repo, monkeypatch):
    head = git_repo.head({"README.md": "x\n"})
    real = subprocess.run

    def run(argv, *a, **k):
        if argv[:2] == ["git", "merge-base"]:
            raise FileNotFoundError("git")
        return real(argv, *a, **k)

    monkeypatch.setattr(mp.subprocess, "run", run)
    _alone(nightly(tmp_path, git_repo, git_repo.base, head), git_repo,
           "git could not be run (FileNotFoundError)")


@pytest.mark.parametrize("exc", [ImportError("mutmut"), subprocess.CalledProcessError(1, "git"),
                                 KeyError("x"), ValueError("odd")])
def test_a_diff_planner_that_raises_plans_full_alone(tmp_path, git_repo, monkeypatch, exc):
    head = git_repo.head({"README.md": "x\n"})

    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(mp, "diff_plan", boom)
    _alone(nightly(tmp_path, git_repo, git_repo.base, head), git_repo,
           "the diff planner failed (%s)" % type(exc).__name__)


@pytest.mark.parametrize("got", [
    {"gate_set": "full", "reasons": ["r"], "sets": {"full": {"shards": [["x"]]}}},
    {"gate_set": "diff", "reasons": ["r"], "sets": {"full": {"shards": []},
                                                    "diff": {"shards": []}}},
    {"gate_set": "diff", "reasons": ["r"], "sets": {"diff": {"shards": [["x"]]}}},
    {"reasons": ["r"]},
], ids=["full-only", "gated-on-diff", "diff-only", "no-sets"])
def test_a_diff_plan_that_is_not_a_shadow_plans_full_alone(tmp_path, git_repo, monkeypatch,
                                                            got):
    head = git_repo.head({"README.md": "x\n"})
    monkeypatch.setattr(mp, "diff_plan", lambda *a, **k: got)
    _alone(nightly(tmp_path, git_repo, git_repo.base, head), git_repo,
           "the diff since %s plans no shadow: r" % git_repo.base[:12])


@pytest.mark.usefixtures("needs_mutmut")
def test_a_full_run_trigger_with_no_core_change_since_the_base_plans_full_alone(
        tmp_path, git_repo):
    # A trigger still shadows the diff scope (D14), and here that scope is empty.
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n"})
    _alone(nightly(tmp_path, git_repo, git_repo.base, head), git_repo,
           "the diff since %s plans no shadow: scripts/mutation_new.py changed; no diff "
           "shadow: diff scope: no boost_cli/core function changed; shadow: the diff scope "
           "is empty, nothing to compare; full only" % git_repo.base[:12])


def test_a_nightly_shadow_marks_the_diff_set_advisory(tmp_path, git_repo, monkeypatch):
    head = git_repo.head({"README.md": "x\n"})
    seen = {}
    shadow = {"gate_set": "full", "reasons": ["diff scope: 3 mutants", "shadow: gating"],
              "sets": {"diff": {"shards": [["n1"]], "base": git_repo.base},
                       "full": {"shards": [["f"]]}}}

    def diff_plan(root, base, head_, stats, **kw):
        seen.update(root=root, base=base, head=head_, stats=stats, **kw)
        return json.loads(json.dumps(shadow))

    monkeypatch.setattr(mp, "diff_plan", diff_plan)
    plan = nightly(tmp_path, git_repo, git_repo.base, head, base_run="41682296301")
    assert seen == {"root": git_repo.root, "base": git_repo.base, "head": head,
                    "stats": git_repo.stats, "shadow": True, "shards": 2,
                    "comparator_merged": True}
    assert plan["advisory"] == ["diff"]
    assert plan["gate_set"] == "full"
    assert plan["sets"] == shadow["sets"]
    # The nightly writes the ledger and never reads one.
    assert plan["ledger_eligible"] is False
    assert plan["reasons"] == [_WHY, "nightly shadow against %s (run 41682296301): diff "
                               "scope: 3 mutants; shadow: gating" % git_repo.base[:12]]
    assert mp.advisory_sets(plan) == ["diff"]
    assert mp.matrix(plan) == [{"set": "full", "index": 0}]
    assert mp.matrix(plan, advisory=True) == [{"set": "diff", "index": 0}]


@pytest.mark.parametrize("run", [None, "", "0", "-1", "41x", "1" * 21, "\n7"])
def test_a_base_run_that_is_not_a_run_id_is_never_echoed(tmp_path, git_repo, monkeypatch, run):
    head = git_repo.head({"README.md": "x\n"})
    monkeypatch.setattr(mp, "diff_plan", lambda *a, **k: {
        "gate_set": "full", "reasons": ["d"],
        "sets": {"diff": {"shards": [["n"]]}, "full": {"shards": [["f"]]}}})
    plan = nightly(tmp_path, git_repo, git_repo.base, head, base_run=run)
    assert plan["reasons"][1] == "nightly shadow against %s (run ?): d" % git_repo.base[:12]


@pytest.mark.usefixtures("needs_mutmut")
def test_a_real_change_since_the_base_plans_both_sets(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = nightly(tmp_path, git_repo, git_repo.base, head, base_run="41682296301")
    assert plan["gate_set"] == "full"
    assert plan["advisory"] == ["diff"]
    assert set(plan["sets"]) == {"full", "diff"}
    # The gating set is exactly what tonight would have run without a shadow.
    assert plan["sets"]["full"] == mp.full_plan(git_repo.root, 2, [])["sets"]["full"]
    assert plan["sets"]["diff"]["shards"]
    assert plan["sets"]["diff"]["base"] == git_repo.base
    assert plan["ledger_eligible"] is False
    assert plan["reasons"][0] == _WHY
    assert plan["reasons"][1].startswith("nightly shadow against %s (run 41682296301): "
                                         "diff scope: " % git_repo.base[:12])


@pytest.mark.usefixtures("needs_mutmut")
def test_an_empty_shadow_scope_plans_full_alone(tmp_path, git_repo):
    # Core changed, no function body did: the PR shadow plans full alone now
    # too, rather than a 0/0 report that reads like agreement.
    head = git_repo.head({"README.md": "docs\n"})
    plan = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert set(plan["sets"]) == {"full"} and plan["gate_set"] == "full"
    assert plan["reasons"][-1] == "shadow: the diff scope is empty, nothing to compare; full only"
    assert plan["ledger_eligible"] is True
    _alone(nightly(tmp_path, git_repo, git_repo.base, head), git_repo,
           "the diff since %s plans no shadow: %s" % (git_repo.base[:12],
                                                      "; ".join(plan["reasons"])))


# -- a forced full run still shadows its diff scope (owner decision D14, 2026-12-01)

_D14 = ("shadow (owner decision D14): the full run is forced, so the diff set runs "
        "alongside it as a comparison only")


@pytest.mark.usefixtures("needs_mutmut")
def test_a_forced_full_run_still_shadows_its_diff_scope(tmp_path, git_repo):
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n",
                          "boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert plan["gate_set"] == "full"
    assert set(plan["sets"]) == {"full", "diff"}
    # The gating set is exactly the full run the trigger forced.
    assert plan["sets"]["full"] == mp.full_plan(git_repo.root, 2, [])["sets"]["full"]
    assert plan["sets"]["diff"]["counts"] == {"boost_cli.core.m.x_a": mock.ANY,
                                              "boost_cli.core.m.x_b": mock.ANY}
    assert plan["reasons"][0] == "scripts/mutation_new.py changed"
    assert plan["reasons"][1].startswith("diff scope: ")
    assert plan["reasons"][-1] == _D14
    # A full-run trigger never uses the survivor ledger (its design, risk 3).
    assert plan["ledger_eligible"] is False
    assert mp._load_diff().validate_plan(plan)[1] == []
    # Without --shadow (a binding diff gate) a trigger is still the full run alone.
    assert set(plan_diff(tmp_path, git_repo, head)["sets"]) == {"full"}


@pytest.mark.usefixtures("needs_mutmut")
def test_a_forced_shadow_of_an_empty_scope_plans_full_alone(tmp_path, git_repo):
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n"})
    plan = plan_diff(tmp_path, git_repo, head, "--shadow", "--exempt-unmutated")
    assert set(plan["sets"]) == {"full"} and plan["gate_set"] == "full"
    assert plan["reasons"] == [
        "scripts/mutation_new.py changed",
        "no diff shadow: diff scope: no boost_cli/core function changed; shadow: the "
        "diff scope is empty, nothing to compare; full only"]
    assert plan["ledger_eligible"] is False


@pytest.mark.usefixtures("needs_mutmut")
def test_a_forced_shadow_of_a_blind_function_plans_full_alone(tmp_path, git_repo):
    # A changed function with no mutants whose callers cannot be found by
    # name (here: nothing names it) has unknown callers: no honest shadow.
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n",
                          "boost_cli/core/m.py": _M_BASE + "\n\ndef d():\n    pass\n"})
    plan = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert set(plan["sets"]) == {"full"}
    assert plan["reasons"] == [
        "scripts/mutation_new.py changed",
        "no diff shadow: changed function has no mutants (boost_cli.core.m.x_d), and its "
        "callers cannot all be found by name: boost_cli.core.m.x_d: nothing names it, "
        "so whatever calls it uses another name"]
    assert plan["ledger_eligible"] is False


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("path, text, reason", [
    ("scripts/mutation_diff.py", "x = 1\n", "scripts/mutation_diff.py changed"),
    ("scripts/mutation_shards.py", "x = 1\n", "scripts/mutation_shards.py changed"),
    (".github/workflows/ci.yml", "jobs:\n  mutation-x: {}\n", "ci.yml jobs.mutation* changed"),
])
def test_a_pull_request_that_edits_the_comparison_never_shadows_itself(
        tmp_path, git_repo, path, text, reason):
    # Its report would be written by the branch's own unmerged comparator.
    head = git_repo.head({path: text,
                          "boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert set(plan["sets"]) == {"full"}
    assert plan["reasons"] == [
        reason, "no diff shadow: the change edits the shadow comparison itself (%s), so "
        "this run's report would grade its own unmerged comparator" % reason]
    # The nightly runs main's merged comparator, so it still shadows.
    night = nightly(tmp_path, git_repo, git_repo.base, head, base_run="41682296301")
    assert night["advisory"] == ["diff"]


def test_a_forced_shadow_whose_planner_fails_plans_full_alone(tmp_path, git_repo, monkeypatch):
    md = mp._load_diff()
    monkeypatch.setattr(mp, "_load_diff", lambda: md)

    def boom(*a, **k):
        raise RuntimeError("no")

    monkeypatch.setattr(md, "diff_scope", boom)
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n",
                          "boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats, shadow=True,
                        shards=2)
    assert plan == mp.full_plan(git_repo.root, 2, [
        "scripts/mutation_new.py changed",
        "no diff shadow: the diff planner failed (RuntimeError)"])
    # Unforced, the same failure still fails the planner: never under-scope.
    plain = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 3")})
    with pytest.raises(RuntimeError):
        mp.diff_plan(git_repo.root, head, plain, git_repo.stats, shadow=True)


def test_an_unparsable_core_source_never_shadows(tmp_path, git_repo, monkeypatch):
    md = mp._load_diff()
    monkeypatch.setattr(mp, "_load_diff", lambda: md)
    monkeypatch.setattr(md, "diff_scope", lambda *a, **k: pytest.fail("scoped"))
    head = git_repo.head({"boost_cli/core/m.py": "def (\n"})
    plan = mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats, shadow=True,
                        shards=2)
    assert plan == mp.full_plan(git_repo.root, 2, [
        "unparsable source: boost_cli/core/m.py (head)",
        "no diff shadow: a changed core source does not parse, so its scope cannot be read"])


@pytest.mark.usefixtures("needs_mutmut")
def test_a_nightly_shadows_across_a_machinery_change(tmp_path, git_repo):
    head = git_repo.head({"scripts/mutation_new.py": "x = 1\n",
                          "boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = nightly(tmp_path, git_repo, git_repo.base, head, base_run="41682296301")
    assert plan["advisory"] == ["diff"] and plan["gate_set"] == "full"
    assert plan["ledger_eligible"] is False
    assert plan["reasons"][1].startswith(
        "nightly shadow against %s (run 41682296301): scripts/mutation_new.py changed; "
        "diff scope: " % git_repo.base[:12])
    assert plan["reasons"][1].endswith(_D14)


# -- a pull request that mutates nothing plans none (owner decision D12, 2026-11-30)

@pytest.mark.parametrize("path", [
    "tests/unit/test_store.py", "tests/functional/test_install.py", "tests/test_.py",
    "tests/unit/data/fixture.json", "tests/eval/golden.jsonl", "tests/eval/taps.txt",
    "tests/smoke.sh", "tests/visual/page.html", mp.CI_YML,
    # paths `is_relevant` already ignores
    "README.md", "docs/roadmap/items/x.md", "scripts/mutation_weights.json",
    ".github/workflows/publish.yml", "scripts/ci_proven_tree.py",
    # package data that is not Python (owner decision D13, 2026-12-01)
    "boost_cli/data/registries.json", "boost_cli/data/x.txt",
    "boost_cli/data/rules/boost-first.mdc", "boost_cli/data/skills/x/SKILL.md",
    # the CLI layer, which no core module imports (owner decision D17, 2026-12-03)
    "boost_cli/commands/install.py", "boost_cli/commands/__init__.py",
    "boost_cli/cli.py", "boost_cli/cliparse.py", "boost_cli/spin.py", "boost_cli/__main__.py",
])
def test_a_path_that_mutates_nothing_is_exempt(path):
    assert mp.mutated_inputs([path]) == []


@pytest.mark.parametrize("path", [
    "boost_cli/core/store.py", "boost_cli/core/sub/x.py", "boost_cli/core/__init__.py",
    # core imports these (D17 exempts only the CLI layer), and a module
    # nobody has placed yet is held until someone does
    "boost_cli/errors.py", "boost_cli/__init__.py", "boost_cli/x.py",
    "boost_cli/commands/x.json", "boost_cli/commands/conftest.py",
    # Python under boost_cli/data is code, not data (D13 exempts only the
    # rest), and a pytest config file is one wherever it sits; anything
    # else under boost_cli/ that is not boost_cli/data is not data either.
    "boost_cli/data/x.py", "boost_cli/data/sub/__init__.py", "boost_cli/data/conftest.py",
    "boost_cli/data/pytest.ini", "boost_cli/x.json", "boost_cli/core/x.json",
    "boost_cli/database/x.json", "boost_cli/data",
    # Python under tests/ that is not a test module reaches every test that
    # imports it; full_run_reasons knows tests/_*.py alone.
    "tests/unit/_helpers.py", "tests/_support.py", "tests/make_fixture.py",
    "tests/unit/__init__.py", "tests/visual/harness.py", "tests/unit/data/gen.py",
    "tests/unit/Test_x.py", "tests/unit/x_test.py",
    # pytest's rootdir search reads these from tests/unit/ upwards, so one
    # under tests/ wins over the root's; tox.ini no other check names.
    "tests/conftest.py", "tests/unit/conftest.py", "tests/unit/tox.ini",
    "tests/pyproject.toml", "tests/unit/setup.cfg", "tests/pytest.ini", "tox.ini",
    # relevant whether or not a full-run trigger fired for them
    "pyproject.toml", "setup.cfg", "pytest.ini", "requirements/mutation-tools.txt",
    "scripts/mutation_plan.py",
])
def test_a_path_that_reaches_the_mutants_holds_the_full_run(path):
    assert mp.mutated_inputs([path]) == [path]


def _imported_by_core(root: Path) -> set[str]:
    """Every package path a boost_cli/core module imports statically."""
    out: set[str] = set()
    for path in sorted((root / "boost_cli" / "core").rglob("*.py")):
        here = path.relative_to(root).parent.parts
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                pkg = ".".join(here[:len(here) - node.level + 1]) if node.level else ""
                base = ".".join(p for p in (pkg, node.module or "") if p)
                mods = [base, *("%s.%s" % (base, a.name) for a in node.names)]
            else:
                continue
            for mod in mods:
                if not mod.startswith("boost_cli"):
                    continue
                rel = Path(*mod.split("."))
                for candidate in (rel.with_suffix(".py"), rel / "__init__.py"):
                    if (root / candidate).is_file():
                        out.add(candidate.as_posix())
    return out


def test_no_module_core_imports_is_exempt():
    # D17 exempts the CLI layer because a change there reaches core's mutants
    # only the way a test edit does. A module core imports reaches them as
    # code: an exemption that covered one would plan none for a change to
    # what core runs. (Core runs command code at run time in two places,
    # D17's accepted gap: complete._parser_for imports a command by name to
    # read its parser, and mcp.Registry.call runs the tool handlers
    # commands/configuration.py registers.)
    root = Path(__file__).resolve().parents[2]
    if not (root / "boost_cli" / "core").is_dir():
        pytest.skip("boost_cli/ not reachable")
    imported = _imported_by_core(root)
    assert {"boost_cli/errors.py", "boost_cli/__init__.py"} <= imported
    assert [p for p in sorted(imported) if not p.startswith("boost_cli/core/")
            and not mp.mutated_inputs([p])] == []


def test_one_held_path_holds_the_whole_change():
    assert mp.mutated_inputs(["tests/unit/test_a.py", "boost_cli/data/x.json",
                              "boost_cli/data/x.py", "README.md"]) == ["boost_cli/data/x.py"]


_TEST_MODULE = "def test_a():\n    assert True\n"
_CI = ("name: ci\non: [push]\npermissions:\n  contents: read\njobs:\n"
       "  tests:\n    runs-on: ubuntu-latest\n"
       "  mutation:\n    runs-on: ubuntu-latest\n")


def plan_exempt(tmp_path, repo: GitRepo, head: str) -> dict:
    return plan_diff(tmp_path, repo, head, "--shadow", "--exempt-unmutated")


@pytest.mark.usefixtures("needs_mutmut")
def test_ci_yml_is_named_as_mutation_diff_names_it():
    assert mp.CI_YML == mp._load_diff().CI_YML


@pytest.mark.usefixtures("needs_mutmut")
def test_an_exempt_pr_that_changed_only_tests_plans_none(tmp_path, git_repo):
    head = git_repo.head({"tests/unit/test_m.py": _TEST_MODULE,
                          "tests/unit/data/case.json": "{}\n", "README.md": "x\n"})
    plan = plan_exempt(tmp_path, git_repo, head)
    assert plan == {"gate_set": None, "sets": {}, "reasons": [
        "diff scope: no boost_cli/core function changed", mp.EXEMPT_REASON]}
    assert mp.matrix(plan) == [] and mp.matrix(plan, advisory=True) == []
    # Without the flag -- the merge queue, and every plan before D12 -- the
    # same change runs the full set alone, as it did.
    plain = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert set(plain["sets"]) == {"full"} and plain["gate_set"] == "full"
    assert plain["reasons"][-1].startswith("shadow: the diff scope is empty")
    # The nightly never passes the flag: tonight's whole-codebase run is the
    # one these exemptions lean on.
    tonight = nightly(tmp_path, git_repo, git_repo.base, head)
    assert tonight["gate_set"] == "full" and set(tonight["sets"]) == {"full"}


@pytest.mark.usefixtures("needs_mutmut")
def test_an_exempt_pr_that_changed_only_package_data_plans_none(tmp_path, git_repo):
    # Owner decision D13 (2026-12-01): a data file adds no mutant. It can move
    # a verdict only the way a test edit can, and the nightly scores that.
    head = git_repo.head({"boost_cli/data/registries.json": "{}\n",
                          "boost_cli/data/rules/x.mdc": "x\n",
                          "tests/unit/test_m.py": _TEST_MODULE})
    plan = plan_exempt(tmp_path, git_repo, head)
    assert plan == {"gate_set": None, "sets": {}, "reasons": [
        "diff scope: no boost_cli/core function changed", mp.EXEMPT_REASON]}
    assert "package data" in mp.EXEMPT_REASON
    # Without the flag (the merge queue, the nightly) it runs in full, as before.
    plain = plan_diff(tmp_path, git_repo, head, "--shadow")
    assert plain["gate_set"] == "full" and set(plain["sets"]) == {"full"}


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("link, target", [
    ("boost_cli/core/x.py", "boost_cli/data/x.txt"),     # D13's directory
    ("tests/unit/_x.py", "tests/unit/data/x.txt"),        # D12's
])
def test_no_exemption_while_the_tree_tracks_a_symlink(tmp_path, git_repo, link, target):
    # mutmut and pytest follow a symlink, so changing its target, a path the
    # exemption calls data, changes the code it points from. No symlink is
    # tracked today; one present makes every empty-scope PR run full.
    src = git_repo.root / link
    try:
        src.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.path.relpath(git_repo.root / target, src.parent), src)
    except OSError:
        pytest.skip("this platform cannot create a symlink")
    git_repo.base = git_repo.head({target: "def f(x):\n    return x + 1\n"})
    assert mp.tracked_symlinks(git_repo.root, git_repo.base) == [link]
    head = git_repo.head({target: "def f(x):\n    return x * 2 + 1\n"})
    plan = plan_exempt(tmp_path, git_repo, head)
    assert plan["gate_set"] == "full" and "full" in plan["sets"]
    assert mp.EXEMPT_REASON not in plan["reasons"]
    assert plan["reasons"][-1] == (
        "not exempt: the tree tracks a symlink, through which a change to a path "
        "that mutates nothing can change code: %s" % link)


def test_tracked_symlinks_reads_the_mode_not_the_name(tmp_path, git_repo):
    # Names every platform can create (Windows refuses a tab in a path).
    head = git_repo.head({"boost_cli/data/120000 x.txt": "x\n", "tests/120000": "y\n"})
    assert mp.tracked_symlinks(git_repo.root, head) == []


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("files", [
    {"tests/unit/_helper.py": "X = 1\n"},
    {"tests/_support.py": "X = 1\n"},
    {"tests/unit/tox.ini": "[pytest]\naddopts = -x\n"},
    {"boost_cli/data/x.py": "X = 1\n"},
    {"boost_cli/errors.py": "X = 1\n"},
    {"boost_cli/core/m.py": _M_BASE + "\nLIMIT = 3\n"},
    {"boost_cli/core/n.py": None},
    {"pyproject.toml": "[project]\nname = 'x'\n"},
], ids=["helper", "shared-support", "nested-pytest-config", "data-python", "core-imported",
        "core-module-level", "core-deleted", "pyproject"])
def test_an_exempt_pr_that_reaches_the_mutants_still_runs_full(tmp_path, git_repo, files):
    # A second core module, so deleting one leaves the full pack something.
    git_repo.base = git_repo.head({"boost_cli/core/n.py": "def z(x):\n    return x + 1\n"})
    head = git_repo.head({"tests/unit/test_m.py": _TEST_MODULE, **files})
    plan = plan_exempt(tmp_path, git_repo, head)
    assert plan["gate_set"] == "full" and "full" in plan["sets"], plan["reasons"]
    assert mp.EXEMPT_REASON not in plan["reasons"]


@pytest.mark.usefixtures("needs_mutmut")
def test_an_exempt_pr_with_no_changed_path_runs_full(tmp_path, git_repo):
    # A diff git describes as empty is not proof that nothing mutated changed.
    plan = plan_exempt(tmp_path, git_repo, git_repo.head({}))
    assert plan["gate_set"] == "full"


@pytest.mark.usefixtures("needs_mutmut")
def test_an_exempt_pr_may_change_the_jobs_mutation_never_reads(tmp_path, git_repo):
    git_repo.base = git_repo.head({mp.CI_YML: _CI})
    head = git_repo.head({mp.CI_YML: _CI.replace("tests:\n    runs-on: ubuntu-latest",
                                                 "tests:\n    runs-on: macos-latest")})
    assert plan_exempt(tmp_path, git_repo, head)["gate_set"] is None


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("edit", [
    ("mutation:\n    runs-on: ubuntu-latest", "mutation:\n    runs-on: macos-latest"),
    ("permissions:\n", "env:\n  PYTHONHASHSEED: '1'\npermissions:\n"),
    ("on: [push]\n", "on: [push]\ndefaults:\n  run:\n    shell: sh\n"),
], ids=["mutation-job", "workflow-env", "workflow-defaults"])
def test_an_exempt_pr_that_changes_what_a_mutation_job_runs_under_runs_full(
        tmp_path, git_repo, edit):
    git_repo.base = git_repo.head({mp.CI_YML: _CI})
    head = git_repo.head({mp.CI_YML: _CI.replace(*edit)})
    assert plan_exempt(tmp_path, git_repo, head)["gate_set"] == "full"


@pytest.mark.usefixtures("needs_mutmut")
def test_nightly_runs_as_a_script(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    out = tmp_path / "plan.json"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "mutation_plan.py"),
                    "nightly", "--base", git_repo.base, "--base-run", "7", "--head", head,
                    "--stats", str(git_repo.stats), "--root", str(git_repo.root),
                    "--reason", _WHY, "--shards", "2", "--out", str(out)],
                   check=True, capture_output=True)
    assert json.loads(out.read_text(encoding="utf-8"))["advisory"] == ["diff"]


def test_nightly_from_the_command_line_falls_back_without_mutmut_where_it_must(
        tmp_path, git_repo):
    out = tmp_path / "plan.json"
    assert mp.main(["nightly", "--base", git_repo.base, "--head", git_repo.base,
                    "--stats", str(git_repo.stats), "--root", str(git_repo.root),
                    "--reason", _WHY, "--shards", "2", "--out", str(out)]) == 0
    _alone(json.loads(out.read_text(encoding="utf-8")), git_repo,
           "the base is tonight's own commit, so there is nothing to shadow")


def _shard_results(tmp_path: Path, spec: dict, survivor: str | None = None) -> Path:
    """What the diff shards would upload for ``spec``: one ``m.py.meta`` per
    shard at the artifact's root (the upload root is ``mutants/boost_cli/core``),
    holding every in-scope mutant killed -- bar ``survivor`` -- and ``None``
    for the file's out-of-scope functions, as a real shard writes them."""
    source = tmp_path / "shard-results" / "diff"
    for index, shard in enumerate(spec["shards"]):
        codes: dict = {"boost_cli.core.m.x_c__mutmut_1": None,
                       "boost_cli.core.m.xǁKǁm__mutmut_1": None}
        codes.update(dict.fromkeys(shard, 1))
        if survivor in codes:
            codes[survivor] = 0
        meta = source / ("mutation-diff-shard-%d" % index) / "m.py.meta"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"exit_code_by_key": codes}), encoding="utf-8")
    return source


@pytest.mark.usefixtures("needs_mutmut")
@pytest.mark.parametrize("survivor, rc, verdict", [
    (None, 0, "PASS"),
    # Under ten mutants in scope, so one survivor fails it.
    ("boost_cli.core.m.x_a__mutmut_1", 1, "FAIL"),
])
def test_the_gate_scores_what_the_planner_actually_writes(
        tmp_path, git_repo, monkeypatch, capsys, survivor, rc, verdict):
    # The gate's own tests write plans by hand. This one feeds it the plan
    # `diff` really writes, so a field the planner stops writing -- or starts
    # writing in a shape the gate refuses -- fails here and not on a PR
    # (Task 6 review N-3).
    md = mp._load_diff()
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    plan = plan_diff(tmp_path, git_repo, head)
    spec, problems = md.validate_plan(plan)
    assert problems == []
    assert spec is not None and spec["mutants"] < 10
    source = _shard_results(tmp_path, spec, survivor)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert md.main(["gate", "--plan", str(tmp_path / "plan.json"),
                    "--source", str(source), "--prefix", "mutation-diff-shard-",
                    "--root", str(git_repo.root)]) == rc
    out = capsys.readouterr().out
    assert "mutation diff gate: %s" % verdict in out
    assert "%d/%d killed" % (spec["mutants"] - bool(survivor), spec["mutants"]) in out
    assert "### Mutation (diff scope): %s" % verdict in summary.read_text(encoding="utf-8")
    warnings = [line for line in out.splitlines() if line.startswith("::warning")]
    if survivor:
        # At `def a` in the head checkout: the line a reviewer acts on.
        assert warnings == ["::warning file=boost_cli/core/m.py,line=1::"
                            "boost_cli.core.m.x_a: 1 mutants not killed: "
                            "%s (survived)" % survivor]
    else:
        assert warnings == []


@pytest.mark.usefixtures("needs_mutmut")
def test_the_planner_never_hands_the_gate_an_empty_diff_set(tmp_path, git_repo, capsys):
    # An empty scope plans none or full (see above), so the diff gate is never
    # given a plan of nothing: fed one that has no diff set, it refuses.
    md = mp._load_diff()
    head = git_repo.head({"tests/unit/test_m.py": "def test(): pass\n"})
    plan = plan_diff(tmp_path, git_repo, head)
    assert "diff" not in plan["sets"]
    assert md.validate_plan(plan) == (None, ["the plan has no `sets.diff` to score"])
    assert md.main(["gate", "--plan", str(tmp_path / "plan.json"),
                    "--source", str(tmp_path / "absent"), "--prefix",
                    "mutation-diff-shard-", "--root", str(git_repo.root)]) == 2
    assert "mutation diff gate: INCOMPLETE" in capsys.readouterr().out


def test_diff_plan_refuses_an_unreadable_blob(tmp_path, git_repo):
    # A path that is in the tree but whose blob git cannot produce (a partial
    # clone whose lazy fetch failed; here, a deleted loose object) must not
    # read as "file deleted" -> empty scope -> pass (review M-3).
    head = git_repo.head({"boost_cli/core/n.py": "def z(y):\n    return y == 13579\n"})
    blob = _git(git_repo.root, "rev-parse", head + ":boost_cli/core/n.py")
    loose = git_repo.root / ".git" / "objects" / blob[:2] / blob[2:]
    loose.chmod(loose.stat().st_mode | stat.S_IWRITE)  # git writes it 0444; Windows will not unlink that
    loose.unlink()
    with pytest.raises(subprocess.CalledProcessError):
        mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats)


def test_diff_plan_refuses_an_unknown_revision(tmp_path, git_repo):
    # A bad SHA must not read as "every file missing" -> empty scope -> pass.
    with pytest.raises(subprocess.CalledProcessError):
        mp.main(["diff", "--base", "0" * 40, "--head", git_repo.base,
                 "--stats", str(git_repo.stats), "--root", str(git_repo.root),
                 "--out", str(tmp_path / "plan.json")])


def test_diff_plan_refuses_stats_without_dependencies(tmp_path, git_repo):
    head = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    git_repo.stats.write_text("{}", encoding="utf-8")
    with pytest.raises(KeyError):
        mp.diff_plan(git_repo.root, git_repo.base, head, git_repo.stats)


# --------------------------------------------------------------------------
# base: what the diff planner diffs against
# --------------------------------------------------------------------------

class MergedRepo:
    """``c0`` on main; ``feature`` adds ``c1``; main moves on to ``c2``; then
    ``merge`` is c1 merged into c2, the shape of a PR's ``refs/pull/N/merge``."""

    def __init__(self, root: Path):
        root.mkdir()
        self.root = root
        _git(root, "init", "-q", "-b", "main")
        self.c0 = self._commit("a.txt", "0")
        _git(root, "checkout", "-q", "-b", "feature")
        self.c1 = self._commit("b.txt", "1")
        _git(root, "checkout", "-q", "main")
        self.c2 = self._commit("c.txt", "2")
        _git(root, "merge", "-q", "--no-ff", "-m", "merge", "feature")
        self.merge = _git(root, "rev-parse", "HEAD")
        # The same two commits merged the other way round: main into the
        # branch, so the PR head is the FIRST parent and main the second.
        _git(root, "checkout", "-q", "-b", "reversed", self.c1)
        _git(root, "merge", "-q", "--no-ff", "-m", "reversed", self.c2)
        self.reversed = _git(root, "rev-parse", "HEAD")
        _git(root, "checkout", "-q", "main")

    def _commit(self, name: str, text: str) -> str:
        (self.root / name).write_text(text, encoding="utf-8")
        _git(self.root, "add", name)
        _git(self.root, "commit", "-q", "-m", name)
        return _git(self.root, "rev-parse", "HEAD")


@pytest.fixture
def merged(tmp_path):
    return MergedRepo(tmp_path / "merged")


def test_a_pr_merge_commit_diffs_against_its_first_parent(merged):
    # The PR's own change, exactly as applied to the commit the shards test.
    # base.sha is deliberately stale (c0): the merge commit's parent wins.
    base, why = mp.diff_base(merged.root, "pull_request", merged.merge,
                             base_sha=merged.c0, head_sha=merged.c1)
    assert base == merged.c2
    assert "first parent" in why


def test_a_merge_whose_second_parent_is_not_the_pr_head_falls_back(merged):
    # Parents reversed: trusting parents[0] would make the PR head the base,
    # and the scope would be main's interim changes with the PR's own dropped
    # -- narrower, silently, under a gate that binds (Task 7 review M2).
    base, why = mp.diff_base(merged.root, "pull_request", merged.reversed,
                             base_sha=merged.c2, head_sha=merged.c1)
    assert base == merged.c0
    assert "merge base" in why
    assert "second parent" in why


def test_a_merge_of_some_other_head_falls_back(merged):
    # Two parents, but the second is not the head the event names (a stale
    # head.sha, or a merge commit built from a different push).
    base, why = mp.diff_base(merged.root, "pull_request", merged.merge,
                             base_sha=merged.c2, head_sha=merged.c2)
    assert base == merged.c2      # merge-base(c2, c2)
    assert "merge base" in why


def test_an_abbreviated_head_sha_still_matches_the_second_parent(merged):
    base, why = mp.diff_base(merged.root, "pull_request", merged.merge,
                             base_sha=merged.c0, head_sha=merged.c1[:12])
    assert base == merged.c2
    assert "first parent" in why


def test_a_pr_sha_that_is_no_merge_falls_back_to_the_merge_base(merged):
    # Not two parents (a checkout of the head itself, say): the wider merge
    # base of the event's base and head, and the reason says so.
    base, why = mp.diff_base(merged.root, "pull_request", merged.c1,
                             base_sha=merged.c2, head_sha=merged.c1)
    assert base == merged.c0
    assert "merge base" in why


def test_the_merge_queue_diffs_against_its_base_sha(merged):
    base, why = mp.diff_base(merged.root, "merge_group", merged.merge,
                             base_sha=merged.c2, head_sha=merged.merge)
    assert base == merged.c2
    assert "base_sha" in why


@pytest.mark.parametrize("event", ["push", "schedule", ""])
def test_no_other_event_has_a_diff_base(merged, event):
    with pytest.raises(ValueError):
        mp.diff_base(merged.root, event, merged.merge, base_sha=merged.c2,
                     head_sha=merged.c1)


@pytest.mark.parametrize("event, sha, base_sha, head_sha", [
    ("pull_request", "0" * 40, "c2", "c1"),     # the commit under test is unknown
    ("pull_request", "c1", "", "c1"),           # no merge commit, and no base to widen to
    # A merge commit, but no head to check its second parent against: the
    # first parent is no longer taken on trust, and there is nothing to widen to.
    ("pull_request", "merge", "c2", ""),
    ("pull_request", "merge", "c2", "0" * 40),
    ("merge_group", "merge", "", "c1"),         # the queue sent no base
    ("merge_group", "merge", "0" * 40, "c1"),   # or one this clone lacks
])
def test_an_unusable_sha_is_an_error_never_a_guess(merged, event, sha, base_sha, head_sha):
    sha = getattr(merged, sha, sha)
    base_sha = getattr(merged, base_sha, base_sha)
    head_sha = getattr(merged, head_sha, head_sha)
    with pytest.raises(subprocess.CalledProcessError):
        mp.diff_base(merged.root, event, sha, base_sha=base_sha, head_sha=head_sha)


def test_base_prints_the_sha_alone_and_logs_why(merged, capsys):
    assert mp.main(["base", "--root", str(merged.root), "--event", "pull_request",
                    "--sha", merged.merge, "--base-sha", merged.c0,
                    "--head-sha", merged.c1]) == 0
    out, err = capsys.readouterr()
    assert out == merged.c2 + "\n"        # captured by $(...) in ci.yml
    assert "first parent" in err


def test_base_failure_prints_nothing_on_stdout(merged, capsys):
    assert mp.main(["base", "--root", str(merged.root), "--event", "push",
                    "--sha", merged.merge, "--base-sha", "", "--head-sha", ""]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "no diff base" in err


# --------------------------------------------------------------------------
# ci.yml wiring
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def jobs():
    # Guarded here rather than at module level, so the planner tests above
    # still run where PyYAML is absent; only the workflow tests need it.
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def _run_text(job: dict) -> str:
    return "\n".join(s.get("run", "") for s in job.get("steps", []))


def test_the_gate_always_runs(jobs):
    assert jobs["mutation"]["if"] == "always()"
    assert set(jobs["mutation"]["needs"]) == {"mutation-plan", "mutation-shard",
                                              "mutation-advisory-shard"}


def test_the_gate_fails_when_the_planner_did_not_succeed(jobs):
    # A failed planner leaves its outputs empty, and an empty matrix is the
    # "nothing to run" answer — so the gate must look at the planner's RESULT,
    # not only at its matrix.
    for step in jobs["mutation"]["steps"]:
        env = step.get("env", {})
        if any("needs.mutation-plan.result" in str(v) for v in env.values()):
            var = next(k for k, v in env.items()
                       if "needs.mutation-plan.result" in str(v))
            run = step["run"]
            assert '"$%s" != "success"' % var in run
            after = run.split('"$%s" != "success"' % var, 1)[1]
            assert "exit 1" in after.split("fi", 1)[0]
            assert "if" not in step, "the conclusive check must never be skipped"
            return
    pytest.fail("no step in `mutation` inspects needs.mutation-plan.result")


def test_the_gate_fails_when_a_shard_did_not_succeed(jobs):
    run = _run_text(jobs["mutation"])
    assert "needs.mutation-shard.result" in json.dumps(jobs["mutation"])
    assert "a mutation shard did not succeed" in run


def test_no_shard_restores_a_cache(jobs):
    # Nor any mutation job: the survivor ledger is an artifact a green
    # whole-codebase run writes, never a cache (its design, "What this reverses").
    for name in [n for n in jobs if n.startswith("mutation")]:
        for step in jobs[name]["steps"]:
            assert not step.get("uses", "").startswith("actions/cache"), (name, step)


def test_the_shard_matrix_comes_from_the_plan(jobs):
    shard = jobs["mutation-shard"]
    assert "needs.mutation-plan.outputs.matrix" in shard["strategy"]["matrix"]["include"]
    assert "needs.mutation-plan.outputs.matrix" in shard["if"]
    assert "'[]'" in shard["if"]
    assert shard["needs"] == "mutation-plan" or shard["needs"] == ["mutation-plan"]


def test_each_shard_restores_the_stats_before_running(jobs):
    # The whole saving: without the stats file in mutants/, mutmut re-runs
    # the full `Running stats` phase in every shard.
    run = _run_text(jobs["mutation-shard"])
    copy = run.index("mutmut-stats.json")
    assert copy < run.index("mutmut run"), "stats must be in place before mutmut runs"
    assert "mutation_plan.py patterns" in run


def test_the_planner_uploads_plan_and_stats(jobs):
    uploads = {s["with"]["name"]: s["with"]
               for s in jobs["mutation-plan"]["steps"]
               if s.get("uses", "").startswith("actions/upload-artifact")}
    # Plus the whole-codebase markers (tested in test_ci_idle_nightly.py).
    assert set(uploads) == {"mutation-plan", "mutation-stats",
                            "mutated-tree-${{ steps.tree.outputs.tree }}",
                            "inherited-tree-${{ steps.tree.outputs.tree }}"
                            "-from-${{ steps.scope.outputs.source_run }}"}
    for spec in uploads.values():
        assert spec["if-no-files-found"] == "error"


def test_the_planner_and_shards_share_one_environment(jobs):
    # Stats collected under a different Python or install set can collect a
    # different test set; a shard then sees "new" test ids and re-collects,
    # silently undoing the whole point of the planner.
    def python(job):
        return [s["with"]["python-version"] for s in job["steps"]
                if s.get("uses", "").startswith("actions/setup-python")]

    def installs(job):
        return sorted(line.strip() for line in _run_text(job).splitlines()
                      if "pip -q install" in line)

    plan, shard = jobs["mutation-plan"], jobs["mutation-shard"]
    assert python(plan) == python(shard) != []
    assert installs(plan) == installs(shard) != []
    advisory = jobs["mutation-advisory-shard"]
    assert python(advisory) == python(shard)
    assert installs(advisory) == installs(shard)


ADVISORY_SHARD_IF = (
    "${{ !cancelled() && github.event_name == 'schedule'"
    " && needs.mutation-plan.result == 'success'"
    " && needs.mutation-plan.outputs.advisory_matrix != ''"
    " && needs.mutation-plan.outputs.advisory_matrix != '[]' }}")


def test_the_advisory_legs_are_the_shard_legs_verbatim_and_cannot_redden(jobs):
    # The same steps, so a diff leg tonight mutates exactly as a PR's does and
    # uploads under the same `mutation-diff-shard-<i>` name the gate's
    # download and the comparison read; only the matrix and the leniency differ.
    advisory, shard = jobs["mutation-advisory-shard"], jobs["mutation-shard"]
    assert advisory["steps"] == shard["steps"]
    for key in ("runs-on", "timeout-minutes", "permissions"):
        assert advisory[key] == shard[key], key
    assert advisory["strategy"]["fail-fast"] is shard["strategy"]["fail-fast"] is False
    assert advisory["strategy"]["matrix"] == {
        "include": "${{ fromJSON(needs.mutation-plan.outputs.advisory_matrix) }}"}
    assert advisory["continue-on-error"] is True
    assert "continue-on-error" not in shard
    assert advisory["needs"] == "mutation-plan"
    assert advisory["if"] == ADVISORY_SHARD_IF
    assert jobs["mutation-plan"]["outputs"]["advisory_matrix"] == (
        "${{ steps.plan.outputs.advisory_matrix }}")


def _stats_mutant(jobs) -> str:
    for step in jobs["mutation-plan"]["steps"]:
        name = step.get("env", {}).get("STATS_MUTANT")
        if name:
            return name
    pytest.fail("the planner's stats step has no STATS_MUTANT")


def test_the_stats_mutant_is_one_exact_name(jobs):
    # A glob never matches a key of mutmut's tests_by_mangled_function_name,
    # so its clean run falls back to the whole unit suite: measured, 27.4 min
    # for the planner instead of 15.1.
    name = _stats_mutant(jobs)
    assert not set("*?[") & set(name), name
    assert name.rpartition("__mutmut_")[2].isdigit(), name


def test_the_stats_mutant_names_a_real_function(jobs):
    # mutmut asserts "Filtered for specific mutants, but nothing matches" on a
    # name with no mutant, so renaming this function would red every PR's
    # planner. Pin it here, where the rename shows up as a one-line failure.
    name = _stats_mutant(jobs)
    head = name.rpartition("__mutmut_")[0]
    module, _, mangled = head.rpartition(".")
    assert mangled.startswith("x_"), name
    func = mangled[len("x_"):]
    path = ROOT / (module.replace(".", "/") + ".py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = [n.name for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    assert func in names, "%s names no top-level function in %s" % (name, path)


def test_shard_artifacts_are_named_by_set(jobs):
    shard_uploads = [s["with"]["name"] for s in jobs["mutation-shard"]["steps"]
                     if s.get("uses", "").startswith("actions/upload-artifact")]
    assert shard_uploads == ["mutation-${{ matrix.set }}-shard-${{ matrix.index }}"]
    downloads = [s["with"].get("pattern") for s in jobs["mutation"]["steps"]
                 if s.get("uses", "").startswith("actions/download-artifact")]
    assert "mutation-full-shard-*" in downloads
    assert "--prefix mutation-full-shard-" in _run_text(jobs["mutation"])
    assert "mutation-diff-shard-*" in downloads


# --------------------------------------------------------------------------
# ci.yml wiring: shadow mode (full binds, diff runs alongside and is compared)
# --------------------------------------------------------------------------
#
# The static checks pin where things are; the bash-driven ones below run the
# steps' own shell, with stubs for python and git, because what matters is the
# exit code each combination of upstream results produces, and a regex over a
# `case` statement cannot tell `exit 1` in the wrong arm from the right one.

needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash") or not shutil.which("jq"),
    reason="runs a workflow step's bash, which needs bash and jq (ubuntu runners have both)")

MUTATION_JOBS = ("mutation-plan", "mutation-shard", "mutation-advisory-shard", "mutation")


def _step(job: dict, *, name: str | None = None, step_id: str | None = None,
          runs: str | None = None) -> dict:
    found = [s for s in job["steps"]
             if (name is None or s.get("name") == name)
             and (step_id is None or s.get("id") == step_id)
             and (runs is None or runs in s.get("run", ""))]
    assert len(found) == 1, "expected one step (name=%r id=%r runs=%r), found %d" % (
        name, step_id, runs, len(found))
    return found[0]


def _uploads(job: dict) -> dict:
    return {s["with"]["name"]: s for s in job["steps"]
            if s.get("uses", "").startswith("actions/upload-artifact")}


def _downloads(job: dict) -> dict:
    return {s["with"].get("pattern") or s["with"].get("name"): s for s in job["steps"]
            if s.get("uses", "").startswith("actions/download-artifact")}


def _stub(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _bash(step: dict, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    # `bash -e {0}` is what an ubuntu runner runs a `run:` with when the job
    # sets no `shell:` -- note: no pipefail, which is why the shadow step must
    # capture exit codes itself rather than pipe through tee.
    script = cwd / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    full = {"PATH": os.environ["PATH"], "HOME": str(cwd)}
    full.update(env)
    return subprocess.run(["bash", "-e", str(script)], cwd=cwd, env=full,
                          capture_output=True, text=True)


def _outputs(path: Path) -> dict:
    return dict(line.split("=", 1) for line in
                path.read_text(encoding="utf-8").splitlines() if "=" in line)


def _shard_step_tree(tmp_path: Path, plan: dict) -> tuple[Path, Path, dict]:
    """A workspace for the shard step: the real planner as ``python3``, and
    a ``mutmut`` that records its argv NUL-separated instead of mutating."""
    (tmp_path / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    bindir = tmp_path / "bin"
    _stub(bindir / "python3", 'exec "%s" "$@"\n' % sys.executable)
    argv = tmp_path / "mutmut-argv"
    _stub(tmp_path / ".venv" / "bin" / "mutmut", "printf '%%s\\0' \"$@\" > '%s'\n" % argv)
    runner_temp = tmp_path / "runner-temp"
    (runner_temp / "mutation-stats").mkdir(parents=True)
    (runner_temp / "mutation-stats" / "mutmut-stats.json").write_text("{}", encoding="utf-8")
    (runner_temp / "mutation-plan").mkdir()
    (runner_temp / "mutation-plan" / "mutation-plan.json").write_text(
        json.dumps(plan), encoding="utf-8")
    env = {"RUNNER_TEMP": str(runner_temp), "SET": "diff",
           "PATH": "%s:%s" % (bindir, os.environ["PATH"])}
    return argv, runner_temp, env


@needs_bash
def test_the_shard_step_passes_each_planned_name_as_one_argument(jobs, tmp_path):
    # A diff shard's names carry a module part from a file name the PR chose:
    # a space must not split one, a `*` must not glob against the checkout,
    # and a newline must not end one.
    names = ["boost_cli.core.m.x_a__mutmut_1",
             "boost_cli.core.a b.x_f__mutmut_2",
             "boost_cli.core.m*.x_g__mutmut_1",
             "boost_cli.core.n\nl.x_h__mutmut_1"]
    (tmp_path / "boost_cli.core.mX.x_g__mutmut_1").write_text("", encoding="utf-8")
    step = _step(jobs["mutation-shard"], runs="mutation_plan.py patterns")
    argv, _, env = _shard_step_tree(
        tmp_path, {"gate_set": "diff", "reasons": ["test"],
                   "sets": {"diff": {"shards": [names]}}})
    proc = _bash(step, tmp_path, env | {"SHARD": "0"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert argv.read_bytes().split(b"\0")[:-1] == (
        [b"run", b"--"] + [n.encode("utf-8") for n in names])
    assert (tmp_path / "mutants" / "mutmut-stats.json").exists()


@needs_bash
@pytest.mark.parametrize("shard", ["1", "7"])
def test_the_shard_step_never_runs_mutmut_with_no_names(jobs, tmp_path, shard):
    # `mutmut run` with no names runs every mutant: an empty or unknown shard
    # must fail the step before mutmut starts.
    step = _step(jobs["mutation-shard"], runs="mutation_plan.py patterns")
    argv, _, env = _shard_step_tree(
        tmp_path, {"gate_set": "diff", "reasons": ["test"],
                   "sets": {"diff": {"shards": [["a.x_f__mutmut_1"], []]}}})
    proc = _bash(step, tmp_path, env | {"SHARD": shard})
    assert proc.returncode != 0
    assert not argv.exists(), "mutmut ran with no names"


def test_no_mutation_job_expands_an_expression_inside_run(jobs):
    # zizmor's template-injection class, wholesale: every `${{ }}` a `run:`
    # needs goes through `env:` -- matrix values and job outputs included.
    for name in MUTATION_JOBS:
        for step in jobs[name]["steps"]:
            assert "${{" not in step.get("run", ""), (name, step.get("name"))


def test_the_planner_checkout_has_every_object(jobs):
    # The diff planner reads base and head blobs with `git show`; a shallow
    # or blob-filtered clone makes that fail (or, worse, a lazy fetch fail).
    (checkout,) = [s for s in jobs["mutation-plan"]["steps"]
                   if s.get("uses", "").startswith("actions/checkout")]
    assert checkout["with"]["fetch-depth"] == 0
    assert "filter" not in checkout["with"]


def test_the_planner_asks_mutation_plan_base_for_the_diff_base(jobs):
    # The choice (merge commit's first parent, else the merge base; the
    # queue's base_sha) lives in `mutation_plan.py base`, unit-tested above;
    # the step only hands it the event's facts.
    step = _step(jobs["mutation-plan"], step_id="plan")
    env = step["env"]
    assert env["EVENT"] == "${{ github.event_name }}"
    assert env["BASE_SHA"] == ("${{ github.event.pull_request.base.sha"
                               " || github.event.merge_group.base_sha }}")
    assert env["HEAD_SHA"] == ("${{ github.event.pull_request.head.sha"
                               " || github.event.merge_group.head_sha }}")
    assert ('python3 scripts/mutation_plan.py base --event "$EVENT" --sha "$GITHUB_SHA"'
            ' --base-sha "$BASE_SHA" --head-sha "$HEAD_SHA"') in " ".join(
        w for w in step["run"].split() if w != "\\")   # line continuations
    assert "git merge-base" not in step["run"]


def test_the_planner_exports_whether_the_plan_is_shadow(jobs):
    assert jobs["mutation-plan"]["outputs"]["shadow"] == "${{ steps.plan.outputs.shadow }}"


#: The nightly planner's command, as the stub logs it. Not " nightly ": every
#: full fallback's reason says "no nightly shadow".
_NIGHTLY = "scripts/mutation_plan.py nightly "


@needs_bash
class TestPlannerByEvent:
    """Run the `write the plan` step's bash with python and git stubbed."""

    @pytest.fixture
    def planner(self, jobs, tmp_path):
        step = _step(jobs["mutation-plan"], step_id="plan")
        bin_dir = tmp_path / "bin"
        calls = tmp_path / "calls.log"
        # One stub for both interpreters: it logs which one ran ($0) and writes
        # a plan of the shape the real subcommand would, so the step's own jq
        # and matrix lines run against something real.
        stub = r'''
echo "$0 $*" >> "$CALLS"
out=""; prev=""
for a in "$@"; do [ "$prev" = "--out" ] && out="$a"; prev="$a"; done
case " $* " in
  *"mutation_ledger.py "*) [ -n "$LEDGER_FAIL" ] && exit 1; exit 0 ;;
  *" --advisory "*) echo "${ADVISORY_OUT:-[]}"; exit 0 ;;
  *" matrix "*) echo '[{"set":"full","index":0}]'; exit 0 ;;
  *"mutation_plan.py base "*) [ -n "$BASE_FAIL" ] && exit 1; echo forkpoint0; exit 0 ;;
  *"mutation_plan.py nightly "*)
    [ -n "$NIGHTLY_FAIL" ] && exit 1
    plan='{"gate_set":"full","reasons":["w","nightly shadow against bbbbbbbbbbbb"],"advisory":["diff"],"sets":{"diff":{"shards":[["d"]]},"full":{"shards":[["a"]]}}}'
    [ -n "$NIGHTLY_OVERRIDE" ] && plan="$NIGHTLY_OVERRIDE"
    [ -n "$out" ] && echo "$plan" > "$out"
    exit 0 ;;
  *" --shadow "*) plan='{"gate_set":"full","reasons":[],"sets":{"diff":{"shards":[]},"full":{"shards":[["a"]]}}}' ;;
  *"mutation_plan.py diff "*) plan='{"gate_set":"diff","reasons":["diff scope: 3 mutants"],"sets":{"diff":{"shards":[["d"]],"mutants":3}}}' ;;
  *" none "*) plan='{"gate_set":null,"reasons":["n"],"sets":{}}' ;;
  *) plan='{"gate_set":"full","reasons":[],"sets":{"full":{"shards":[["a"]]}}}' ;;
esac
[ -n "$PLAN_OVERRIDE" ] && plan="$PLAN_OVERRIDE"
[ -n "$out" ] && echo "$plan" > "$out"
exit 0
'''
        _stub(bin_dir / "python3", stub)
        _stub(tmp_path / ".venv" / "bin" / "python", stub)
        _stub(bin_dir / "git", r'''
echo "git $*" >> "$CALLS"
if [ "$1" = merge-base ]; then
  [ -n "$MB_FAIL" ] && exit 128
  echo forkpoint0; exit 0
fi
exit 0
''')

        def run(event: str, relevant: str = "true", **extra: str):
            out = tmp_path / "github_output"
            out.write_text("", encoding="utf-8")
            env = {"PATH": "%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]),
                   "CALLS": str(calls), "GITHUB_OUTPUT": str(out),
                   "GITHUB_SHA": "mergecommit0", "GITHUB_RUN_ATTEMPT": "1",
                   "EVENT": event, "RELEVANT": relevant,
                   "BASE_SHA": "basetip0" if event != "push" else "",
                   "HEAD_SHA": "prhead0" if event != "push" else "",
                   "PR_BASE_REF": "main" if event == "pull_request" else ""}
            env.update(extra)
            proc = _bash(step, tmp_path, env)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            log = calls.read_text(encoding="utf-8").splitlines()
            calls.unlink()
            plans = [line for line in log if "--out mutation-plan.json" in line]
            # One plan, or a nightly's attempt and then the full fallback.
            assert len(plans) == 1 or (len(plans) == 2 and _NIGHTLY in plans[0]), log
            # The helper owns every git question; the step asks none itself.
            assert not any(line.startswith("git ") for line in log), log
            return plans[-1], log, _outputs(out)
        return run

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_prs_and_the_queue_plan_a_binding_diff(self, planner, event):
        plan, log, outputs = planner(event)
        assert plan.startswith(".venv/bin/python scripts/mutation_plan.py diff "), plan
        # The diff gate binds (plan Task 8): no shadow full set on a PR.
        assert " --shadow " not in plan + " ", plan
        assert " --shards 18 " in plan
        # Only a pull request may plan none for a change that mutates
        # nothing (D12); the queue plans full for an empty scope.
        assert (" --exempt-unmutated " in plan + " ") == (event == "pull_request"), plan
        # The base comes from `mutation_plan.py base`, given the event's facts ...
        assert any("mutation_plan.py base --event %s --sha mergecommit0 --base-sha basetip0 "
                   "--head-sha prhead0" % event in line for line in log), log
        assert " --base forkpoint0 " in plan
        # ... but the far end is the commit every shard checks out and the
        # stats were taken at. The PR head would count mutants of a tree no
        # shard mutates, and the gate refuses a shortfall as INCOMPLETE.
        assert " --head mergecommit0 " in plan
        assert " --stats mutants/mutmut-stats.json " in plan
        assert outputs["shadow"] == "false"
        assert outputs["gate_set"] == "diff"

    @pytest.mark.parametrize("base_ref", ["feature", ""])
    def test_a_pr_into_another_branch_never_plans_none(self, planner, base_ref):
        # A stacked PR's diff is against its lower branch, so a tests-only
        # upper PR would plan none over core changes main has never scored.
        # Retargeted to main, its green run then proves the push (a base
        # change starts no new run) and the release ships unscored code.
        plan, _, _ = planner("pull_request", PR_BASE_REF=base_ref)
        assert plan.startswith(".venv/bin/python scripts/mutation_plan.py diff "), plan
        assert " --exempt-unmutated " not in plan + " ", plan

    def test_an_exempt_pr_writes_the_outputs_of_a_pr_that_plans_nothing(self, planner):
        # The exempt plan is the first `none` the diff planner hands a
        # relevant run. Every downstream job reads these outputs, so they
        # must be the ones a docs-only PR already writes.
        exempt = mp.none_plan("diff scope: no boost_cli/core function changed")
        exempt["reasons"].append(mp.EXEMPT_REASON)
        _, _, nothing = planner("pull_request", relevant="false")
        plan, _, got = planner("pull_request", PLAN_OVERRIDE=json.dumps(exempt))
        assert " --exempt-unmutated " in plan + " ", plan
        for key in ("gate_set", "shadow", "ledgered"):
            assert got[key] == nothing[key], key
        assert (got["gate_set"], got["shadow"]) == ("", "false")
        assert got["reason"] == "diff scope: no boost_cli/core function changed; " + mp.EXEMPT_REASON

    @pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
    def test_everything_else_plans_full(self, planner, event):
        plan, log, outputs = planner(event)
        assert "python3 scripts/mutation_plan.py full --shards 18 " in plan
        assert not any("mutation_plan.py base " in line for line in log)
        assert outputs["shadow"] == "false"
        assert outputs["gate_set"] == "full"

    # -- the survivor ledger (docs/superpowers/specs/2026-11-24-mutation-survivor-ledger.md)

    @pytest.mark.parametrize("event", ["pull_request", "push", "schedule",
                                       "workflow_dispatch", "merge_group"])
    def test_with_mutation_ledger_unset_the_planner_is_unchanged(self, planner, event):
        _, log, outputs = planner(event)
        assert not any("mutation_ledger.py" in line for line in log), log
        assert outputs["ledgered"] == "false"

    @pytest.mark.parametrize("event, applies", [("pull_request", True), ("push", True),
                                                ("schedule", False),
                                                ("workflow_dispatch", False),
                                                ("merge_group", False)])
    def test_with_it_set_every_plan_is_stamped_and_only_prs_and_pushes_applied(
            self, planner, event, applies):
        _, log, _ = planner(event, MUTATION_LEDGER="write,pull_request,push",
                            LEDGER_RUN="4242")
        ledger = [line for line in log if "mutation_ledger.py" in line]
        assert ledger[0].startswith(".venv/bin/python scripts/mutation_ledger.py stamp "
                                    "--plan mutation-plan.json"), ledger
        if applies:
            (apply,) = ledger[1:]
            assert apply.startswith(".venv/bin/python scripts/mutation_ledger.py apply "
                                    "--plan mutation-plan.json")
            assert "--run-id 4242 --meta mutants" in apply
        else:
            assert ledger[1:] == [], ledger

    def test_nothing_ledgers_a_plan_with_no_work(self, planner):
        _, log, _ = planner("pull_request", relevant="false",
                            MUTATION_LEDGER="pull_request")
        assert not any("mutation_ledger.py" in line for line in log), log

    def test_a_failing_ledger_command_never_fails_the_planner(self, planner):
        # `planner` asserts the step exits 0: the plan as written stands.
        _, _, outputs = planner("push", MUTATION_LEDGER="push", LEDGER_FAIL="1")
        assert outputs["gate_set"] == "full"

    def test_only_a_push_says_its_full_plan_is_ledger_eligible(self, planner):
        plan, _, _ = planner("push")
        assert plan.endswith("--out mutation-plan.json --ledger-eligible")
        plan, _, _ = planner("workflow_dispatch")
        assert "--ledger-eligible" not in plan
        plan, _, _ = planner("pull_request", BASE_FAIL="1")
        assert "--ledger-eligible" not in plan

    def test_the_ledgered_output_is_read_from_the_plan(self, planner):
        _, _, outputs = planner("push", PLAN_OVERRIDE=json.dumps(
            {"gate_set": "full", "reasons": [],
             "sets": {"full": {"shards": [["a"]], "carried": ["m.x__mutmut_1"]}}}))
        assert outputs["ledgered"] == "true"

    def test_no_diff_base_falls_back_to_full(self, planner):
        # A missing or unfetched base must widen the gate, never empty it.
        plan, _, outputs = planner("pull_request", BASE_FAIL="1")
        assert "scripts/mutation_plan.py full --shards 18 " in plan
        assert outputs["shadow"] == "false"

    @pytest.mark.parametrize("event", ["pull_request", "push"])
    def test_an_irrelevant_change_plans_nothing(self, planner, event):
        plan, log, outputs = planner(event, relevant="false")
        assert "scripts/mutation_plan.py none " in plan
        assert not any("mutation_plan.py base " in line for line in log)
        assert outputs["gate_set"] == ""
        assert outputs["shadow"] == "false"

    def test_a_proven_push_plans_nothing_and_names_the_run(self, planner):
        # `proven` said this tree is the one a green PR run tested: no shards,
        # and a reason that says which run, not "nothing changed".
        plan, _, outputs = planner("push", relevant="false", PROVEN="true",
                                   PR_RUN_ID="4242")
        assert "scripts/mutation_plan.py none --reason proven by PR run 4242 " in plan
        assert outputs["gate_set"] == ""
        assert outputs["shadow"] == "false"

    def test_an_unproven_irrelevant_push_keeps_its_old_reason(self, planner):
        plan, _, _ = planner("push", relevant="false")
        # The tail only: the stub logs its own path, which holds the test name.
        reason = plan.split(" none ", 1)[1]
        assert "proven" not in reason
        assert reason.startswith("--reason no change under boost_cli/")

    @pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
    def test_a_whole_codebase_run_plans_full_and_says_so(self, planner, event):
        plan, _, outputs = planner(event)
        assert "python3 scripts/mutation_plan.py full --shards 18 " in plan
        assert "whole-codebase run (%s)" % event in plan
        assert outputs["gate_set"] == "full"

    def test_an_idle_nightly_plans_nothing_and_names_what_it_inherits(self, planner):
        why = ("idle nightly: main is still aaaaaaaaaaaa, tree eeeeeeeeeeee; inherits "
               "run 41682296301 (schedule), created 2026-11-03T17:14:31Z")
        plan, log, outputs = planner("schedule", relevant="false", IDLE="true",
                                     IDLE_REASON=why)
        assert plan.split(" none ", 1)[1].startswith("--reason %s --out" % why)
        assert outputs["gate_set"] == ""
        assert not any(".venv/bin/python" in line for line in log)

    def test_an_idle_nightly_without_a_reason_still_says_it_is_one(self, planner):
        plan, _, _ = planner("schedule", relevant="false", IDLE="true")
        assert plan.split(" none ", 1)[1].startswith("--reason idle nightly: ")

    @pytest.mark.parametrize("extra, said", [
        ({"IDLE_REASON": "not idle: run 7 (schedule) concluded failure"},
         "whole-codebase run (schedule) — not idle: run 7 (schedule) concluded failure"),
        ({}, "whole-codebase run (schedule) — idle-nightly gave no answer"),
        ({"IDLE": "mismatch", "IDLE_REASON": "idle nightly: inherits run 7"},
         "whole-codebase run (schedule) — idle-nightly vouched for another run or tree"),
        # A re-run's reused yes: never the yes itself as the reason for full.
        ({"IDLE": "rerun", "IDLE_REASON": "idle nightly: inherits run 7"},
         "whole-codebase run (schedule) — a re-run: idle-nightly's yes is an earlier "
         "attempt's, and only a first attempt may inherit --out"),
    ], ids=["not-idle", "no-answer", "mismatch", "rerun"])
    def test_a_nightly_that_is_not_idle_plans_full_and_says_why(self, planner, extra, said):
        plan, _, outputs = planner("schedule", **extra)
        assert "python3 scripts/mutation_plan.py full --shards 18 --reason %s" % said in plan
        assert outputs["gate_set"] == "full"

    def test_a_dispatch_ignores_a_stray_idle_verdict(self, planner):
        plan, _, outputs = planner("workflow_dispatch", IDLE="true",
                                   IDLE_REASON="idle nightly: inherits run 7")
        assert "--reason whole-codebase run (workflow_dispatch) --out" in plan
        assert outputs["gate_set"] == "full"

    def test_an_irrelevant_push_ignores_a_stray_idle_verdict(self, planner):
        plan, _, _ = planner("push", relevant="false", IDLE="true",
                             IDLE_REASON="idle nightly: inherits run 7")
        assert plan.split(" none ", 1)[1].startswith("--reason no change under boost_cli/")

    def test_the_plan_reason_is_one_line_for_the_gate_summary(self, planner):
        _, _, outputs = planner("push", relevant="false")
        assert outputs["reason"] == "n"

    def test_a_reason_with_a_newline_cannot_start_another_output(self, planner, tmp_path):
        # A raw newline in `reason=` would end that output and let the rest of
        # the line set any other one, e.g. gate_set.
        plan = {"gate_set": None, "sets": {},
                "reasons": ["a\ngate_set=full", "b\r", "x" * 600]}
        _, _, outputs = planner("push", relevant="false",
                                PLAN_OVERRIDE=json.dumps(plan))
        assert outputs["gate_set"] == ""
        assert outputs["reason"].startswith("a gate_set=full; b ; xxx")
        assert len(outputs["reason"]) == 500
        out = (tmp_path / "github_output").read_text(encoding="utf-8")
        assert sum(line.startswith("gate_set=") for line in out.splitlines()) == 1

    # -- the full nightly's diff shadow (C4) --------------------------------

    BASE: ClassVar[str] = "b" * 40
    WHY: ClassVar[str] = "whole-codebase run (schedule) — idle-nightly gave no answer"
    ADVISORY: ClassVar[str] = '[{"set":"diff","index":0}]'

    def _shadow(self, **extra):
        return {"SHADOW_BASE": self.BASE, "SHADOW_BASE_RUN": "41682296301",
                "SHADOW_REASON": "diff shadow against run 41682296301 (schedule)"} | extra

    def test_a_full_nightly_with_a_base_plans_its_shadow(self, planner):
        plan, log, outputs = planner("schedule", **self._shadow(ADVISORY_OUT=self.ADVISORY))
        assert plan.startswith(".venv/bin/python scripts/mutation_plan.py nightly "), plan
        assert (" nightly --shards 18 --base %s --base-run 41682296301 --head mergecommit0 "
                "--stats mutants/mutmut-stats.json --reason %s --out mutation-plan.json"
                % (self.BASE, self.WHY)) in plan
        assert any(line.endswith("matrix --plan mutation-plan.json --advisory") for line in log)
        assert outputs["advisory_matrix"] == self.ADVISORY
        assert outputs["matrix"] == '[{"set":"full","index":0}]'
        assert (outputs["gate_set"], outputs["shadow"]) == ("full", "true")
        assert outputs["reason"] == "w; nightly shadow against bbbbbbbbbbbb"

    def test_a_rerun_plans_full_without_a_shadow(self, planner):
        plan, log, outputs = planner("schedule", GITHUB_RUN_ATTEMPT="2", **self._shadow())
        assert ("scripts/mutation_plan.py full --shards 18 --reason %s; no nightly shadow: a "
                "re-run plans full only --out" % self.WHY) in plan
        assert not any(_NIGHTLY in line for line in log)
        assert (outputs["shadow"], outputs["advisory_matrix"]) == ("false", "[]")

    @pytest.mark.parametrize("base", ["", "main", "B" * 40, "b" * 39, "b" * 41, "b" * 63,
                                      "b" * 40 + " x", "-x"])
    def test_no_usable_base_plans_full_and_says_why(self, planner, base):
        plan, log, outputs = planner("schedule", **self._shadow(
            SHADOW_BASE=base, SHADOW_REASON="no green real whole-codebase run since x"))
        assert ("--reason %s; no nightly shadow: no green real whole-codebase run since x "
                "--out" % self.WHY) in plan
        assert not any(_NIGHTLY in line for line in log)
        assert outputs["gate_set"] == "full"

    def test_no_base_and_no_reason_still_says_so(self, planner):
        plan, _, _ = planner("schedule", SHADOW_BASE="")
        assert "no nightly shadow: nightly-shadow-base named no base --out" in plan

    def test_a_sha256_base_is_planned(self, planner):
        plan, _, _ = planner("schedule", **self._shadow(SHADOW_BASE="c" * 64))
        assert " nightly --shards 18 --base %s " % ("c" * 64) in plan

    def test_a_nightly_planner_that_fails_falls_back_to_full(self, planner):
        plan, log, outputs = planner("schedule", NIGHTLY_FAIL="1", **self._shadow())
        assert any(" nightly --shards 18 " in line for line in log)
        assert ("scripts/mutation_plan.py full --shards 18 --reason %s; no nightly shadow: "
                "the nightly planner did not write a full-gated plan --out" % self.WHY) in plan
        assert outputs["gate_set"] == "full"

    @pytest.mark.parametrize("written", [
        '{"gate_set":"diff","reasons":[],"advisory":["full"],"sets":{"diff":{"shards":[["d"]]},"full":{"shards":[["a"]]}}}',
        '{"gate_set":"full","reasons":[],"advisory":["diff"],"sets":{"diff":{"shards":[["d"]]},"full":{"shards":[]}}}',
        '{"gate_set":"full","reasons":[],"advisory":["full"],"sets":{"diff":{"shards":[["d"]]},"full":{"shards":[["a"]]}}}',
        '{"gate_set":"full","reasons":[],"advisory":["diff","x"],"sets":{"diff":{"shards":[["d"]]},"full":{"shards":[["a"]]}}}',
        '{"gate_set":null,"reasons":[],"sets":{}}',
        "not json",
    ], ids=["gated-on-diff", "no-full-shards", "full-advisory", "unknown-advisory", "none",
            "not-json"])
    def test_a_plan_the_belt_does_not_recognise_falls_back_to_full(self, planner, written):
        plan, _, outputs = planner("schedule", NIGHTLY_OVERRIDE=written, **self._shadow())
        assert "no nightly shadow: the nightly planner did not write a full-gated plan" in plan
        assert outputs["gate_set"] == "full"

    def test_a_full_alone_answer_from_the_nightly_planner_is_kept(self, planner):
        # nightly_plan's own fallbacks (not an ancestor, an empty scope, ...)
        # are full plans with no advisory key, and say why themselves.
        alone = ('{"gate_set":"full","reasons":["w","no nightly shadow: x"],'
                 '"sets":{"full":{"shards":[["a"]]}}}')
        plan, _, outputs = planner("schedule", NIGHTLY_OVERRIDE=alone, **self._shadow())
        assert " nightly --shards 18 " in plan
        assert outputs["reason"] == "w; no nightly shadow: x"
        assert outputs["shadow"] == "false"

    def test_a_dispatch_never_shadows(self, planner):
        plan, log, outputs = planner("workflow_dispatch", **self._shadow())
        assert "--reason whole-codebase run (workflow_dispatch) --out" in plan
        assert not any(_NIGHTLY in line for line in log)
        assert (outputs["shadow"], outputs["gate_set"]) == ("false", "full")

    def test_an_idle_night_never_shadows(self, planner):
        plan, log, outputs = planner("schedule", relevant="false", IDLE="true", **self._shadow())
        assert " none " in plan
        assert not any(_NIGHTLY in line for line in log)
        assert outputs["gate_set"] == ""

    @pytest.mark.parametrize("idle", ["mismatch", "rerun"])
    def test_an_idle_refusal_never_shadows(self, planner, idle):
        plan, log, _ = planner("schedule", IDLE=idle, **self._shadow())
        assert "scripts/mutation_plan.py full --shards 18 " in plan
        assert not any(_NIGHTLY in line for line in log)


@needs_bash
class TestScopeByEvent:
    """Run the `can the mutation score have changed?` step's bash, stubbed."""

    @pytest.fixture
    def scope(self, jobs, tmp_path):
        step = _step(jobs["mutation-plan"], step_id="scope")
        bin_dir = tmp_path / "bin"
        calls = tmp_path / "calls.log"
        _stub(bin_dir / "git", 'echo "git $*" >> "$CALLS"\nexit 0\n')
        _stub(bin_dir / "python3", 'echo "python3 $*" >> "$CALLS"\necho true\n')

        def run(event: str, **extra: str):
            out = tmp_path / "github_output"
            out.write_text("", encoding="utf-8")
            calls.write_text("", encoding="utf-8")
            # GITHUB_RUN_ATTEMPT is a runner default, not in the step's env:
            # every run has one, and a first attempt is the ordinary case.
            env = {"PATH": "%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]),
                   "CALLS": str(calls), "GITHUB_OUTPUT": str(out), "EVENT": event,
                   "BASE": "base0" if event != "schedule" else "", "HEAD": "head0",
                   "GITHUB_RUN_ATTEMPT": "1"}
            env.update(extra)
            proc = _bash(step, tmp_path, env)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            return _outputs(out), calls.read_text(encoding="utf-8").splitlines()
        return run

    def test_the_step_reads_proven_through_env(self, jobs):
        env = _step(jobs["mutation-plan"], step_id="scope")["env"]
        assert env["EVENT"] == "${{ github.event_name }}"
        assert env["SKIP"] == "${{ needs.proven.outputs.skip }}"
        assert env["MUTATION_PROVEN"] == "${{ needs.proven.outputs.mutation_proven }}"
        assert env["PR_RUN_ID"] == "${{ needs.proven.outputs.pr_run_id }}"
        assert env["BASE_GREEN"] == "${{ needs.proven.outputs.base_mutation_green }}"

    def test_a_proven_push_collects_nothing(self, scope):
        # relevant=false is what skips the stats run, the planner tests and
        # the stats upload: the 15 minutes this push does not need.
        outputs, calls = scope("push", SKIP="true", PR_RUN_ID="4242", BASE_GREEN="true")
        assert outputs == {"relevant": "false", "proven": "true"}
        assert calls == []

    @pytest.mark.parametrize("base_green", ["false", ""])
    def test_a_proven_push_on_a_base_not_green_is_not_proven(self, scope, base_green):
        # The PR run diffed against the same base, so on a red base its green
        # is the base's red, inherited (#1285 -> #1287).
        outputs, _ = scope("push", SKIP="true", PR_RUN_ID="4242", BASE_GREEN=base_green)
        assert outputs.get("relevant") == "true"
        assert "proven" not in outputs

    @pytest.mark.parametrize("skip", ["false", ""])
    def test_an_unproven_push_asks_the_diff(self, scope, skip):
        outputs, calls = scope("push", SKIP=skip)
        assert outputs == {"relevant": "true"}
        assert any("mutation_shards.py scope" in c for c in calls), calls

    def test_a_push_proven_for_mutation_alone_collects_nothing(self, scope):
        # A re-run PR run whose mutation jobs all ran in attempt 1 (approved
        # 2026-11-24): the same `none` plan as a skip, on the same base rule.
        outputs, calls = scope("push", SKIP="false", MUTATION_PROVEN="true",
                               PR_RUN_ID="4242", BASE_GREEN="true")
        assert outputs == {"relevant": "false", "proven": "true"}
        assert calls == []

    @pytest.mark.parametrize("base_green", ["false", ""])
    def test_a_push_proven_for_mutation_alone_on_a_base_not_green_is_not(self, scope,
                                                                         base_green):
        outputs, _ = scope("push", SKIP="false", MUTATION_PROVEN="true",
                           PR_RUN_ID="4242", BASE_GREEN=base_green)
        assert outputs.get("relevant") == "true"
        assert "proven" not in outputs

    @pytest.mark.parametrize("value", ["false", "", "TRUE", "true ", "1", "yes"])
    def test_only_an_exact_true_proves_mutation(self, scope, value):
        outputs, calls = scope("push", SKIP="false", MUTATION_PROVEN=value,
                               PR_RUN_ID="4242", BASE_GREEN="true")
        assert "proven" not in outputs
        assert any("mutation_shards.py scope" in c for c in calls), calls

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_mutation_proven_means_nothing_off_a_push(self, scope, event):
        outputs, _ = scope(event, MUTATION_PROVEN="true", PR_RUN_ID="1", BASE_GREEN="true")
        assert "proven" not in outputs
        assert outputs["relevant"] == "true"

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_skip_means_nothing_off_a_push(self, scope, event):
        # `proven` never runs there, so a stray value must not be trusted.
        outputs, _ = scope(event, SKIP="true", PR_RUN_ID="1")
        assert "proven" not in outputs
        assert outputs["relevant"] == "true"

    IDLE_OK: ClassVar[dict[str, str]] = {
        "IDLE": "true", "IDLE_RUN": "41682296301", "IDLE_TREE": "e" * 40, "TREE": "e" * 40}

    def test_an_idle_nightly_collects_nothing_and_passes_its_source_on(self, scope):
        outputs, calls = scope("schedule", **self.IDLE_OK)
        assert outputs == {"relevant": "false", "idle": "true",
                           "source_run": "41682296301"}
        assert calls == []

    @pytest.mark.parametrize("idle", ["false", "", "TRUE", "true ", "1", "yes"])
    def test_only_an_exact_true_makes_a_nightly_idle(self, scope, idle):
        outputs, _ = scope("schedule", **{**self.IDLE_OK, "IDLE": idle})
        assert outputs == {"relevant": "true"}

    @pytest.mark.parametrize("bad", [
        {"IDLE_TREE": "f" * 40}, {"TREE": ""}, {"IDLE_TREE": ""},
        {"IDLE_RUN": ""}, {"IDLE_RUN": "0"}, {"IDLE_RUN": "12a"},
        {"IDLE_RUN": "1" * 21}, {"IDLE_RUN": "7 8"}, {"IDLE_RUN": "-7"},
    ], ids=lambda d: "%s=%r" % next(iter(d.items())))
    def test_an_idle_verdict_for_another_run_or_tree_is_the_full_gate(self, scope, bad):
        outputs, _ = scope("schedule", **{**self.IDLE_OK, **bad})
        assert outputs == {"relevant": "true", "idle": "mismatch"}

    @pytest.mark.parametrize("attempt", ["2", "3", "", "01"])
    def test_a_yes_reused_by_a_re_run_is_the_full_gate(self, scope, attempt):
        # "Re-run failed jobs" (and "re-run this job") re-runs mutation-plan
        # but not idle-nightly, whose outputs from the attempt before are
        # reused -- so attempt 2 would read attempt 1's yes, and plan none on
        # it, with no request ever made for attempt 2. Only a first attempt
        # may inherit, here as in ci_proven_tree.idle; anything that is not
        # exactly "1" is the full gate.
        outputs, calls = scope("schedule", **{**self.IDLE_OK, "GITHUB_RUN_ATTEMPT": attempt})
        assert outputs == {"relevant": "true", "idle": "rerun"}
        assert calls == []

    def test_a_dispatch_is_never_idle(self, scope):
        # `idle-nightly` never runs on one, so a value seen here is not its.
        outputs, _ = scope("workflow_dispatch", **self.IDLE_OK)
        assert outputs == {"relevant": "true"}

    @pytest.mark.parametrize("event", ["push", "pull_request", "merge_group"])
    def test_an_idle_verdict_means_nothing_off_a_nightly(self, scope, event):
        outputs, calls = scope(event, **self.IDLE_OK)
        assert "idle" not in outputs
        assert outputs["relevant"] == "true"
        assert any("mutation_shards.py scope" in c for c in calls), calls

    @pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
    def test_a_whole_codebase_run_is_always_relevant(self, scope, event):
        # Decided by the event, not by `github.event.before` happening to be
        # empty: even with a base to diff against, the nightly runs it all.
        outputs, calls = scope(event, BASE="base0")
        assert outputs == {"relevant": "true"}
        assert calls == []


FULL2 = '[{"set":"full","index":0},{"set":"full","index":1}]'
DIFF2 = '[{"set":"diff","index":0},{"set":"diff","index":1}]'
#: The guards of the `mutation` job's steps: any plan with work, each gate set.
ANY_GATE = "needs.mutation-plan.outputs.gate_set != ''"
FULL_GATE = "needs.mutation-plan.outputs.gate_set == 'full'"
DIFF_GATE = "needs.mutation-plan.outputs.gate_set == 'diff'"
SHADOW = "needs.mutation-plan.outputs.shadow == 'true'"
#: The diff legs' results: the binding diff gate's, or a nightly shadow's.
DIFF_RESULTS = SHADOW + " || " + DIFF_GATE
#: What the binding diff gate runs, verbatim.
DIFF_GATE_RUN = ('.venv/bin/python scripts/mutation_diff.py gate --plan '
                 '"$RUNNER_TEMP/mutation-plan/mutation-plan.json" --source shard-results/diff '
                 '--prefix mutation-diff-shard- --root "$GITHUB_WORKSPACE"')
SHADOW3 = ('[{"set":"full","index":0},{"set":"full","index":1},'
           '{"set":"diff","index":0}]')


@needs_bash
@pytest.mark.parametrize("plan, shards, matrix, gate_set, shadow, rc", [
    # nothing mutable changed: the only green with no shards
    ("success", "skipped", "[]", "", "false", 0),
    # the planner did not finish: its empty outputs must not read as "none"
    ("failure", "skipped", "", "", "", 1),
    ("cancelled", "skipped", "", "", "", 1),
    # push: full plan
    ("success", "success", FULL2, "full", "false", 0),
    ("success", "failure", FULL2, "full", "false", 1),
    ("success", "cancelled", FULL2, "full", "false", 1),
    # PR / merge_group: the diff gate binds (plan Task 8). A lost leg is red.
    ("success", "success", DIFF2, "diff", "false", 0),
    ("success", "failure", DIFF2, "diff", "false", 1),
    ("success", "cancelled", DIFF2, "diff", "false", 1),
    # a shadow plan (a full nightly's). A failed DIFF shard in the gating
    # matrix is red too: a comparison with a hole in it is not one.
    ("success", "success", SHADOW3, "full", "true", 0),
    ("success", "failure", SHADOW3, "full", "true", 1),
    ("success", "cancelled", SHADOW3, "full", "true", 1),
    # a full or diff gate with nothing to score: the planner writes neither
    ("success", "skipped", "[]", "full", "false", 1),
    ("success", "skipped", "[]", "diff", "false", 1),
    # unknown, and a shadow plan that would not gate on the full set
    ("success", "success", FULL2, "bogus", "false", 1),
    ("success", "success", SHADOW3, "", "true", 1),
    ("success", "success", SHADOW3, "diff", "true", 1),
])
def test_the_gate_is_conclusive_for_every_upstream_outcome(
        jobs, tmp_path, plan, shards, matrix, gate_set, shadow, rc):
    step = _step(jobs["mutation"], name="upstream jobs must be conclusive")
    assert "if" not in step, "the conclusive check must never be skipped"
    assert step["env"]["SHADOW"] == "${{ needs.mutation-plan.outputs.shadow }}"
    proc = _bash(step, tmp_path, {"PLAN": plan, "SHARDS": shards, "MATRIX": matrix,
                                  "GATE_SET": gate_set, "SHADOW": shadow})
    assert proc.returncode == rc, proc.stdout + proc.stderr
    if rc:
        assert "::error::" in proc.stdout


NIGHTLY_ADVISORY = '[{"set":"diff","index":0},{"set":"diff","index":1}]'


@needs_bash
@pytest.mark.parametrize("event, advisory, advisory_matrix, gate_set, shadow, rc", [
    # a full nightly with its shadow: the advisory legs' result is not read
    ("schedule", "success", NIGHTLY_ADVISORY, "full", "true", 0),
    ("schedule", "failure", NIGHTLY_ADVISORY, "full", "true", 0),
    ("schedule", "cancelled", NIGHTLY_ADVISORY, "full", "true", 0),
    ("schedule", "skipped", "[]", "full", "false", 0),
    ("schedule", "skipped", "", "full", "false", 0),
    ("pull_request", "skipped", "[]", "full", "true", 0),
    # advisory legs anywhere else are a plan this workflow never writes
    ("pull_request", "success", NIGHTLY_ADVISORY, "full", "true", 1),
    ("merge_group", "success", NIGHTLY_ADVISORY, "full", "true", 1),
    ("workflow_dispatch", "success", NIGHTLY_ADVISORY, "full", "true", 1),
    ("push", "success", NIGHTLY_ADVISORY, "full", "true", 1),
    ("schedule", "success", NIGHTLY_ADVISORY, "full", "false", 1),
    ("schedule", "success", NIGHTLY_ADVISORY, "diff", "true", 1),
    # the gate set's own work can never be advisory
    ("schedule", "success", '[{"set":"full","index":0}]', "full", "true", 1),
    ("schedule", "success", '[{"set":"diff","index":0},{"set":"full","index":3}]',
     "full", "true", 1),
])
def test_advisory_legs_are_legal_only_as_a_full_nightlys_shadow(
        jobs, tmp_path, event, advisory, advisory_matrix, gate_set, shadow, rc):
    step = _step(jobs["mutation"], name="upstream jobs must be conclusive")
    assert step["env"]["ADVISORY_MATRIX"] == "${{ needs.mutation-plan.outputs.advisory_matrix }}"
    assert step["env"]["EVENT"] == "${{ github.event_name }}"
    assert step["env"]["ADVISORY"] == "${{ needs.mutation-advisory-shard.result }}"
    proc = _bash(step, tmp_path, {"PLAN": "success", "SHARDS": "success", "MATRIX": FULL2,
                                  "GATE_SET": gate_set, "SHADOW": shadow, "EVENT": event,
                                  "ADVISORY": advisory, "ADVISORY_MATRIX": advisory_matrix})
    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert ("::error::" in proc.stdout) is bool(rc)
    # Echoed for the log, never judged: a red diff leg is evidence, not a verdict.
    reads = [line for line in step["run"].splitlines()
             if "$ADVISORY" in line.replace("$ADVISORY_MATRIX", "")]
    assert reads == [step["run"].splitlines()[0]]


def test_full_and_diff_results_download_to_separate_dirs(jobs):
    job = jobs["mutation"]
    downloads = _downloads(job)
    full, diff = downloads["mutation-full-shard-*"], downloads["mutation-diff-shard-*"]
    full_dir, diff_dir = full["with"]["path"], diff["with"]["path"]
    assert full_dir != diff_dir
    assert not full_dir.startswith(diff_dir) and not diff_dir.startswith(full_dir)
    assert full["if"] == FULL_GATE
    assert diff["if"] == DIFF_RESULTS
    # Every consumer reads the dir its set landed in.
    merge = _step(job, runs="mutation_shards.py merge")["run"]
    assert "--source %s " % full_dir in merge
    assert "--prefix mutation-full-shard-" in merge
    shadow = _step(job, step_id="shadow")["run"]
    assert "--full-source %s " % full_dir in shadow
    assert "--diff-source %s " % diff_dir in shadow
    assert "--source %s " % diff_dir in shadow
    assert "--prefix mutation-diff-shard-" in shadow
    assert "--source %s " % diff_dir in _step(job, step_id="diff-gate")["run"]
    # The merge, both gates and compare read the plan the shards ran from:
    # the merge takes ownership from it on every full gate, ledgered or not.
    assert downloads["mutation-plan"]["if"] == ANY_GATE



def test_a_diff_gate_has_its_checkout_venv_and_plan(jobs):
    # Every step the diff gate needs runs for it too, not only for `full`.
    job = jobs["mutation"]
    for step in (_step(job, name="install mutmut (for export-cicd-stats and the diff gate)"),
                 *[s for s in job["steps"] if s.get("uses", "").startswith(
                     ("actions/checkout", "actions/setup-python"))],
                 _downloads(job)["mutation-plan"]):
        assert step["if"] == ANY_GATE, step.get("name") or step.get("uses")
    steps = job["steps"]
    gate = _step(job, step_id="diff-gate")
    for before in (_step(job, name="every planned shard uploaded results"),
                   _downloads(job)["mutation-diff-shard-*"]):
        assert steps.index(before) < steps.index(gate)


@needs_bash
@pytest.mark.parametrize("matrix, present, rc", [
    (DIFF2, ["diff/mutation-diff-shard-0", "diff/mutation-diff-shard-1"], 0),
    (DIFF2, ["diff/mutation-diff-shard-0"], 1),
    ('[{"set":"diff","index":0}]', ["diff/mutation-diff-shard-0"], 0),
])
def test_every_planned_diff_leg_must_have_uploaded(jobs, tmp_path, matrix, present, rc):
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    root = Path(_downloads(job)["mutation-diff-shard-*"]["with"]["path"]).parent
    for rel in present:
        (tmp_path / root / rel).mkdir(parents=True)
    proc = _bash(step, tmp_path, {"MATRIX": matrix})
    assert proc.returncode == rc, proc.stdout + proc.stderr


@needs_bash
@pytest.mark.parametrize("gate_set, plan, lines", [
    ("diff", {"gate_set": "diff", "reasons": ["diff scope: 412 mutants in 7 functions", "x"],
              "sets": {"diff": {"shards": [["a"], ["b"]], "mutants": 412,
                                "counts": {"f%d" % i: 1 for i in range(7)}}}},
     ["- **Mutation plan:** `diff`, 412 mutants in 7 functions, 2 shards",
      "- **Why:** diff scope: 412 mutants in 7 functions; x"]),
    ("full", {"gate_set": "full", "reasons": ["a mutation-relevant path changed"],
              "sets": {"full": {"shards": [["p"]] * 18, "mutants": None}}},
     ["- **Mutation plan:** `full`, every mutant, 18 shards",
      "- **Why:** a mutation-relevant path changed"]),
    ("full", {"gate_set": "full", "reasons": ["w"], "advisory": ["diff"],
              "sets": {"full": {"shards": [["p"]] * 18, "mutants": None},
                       "diff": {"shards": [["a"]] * 4, "mutants": 492,
                                "counts": {"f": 492}}}},
     ["- **Mutation plan:** `full`, every mutant, 18 shards, plus 4 advisory legs",
      "- **Why:** w"]),
])
def test_the_summary_names_the_mode_reasons_mutants_and_shards(jobs, tmp_path, gate_set,
                                                               plan, lines):
    step = _step(jobs["mutation"], step_id="plan-summary")
    assert step["if"] == ANY_GATE
    (tmp_path / "mutation-plan").mkdir()
    (tmp_path / "mutation-plan" / "mutation-plan.json").write_text(json.dumps(plan),
                                                                    encoding="utf-8")
    summary = tmp_path / "summary.md"
    proc = _bash(step, tmp_path, {"RUNNER_TEMP": str(tmp_path), "GATE_SET": gate_set,
                                  "GITHUB_STEP_SUMMARY": str(summary)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert summary.read_text(encoding="utf-8").splitlines() == lines


#: The survivor ledger's writer steps: the only lenient steps besides the
#: shadow, because a ledger failure must never change the run's conclusion.
LEDGER_WRITER = ["write the survivor ledger", "self-check the survivor ledger",
                 "upload the survivor ledger"]


def test_only_the_shadow_step_continues_on_error(jobs):
    job = jobs["mutation"]
    lenient = [s for s in job["steps"] if s.get("continue-on-error")]
    assert lenient[0].get("id") == "shadow"
    assert [s.get("name") for s in lenient[1:]] == LEDGER_WRITER
    shadow = lenient[0]
    assert shadow["continue-on-error"] is True
    assert shadow["if"] == "needs.mutation-plan.outputs.shadow == 'true'"
    run = shadow["run"]
    assert ".venv/bin/python scripts/mutation_diff.py compare " in run
    assert ".venv/bin/python scripts/mutation_diff.py gate " in run
    assert '--root "$GITHUB_WORKSPACE"' in run
    # Advisory: no ::warning on every changed function of every PR.
    assert " --no-annotations" in run
    # One other step runs it: the binding diff gate, on a diff plan alone. In
    # a shadow the diff gate is data, never the verdict.
    others = [s for s in job["steps"] if s is not shadow and "mutation_diff.py" in s.get("run", "")]
    assert [s.get("id") for s in others] == ["diff-gate"]
    assert others[0]["if"] == DIFF_GATE


def test_the_binding_gate_is_the_one_gate_set_names(jobs):
    job = jobs["mutation"]
    gate = _step(job, runs="scripts/mutation_gate.py")
    assert gate["if"] == FULL_GATE
    assert "continue-on-error" not in gate
    # The diff gate binds a diff plan (plan Task 8): its own exit code is the
    # verdict, its summary is the job's, and survivors are annotated.
    diff = _step(job, step_id="diff-gate")
    assert diff["if"] == DIFF_GATE
    assert "continue-on-error" not in diff and "env" not in diff
    assert diff["run"] == DIFF_GATE_RUN
    # The merge it scores comes from full shards only, and is what the weights
    # are measured from: a diff run's partial weights would repack on a sliver.
    assert "--into mutants " in _step(job, runs="mutation_shards.py merge")["run"]
    # ...and only from a plain full set (I6): decided on the plan file by the
    # `ledgered` step, never on an output string that could arrive empty.
    plain = ("needs.mutation-plan.outputs.gate_set == 'full'"
             " && steps.ledgered.outputs.plain == 'true'")
    weights = _uploads(job)["mutation-weights"]
    assert weights["if"] == plain
    refresh = _step(job, runs="mutation_shards.py weights")
    assert refresh["if"] == plain
    assert "--source mutants" in refresh["run"]


def test_the_shadow_report_is_summarised_and_uploaded(jobs):
    job = jobs["mutation"]
    run = _step(job, step_id="shadow")["run"]
    assert "Diff-gate shadow" in run
    assert '>> "$GITHUB_STEP_SUMMARY"' in run
    report = _uploads(job)["mutation-shadow-report"]
    assert report["with"]["path"].split() == ["mutation-shadow-report.md",
                                              "mutation-shadow-evidence.json"]
    # The evidence is collected across weeks (plan Task 7 Step 6), and this
    # artifact is the only record of a DISAGREE: kept the longest a public
    # repository allows, so an early stop does not expire before it is read.
    assert int(report["with"]["retention-days"]) == 90
    assert "--json mutation-shadow-evidence.json" in run
    # The report names the run's head as the artifact listing does -- the PR
    # head on a pull request, not GITHUB_SHA's merge commit -- so `evidence`
    # can match it to its listed run.
    assert _step(job, step_id="shadow")["env"]["SHADOW_HEAD_SHA"] == (
        "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha"
        " || github.sha }}")
    assert report["if"] == "needs.mutation-plan.outputs.shadow == 'true'"
    assert "continue-on-error" not in report
    # After the shadow step, before the merge: a red full gate is exactly the
    # run whose report is worth reading.
    names = [s.get("id") or s.get("name") or s.get("uses") for s in job["steps"]]
    order = [names.index("shadow"), names.index(report.get("name")),
             names.index(_step(job, runs="mutation_shards.py merge")["name"])]
    assert order == sorted(order)


@needs_bash
@pytest.mark.parametrize("gate_rc, compare_rc, rc", [
    (0, 0, 0),
    (1, 0, 0),   # the diff gate says FAIL: data for the comparison, not an error
    (0, 1, 1),   # a killed/not-killed disagreement: the step goes red, visibly
    (0, 2, 1),   # an incomplete comparison
    (2, 2, 1),   # unrun diff results
    (2, 0, 1),
    (0, 3, 0),   # VACUOUS: too few mutants to count, which is not an error
    (1, 3, 0),
    (2, 3, 1),   # ... but unrun diff results still are
    (0, 4, 1),   # an exit compare never gives: it crashed
])
def test_the_shadow_step_fails_visibly_on_disagreement(
        jobs, tmp_path, gate_rc, compare_rc, rc):
    step = _step(jobs["mutation"], step_id="shadow")
    _stub(tmp_path / ".venv" / "bin" / "python", r'''
case "$*" in
  *"mutation_diff.py gate "*)
    echo "mutation diff gate: stub"
    [ -n "$GITHUB_STEP_SUMMARY" ] && echo "### Mutation (diff scope): STUB" >> "$GITHUB_STEP_SUMMARY"
    exit "$GATE_RC" ;;
  *"mutation_diff.py compare "*)
    echo "agree 7, disagree 0, excluded-timeouts 0"
    exit "$COMPARE_RC" ;;
esac
exit 99
''')
    summary = tmp_path / "summary.md"
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    proc = _bash(step, tmp_path, {
        "GATE_RC": str(gate_rc), "COMPARE_RC": str(compare_rc),
        "GITHUB_STEP_SUMMARY": str(summary), "RUNNER_TEMP": str(runner_temp),
        "GITHUB_WORKSPACE": str(tmp_path)})
    assert proc.returncode == rc, proc.stdout + proc.stderr
    report = (tmp_path / "mutation-shadow-report.md").read_text(encoding="utf-8")
    assert report.startswith("## Diff-gate shadow\n")
    assert "agree 7, disagree 0, excluded-timeouts 0" in report
    # The diff gate's own summary lands in the report, not as a top-level
    # verdict in the job summary a reader would take for the binding one.
    assert "### Mutation (diff scope): STUB" in report
    assert summary.read_text(encoding="utf-8") == report
    vacuous = "::notice::diff-gate shadow: VACUOUS — this report does not count toward the bar"
    assert (vacuous in proc.stdout) is (compare_rc == 3)
    assert ("::error::diff-gate shadow:" in proc.stdout) is bool(rc)


@needs_bash
@pytest.mark.parametrize("present, rc", [
    (["full/mutation-full-shard-0", "full/mutation-full-shard-1",
      "diff/mutation-diff-shard-0"], 0),
    (["full/mutation-full-shard-0", "full/mutation-full-shard-1"], 1),
    (["full/mutation-full-shard-0", "diff/mutation-diff-shard-0"], 1),
])
def test_every_planned_shard_must_have_uploaded(jobs, tmp_path, present, rc):
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    assert step["if"] == ANY_GATE
    assert "continue-on-error" not in step
    root = Path(_downloads(job)["mutation-full-shard-*"]["with"]["path"]).parent
    for rel in present:
        (tmp_path / root / rel).mkdir(parents=True)
    proc = _bash(step, tmp_path, {"MATRIX": SHADOW3})
    assert proc.returncode == rc, proc.stdout + proc.stderr


@needs_bash
def test_a_lone_shard_downloaded_flat_is_put_back_under_its_name(jobs, tmp_path):
    # download-artifact (v8.0.2, src/download-artifact.ts) writes a pattern
    # download that matches ONE artifact straight into `path:`, with no
    # <artifact-name>/ level -- `artifacts.length === 1 ? resolvedPath : ...`.
    # One diff shard is the commonest diff plan, so without this every such
    # PR would read "no results from diff shard 0" and go red.
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    root = tmp_path / Path(_downloads(job)["mutation-full-shard-*"]["with"]["path"]).parent
    for i in range(2):
        (root / "full" / ("mutation-full-shard-%d" % i)).mkdir(parents=True)
    (root / "diff").mkdir()
    (root / "diff" / "m.py.meta").write_text("{}", encoding="utf-8")
    proc = _bash(step, tmp_path, {"MATRIX": SHADOW3})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (root / "diff" / "mutation-diff-shard-0" / "m.py.meta").is_file()
    assert not (root / "diff" / "m.py.meta").exists()


@needs_bash
def test_a_flat_download_of_several_planned_shards_stays_red(jobs, tmp_path):
    # Two planned, one arrived (flat, because it was the only match): which
    # shard it was is unknowable, so nothing is moved and the check fails.
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    root = tmp_path / Path(_downloads(job)["mutation-full-shard-*"]["with"]["path"]).parent
    (root / "full").mkdir(parents=True)
    (root / "full" / "m.py.meta").write_text("{}", encoding="utf-8")
    (root / "diff" / "mutation-diff-shard-0").mkdir(parents=True)
    proc = _bash(step, tmp_path, {"MATRIX": SHADOW3})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert not (root / "full" / "mutation-full-shard-0").exists()


@needs_bash
@pytest.mark.parametrize("present, rc, warned", [
    (["full/mutation-full-shard-0", "full/mutation-full-shard-1",
      "diff/mutation-diff-shard-0", "diff/mutation-diff-shard-1"], 0, []),
    # A missing advisory leg is a warning: the comparison says INCOMPLETE.
    (["full/mutation-full-shard-0", "full/mutation-full-shard-1",
      "diff/mutation-diff-shard-0"], 0, ["diff 1"]),
    (["full/mutation-full-shard-0", "full/mutation-full-shard-1"], 0, ["diff 0", "diff 1"]),
    # A missing full leg is still the gate's hole.
    (["full/mutation-full-shard-0", "diff/mutation-diff-shard-0",
      "diff/mutation-diff-shard-1"], 1, []),
])
def test_a_nightlys_advisory_legs_are_checked_but_never_gate(jobs, tmp_path, present, rc,
                                                             warned):
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    assert step["env"]["ADVISORY_MATRIX"] == (
        "${{ needs.mutation-plan.outputs.advisory_matrix }}")
    root = Path(_downloads(job)["mutation-full-shard-*"]["with"]["path"]).parent
    for rel in present:
        (tmp_path / root / rel).mkdir(parents=True)
    proc = _bash(step, tmp_path, {"MATRIX": FULL2, "ADVISORY_MATRIX": NIGHTLY_ADVISORY})
    assert proc.returncode == rc, proc.stdout + proc.stderr
    got = [line for line in proc.stdout.splitlines() if line.startswith("::warning::")]
    assert got == ["::warning::no results from advisory %s shard %s — the shadow "
                   "comparison will say INCOMPLETE" % tuple(w.split()) for w in warned]


@needs_bash
def test_a_lone_advisory_leg_downloaded_flat_is_put_back(jobs, tmp_path):
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    root = tmp_path / Path(_downloads(job)["mutation-full-shard-*"]["with"]["path"]).parent
    for i in range(2):
        (root / "full" / ("mutation-full-shard-%d" % i)).mkdir(parents=True)
    (root / "diff").mkdir()
    (root / "diff" / "m.py.meta").write_text("{}", encoding="utf-8")
    proc = _bash(step, tmp_path, {"MATRIX": FULL2,
                                  "ADVISORY_MATRIX": '[{"set":"diff","index":0}]'})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (root / "diff" / "mutation-diff-shard-0" / "m.py.meta").is_file()
    assert "::warning::" not in proc.stdout


@needs_bash
@pytest.mark.parametrize("advisory", ["", "[]"])
def test_a_plan_with_no_advisory_legs_checks_as_before(jobs, tmp_path, advisory):
    job = jobs["mutation"]
    step = _step(job, name="every planned shard uploaded results")
    root = tmp_path / Path(_downloads(job)["mutation-full-shard-*"]["with"]["path"]).parent
    for rel in ("full/mutation-full-shard-0", "full/mutation-full-shard-1",
                "diff/mutation-diff-shard-0"):
        (root / rel).mkdir(parents=True)
    proc = _bash(step, tmp_path, {"MATRIX": SHADOW3, "ADVISORY_MATRIX": advisory})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::warning::" not in proc.stdout


def test_the_planner_runs_the_mutmut_backed_tests(jobs):
    # They skip in every `tests` cell, which has no mutmut; this is the one
    # place in CI they run, against the same venv the shards mutate with, and
    # BOOST_REQUIRE_MUTMUT turns a skip there into a failure.
    steps = jobs["mutation-plan"]["steps"]
    step = _step(jobs["mutation-plan"], runs="-m pytest")
    assert step["run"].strip() == (".venv/bin/python -m pytest -q "
                                   "tests/unit/test_mutation_diff.py "
                                   "tests/unit/test_mutation_plan.py "
                                   "tests/unit/test_mutation_ledger.py")
    assert step["env"] == {"BOOST_REQUIRE_MUTMUT": "1"}
    assert step["if"] == "steps.scope.outputs.relevant == 'true'"
    assert "continue-on-error" not in step
    stats = steps.index(_step(jobs["mutation-plan"], name="collect mutmut stats once"))
    plan = steps.index(_step(jobs["mutation-plan"], step_id="plan"))
    # After the stats run, so nothing it writes can reach mutmut's view of the
    # checkout; before the planner, which leans on what these tests pin.
    assert stats < steps.index(step) < plan


# mutmut runs the suite from its `mutants/` copy, where every mutated module
# opens with `from mutmut.mutation.trampoline import ...`. Blocking mutmut there
# breaks `import boost_cli.core` itself, before any mutmut-backed test is
# reached, so the probe cannot model "mutmut is absent" in that tree.
_IN_MUTANTS_COPY = "from mutmut." in (
    ROOT / "boost_cli" / "core" / "__init__.py").read_text(encoding="utf-8")


@needs_bash
@pytest.mark.skipif(_IN_MUTANTS_COPY, reason="the mutated tree imports mutmut by construction")
def test_a_required_mutmut_is_an_error_not_a_skip(tmp_path):
    # The fixture's contract, checked from the outside: with mutmut blocked
    # and BOOST_REQUIRE_MUTMUT=1, a mutmut-backed test errors instead of
    # skipping.
    probe = tmp_path / "sitecustomize.py"
    probe.write_text("import sys\nsys.modules['mutmut'] = None\n", encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(tmp_path), BOOST_REQUIRE_MUTMUT="1")
    target = "tests/unit/test_mutation_diff.py::test_body_edit_is_a_change"
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly",
                           "-p", "no:cacheprovider", target],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode != 0, proc.stdout
    assert "ERROR " + target in proc.stdout, proc.stdout
    assert "ModuleNotFoundError" in proc.stdout, proc.stdout
    env.pop("BOOST_REQUIRE_MUTMUT")
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly",
                           "-p", "no:cacheprovider", "-rs", target],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout
    assert "could not import 'mutmut'" in proc.stdout, proc.stdout


# --------------------------------------------------------------------------
# the survivor ledger's jobs and steps
# --------------------------------------------------------------------------

DOWNLOAD_PIN = "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"


def test_the_ledger_reader_is_advisory_and_holds_only_read_tokens(jobs):
    job = jobs["mutation-ledger"]
    # Skipped unless the owner set MUTATION_LEDGER (test_ci_proven_tree.py
    # simulates both); never on a whole-codebase run, which writes the ledger.
    assert job["if"] == ("(github.event_name == 'pull_request' || github.event_name == 'push')"
                         " && vars.MUTATION_LEDGER != ''")
    assert job["continue-on-error"] is True
    assert job["permissions"] == {"contents": "read", "actions": "read",
                                  "pull-requests": "read"}
    assert job["timeout-minutes"] <= 5
    find = _step(job, step_id="find")
    assert find["run"] == "python3 scripts/mutation_ledger.py find"
    assert find["env"]["MUTATION_LEDGER"] == "${{ vars.MUTATION_LEDGER }}"
    assert find["env"]["GITHUB_TOKEN"] == "${{ github.token }}"  # noqa: S105 an expression
    download = _downloads(job)["mutation-ledger"]
    assert download["uses"].startswith(DOWNLOAD_PIN)
    assert download["if"] == "steps.find.outputs.run_id != ''"
    assert download["with"]["run-id"] == "${{ steps.find.outputs.run_id }}"
    assert download["with"]["github-token"] == "${{ github.token }}"
    handed = _uploads(job)["mutation-ledger-in"]
    assert handed["if"] == "steps.find.outputs.run_id != ''"
    assert handed["with"]["retention-days"] == 1
    assert handed["with"]["path"].endswith("/mutation-ledger/mutation-ledger.json")


def test_the_planner_reads_the_ledger_without_a_token_and_cannot_fail_on_it(jobs):
    plan = jobs["mutation-plan"]
    assert "mutation-ledger" in plan["needs"]
    assert plan["permissions"] == {"contents": "read"}
    download = _downloads(plan)["mutation-ledger-in"]
    assert download["continue-on-error"] is True
    assert "github-token" not in download["with"] and "run-id" not in download["with"]
    assert "needs.mutation-ledger.outputs.run_id != ''" in download["if"]
    steps = plan["steps"]
    assert steps.index(download) < steps.index(_step(plan, step_id="plan"))
    env = _step(plan, step_id="plan")["env"]
    assert env["MUTATION_LEDGER"] == "${{ vars.MUTATION_LEDGER }}"
    assert env["LEDGER_RUN"] == "${{ needs.mutation-ledger.outputs.run_id }}"
    assert plan["outputs"]["ledgered"] == "${{ steps.plan.outputs.ledgered }}"


def test_the_gate_merges_and_scores_against_the_plan(jobs):
    job = jobs["mutation"]
    plan = '--plan "$RUNNER_TEMP/mutation-plan/mutation-plan.json"'
    assert _step(job, runs="mutation_shards.py merge")["run"].endswith(plan)
    assert _step(job, runs="scripts/mutation_gate.py")["run"] == (
        ".venv/bin/python scripts/mutation_gate.py --min 80 " + plan)


def test_every_step_that_reads_the_plan_runs_only_where_it_was_downloaded(jobs):
    # Main downloaded the plan for a shadow alone. The merge, the gate and the
    # `ledgered` step now read it on every full gate, so a step reading it
    # where it was not downloaded would turn a plain run red on a missing
    # file -- a PR's binding diff plan included, which reads it too.
    job = jobs["mutation"]
    steps = job["steps"]
    full, shadow = FULL_GATE, SHADOW
    download = _downloads(job)["mutation-plan"]
    assert download["if"] == ANY_GATE
    readers = [s for s in steps if "mutation-plan/mutation-plan.json"
               in str(s.get("run", "")) + str(s.get("env", ""))]
    assert {s.get("id") for s in readers} >= {"ledgered", "shadow", "diff-gate", "plan-summary"}
    assert _step(job, runs="mutation_shards.py merge") in readers
    assert _step(job, runs="scripts/mutation_gate.py") in readers
    by_id = {s["id"]: s for s in steps if "id" in s}
    for step in readers:
        assert steps.index(step) > steps.index(download), step.get("name")
        cond = step["if"]
        # A step chained on another step's outcome inherits that step's guard.
        while cond.startswith("steps.") and cond.endswith(".outcome == 'success'"):
            cond = by_id[cond[len("steps."):-len(".outcome == 'success'")]]["if"]
        assert cond in (shadow, full, DIFF_GATE, ANY_GATE) or cond.startswith(full + " && "), (
            step.get("name"), step["if"])
    # And a shadow is a full gate: the conclusive step, ahead of the download,
    # refuses a shadow plan that gates on anything else.
    conclusive = _step(job, name="upstream jobs must be conclusive")
    assert steps.index(conclusive) < steps.index(download)
    assert '[ "$SHADOW" = "true" ] && [ "$GATE_SET" != "full" ]' in conclusive["run"]


@needs_bash
@pytest.mark.parametrize("event, full, rc, plain", [
    ("pull_request", {"shards": [["a"]]}, 0, "true"),
    ("push", {"shards": [["a"]], "carried": ["m.x__mutmut_1"]}, 0, "false"),
    ("pull_request", {"shards": [["a"]], "carried": ["m.x__mutmut_1"]}, 0, "false"),
    # A whole-codebase run is the writer and must only see fresh verdicts.
    ("schedule", {"shards": [["a"]], "carried": ["m.x__mutmut_1"]}, 1, None),
    ("workflow_dispatch", {"shards": [["a"]], "carried": ["m.x__mutmut_1"]}, 1, None),
    ("schedule", {"shards": [["a"]]}, 0, "true"),
    # Unreadable: the gate cannot tell, so it refuses rather than guess.
    ("push", None, 1, None),
])
def test_plain_or_ledgered_is_decided_from_the_plan_file(jobs, tmp_path, event, full, rc,
                                                          plain):
    step = _step(jobs["mutation"], step_id="ledgered")
    assert step["if"] == "needs.mutation-plan.outputs.gate_set == 'full'"
    assert "continue-on-error" not in step
    (tmp_path / "mutation-plan").mkdir()
    sets = {} if full is None else {"full": full}
    (tmp_path / "mutation-plan" / "mutation-plan.json").write_text(
        json.dumps({"gate_set": "full", "sets": sets}), encoding="utf-8")
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    proc = _bash(step, tmp_path, {"RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(out),
                                  "EVENT": event})
    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert _outputs(out).get("plain") == plain


def test_the_ledger_writer_runs_only_after_a_green_plain_whole_codebase_gate(jobs):
    job = jobs["mutation"]
    steps = job["steps"]
    write = _step(job, name=LEDGER_WRITER[0])
    check = _step(job, name=LEDGER_WRITER[1])
    upload = _step(job, name=LEDGER_WRITER[2])
    # After the gate and the weights, in this order.
    gate = steps.index(_step(job, runs="scripts/mutation_gate.py"))
    assert gate < steps.index(write) < steps.index(check) < steps.index(upload)
    # No status function anywhere, so each keeps the implicit success(): a red
    # merge or gate writes nothing.
    for step in (write, check, upload):
        assert not re.search(r"\b(always|failure|cancelled|success)\(", step["if"]), step
        assert step["continue-on-error"] is True
        assert 0 < step["timeout-minutes"] <= 10
    for part in ("needs.mutation-plan.outputs.gate_set == 'full'",
                 "steps.ledgered.outputs.plain == 'true'",
                 "(github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')",
                 "github.ref == 'refs/heads/main'", "vars.MUTATION_LEDGER != ''"):
        assert part in write["if"], part
    assert write["env"] == {"MUTATION_LEDGER": "${{ vars.MUTATION_LEDGER }}"}
    # .venv: the key and the digest need mutmut, libcst and PyYAML.
    assert write["run"].startswith(".venv/bin/python scripts/mutation_ledger.py write ")
    assert check["run"].startswith(".venv/bin/python scripts/mutation_ledger.py selfcheck ")
    # outcome, not conclusion: a continue-on-error step that failed concludes
    # "success".
    assert check["if"] == "steps.ledger-write.outcome == 'success'"
    assert upload["if"] == "steps.ledger-selfcheck.outcome == 'success'"
    assert upload["with"]["name"] == "mutation-ledger"
    assert upload["with"]["retention-days"] == 30
    assert upload["with"]["overwrite"] is True
    assert upload["with"]["if-no-files-found"] == "error"
    # A hung ledger step times out as a step, never as the required check.
    caps = sum(s["timeout-minutes"] for s in (write, check, upload))
    assert job["timeout-minutes"] >= 20 + caps


def test_the_ledger_age_bound_is_shorter_than_its_retention(jobs):
    ml = _load_ledger()
    upload = _uploads(jobs["mutation"])["mutation-ledger"]
    assert ml.MAX_LEDGER_AGE.days < upload["with"]["retention-days"]


def _load_ledger():
    spec = importlib.util.spec_from_file_location("mutation_ledger_for_plan_tests",
                                                  ROOT / "scripts" / "mutation_ledger.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# MUTATION_LEDGER unset: the merge, the gate's plan read and the plain/ledgered
# step see every plain plan the planner writes exactly as main 3e5fc88e did
# (docs/superpowers/specs/2026-11-24-mutation-survivor-ledger.md, "Rollout")
# --------------------------------------------------------------------------

import argparse as _argparse  # noqa: E402
import fnmatch as _fnmatch  # noqa: E402


def _def(name: str, body_lines: int = 3) -> str:
    return "def %s():\n%s\n" % (name, "\n".join("    x = %d" % i for i in range(body_lines)))


#: A tree with every shape `pack` treats differently: a file heavy enough to
#: split into function units, a class-bearing file that never splits, a file
#: in a subpackage, two ``__init__.py`` (which no pattern can address), and --
#: at the wider shard counts -- more shards than units, so empty bins.
_SHAPES = {
    "__init__.py": "",
    "big.py": "".join(_def("f%d" % i, 20) for i in range(8)),
    "small.py": _def("tiny"),
    "klass.py": "class K:\n    def m(self):\n        return 1\n\n\n" + _def("helper"),
    "rag/__init__.py": "",
    "rag/bm25.py": _def("score") + _def("rank"),
}
_SHAPE_KEYS = {
    "big.py": ["boost_cli.core.big.x_f%d__mutmut_%d" % (i, n) for i in range(8)
               for n in (1, 2, 3)],
    "small.py": ["boost_cli.core.small.x_tiny__mutmut_%d" % n for n in (1, 2)],
    "klass.py": ["boost_cli.core.klass.xǁKǁm__mutmut_1", "boost_cli.core.klass.xǁKǁm__mutmut_2",
                 "boost_cli.core.klass.x_helper__mutmut_1"],
    "rag/bm25.py": ["boost_cli.core.rag.bm25.x_score__mutmut_1",
                    "boost_cli.core.rag.bm25.x_rank__mutmut_1"],
}


def _shape_tree(root: Path) -> Path:
    for rel, text in _SHAPES.items():
        path = root / "boost_cli" / "core" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _codes(keys_by_file: dict) -> dict:
    """A deterministic mix of mutmut's verdicts: killed, survived, timeout, no tests."""
    cycle = (1, 0, 1, 36, 1, 33, 1)
    keys = [k for ks in keys_by_file.values() for k in ks]
    return {k: cycle[i % len(cycle)] for i, k in enumerate(keys)}


def _plain_artifacts(parent: Path, shards: list, keys_by_file: dict, inits=()) -> None:
    """Every shard's .meta for every file, as mutmut leaves them: a key has a
    code only where one of that shard's selectors fnmatches it."""
    codes = _codes(keys_by_file)
    for i, selectors in enumerate(shards):
        core = parent / ("mutation-full-shard-%d" % i) / "boost_cli" / "core"
        for rel, keys in keys_by_file.items():
            ran = {k for k in keys if any(_fnmatch.fnmatchcase(k, s) for s in selectors)}
            dest = core / (rel + ".meta")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps({
                "exit_code_by_key": {k: (codes[k] if k in ran else None) for k in keys},
                "hash_by_function_name": {k.rpartition(".")[2].partition("__mutmut_")[0]:
                                          "0123456789ab" for k in keys},
                "type_check_error_by_key": {},
                "durations_by_key": dict.fromkeys(sorted(ran), 0.5),
                "estimated_durations_by_key": {}}), encoding="utf-8")
        for rel in inits:
            dest = core / (rel + ".meta")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps({"exit_code_by_key": {}}), encoding="utf-8")


def _tree_bytes(top: Path) -> dict:
    return {p.relative_to(top).as_posix(): p.read_bytes()
            for p in sorted(top.rglob("*")) if p.is_file()}


def _merge_both_ways(root: Path, plan_path: Path, shards: int, source: Path,
                     work: Path, capsys) -> tuple:
    """`merge` as main ran it (no plan) and as this branch runs it (--plan)."""
    got = []
    for label, plan in (("main", None), ("plan", str(plan_path))):
        into = work / ("merged-" + label)
        args = _argparse.Namespace(root=str(root), shards=shards, into=str(into),
                                   source=str(source), prefix="mutation-full-shard-",
                                   plan=plan, set="full")
        capsys.readouterr()
        rc = ms.cmd_merge(args)
        got.append((rc, capsys.readouterr().out, _tree_bytes(into) if into.exists() else {}))
    return got[0], got[1]


def _plan_variants(plan: dict) -> dict:
    """The plan as the planner writes it, and with `ledger_eligible` flipped or
    absent: nothing but `mutation_ledger.py apply` may read the field."""
    out = {"as written": plan}
    for value in (True, False, None):
        variant = json.loads(json.dumps(plan))
        if value is None:
            variant.pop("ledger_eligible", None)
        else:
            variant["ledger_eligible"] = value
        out["ledger_eligible=%s" % value] = variant
    return out


# The real tree at CI's width: test_mutation_shards.py::
# test_the_committed_plans_ownership_is_the_committed_packs (not here: this file
# runs on the planner's critical path, and packing the real tree costs ~9 s).


@pytest.mark.parametrize("shards", [1, 2, 3, 5, 12, 26])
def test_a_plain_plan_merges_byte_for_byte_as_main_merged_without_one(tmp_path, capsys,
                                                                     shards):
    root = _shape_tree(tmp_path / "repo")
    plan = mp.full_plan(root, shards, ["x"])
    full = plan["sets"]["full"]
    if shards >= 2:
        # the fixture reaches the split-file path it exists for
        assert any("big.x_f0__mutmut_*" in s for shard in full["shards"] for s in shard)
    if shards == 26:
        assert [] in full["shards"]     # ... and empty bins
    assert ms.plan_ownership(full["shards"]) == ms.pack_ownership(root, shards)
    source = tmp_path / "shard-results"
    _plain_artifacts(source, full["shards"], _SHAPE_KEYS,
                     inits=("__init__.py", "rag/__init__.py"))
    # Every plain shape a plan reaches the merge in: a push's (eligible), a
    # PR shadow's (a diff set beside it), a nightly's (that set advisory).
    shapes = {**_plan_variants(plan),
              "shadow": {**plan, "sets": {"full": full, "diff": {"shards": [["n"]]}}},
              "nightly": {**plan, "advisory": ["diff"],
                          "sets": {"full": full, "diff": {"shards": [["n"]]}}}}
    for label, shape in shapes.items():
        path = tmp_path / ("plan-%s.json" % label.replace(" ", "-"))
        path.write_text(json.dumps(shape), encoding="utf-8")
        main_merge, plan_merge = _merge_both_ways(root, path, shards, source,
                                                  tmp_path / label.replace(" ", "-"), capsys)
        assert main_merge[0] == 0, main_merge[1]
        assert plan_merge == main_merge, label
        assert ms.CARRIED_RECORD not in main_merge[2]


@pytest.mark.parametrize("shards", [2, 26])
def test_a_refused_plain_merge_is_refused_the_same_way_with_its_plan(tmp_path, capsys,
                                                                    shards):
    root = _shape_tree(tmp_path / "repo")
    plan = mp.full_plan(root, shards, ["x"])
    source = tmp_path / "shard-results"
    _plain_artifacts(source, plan["sets"]["full"]["shards"], _SHAPE_KEYS,
                     inits=("__init__.py", "rag/__init__.py"))
    owner = next(i for i, s in enumerate(plan["sets"]["full"]["shards"]) if s)
    shutil.rmtree(source / ("mutation-full-shard-%d" % owner))
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    main_merge, plan_merge = _merge_both_ways(root, path, shards, source, tmp_path, capsys)
    assert main_merge[0] == 1 and "INCOMPLETE" in main_merge[1]
    assert plan_merge == main_merge


@pytest.mark.usefixtures("needs_mutmut")
def test_every_plain_plan_the_planner_writes_is_the_committed_pack(tmp_path, git_repo,
                                                                   monkeypatch, capsys):
    """Each planner path that ends in a full set -- `full` plain and eligible,
    the three diff-to-full fallbacks, the shadow, the empty shadow, the nightly
    with and without its shadow -- writes exactly `full_plan`'s set, which the
    merge reads exactly as it read no plan at all. Each is checked against the
    tree it was planned on, before the next commit changes it."""
    root = git_repo.root
    keys = {"m.py": ["boost_cli.core.m.x_a__mutmut_1", "boost_cli.core.m.x_c__mutmut_1",
                     "boost_cli.core.m.xǁKǁm__mutmut_1"],
            "n.py": ["boost_cli.core.n.x_install__mutmut_1"]}
    seen = []

    def check(label: str, plan: dict) -> None:
        seen.append(label)
        assert plan["gate_set"] == "full", label
        full = plan["sets"]["full"]
        assert "carried" not in json.dumps(plan), label
        assert full == mp.full_plan(root, 2, [])["sets"]["full"], label
        assert ms.plan_ownership(full["shards"]) == ms.pack_ownership(root, 2), label
        here = {r: k for r, k in keys.items() if (root / "boost_cli/core" / r).exists()}
        source = tmp_path / ("src-%d" % len(seen))
        _plain_artifacts(source, full["shards"], here, inits=("__init__.py",))
        for variant, shape in _plan_variants(plan).items():
            path = tmp_path / ("plan-%d-%s.json" % (len(seen), variant))
            path.write_text(json.dumps(shape), encoding="utf-8")
            main_merge, plan_merge = _merge_both_ways(root, path, 2, source,
                                                      path.with_suffix(""), capsys)
            assert main_merge[0] == 0, (label, main_merge[1])
            assert plan_merge == main_merge, (label, variant)

    for label, extra in (("full", []), ("full, eligible", ["--ledger-eligible"])):
        out = tmp_path / "full.json"
        assert mp.main(["full", "--shards", "2", "--root", str(root), "--out", str(out),
                        *extra]) == 0
        check(label, json.loads(out.read_text(encoding="utf-8")))
    check("nightly, alone", nightly(tmp_path, git_repo, git_repo.base, git_repo.base))
    changed = git_repo.head({"boost_cli/core/m.py": _M_BASE.replace("+ 1", "+ 2")})
    check("shadow", plan_diff(tmp_path, git_repo, changed, "--shadow"))
    check("nightly, shadow", nightly(tmp_path, git_repo, git_repo.base, changed,
                                     base_run="41"))
    md = mp._load_diff()
    with monkeypatch.context() as patch:
        patch.setattr(mp, "_load_diff", lambda: md)
        # Names split across legs (Task 4): too wide needs the legs capped too.
        patch.setattr(md, "MAX_NAMES", 1)
        patch.setattr(md, "MAX_SHARDS", 1)
        wide = mp.diff_plan(root, git_repo.base, changed, git_repo.stats, shards=2)
    assert wide["reasons"][0].startswith("diff scope: ")
    check("diff, too wide", wide)

    def diff(base: str, head: str, *extra: str) -> dict:
        out = tmp_path / "diff.json"
        assert mp.main(["diff", "--base", base, "--head", head, "--stats",
                        str(git_repo.stats), "--root", str(root), "--shards", "2",
                        "--out", str(out), *extra]) == 0
        return json.loads(out.read_text(encoding="utf-8"))

    docs = git_repo.head({"README.md": "docs\n"})
    empty = diff(changed, docs, "--shadow")
    assert empty["reasons"][-1].startswith("shadow: the diff scope is empty")
    check("shadow, empty", empty)
    trigger = git_repo.head({"scripts/mutation_new.py": "x = 1\n"})
    triggered = diff(docs, trigger)
    assert triggered["reasons"] == ["scripts/mutation_new.py changed"]
    check("diff, trigger", triggered)
    # A changed function with no mutants that nothing names (D18 gives up).
    blind_base = git_repo.head({"boost_cli/core/n.py": _UNTRAMPOLINED
                                + "\n\ndef idle():\n    pass\n"})
    blind = git_repo.head({"boost_cli/core/n.py": _UNTRAMPOLINED
                           + "\n\ndef idle():\n    return None\n"})
    unknown = diff(blind_base, blind)
    assert unknown["reasons"][0].startswith("changed function has no mutants")
    check("diff, blind", unknown)
    assert len(seen) == 9


@needs_bash
@pytest.mark.parametrize("event", ["pull_request", "merge_group", "push", "schedule",
                                   "workflow_dispatch"])
def test_every_plain_plan_shape_is_plain_to_the_gate(jobs, tmp_path, event):
    # The fail-closed `ledgered` step is new on the unset path; on any plan the
    # planner writes it must answer plain, so the weights steps run as before.
    step = _step(jobs["mutation"], step_id="ledgered")
    root = _shape_tree(tmp_path / "repo")
    plan = mp.full_plan(root, 3, ["x"], ledger_eligible=event == "push")
    full = plan["sets"]["full"]
    shapes = {"full": plan,
              "shadow": {**plan, "sets": {"full": full, "diff": {"shards": [["n"]]}}},
              "nightly": {**plan, "advisory": ["diff"], "ledger_eligible": False,
                          "sets": {"full": full, "diff": {"shards": [["n"]]}}}}
    for label, shape in shapes.items():
        (tmp_path / "mutation-plan").mkdir(exist_ok=True)
        (tmp_path / "mutation-plan" / "mutation-plan.json").write_text(
            json.dumps(shape), encoding="utf-8")
        out = tmp_path / "out"
        out.write_text("", encoding="utf-8")
        proc = _bash(step, tmp_path, {"RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(out),
                                      "EVENT": event})
        assert proc.returncode == 0, (label, proc.stdout + proc.stderr)
        assert _outputs(out) == {"plain": "true"}, label


def test_only_the_ledger_reads_ledger_eligible():
    # The field every plan now carries is inert on the unset path: the planner
    # writes it, `mutation_ledger.py apply` reads it, and nothing else that
    # consumes a plan (matrix, patterns, the gates, compare, ci.yml's jq) does.
    readers = {p.relative_to(ROOT).as_posix()
               for p in [*(ROOT / "scripts").glob("*.py"), *(ROOT / ".github").rglob("*.yml")]
               if "ledger_eligible" in p.read_text(encoding="utf-8")}
    assert readers == {"scripts/mutation_plan.py", "scripts/mutation_ledger.py"}
    # ci.yml names it once, as the flag a push passes the planner.
    ci = CI.read_text(encoding="utf-8")
    assert ci.count("--ledger-eligible") == 1


def test_matrix_and_patterns_ignore_ledger_eligible(tmp_path):
    root = _shape_tree(tmp_path / "repo")
    seen = set()
    for label, shape in _plan_variants(mp.full_plan(root, 5, ["x"])).items():
        path = tmp_path / ("%s.json" % label)
        path.write_text(json.dumps(shape), encoding="utf-8")
        args = tmp_path / ("%s.args" % label)
        got = [run_cli("matrix", "--plan", str(path))]
        for i in range(5):
            run_cli("patterns", "--plan", str(path), "--set", "full", "--index", str(i),
                    "--out", str(args))
            got.append(args.read_bytes())
        seen.add(tuple(got))
    assert len(seen) == 1
