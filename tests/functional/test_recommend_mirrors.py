# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost recommend` ranks skills, not copies of them.

Registries vendor one skill into several directories (``skills/x`` plus a
``plugins/<bundle>/skills/x`` per bundle), and recommend used to add a name's
score up once per catalogue row. On the 20-repo eval corpus that put
``fastapi-pro`` at 840 for a FastAPI project — five identical copies of a
168-point match — and pushed the purpose-built ``python-fastapi-ddd-*`` skills
to ranks 27-31, outside the eight rows shown and the AI shortlist alike.
"""
from __future__ import annotations

import json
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
        # The row shown is the registry's own copy, not a bundle's.
        assert many[0]["rel_dir"] == "skills/generic-python"
