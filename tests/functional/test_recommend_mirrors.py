# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost recommend` ranks skills, not copies of them.

Registries vendor one skill into several directories (``skills/x`` plus a
``plugins/<bundle>/skills/x`` per bundle), and recommend used to add a name's
score up once per catalogue row. On the 20-repo eval corpus that put
``fastapi-pro`` at 840 for a FastAPI project — five identical copies of a
168-point match — and pushed the purpose-built ``python-fastapi-ddd-*`` skills
to ranks 27-31, outside the eight rows shown and the AI shortlist alike.
Translations under one name (each its own digest) added up the same way, so
a name now scores its strongest copy, and that copy is the row installed.
"""
from __future__ import annotations

import json
import shlex
import subprocess

import pytest


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t.test", "-c", "user.name=t",
                    *list(args)], cwd=str(cwd), check=True, capture_output=True)


def _skill(root, rel, name, desc, extra=""):
    d = root / rel
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: %s\n%s---\n\n# %s\n\nBody.\n"
        % (name, desc, extra, name), encoding="utf-8")


def _commit(root):
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    return root


#: Where the mirrored registry puts its five copies: the original, then four
#: plugin bundles, as sickn33/antigravity-awesome-skills ships fastapi-pro.
COPIES = ("skills/generic-python",
          "plugins/bundle-a/skills/generic-python",
          "plugins/bundle-b/skills/generic-python",
          "plugins/bundle-c/skills/generic-python",
          "plugins/bundle-d/skills/generic-python")


@pytest.fixture()
def fastapi_project(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "requirements.txt").write_text("fastapi\npytest\n", encoding="utf-8")
    (proj / "app.py").write_text("print(1)\n", encoding="utf-8")
    return proj


@pytest.fixture()
def mirrored(boost, tmp_path):
    """Tap `mirrors` ships one python-only skill five times, byte-identical;
    tap `purpose` ships a single skill that is about the whole stack."""
    a = tmp_path / "mirrors"
    for rel in COPIES:
        _skill(a, rel, "generic-python", "General Python coding advice")
    boost("tap", _commit(a))
    b = tmp_path / "purpose"
    _skill(b, "skills/fastapi-expert", "fastapi-expert",
           "FastAPI services tested with pytest, in idiomatic Python")
    boost("tap", _commit(b))


class TestCopiesScoreOnce:
    def test_a_purpose_built_skill_outranks_five_copies_of_a_generic_one(
            self, boost, mirrored, fastapi_project):
        data = json.loads(boost("recommend", "--path", fastapi_project,
                                "--json").out)
        names = [r["name"] for r in data["recommendations"]]
        assert names == ["fastapi-expert", "generic-python"]

    def test_limit_one_shows_the_purpose_built_skill(
            self, boost, mirrored, fastapi_project):
        r = boost("recommend", "--path", fastapi_project, "--limit", "1")
        assert "fastapi-expert" in r.out
        assert "generic-python" not in r.out

    def test_the_score_of_five_copies_is_the_score_of_one(
            self, boost, tmp_path, fastapi_project):
        one = tmp_path / "one"
        _skill(one, COPIES[0], "generic-python", "General Python coding advice")
        boost("tap", _commit(one))
        single = json.loads(boost("recommend", "--path", fastapi_project,
                                  "--json").out)["recommendations"]
        boost("untap", "one")
        five = tmp_path / "five"
        for rel in COPIES:
            _skill(five, rel, "generic-python", "General Python coding advice")
        boost("tap", _commit(five))
        many = json.loads(boost("recommend", "--path", fastapi_project,
                                "--json").out)["recommendations"]
        assert [r["score"] for r in many] == [r["score"] for r in single]
        assert single[0]["score"] > 0
        # The row shown is the one recommend always showed: the first copy
        # search returned. Only the score changed.
        assert many[0]["rel_dir"] == "plugins/bundle-a/skills/generic-python"


class TestOneNameScoresItsBestCopy:
    """Copies under one name with different digests — a registry's
    translations, one name in two taps — score as the best of them."""

    def test_translations_score_what_the_best_one_scores(
            self, boost, tmp_path, fastapi_project):
        descs = ("General Python coding advice",
                 "Consejos generales de Python",
                 "Allgemeine Python-Ratschlaege",
                 "Conseils generaux pour Python")
        one = tmp_path / "one"
        _skill(one, "skills/generic-python", "generic-python", descs[0])
        boost("tap", _commit(one))
        single = json.loads(boost("recommend", "--path", fastapi_project,
                                  "--json").out)["recommendations"]
        boost("untap", "one")
        many = tmp_path / "many"
        for i, desc in enumerate(descs):
            _skill(many, "docs/l%d/skills/generic-python" % i,
                   "generic-python", desc)
        boost("tap", _commit(many))
        recs = json.loads(boost("recommend", "--path", fastapi_project,
                                "--json").out)["recommendations"]
        assert [r["name"] for r in recs] == ["generic-python"]
        assert recs[0]["score"] == single[0]["score"] > 0

    def test_the_row_shown_and_installed_is_the_strongest_copy(
            self, boost, tmp_path, fastapi_project):
        # Both copies score alike on "fastapi", the first stack keyword, and
        # `aweak` is tapped first, so its copy is the one search returns
        # first: the row recommend used to show, and install, whatever the
        # other copy matched.
        weak = tmp_path / "aweak"
        _skill(weak, "skills/py-tool", "py-tool", "FastAPI helpers")
        boost("tap", _commit(weak))
        strong = tmp_path / "zstrong"
        _skill(strong, "skills/py-tool", "py-tool",
               "FastAPI services tested with pytest, in Python")
        boost("tap", _commit(strong))
        recs = json.loads(boost("recommend", "--path", fastapi_project,
                                "--json").out)["recommendations"]
        assert [(r["name"], r["tap"]) for r in recs] == [("py-tool",
                                                         "zstrong")]
        assert recs[0]["install"] == "boost install zstrong:py-tool"
        assert set(recs[0]["because"]) == {"fastapi", "pytest", "python"}
        text = boost("recommend", "--path", fastapi_project).out
        assert "    boost install zstrong:py-tool" in text.splitlines()
        boost("install", "zstrong:py-tool")
        from boost_cli.core import lockfile
        assert lockfile.read()["skills"]["py-tool"]["tap"] == "zstrong"


def _spec(line_or_cmd):
    """``boost install <args>`` -> (name, path) as resolve_one takes them."""
    args = shlex.split(line_or_cmd)
    assert args[:2] == ["boost", "install"], line_or_cmd
    args = args[2:]
    path = args[args.index("--path") + 1] if "--path" in args else None
    return args[0], path


@pytest.fixture()
def refused_by_name(boost, tmp_path):
    """The shapes `boost install <name>` refuses, as recommend rows.

    - `fastapi-pro`: one tap, five copies of one digest whose frontmatter
      differs only in provenance (`source:` at the top in three, under
      `metadata:` in two) — "matches 5 different skills".
    - `shared-python`: two taps, two different skills — cross-tap ambiguity.
    - `solo-fastapi`: shipped once, so the bare name installs it.
    """
    a = tmp_path / "prov"
    for i, rel in enumerate(("skills/fastapi-pro",
                             "plugins/b1/skills/fastapi-pro",
                             "plugins/b2/skills/fastapi-pro",
                             "plugins/b3/skills/fastapi-pro",
                             "plugins/b4/skills/fastapi-pro")):
        _skill(a, rel, "fastapi-pro", "FastAPI services in Python",
               "source: community\n" if i < 3
               else "metadata:\n  aas-source: community\n")
    _skill(a, "skills/shared-python", "shared-python", "Python helpers, take A")
    _skill(a, "skills/solo-fastapi", "solo-fastapi", "FastAPI only")
    boost("tap", _commit(a))
    b = tmp_path / "other"
    _skill(b, "skills/shared-python", "shared-python", "Python helpers, take B")
    boost("tap", _commit(b))


class TestEveryRowNamesAnInstallThatWorks:
    def test_json_rows_carry_an_install_command_resolving_to_that_row(
            self, boost, refused_by_name, fastapi_project):
        from boost_cli.core import catalog
        recs = json.loads(boost("recommend", "--path", fastapi_project,
                                "--json").out)["recommendations"]
        by_name = {r["name"]: r for r in recs}
        assert set(by_name) == {"fastapi-pro", "shared-python", "solo-fastapi"}
        assert by_name["solo-fastapi"]["install"] == "boost install solo-fastapi"
        assert by_name["fastapi-pro"]["install"] == (
            "boost install prov:fastapi-pro --path "
            "plugins/b1/skills/fastapi-pro")
        assert by_name["shared-python"]["install"] == (
            "boost install %s:shared-python" % by_name["shared-python"]["tap"])
        for r in recs:
            got = catalog.resolve_one(*_spec(r["install"]))
            assert (got["tap"], got["rel_dir"]) == (r["tap"], r["rel_dir"])

    def test_the_bare_names_it_replaces_are_refused(self, boost,
                                                    refused_by_name):
        # Why the command is needed: the name alone does not install.
        for name in ("fastapi-pro", "shared-python"):
            boost("install", name, expect=1)

    def test_text_prints_the_command_whole_under_each_row(
            self, boost, refused_by_name, fastapi_project, monkeypatch):
        # Data, so never clipped or wrapped, even in a pane narrower than it.
        monkeypatch.setenv("COLUMNS", "40")
        r = boost("recommend", "--path", fastapi_project)
        lines = r.out.splitlines()
        rows = [i for i, ln in enumerate(lines) if "because: " in ln]
        assert len(rows) == 3
        cmds = [lines[i + 1].strip() for i in rows]
        assert ("boost install prov:fastapi-pro --path "
                "plugins/b1/skills/fastapi-pro") in cmds
        assert "boost install solo-fastapi" in cmds
        assert all(c.startswith("boost install ") for c in cmds), cmds

    def test_the_printed_command_installs(self, boost, refused_by_name,
                                          fastapi_project):
        recs = json.loads(boost("recommend", "--path", fastapi_project,
                                "--json").out)["recommendations"]
        cmd = next(r["install"] for r in recs if r["name"] == "fastapi-pro")
        boost(*shlex.split(cmd)[1:])
        from boost_cli.core import lockfile
        assert lockfile.read()["skills"]["fastapi-pro"]["tap"] == "prov"

    def test_the_curated_fallback_rows_carry_one_too(self, boost, tmp_path):
        a = tmp_path / "cur"
        _skill(a, "skills/nothing-stacky", "nothing-stacky", "General advice")
        boost("tap", _commit(a), "--curated")
        proj = tmp_path / "empty"
        proj.mkdir()
        recs = json.loads(boost("recommend", "--path", proj,
                                "--json").out)["recommendations"]
        assert [r["install"] for r in recs] == [
            "boost install nothing-stacky"]
        r = boost("recommend", "--path", proj)
        assert "    boost install nothing-stacky" in r.out.splitlines()

    def test_a_category_slice_still_names_the_tap_install_needs(
            self, boost, tmp_path, fastapi_project):
        # Only `webcat`'s copy is filed under `web`, so the --category slice
        # holds one `py-api`; install resolves against every tap, where the
        # name is ambiguous, so the command must still name the tap.
        a = tmp_path / "webcat"
        _skill(a, "skills/py-api", "py-api", "FastAPI services in Python",
               "category: web\n")
        boost("tap", _commit(a))
        b = tmp_path / "othercat"
        _skill(b, "skills/py-api", "py-api", "Python API helpers",
               "category: docs\n")
        boost("tap", _commit(b))
        recs = json.loads(boost("recommend", "--path", fastapi_project,
                                "--category", "web",
                                "--json").out)["recommendations"]
        assert [(r["name"], r["tap"]) for r in recs] == [("py-api", "webcat")]
        assert recs[0]["install"] == "boost install webcat:py-api"
        boost("install", "py-api", expect=1)
