# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""``boost attest --sbom cyclonedx|spdx [-o FILE]``: the installed set as an SBOM.

The lock already records what a supply-chain inventory keys on, so the flag is
an export of both locks across all three kinds — and nothing else about
``attest`` moves. ``TestDefaultPathUnchanged`` pins that: its expected text was
captured from ``boost attest`` before the flag existed, over a lock written
byte-for-byte here, and every run without ``--sbom`` must still match it.
"""
from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from boost_cli.core import lockfile, paths

posix_only = pytest.mark.skipif(sys.platform == "win32",
                                reason="symlinks and POSIX modes")

COMMIT = "0123456789abcdef0123456789abcdef01234567"
FIXED = "2020-01-02T03:04:05Z"
EPOCH = "1700000000"   # 2023-11-14T22:13:20Z


@pytest.fixture()
def seeded(sandbox):
    """A user lock with one row of each kind plus a local skill, all dated."""
    common = {"commit": COMMIT, "installed_at": FIXED, "updated_at": FIXED,
              "pinned": False, "quarantined": False}
    lockfile.write({
        "skills": {
            "brainstorming": {
                "version": "0.0.0", "tap": "fixture-tap",
                "tap_url": "/nowhere/fixture-tap",
                "source_dir": "skills/brainstorming", "sha256": "a" * 64,
                "agents": [], **common},
            "mine": {
                "version": "0.0.0", "tap": "local", "source_url": "",
                "source_dir": "/nowhere/mine", "sha256": "d" * 64,
                "agents": [], **common, "commit": ""}},
        "rules": {
            "house-style": {
                "kind": "rule", "version": "1.0.0", "tap": "fixture-tap",
                "tap_url": "/nowhere/fixture-tap",
                "source_file": "rules/house.mdc", "sha256": "b" * 64,
                "scope": "user", "base": None, "materializations": [],
                **common}},
        "workflows": {
            "ship-it": {
                "kind": "workflow", "slot": "commands", "version": "1.0.0",
                "tap": "acme/flows",
                "tap_url": "https://github.com/acme/flows.git",
                "source_file": "commands/ship-it.md", "sha256": "c" * 64,
                "scope": "user", "base": None, "materializations": [],
                **common}},
    })
    return sandbox


# --- the default path ---------------------------------------------------------

#: ``boost attest`` over :func:`seeded`, as the release before ``--sbom``
#: printed it: argv -> (rc, stdout, stderr).
BEFORE = {
    ('attest',): (
        0,
        ('NAME                WHO  WHEN        TAP          COMMIT     SHA\n'
         'brainstorming       ?    2020-01-02  fixture-tap  012345678  aaaaa'
         'aaaaaaa\n'
         'mine                ?    2020-01-02  local        -          ddddd'
         'ddddddd\n'
         'house-style (rule)  ?    2020-01-02  fixture-tap  012345678  bbbbb'
         'bbbbbbb\n'
         'ship-it (workflow)  ?    2020-01-02  acme/flows   012345678  ccccc'
         'ccccccc\n'),
        "",
    ),
    ('attest', '--json'): (
        0,
        ('{"skills": [{"name": "brainstorming", "kind": "skill", "scope": "u'
         'ser", "who": "?", "when": "2020-01-02T03:04:05Z", "tap": "fixture-'
         'tap", "commit": "012345678", "sha256": "aaaaaaaaaaaa"}, {"name": "'
         'mine", "kind": "skill", "scope": "user", "who": "?", "when": "2020'
         '-01-02T03:04:05Z", "tap": "local", "commit": "", "sha256": "dddddd'
         'dddddd"}, {"name": "house-style", "kind": "rule", "scope": "user",'
         ' "who": "?", "when": "2020-01-02T03:04:05Z", "tap": "fixture-tap",'
         ' "commit": "012345678", "sha256": "bbbbbbbbbbbb"}, {"name": "ship-'
         'it", "kind": "workflow", "scope": "user", "who": "?", "when": "202'
         '0-01-02T03:04:05Z", "tap": "acme/flows", "commit": "012345678", "s'
         'ha256": "cccccccccccc"}], "failed": 0}\n'),
        "",
    ),
    ('attest', 'brainstorming'): (
        0,
        ('NAME           WHO  WHEN        TAP             COMMIT  SHA\n'
         'brainstorming  ?    2020-01-02  fixture-tap  012345678  aaaaaaaaaa'
         'aa\n'),
        "",
    ),
    ('attest', 'house-style', '--json'): (
        0,
        ('{"skills": [{"name": "house-style", "kind": "rule", "scope": "user'
         '", "who": "?", "when": "2020-01-02T03:04:05Z", "tap": "fixture-tap'
         '", "commit": "012345678", "sha256": "bbbbbbbbbbbb"}], "failed": 0}'
         '\n'),
        "",
    ),
    ('attest', '--verify'): (
        1,
        ('NAME                WHO  WHEN        TAP          COMMIT     SHA\n'
         'brainstorming       ?    2020-01-02  fixture-tap  012345678  aaaaa'
         'aaaaaaa\n'
         'mine                ?    2020-01-02  local        -          ddddd'
         'ddddddd\n'
         'house-style (rule)  ?    2020-01-02  fixture-tap  012345678  bbbbb'
         'bbbbbbb\n'
         'ship-it (workflow)  ?    2020-01-02  acme/flows   012345678  ccccc'
         'ccccccc\n'
         '  ! brainstorming: store directory missing (boost heal)\n'
         '  ! mine: store directory missing (boost heal)\n'
         '  ! house-style: no journal record (installed before journaling?)\n'
         '  ! ship-it: no journal record (installed before journaling?)\n'),
        "",
    ),
    ('attest', '--verify', '--json'): (
        1,
        ('{"skills": [{"name": "brainstorming", "kind": "skill", "scope": "u'
         'ser", "who": "?", "when": "2020-01-02T03:04:05Z", "tap": "fixture-'
         'tap", "commit": "012345678", "sha256": "aaaaaaaaaaaa", "sha_ok": f'
         'alse, "journal": false, "reason": "missing"}, {"name": "mine", "ki'
         'nd": "skill", "scope": "user", "who": "?", "when": "2020-01-02T03:'
         '04:05Z", "tap": "local", "commit": "", "sha256": "dddddddddddd", "'
         'sha_ok": false, "journal": false, "reason": "missing"}, {"name": "'
         'house-style", "kind": "rule", "scope": "user", "who": "?", "when":'
         ' "2020-01-02T03:04:05Z", "tap": "fixture-tap", "commit": "01234567'
         '8", "sha256": "bbbbbbbbbbbb", "sha_ok": true, "journal": false}, {'
         '"name": "ship-it", "kind": "workflow", "scope": "user", "who": "?"'
         ', "when": "2020-01-02T03:04:05Z", "tap": "acme/flows", "commit": "'
         '012345678", "sha256": "cccccccccccc", "sha_ok": true, "journal": f'
         'alse}], "failed": 2}\n'),
        "",
    ),
    ('attest', 'mine', '--verify'): (
        1,
        ('NAME  WHO  WHEN        TAP    COMMIT  SHA\n'
         'mine  ?    2020-01-02  local  -       dddddddddddd\n'
         '  ! mine: store directory missing (boost heal)\n'),
        "",
    ),
    ('attest', 'nosuch'): (
        1,
        "",
        ('Error: not installed: nosuch\n'
         '  hint: see what is with `boost list`\n'),
    ),
}


class TestDefaultPathUnchanged:
    @pytest.mark.parametrize("argv", sorted(BEFORE))
    def test_output_is_byte_identical_to_before_the_flag(self, boost, seeded,
                                                         monkeypatch, argv):
        monkeypatch.setenv("COLUMNS", "200")
        r = boost(*argv, expect=None)
        assert (r.rc, r.out, r.err) == BEFORE[argv]


# --- --sbom -------------------------------------------------------------------

def _components(text):
    return [(c["name"], c.get("version"), c.get("purl"),
             {p["name"]: p["value"] for p in c["properties"]})
            for c in json.loads(text)["components"]]


class TestCycloneDX:
    def test_every_kind_and_the_local_item_to_stdout(self, boost, seeded,
                                                     monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", EPOCH)
        r = boost("attest", "--sbom", "cyclonedx")
        assert r.err == ""
        doc = json.loads(r.out)
        assert (doc["bomFormat"], doc["specVersion"], doc["version"]) == (
            "CycloneDX", "1.6", 1)
        assert doc["metadata"]["timestamp"] == "2023-11-14T22:13:20Z"
        assert doc["metadata"]["tools"]["components"][0]["name"] == "boost"
        assert _components(r.out) == [
            ("house-style", "1.0.0",
             "pkg:generic/fixture-tap@%s#rules/house.mdc" % COMMIT,
             {"boost:kind": "rule", "boost:scope": "user",
              "boost:tree-sha256": "b" * 64}),
            ("brainstorming", COMMIT,
             "pkg:generic/fixture-tap@%s#skills/brainstorming" % COMMIT,
             {"boost:kind": "skill", "boost:scope": "user",
              "boost:tree-sha256": "a" * 64}),
            ("mine", None, None,
             {"boost:kind": "skill", "boost:scope": "user",
              "boost:tree-sha256": "d" * 64, "boost:local": "true"}),
            ("ship-it", "1.0.0",
             "pkg:github/acme/flows@%s#commands/ship-it.md" % COMMIT,
             {"boost:kind": "workflow", "boost:scope": "user",
              "boost:tree-sha256": "c" * 64}),
        ]

    def test_two_runs_are_byte_identical_under_source_date_epoch(
            self, boost, seeded, monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", EPOCH)
        first = boost("attest", "--sbom", "cyclonedx").out
        assert boost("attest", "--sbom", "cyclonedx").out == first
        assert first.endswith("}\n")

    def test_an_empty_machine_is_an_empty_bom(self, boost, sandbox):
        doc = json.loads(boost("attest", "--sbom", "cyclonedx").out)
        assert doc["components"] == []


class TestSPDX:
    def test_required_fields_and_one_package_per_item(self, boost, seeded,
                                                      monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", EPOCH)
        from boost_cli import __version__
        doc = json.loads(boost("attest", "--sbom", "spdx").out)
        assert (doc["spdxVersion"], doc["dataLicense"], doc["SPDXID"]) == (
            "SPDX-2.3", "CC0-1.0", "SPDXRef-DOCUMENT")
        assert doc["creationInfo"] == {
            "created": "2023-11-14T22:13:20Z",
            "creators": ["Tool: boost-%s" % __version__]}
        assert [(p["SPDXID"], p["downloadLocation"]) for p in doc["packages"]] == [
            ("SPDXRef-rule-user-house-style", "NOASSERTION"),
            ("SPDXRef-skill-user-brainstorming", "NOASSERTION"),
            ("SPDXRef-skill-user-mine", "NOASSERTION"),
            ("SPDXRef-workflow-user-ship-it",
             "git+https://github.com/acme/flows@%s#commands/ship-it.md"
             % COMMIT)]
        assert len(doc["relationships"]) == 4

    def test_a_project_install_is_its_own_scope(self, boost, tapped,
                                                monkeypatch):
        boost("install", "brainstorming")
        proj = paths.home() / "code" / "proj"
        (proj / ".git").mkdir(parents=True)
        monkeypatch.chdir(proj)
        boost("install", "tdd-workflow", "--local")
        commit = lockfile.installed()["brainstorming"]["commit"]
        doc = json.loads(boost("attest", "--sbom", "spdx").out)
        got = {p["name"]: (p["SPDXID"], p["externalRefs"][0]["referenceLocator"])
               for p in doc["packages"]}
        assert got == {
            "brainstorming": (
                "SPDXRef-skill-user-brainstorming",
                "pkg:generic/fixture-tap@%s#skills/brainstorming" % commit),
            "tdd-workflow": (
                "SPDXRef-skill-project-tdd-workflow",
                "pkg:generic/fixture-tap@%s#skills/tdd-workflow" % commit)}


class TestScope:
    def test_a_rule_installed_local_is_project_scoped(self, boost, sandbox):
        lockfile.write({"skills": {}, "workflows": {}, "rules": {
            "house-style": {"kind": "rule", "tap": "o/r", "commit": COMMIT,
                            "tap_url": "https://github.com/o/r",
                            "source_file": "rules/house.mdc",
                            "scope": "project", "base": "/nowhere/repo"}}})
        doc = json.loads(boost("attest", "--sbom", "cyclonedx").out)
        [comp] = doc["components"]
        assert comp["bom-ref"] == "boost:rule:project:house-style"
        assert {"name": "boost:scope", "value": "project"} in comp["properties"]


class TestOutputFile:
    def test_o_writes_the_document_and_says_where(self, boost, seeded,
                                                  monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", EPOCH)
        stdout = boost("attest", "--sbom", "spdx").out
        dest = paths.home() / "sbom.spdx.json"
        r = boost("attest", "--sbom", "spdx", "-o", dest)
        assert dest.read_text(encoding="utf-8") == stdout
        assert r.out == "  ✓ wrote SPDX 2.3 SBOM of 4 items → ~/sbom.spdx.json\n"

    def test_one_item_is_singular(self, boost, sandbox):
        lockfile.write({"skills": {"x": {"tap": "local", "commit": ""}},
                        "rules": {}, "workflows": {}})
        r = boost("attest", "--sbom", "cyclonedx", "--output", "~/x.json")
        assert r.out == "  ✓ wrote CycloneDX 1.6 SBOM of 1 item → ~/x.json\n"

    def test_an_unwritable_destination_is_refused(self, boost, seeded):
        (paths.home() / "a-file").write_text("", encoding="utf-8")
        dest = paths.home() / "a-file" / "sbom.json"
        r = boost("attest", "--sbom", "spdx", "-o", dest, expect=1)
        assert r.out == ""
        assert "cannot write ~/a-file/sbom.json" in r.err
        assert "check the output path exists and is writable" in r.err


@contextlib.contextmanager
def _umask(mask: int):
    """Run the block under ``mask``; the umask is process-wide."""
    old = os.umask(mask)
    try:
        yield
    finally:
        os.umask(old)


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


@posix_only
class TestOutputFileIsTheUsers:
    """``-o FILE`` is a file the user asked for, written like ``audit --sarif``
    writes one: ``util.write_user_file``, not the 0600 replace boost keeps
    for its own state. That writer made a new export 0600, reset an existing
    0644 one to 0600, and swapped a symlink for a detached regular file —
    leaving the file the link named stale while the success line said
    "wrote"."""

    @pytest.mark.parametrize(("mask", "want"), [(0o022, 0o644),
                                                (0o027, 0o640)],
                             ids=["umask-022", "umask-027"])
    def test_a_new_file_gets_the_umask_mode(self, boost, seeded, mask, want):
        dest = paths.home() / "sbom.cdx.json"
        with _umask(mask):
            boost("attest", "--sbom", "cyclonedx", "-o", dest)
        assert _mode(dest) == want

    def test_an_existing_file_keeps_its_mode(self, boost, seeded,
                                             monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", EPOCH)
        stdout = boost("attest", "--sbom", "cyclonedx").out
        dest = paths.home() / "sbom.cdx.json"
        dest.write_text("{}", encoding="utf-8")
        dest.chmod(0o640)   # neither 0600 nor what umask 022 would give
        with _umask(0o022):
            boost("attest", "--sbom", "cyclonedx", "-o", dest)
        assert _mode(dest) == 0o640
        assert dest.read_text(encoding="utf-8") == stdout

    def test_a_symlinked_destination_is_written_through(self, boost, seeded,
                                                        monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", EPOCH)
        stdout = boost("attest", "--sbom", "cyclonedx").out
        real = paths.home() / "shared" / "real.json"
        real.parent.mkdir()
        real.write_text("{}", encoding="utf-8")
        real.chmod(0o644)
        link = paths.home() / "latest.json"
        link.symlink_to(Path("shared", "real.json"))
        with _umask(0o077):
            r = boost("attest", "--sbom", "cyclonedx", "-o", link)
        assert link.is_symlink()
        assert os.readlink(link) == str(Path("shared", "real.json"))
        assert real.read_text(encoding="utf-8") == stdout
        assert _mode(real) == 0o644
        assert r.out == ("  ✓ wrote CycloneDX 1.6 SBOM of 4 items → "
                         "~/shared/real.json\n")


class TestUsage:
    @pytest.mark.parametrize("argv", [
        ("brainstorming", "--sbom", "spdx"),
        ("--verify", "--sbom", "cyclonedx"),
    ])
    def test_sbom_takes_no_name_or_verify(self, boost, seeded, argv):
        r = boost("attest", *argv, expect=2)
        assert r.out == ""
        assert ("--sbom exports every installed item and takes no NAME or "
                "--verify") in r.err
        assert "usage: boost attest" in r.err

    def test_output_needs_sbom(self, boost, seeded):
        r = boost("attest", "-o", "x.json", expect=2)
        assert "-o/--output is only supported with --sbom" in r.err
        assert "boost attest --sbom cyclonedx -o x.json" in r.err
        assert "usage: boost attest" in r.err
        assert not (paths.home() / "x.json").exists()

    def test_an_unknown_format_is_named(self, boost, seeded):
        r = boost("attest", "--sbom", "xml", expect=2)
        assert "invalid choice: 'xml'" in r.err

    def test_a_corrupt_lock_is_refused_not_exported_empty(self, boost,
                                                          installed):
        lock = paths.lockfile_path()
        lock.write_text('{"version": 3, "skills": {', encoding="utf-8")
        r = boost("attest", "--sbom", "cyclonedx", expect=1)
        assert r.out == ""
        assert "lock file is corrupt" in r.err

    @pytest.mark.parametrize("dest", [None, "c2.json"])
    def test_a_corrupt_project_lock_is_refused_not_exported_short(
            self, boost, seeded, monkeypatch, dest):
        # A CI runner's user lock is empty and the committed project lock is
        # the whole inventory: a merge conflict left in it read as no project
        # skills, and the export went out short at exit 0.
        proj = paths.home() / "code" / "proj"
        (proj / ".git").mkdir(parents=True)
        (proj / ".boost").mkdir()
        (proj / ".boost" / "skill-lock.json").write_text(
            '<<<<<<< HEAD\n{"version": 1, "skills": {}}\n=======\n',
            encoding="utf-8")
        monkeypatch.chdir(proj)
        argv = ["attest", "--sbom", "cyclonedx"]
        if dest is not None:
            argv += ["-o", dest]
        r = boost(*argv, expect=1)
        assert r.out == ""
        err = " ".join(r.err.split())   # the refusal is wrapped to the pane
        assert ("project lock is corrupt — boost cannot tell what is "
                "installed") in err
        assert "repair the JSON by hand" in err
        assert not (proj / "c2.json").exists()

    def test_a_malformed_epoch_is_refused(self, boost, seeded, monkeypatch):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "soon")
        r = boost("attest", "--sbom", "spdx", expect=1)
        assert "SOURCE_DATE_EPOCH is not a Unix timestamp: 'soon'" in r.err
        assert r.out == ""
