# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/registry.py — tap specs, config, clone lifecycle."""
from __future__ import annotations

import re
import subprocess
import threading
import time

import pytest

from boost_cli.core import config, gitutil, lockfile, paths, projectlock, registry, util
from boost_cli.errors import BoostError


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True, text=True)


def _make_repo(path, author="Test Author"):
    path.mkdir(parents=True)
    _git("init", "-q", cwd=path)
    _git("config", "user.email", "t@test", cwd=path)
    _git("config", "user.name", author, cwd=path)
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "add a", cwd=path)
    return path



def _refuse_to_remove(path):
    """A `util.remove_path` that fails the way a read-only parent does."""
    raise PermissionError(13, "Permission denied", str(path))


class TestTapProperties:
    def test_safe_name_replaces_slash(self):
        assert registry.Tap("owner/repo", "u").safe_name == "owner__repo"

    def test_safe_name_no_slash_unchanged(self):
        assert registry.Tap("plain", "u").safe_name == "plain"

    def test_path_under_repos_dir(self, sandbox):
        t = registry.Tap("owner/repo", "u")
        assert t.path == paths.repos_dir() / "owner__repo"
        assert str(t.path).startswith(str(sandbox))

    def test_cache_file_under_cache_dir(self, sandbox):
        t = registry.Tap("owner/repo", "u")
        assert t.cache_file == paths.cache_dir() / "owner__repo.json"

    def test_is_cloned(self, sandbox):
        t = registry.Tap("owner/repo", "u")
        assert t.is_cloned is False
        t.path.mkdir(parents=True)
        assert t.is_cloned is True

    def test_curated_defaults_false(self):
        assert registry.Tap("a/b", "u").curated is False


class TestParseSpec:
    def test_owner_repo_becomes_github_url(self):
        assert registry.parse_spec("owner/repo") == (
            "owner/repo", "https://github.com/owner/repo")

    def test_https_url_git_suffix_stripped_from_name(self):
        assert registry.parse_spec("https://github.com/Foo/Bar.git") == (
            "Foo/Bar", "https://github.com/Foo/Bar.git")

    def test_https_url_trailing_slash(self):
        assert registry.parse_spec("https://github.com/foo/bar/") == (
            "foo/bar", "https://github.com/foo/bar")

    def test_git_at_url(self):
        assert registry.parse_spec("git@github.com:foo/bar.git") == (
            "foo/bar", "git@github.com:foo/bar.git")

    def test_ssh_url(self):
        assert registry.parse_spec("ssh://git@github.com/foo/bar") == (
            "foo/bar", "ssh://git@github.com/foo/bar")

    def test_existing_local_dir(self, tmp_path):
        d = tmp_path / "my-tap"
        d.mkdir()
        (d / ".git").mkdir()
        assert registry.parse_spec(str(d)) == ("my-tap", str(d.resolve()))

    def test_local_dir_whitespace_folds_to_a_dash(self, tmp_path):
        # A space in the name broke `tap:skill` and every Boostfile line.
        d = tmp_path / "my  tap x"
        d.mkdir()
        (d / ".git").mkdir()
        assert registry.parse_spec(str(d)) == ("my-tap-x", str(d.resolve()))

    def test_local_dir_non_ascii_name_kept(self, tmp_path):
        d = tmp_path / "\u65e5\u672c"
        d.mkdir()
        (d / ".git").mkdir()
        assert registry.parse_spec(str(d)) == ("\u65e5\u672c", str(d.resolve()))

    def test_local_dir_trailing_slash(self, tmp_path):
        d = tmp_path / "my-tap"
        d.mkdir()
        (d / ".git").mkdir()
        assert registry.parse_spec(str(d) + "/") == ("my-tap", str(d.resolve()))

    def test_tilde_expansion_uses_sandbox_home(self, sandbox):
        (sandbox / "hometap").mkdir()
        (sandbox / "hometap" / ".git").mkdir()
        name, url = registry.parse_spec("~/hometap")
        assert name == "hometap"
        assert url == str((sandbox / "hometap").resolve())

    @pytest.mark.parametrize("bad", ["not a tap spec", "definitely-not-a-real-thing"])
    def test_garbage_raises_with_hint(self, bad):
        with pytest.raises(BoostError) as ei:
            registry.parse_spec(bad)
        assert ei.value.message == "cannot parse tap spec %r" % bad
        assert ei.value.hint == "use owner/repo, a git URL, or a local directory"

    def test_path_shaped_missing_dir_raises_no_such_directory(self, tmp_path):
        missing = tmp_path / "nope"
        with pytest.raises(BoostError) as ei:
            registry.parse_spec(str(missing))
        assert ei.value.message == "no such directory: %s" % missing
        assert "existing local git repository" in ei.value.hint

    def test_relative_path_shaped_missing_dir_raises(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with pytest.raises(BoostError) as ei:
            registry.parse_spec("./nope")
        assert ei.value.message == "no such directory: nope"

    def test_existing_dir_without_git_raises(self, tmp_path):
        d = tmp_path / "plain-skill-dir"
        d.mkdir()
        (d / "SKILL.md").write_text("---\nname: x\n---\nbody\n", encoding="utf-8")
        with pytest.raises(BoostError) as ei:
            registry.parse_spec(str(d))
        assert ei.value.message == "%s is not a git repository" % d
        assert "git init" in ei.value.hint
        assert "boost import %s" % d in ei.value.hint

    def test_bare_repo_dir_is_a_tap_named_without_its_suffix(self, tmp_path):
        """`git clone --bare` has no `.git` entry, and was refused as "not a
        git repository" with a `git init` hint that cannot work on it."""
        work = _make_repo(tmp_path / "work")
        bare = tmp_path / "fx.git"
        _git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
        assert registry.parse_spec(str(bare)) == ("fx", str(bare.resolve()))
        assert registry.parse_spec(bare.as_uri()) == ("fx", str(bare.resolve()))


class TestWebUrl:
    """`web_url`: the page `boost home` opens for a tap's repository.

    `parse_spec` stores a `git@` or `ssh://` spec verbatim as the tap's url,
    and `home` used to read anything that was not http(s) as a filesystem
    path — `ssh:/git@github.com/o/r.git/skills/x`, neither a URL nor a path.
    """

    @pytest.mark.parametrize("url, page", [
        # http(s) is its own page, as `home` always printed it.
        ("https://github.com/o/r", "https://github.com/o/r"),
        ("https://github.com/o/r/", "https://github.com/o/r"),
        ("http://forge.example/o/r", "http://forge.example/o/r"),
        # A GitHub clone URL is the page without its `.git`: `boost tap
        # https://github.com/o/r.git` records it verbatim, and the item
        # link came out as `https://github.com/o/r.git/tree/HEAD/...`.
        ("https://github.com/Acme/Skills.git", "https://github.com/Acme/Skills"),
        ("https://github.com/o/r.git/", "https://github.com/o/r"),
        ("https://GitHub.com/o/r.git", "https://GitHub.com/o/r"),
        ("https://github.com/o/my.github.io.git",
         "https://github.com/o/my.github.io"),
        # Another host's web layout is not boost's to guess: as tapped.
        ("https://forge.example/o/r.git", "https://forge.example/o/r.git"),
        ("https://github.com.evil.example/o/r.git",
         "https://github.com.evil.example/o/r.git"),
        # GitHub over SSH: the same repository's https page, case kept.
        ("git@github.com:Acme/Skills.git", "https://github.com/Acme/Skills"),
        ("git@github.com:acme/skills", "https://github.com/acme/skills"),
        ("ssh://git@github.com/Acme/Skills.git",
         "https://github.com/Acme/Skills"),
        ("ssh://github.com/o/r", "https://github.com/o/r"),
        ("ssh://git@GitHub.com:22/o/r.git/", "https://github.com/o/r"),
        ("git@github.com:/o/r.git", "https://github.com/o/r"),
        # Only the suffix: `my.github.io` is a repository name.
        ("git@github.com:o/my.github.io.git",
         "https://github.com/o/my.github.io"),
    ])
    def test_a_page_boost_knows(self, url, page):
        assert registry.web_url(url) == page

    @pytest.mark.parametrize("url", [
        "ssh://alias/org/repo.git",            # an ssh-config host alias
        "git@github-work:org/repo.git",
        "git@gitlab.example.com:o/r.git",      # a self-hosted forge
        "git@github.com.evil.example:o/r",     # the host must match exactly
        "ssh://git@notgithub.com/o/r",
        "git://github.com/o/r",                # not an SSH transport
        "git@github.com:o",                    # not owner/repo
        "git@github.com:o/r/extra",
        "ssh://git@github.com/",
        "/srv/taps/mine",                      # a local tap
        "relative/dir",
    ])
    def test_no_page_known(self, url):
        assert registry.web_url(url) is None


class TestPlanSpecs:
    """`tap --dry-run` previews via this, and `add_many` clones from it."""

    def _held(self, monkeypatch, *taps):
        monkeypatch.setattr(registry, "list_taps", lambda: [
            registry.Tap(name=n, url=u) for n, u in taps])

    def test_maps_each_spec_in_order(self, sandbox):
        assert registry.plan_specs(["owner/repo", "other/thing"]) == [
            {"spec": "owner/repo", "name": "owner/repo",
             "url": "https://github.com/owner/repo", "todo": True},
            {"spec": "other/thing", "name": "other/thing",
             "url": "https://github.com/other/thing", "todo": True},
        ]

    def test_empty_list(self, sandbox):
        assert registry.plan_specs([]) == []

    def test_does_not_touch_config_or_disk(self, sandbox):
        registry.plan_specs(["owner/repo", "another/one"])
        assert registry.list_taps() == []
        assert not (sandbox / ".boost").exists()

    def test_an_already_tapped_registry_is_skipped(self, sandbox,
                                                   monkeypatch):
        self._held(monkeypatch, ("owner/repo", "https://github.com/owner/repo"))
        assert registry.plan_specs(["owner/repo", "new/one"]) == [
            {"spec": "owner/repo", "name": "owner/repo", "ok": False,
             "skipped": True, "error": "already tapped",
             "tapped_as": "owner/repo"},
            {"spec": "new/one", "name": "new/one",
             "url": "https://github.com/new/one", "todo": True},
        ]

    def test_a_name_held_by_another_source_is_refused(self, sandbox,
                                                      monkeypatch):
        self._held(monkeypatch, ("owner/repo", "https://example.com/x.git"))
        (row,) = registry.plan_specs(["owner/repo"])
        assert row["ok"] is False and "skipped" not in row
        assert "https://example.com/x.git" in row["error"]

    def test_a_repeat_in_the_batch_is_skipped_and_a_clash_refused(
            self, sandbox, tmp_path):
        rows = registry.plan_specs(["owner/repo", "owner/repo",
                                    "https://github.com/owner/repo.git"])
        assert [r.get("todo", False) for r in rows] == [True, False, False]
        assert rows[1]["skipped"] is True and rows[2]["skipped"] is True
        one = _make_repo(tmp_path / "a" / "repo")
        two = _make_repo(tmp_path / "b" / "repo")
        rows = registry.plan_specs([str(one), str(two)])
        assert rows[0]["todo"] is True
        assert "skipped" not in rows[1]
        assert rows[1]["error"].startswith(
            "two specs in this batch both name repo: ")

    def test_a_bad_spec_is_a_refusal_not_a_raise(self, sandbox):
        rows = registry.plan_specs(["owner/repo", "not a tap spec"])
        assert rows[0]["todo"] is True
        assert rows[1]["ok"] is False and rows[1]["name"] == "not a tap spec"
        assert "skipped" not in rows[1]


class TestListAndGet:
    def _seed(self):
        cfg = config.load()
        cfg["taps"] = [
            {"name": "owner/repo", "url": "https://x", "curated": True},
            {"name": "solo"},
        ]
        config.save(cfg)

    def test_list_taps_from_config(self, sandbox):
        self._seed()
        taps = registry.list_taps()
        assert [(t.name, t.url, t.curated) for t in taps] == [
            ("owner/repo", "https://x", True), ("solo", "", False)]

    def test_list_taps_empty_by_default(self, sandbox):
        assert registry.list_taps() == []

    def test_list_taps_survives_null_taps_key(self, sandbox):
        """`"taps": null` must read as "no taps", not crash every command.

        config.get returns its default only when the key is ABSENT, so an
        explicit null reached the comprehension and raised TypeError
        ('NoneType' object is not iterable) — found by pyright, not mypy.
        """
        cfg = config.load()
        cfg["taps"] = None
        config.save(cfg)
        assert registry.list_taps() == []

    @pytest.mark.parametrize("bogus", ["not-a-list", 42, {"name": "x"}])
    def test_list_taps_ignores_non_list_taps(self, sandbox, bogus):
        cfg = config.load()
        cfg["taps"] = bogus
        config.save(cfg)
        assert registry.list_taps() == []

    def test_list_taps_skips_malformed_entries(self, sandbox):
        """A junk element must not take down the whole listing."""
        cfg = config.load()
        cfg["taps"] = [{"name": "good", "url": "https://x"}, "junk", {}, None]
        config.save(cfg)
        assert [t.name for t in registry.list_taps()] == ["good"]

    def test_get_exact_name(self, sandbox):
        self._seed()
        assert registry.get("owner/repo").name == "owner/repo"

    def test_get_safe_name(self, sandbox):
        self._seed()
        assert registry.get("owner__repo").name == "owner/repo"

    def test_get_short_tail(self, sandbox):
        self._seed()
        assert registry.get("repo").name == "owner/repo"

    # ── ambiguity: a short name that matches two taps must not be guessed.
    # `boost untap skills` with angular/skills and microsoft/skills both tapped
    # used to act on whichever came first in config.json.

    def _seed_two(self):
        cfg = config.load()
        cfg["taps"] = [{"name": "angular/skills", "url": "https://x/a"},
                       {"name": "microsoft/skills", "url": "https://x/m"}]
        config.save(cfg)

    def test_ambiguous_tail_refuses(self, sandbox):
        self._seed_two()
        with pytest.raises(BoostError) as ei:
            registry.get("skills")
        assert "ambiguous" in ei.value.message
        # both candidates named, so the user can pick
        assert "angular/skills" in ei.value.message
        assert "microsoft/skills" in ei.value.message
        assert ei.value.hint == "use the full owner/repo name"

    def test_qualified_name_still_resolves_when_tail_is_ambiguous(self, sandbox):
        self._seed_two()
        assert registry.get("angular/skills").name == "angular/skills"
        assert registry.get("microsoft/skills").name == "microsoft/skills"

    def test_safe_name_still_resolves_when_tail_is_ambiguous(self, sandbox):
        self._seed_two()
        assert registry.get("angular__skills").name == "angular/skills"

    def test_exact_name_beats_another_taps_tail(self, sandbox):
        # A tap literally named "skills" must win over owner/skills' tail.
        cfg = config.load()
        cfg["taps"] = [{"name": "angular/skills", "url": "https://x/a"},
                       {"name": "skills", "url": "https://x/s"}]
        config.save(cfg)
        assert registry.get("skills").name == "skills"

    def test_unambiguous_tail_still_works(self, sandbox):
        self._seed()
        assert registry.get("repo").name == "owner/repo"

    def test_get_miss_did_you_mean(self, sandbox):
        self._seed()
        with pytest.raises(BoostError) as ei:
            registry.get("owner/rep0")
        assert ei.value.message == "no such tap: owner/rep0"
        assert ei.value.hint == "did you mean owner/repo?"

    def test_get_miss_no_close_match(self, sandbox):
        self._seed()
        with pytest.raises(BoostError) as ei:
            registry.get("zzzzzz")
        assert ei.value.hint == "list taps with `boost taps`"

    # ── is_tapped: exact-name membership, no shorthand/ambiguity tiering ───

    def test_is_tapped_true_for_configured_tap(self, sandbox):
        self._seed()
        assert registry.is_tapped("owner/repo") is True

    def test_is_tapped_false_when_untapped(self, sandbox):
        self._seed()
        assert registry.is_tapped("nobody/nothing") is False

    def test_is_tapped_false_by_default(self, sandbox):
        assert registry.is_tapped("owner/repo") is False

    def test_is_tapped_exact_only_no_shorthand(self, sandbox):
        """Unlike `get()`, a bare tail or safe_name must not count as tapped —
        a lock entry's `tap` field always stores the full `owner/repo` name,
        so a shorthand match here would be a false positive."""
        self._seed()
        assert registry.is_tapped("repo") is False
        assert registry.is_tapped("owner__repo") is False

    def test_is_tapped_does_not_raise_on_ambiguous_tail(self, sandbox):
        """`get()` raises on an ambiguous short name; `is_tapped` never does,
        since it only ever compares against the full name."""
        self._seed_two()
        assert registry.is_tapped("skills") is False
        assert registry.is_tapped("angular/skills") is True


class TestAddRemove:
    def test_add_bare_local_repo_clones_its_items(self, sandbox, tmp_path,
                                                  fixture_tap_src):
        bare = tmp_path / "remotes" / "fx.git"
        _git("clone", "-q", "--bare", str(fixture_tap_src), str(bare),
             cwd=tmp_path)
        tap = registry.add(str(bare))
        assert tap.name == "fx"
        assert tap.url == str(bare.resolve())
        assert (tap.path / "skills" / "brainstorming" / "SKILL.md").is_file()
        assert [r["name"] for r in config.get("taps")] == ["fx"]

    def test_add_local_repo_clones_and_persists(self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        assert tap.name == "fixture-tap"
        assert tap.url == str(fixture_tap_src.resolve())
        assert tap.is_cloned
        assert (tap.path / "skills" / "brainstorming" / "SKILL.md").is_file()
        rows = config.get("taps")
        # When it was tapped, so a lock row older than `tap_url` and older
        # than this tap reads as installed from an earlier one.
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",
                            rows[0].pop("added_at"))
        assert rows == [
            {"name": "fixture-tap", "url": str(fixture_tap_src.resolve()),
             "curated": False}]
        assert registry.list_taps()[0].added_at == config.get(
            "taps")[0]["added_at"]

    def test_add_curated_persisted(self, sandbox, fixture_tap_src):
        registry.add(str(fixture_tap_src), curated=True)
        assert config.get("taps")[0]["curated"] is True
        assert registry.list_taps()[0].curated is True

    def test_add_replaces_stale_clone_dir(self, sandbox, fixture_tap_src):
        stale = paths.repos_dir() / "fixture-tap"
        stale.mkdir(parents=True)
        (stale / "junk.txt").write_text("stale", encoding="utf-8")
        tap = registry.add(str(fixture_tap_src))
        assert not (tap.path / "junk.txt").exists()
        assert (tap.path / "skills" / "brainstorming" / "SKILL.md").is_file()

    def test_add_duplicate_raises(self, sandbox, fixture_tap_src):
        registry.add(str(fixture_tap_src))
        with pytest.raises(BoostError) as ei:
            registry.add(str(fixture_tap_src))
        assert ei.value.message == "tap fixture-tap is already configured"
        assert ei.value.hint == "`boost update fixture-tap` to refresh it"

    def test_add_at_rejects_a_short_sha_before_cloning(
            self, sandbox, fixture_tap_src, monkeypatch):
        """An abbreviated --at used to cost one full clone before
        `checkout_commit` ever ran its own `_is_sha` check; validating it
        first turns a wasted network round trip into an immediate error."""

        def boom(url, dest):
            raise AssertionError("must not clone before validating --at")

        monkeypatch.setattr(gitutil, "clone_shallow", boom)
        with pytest.raises(BoostError) as ei:
            registry.add(str(fixture_tap_src), at="deadbeef")
        assert ei.value.message == "'deadbeef' is not a full commit SHA"

    def test_add_at_with_a_full_sha_still_clones(
            self, sandbox, fixture_tap_src, monkeypatch):
        """The validation must not reject a legitimate 40-char pin."""
        calls = []
        monkeypatch.setattr(gitutil, "checkout_commit",
                            lambda repo, sha: calls.append(sha))
        registry.add(str(fixture_tap_src), at="a" * 40)
        assert calls == ["a" * 40]

    def test_remove_deletes_clone_cache_and_config(self, sandbox, fixture_tap_src):
        tap = registry.add(str(fixture_tap_src))
        tap.cache_file.write_text("{}", encoding="utf-8")
        removed = registry.remove("fixture-tap")
        assert removed.name == "fixture-tap"
        assert not tap.path.exists()
        assert not tap.cache_file.exists()
        assert config.get("taps") == []

    def test_a_cache_file_it_cannot_remove_is_a_warning(
            self, sandbox, fixture_tap_src, monkeypatch, capsys):
        # A read-only cache dir: the tap is still deregistered and its clone
        # removed, and the leftover file is named rather than a crash.
        tap = registry.add(str(fixture_tap_src))
        tap.cache_file.write_text("{}", encoding="utf-8")
        capsys.readouterr()

        def refuse(self, missing_ok=False):
            raise PermissionError(13, "Permission denied", str(self))

        monkeypatch.setattr(type(tap.cache_file), "unlink", refuse)
        assert registry.remove("fixture-tap").name == "fixture-tap"
        assert config.get("taps") == []
        assert not tap.path.exists()
        assert tap.cache_file.exists()
        cap = capsys.readouterr()
        assert cap.out == ""                       # stdout may be --json
        err = " ".join(cap.err.split())
        assert ("! could not remove the catalog cache for fixture-tap "
                "(Permission denied) — make %s writable, then run "
                "`boost clean`" % paths.tilde(paths.cache_dir())) in err

    def test_a_symlinked_clone_is_unlinked_and_its_target_survives(
            self, sandbox, fixture_tap_src, tmp_path):
        """`~/.boost/repos/<tap>` pointed at a checkout the user is editing.

        An ordinary thing to do, and `tap.path.exists()` answered True through
        the link, so `untap` handed `rmtree` a symlink — which refuses one as
        its argument. The tap was already deregistered by then, so the error
        exited 70 with the config written and the link still there.
        """
        tap = registry.add(str(fixture_tap_src))
        real = tmp_path / "my-checkout"
        real.mkdir()
        (real / "keep.txt").write_text("mine", encoding="utf-8")
        util.rmtree(tap.path)
        tap.path.symlink_to(real, target_is_directory=True)

        assert registry.remove("fixture-tap").name == "fixture-tap"

        assert config.get("taps") == []
        assert not tap.path.is_symlink()
        assert (real / "keep.txt").read_text(encoding="utf-8") == "mine"

    def test_a_clone_it_cannot_remove_is_a_warning(
            self, sandbox, fixture_tap_src, monkeypatch, capsys):
        """Config is saved before the delete, so an unhandled error here left
        the tap deregistered with its clone on disk and nothing naming it."""
        tap = registry.add(str(fixture_tap_src))
        capsys.readouterr()
        monkeypatch.setattr(util, "remove_path", _refuse_to_remove)

        assert registry.remove("fixture-tap").name == "fixture-tap"

        assert config.get("taps") == []
        assert tap.path.exists()
        cap = capsys.readouterr()
        assert cap.out == ""                       # stdout may be --json
        err = " ".join(cap.err.split())
        assert ("! could not remove the clone for fixture-tap (Permission "
                "denied) — delete %s by hand" % paths.tilde(tap.path)) in err

    def test_remove_only_drops_the_named_tap(self, sandbox):
        # Removing one of several taps must leave the others in config. Pins the
        # `cfg["taps"] = [t ... if t["name"] != tap.name]` rewrite and its
        # `config.save(cfg)` — a wrong key, empty default, or save(None) would
        # blow away the survivors instead of keeping them.
        cfg = config.load()
        cfg["taps"] = [{"name": "one", "url": "u1", "curated": False},
                       {"name": "two", "url": "u2", "curated": False},
                       {"name": "three", "url": "u3", "curated": False}]
        config.save(cfg)
        registry.remove("two")
        assert [t["name"] for t in config.get("taps")] == ["one", "three"]

    def test_remove_unknown_raises(self, sandbox):
        with pytest.raises(BoostError):
            registry.remove("nope")


class TestCloneOneNeverRaises:
    """`_clone_one` promises a ThreadPoolExecutor that it never raises.

    It catches `BoostError` and nothing else, so the `remove_path` added in
    front of its clone — which raises `OSError` like the calls it wraps —
    would crash a worker and take the whole `add_many` pool with it: one
    unwritable leftover turning twelve good clones into a 70.
    """

    def test_a_path_it_cannot_clear_is_one_failed_spec(
            self, sandbox, tmp_path, monkeypatch):
        alpha = _make_repo(tmp_path / "alpha")
        beta = _make_repo(tmp_path / "beta")
        monkeypatch.setattr(
            util, "remove_path",
            lambda p: _refuse_to_remove(p) if "beta" in str(p) else None)

        results = registry.add_many([str(alpha), str(beta)])

        by_name = {r["name"]: r for r in results}
        assert by_name["alpha"]["ok"] is True
        assert by_name["beta"]["ok"] is False
        assert "could not clear" in by_name["beta"]["error"]
        assert config.get("taps")            # alpha was still written


class TestDependents:
    def test_no_dependents_is_empty(self, sandbox):
        assert registry.dependents("some/tap") == []

    def test_finds_skill_from_the_named_tap(self, sandbox):
        lockfile.set_skill("brainstorming", {"tap": "fixture-tap"})
        assert registry.dependents("fixture-tap") == [
            ("skill", "brainstorming")]

    def test_ignores_a_different_tap(self, sandbox):
        lockfile.set_skill("brainstorming", {"tap": "other-tap"})
        assert registry.dependents("fixture-tap") == []

    def test_spans_all_three_lock_sections(self, sandbox):
        # A rule or workflow materialized from a tap is as much a dependent
        # as a skill — `boost untap`'s warning must not drop two of three.
        lockfile.set_skill("brainstorming", {"tap": "fixture-tap"})
        lockfile.set_rule("house-style", {"tap": "fixture-tap"})
        lockfile.set_workflow("deploy", {"tap": "fixture-tap"})
        assert registry.dependents("fixture-tap") == [
            ("skill", "brainstorming"),
            ("rule", "house-style"),
            ("workflow", "deploy")]

    def test_sorted_by_name_within_a_kind(self, sandbox):
        lockfile.set_skill("zeta", {"tap": "fixture-tap"})
        lockfile.set_skill("alpha", {"tap": "fixture-tap"})
        assert registry.dependents("fixture-tap") == [
            ("skill", "alpha"), ("skill", "zeta")]


class TestProjectDependents:
    @pytest.fixture
    def repo(self, sandbox, tmp_path, monkeypatch):
        d = tmp_path / "proj"
        (d / ".git").mkdir(parents=True)
        monkeypatch.chdir(d)
        return d

    def test_outside_a_repo_is_empty(self, sandbox, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert registry.project_dependents("fixture-tap") == []

    def test_finds_this_repos_skills_from_the_tap_sorted(self, repo):
        projectlock.set_skill(repo, "zeta", {"tap": "fixture-tap"})
        projectlock.set_skill(repo, "alpha", {"tap": "fixture-tap"})
        projectlock.set_skill(repo, "other", {"tap": "other-tap"})
        assert registry.project_dependents("fixture-tap") == ["alpha", "zeta"]

    def test_user_rows_are_not_project_dependents(self, repo):
        lockfile.set_skill("brainstorming", {"tap": "fixture-tap"})
        assert registry.project_dependents("fixture-tap") == []
        assert registry.dependents("fixture-tap") == [
            ("skill", "brainstorming")]


class TestUpdate:
    def test_update_clones_missing_tap(self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        tap = registry.add(str(origin))
        util.rmtree(tap.path)
        assert registry.update("pullme") == ({"pullme": "cloned"}, {})
        assert tap.is_cloned

    def test_update_reclones_over_a_dangling_link(self, sandbox, tmp_path):
        """The one failure of this shape that cannot be recovered from.

        `is_cloned` is `path.is_dir()`, which a dangling symlink answers False
        to — so a tap whose clone was symlinked to a checkout that later moved
        lands in exactly the branch that clones. Git refuses to clone onto an
        existing link, so `boost update` failed, `boost doctor` reported the
        tap not cloned and pointed at `boost update`, and the loop closed.
        """
        origin = _make_repo(tmp_path / "pullme")
        tap = registry.add(str(origin))
        util.rmtree(tap.path)
        tap.path.symlink_to(tmp_path / "gone", target_is_directory=True)
        assert not tap.is_cloned                 # the link is dangling
        assert tap.path.is_symlink()             # but the path is taken

        assert registry.update("pullme") == ({"pullme": "cloned"}, {})

        assert tap.is_cloned
        assert not tap.path.is_symlink()         # a real clone replaced it

    def test_a_path_it_cannot_clear_fails_only_that_tap(
            self, sandbox, tmp_path, monkeypatch):
        """`remove_path` raises OSError; this loop handles BoostError only.

        So the new clear-before-clone turned one tap's unwritable directory
        into the whole sweep's: the loop aborts, every later tap goes
        unrefreshed, and the successful pulls are thrown away unreported —
        the exact regression `test_one_dead_upstream_does_not_stop_the_others`
        exists to prevent, reintroduced through a different door.
        """
        dead = _make_repo(tmp_path / "deadtap")
        live = _make_repo(tmp_path / "livetap")
        registry.add(str(dead))
        registry.add(str(live))
        util.rmtree(registry.get("deadtap").path)
        monkeypatch.setattr(
            util, "remove_path",
            lambda p: _refuse_to_remove(p) if "deadtap" in str(p) else None)

        results, failures = registry.update()

        assert "livetap" in results          # the healthy tap still refreshed
        assert "deadtap" in failures
        assert "could not clear" in str(failures["deadtap"])

    def test_update_already_up_to_date(self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        registry.add(str(origin))
        assert registry.update() == ({"pullme": "already up to date"}, {})

    def test_update_pulls_new_commit(self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        tap = registry.add(str(origin))
        before = gitutil.head_commit(tap.path)
        (origin / "b.txt").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)
        summary = registry.update("pullme")[0]["pullme"]
        after = gitutil.head_commit(tap.path)
        assert re.fullmatch(r"[0-9a-f]{7} → [0-9a-f]{7}", summary)
        assert summary == "%s → %s" % (before[:7], after[:7])
        assert after == gitutil.head_commit(origin)

    def test_update_unknown_tap_raises(self, sandbox):
        with pytest.raises(BoostError):
            registry.update("nope")

    def test_one_dead_upstream_does_not_stop_the_others(self, sandbox, tmp_path):
        """The regression: `update()` had no error handling, so the first tap
        with a deleted upstream aborted the loop and every later tap went
        unrefreshed — with the successful pulls thrown away unreported.
        """
        dead_origin = _make_repo(tmp_path / "deadtap")
        registry.add(str(dead_origin))
        live_origin = _make_repo(tmp_path / "livetap")
        registry.add(str(live_origin))
        util.rmtree(dead_origin)             # upstream deleted out from under us

        results, failures = registry.update()
        assert "livetap" in results          # the healthy tap still refreshed
        assert "deadtap" not in results      # and is not reported as a success
        assert "deadtap" in failures
        assert failures["deadtap"]           # carries a reason, not an empty string

    def test_a_named_dead_tap_still_raises(self, sandbox, tmp_path):
        """Asking about one tap makes its failure the answer, not a warning."""
        origin = _make_repo(tmp_path / "solo")
        registry.add(str(origin))
        util.rmtree(origin)
        with pytest.raises(BoostError):
            registry.update("solo")


class TestUpdatePinClearing:
    """`--force` moving a pinned tap must say so in the summary, on every
    branch that can clear a pin: the missing-clone reclone, and the ordinary
    pull. The message is the whole fix — the pin itself was already dropped.
    """

    def test_pulled_tap_notes_pin_cleared(self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        first = gitutil.head_commit(origin)
        tap = registry.add(str(origin), at=first)
        (origin / "b.txt").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)
        summary = registry.update(force=True)[0][tap.name]
        assert summary.endswith(" (pin cleared)")
        assert re.match(r"^[0-9a-f]{7} → [0-9a-f]{7} \(pin cleared\)$", summary)
        assert registry.get(tap.name).pin == ""

    def test_pulled_tap_without_force_is_skipped_pin_kept(
            self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        first = gitutil.head_commit(origin)
        tap = registry.add(str(origin), at=first)
        summary = registry.update()[0][tap.name]
        assert summary == "pinned at %s (skipped)" % first[:7]
        assert registry.get(tap.name).pin == first

    def test_missing_clone_of_a_pinned_tap_notes_pin_cleared(
            self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        first = gitutil.head_commit(origin)
        tap = registry.add(str(origin), at=first)
        util.rmtree(tap.path)   # the clone is gone; the pin is still recorded
        summary = registry.update(force=True)[0][tap.name]
        assert summary == "cloned (pin cleared)"
        assert registry.get(tap.name).pin == ""

    def test_missing_clone_of_a_pinned_tap_honors_the_pin_without_force(
            self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        first = gitutil.head_commit(origin)
        tap = registry.add(str(origin), at=first)
        util.rmtree(tap.path)
        summary = registry.update()[0][tap.name]
        assert summary == "cloned at %s" % first[:7]
        assert registry.get(tap.name).pin == first

    def test_unpinned_tap_summary_carries_no_pin_note(self, sandbox, tmp_path):
        origin = _make_repo(tmp_path / "pullme")
        registry.add(str(origin))
        (origin / "b.txt").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)
        summary = registry.update(force=True)[0]["pullme"]
        assert "pin cleared" not in summary


class TestUpdateConcurrency:
    """update() pulls concurrently (mirroring add_many's clone pool), but pin
    clearing must stay single-writer — the same race add_many avoids for
    `config.save` on `add` (see test_registry_parallel.py), here for `unpin`.
    """

    @pytest.fixture()
    def fake_pull(self, monkeypatch):
        state = {"live": 0, "peak": 0}
        lock = threading.Lock()

        def pull(path, verify=None):
            with lock:
                state["live"] += 1
                state["peak"] = max(state["peak"], state["live"])
            time.sleep(0.05)
            with lock:
                state["live"] -= 1
            return "aaaaaaa → bbbbbbb"

        monkeypatch.setattr(gitutil, "pull", pull)
        return state

    def _seed_pinned_taps(self, n):
        cfg = config.load()
        cfg["taps"] = [{"name": "tap%d" % i, "url": "u%d" % i,
                        "curated": False, "pin": "a" * 40}
                       for i in range(n)]
        config.save(cfg)
        for i in range(n):
            # `.git` makes it a clone `update` pulls rather than re-clones.
            (registry.Tap(name="tap%d" % i, url="u%d" % i).path / ".git"
             ).mkdir(parents=True)

    def test_pulls_overlap(self, sandbox, fake_pull):
        self._seed_pinned_taps(4)
        results, failures = registry.update(force=True)
        assert not failures
        assert fake_pull["peak"] > 1, \
            "four independent pulls never overlapped — not actually parallel"
        assert all(s.endswith("(pin cleared)") for s in results.values())

    def test_pin_clearing_is_a_single_config_write(self, sandbox, fake_pull,
                                                    monkeypatch):
        self._seed_pinned_taps(4)
        writes = []
        real_save = config.save
        monkeypatch.setattr(
            config, "save", lambda cfg: (writes.append(1), real_save(cfg))[1])
        registry.update(force=True)
        # Four taps unpinned, one write — a write per tap would race the same
        # way concurrent `registry.add` calls lose taps (add_many's fix).
        assert writes == [1]
        assert all(t.pin == "" for t in registry.list_taps())

    def test_results_keep_target_order(self, sandbox, fake_pull):
        self._seed_pinned_taps(4)
        results, _failures = registry.update(force=True)
        # Completion order is whatever the thread pool decides; output order
        # is not allowed to be (same guarantee add_many's own test pins).
        assert list(results.keys()) == ["tap0", "tap1", "tap2", "tap3"]


class TestGitErrorLine:
    """gitutil._git_error — git states the cause first, then advises."""

    def test_prefers_the_first_fatal_line_over_the_hint_tail(self):
        # Real `git fetch` output for a missing remote. The last line is the
        # tail of a prose hint; the first names the bad path.
        text = ("fatal: '/nope' does not appear to be a git repository\n"
                "fatal: Could not read from remote repository.\n"
                "\n"
                "Please make sure you have the correct access rights\n"
                "and the repository exists.\n")
        assert gitutil._git_error(text) == (
            "fatal: '/nope' does not appear to be a git repository")

    def test_error_prefix_counts_too(self):
        assert gitutil._git_error("error: pathspec 'x' did not match\ntrailing\n") == (
            "error: pathspec 'x' did not match")

    def test_falls_back_to_last_line_without_a_marker(self):
        assert gitutil._git_error("something odd\nlast word\n") == "last word"

    def test_blank_output_is_named_rather_than_empty(self):
        assert gitutil._git_error("   \n\n") == "unknown error"

    def test_skips_blank_lines_when_falling_back(self):
        assert gitutil._git_error("only line\n\n\n") == "only line"


_OLD = {"installed_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z"}


class TestSourceChanged:
    """A lock row's recorded `tap_url` against the tap its name resolves to
    now: an untap + re-tap of another repo under the same name used to turn
    that repo's same-named skill into an "upgrade"."""

    def test_different_repository_is_changed(self):
        tap = registry.Tap(name="reg", url="/src/b/reg")
        assert registry.source_changed({"tap_url": "/src/a/reg"}, tap) is True

    def test_same_url_is_not_changed(self):
        tap = registry.Tap(name="reg", url="/src/a/reg")
        assert registry.source_changed({"tap_url": "/src/a/reg"}, tap) is False

    def test_another_spelling_of_one_remote_is_not_changed(self):
        tap = registry.Tap(name="o/r", url="https://github.com/O/R")
        assert registry.source_changed(
            {"tap_url": "git@github.com:o/r.git"}, tap) is False

    def test_another_host_is_changed(self):
        tap = registry.Tap(name="o/r", url="https://gitlab.com/o/r")
        assert registry.source_changed(
            {"tap_url": "https://github.com/o/r"}, tap) is True

    @pytest.mark.parametrize("lk", [{}, {"tap_url": ""}, {"tap_url": None}])
    def test_row_without_tap_url_keeps_legacy_behaviour(self, lk):
        tap = registry.Tap(name="reg", url="/src/b/reg")
        assert registry.source_changed(lk, tap) is False

    def test_row_older_than_its_tap_is_changed(self, sandbox):
        tap = registry.Tap(name="reg", url="/src/b/reg",
                           added_at="2026-01-02T00:00:01Z")
        assert registry.retapped_since(_OLD, tap) is True
        assert registry.source_changed(_OLD, tap) is True

    def test_recorded_url_outranks_the_tap_date(self, sandbox):
        tap = registry.Tap(name="reg", url="/src/b/reg",
                           added_at="2026-06-01T00:00:00Z")
        assert registry.source_changed(
            dict(_OLD, tap_url="/src/b/reg"), tap) is False

    @pytest.mark.parametrize("added", ["", "2026-01-02T00:00:00Z",
                                       "2026-01-01T12:00:00Z"])
    def test_tap_not_newer_than_the_row_is_the_same_source(self, added):
        # Same second as the last write, or before it, or never dated.
        tap = registry.Tap(name="reg", url="/src/b/reg", added_at=added)
        assert registry.retapped_since(_OLD, tap) is False

    def test_undated_row_is_not_judged(self):
        tap = registry.Tap(name="reg", url="/src/b/reg",
                           added_at="2026-06-01T00:00:00Z")
        assert registry.retapped_since({}, tap) is False

    def test_clone_at_the_rows_commit_is_the_same_source(self, sandbox,
                                                         monkeypatch):
        tap = registry.Tap(name="reg", url="/src/b/reg",
                           added_at="2026-06-01T00:00:00Z")
        heads = []
        monkeypatch.setattr(registry.gitutil, "head_commit",
                            lambda p: heads.append(p) or "c" * 40)
        assert registry.retapped_since(dict(_OLD, commit="c" * 40),
                                       tap) is False
        assert heads == [tap.path]
        assert registry.retapped_since(dict(_OLD, commit="d" * 40),
                                       tap) is True
