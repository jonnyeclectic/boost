# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a `boost tap` that fails leaves what was already in repos/.

`add` and `_clone_one` cleared `repos/<name>` before they cloned, so a clone
that failed cost the directory it was going to replace: the only copy of a
remote that had since gone, or the very clone being tapped.
"""
from __future__ import annotations

import subprocess

import pytest

from boost_cli.core import config, gitutil, paths, policy, registry, util
from boost_cli.errors import BoostError

SHA = "a" * 40


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True, text=True)


def _repo(path):
    (path / "skills" / "a").mkdir(parents=True)
    _git("init", "-q", cwd=path)
    _git("config", "user.email", "t@test", cwd=path)
    _git("config", "user.name", "T", cwd=path)
    (path / "skills" / "a" / "SKILL.md").write_text(
        "---\nname: a\ndescription: A skill\n---\nx\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "add a", cwd=path)
    return path


def _old_clone(name):
    """An unlisted directory where tap ``name`` would be cloned."""
    path = registry.Tap(name=name, url="").path
    path.mkdir(parents=True)
    (path / "NOTES.txt").write_text("mine", encoding="utf-8")
    return path


def _repos():
    return sorted(p.name for p in paths.repos_dir().iterdir())


def _single(spec, at=None):
    with pytest.raises(BoostError) as ei:
        registry.add(spec, at=at)
    return ei.value.message


def _batch(spec, at=None):
    name = registry.parse_spec(spec)[0]
    [res] = registry.add_many([spec], pins={name: at} if at else None)
    assert res["ok"] is False
    return res["error"]


both = pytest.mark.parametrize("tap", [_single, _batch])


@both
class TestAFailedTapKeepsTheOldDirectory:
    def _kept(self, old):
        assert (old / "NOTES.txt").read_text(encoding="utf-8") == "mine"
        assert _repos() == [old.name]
        assert config.get("taps") == []

    def test_a_clone_that_fails(self, sandbox, tmp_path, monkeypatch, tap):
        old = _old_clone("kit")
        src = _repo(tmp_path / "kit")

        def gone(url, dest, **_kw):
            dest.mkdir()
            raise BoostError("git clone failed: gone")
        monkeypatch.setattr(gitutil, "clone_shallow", gone)
        assert tap(str(src)) == "git clone failed: gone"
        self._kept(old)

    def test_a_pin_that_cannot_be_checked_out(self, sandbox, tmp_path,
                                              monkeypatch, tap):
        old = _old_clone("kit")
        src = _repo(tmp_path / "kit")

        def refuse(repo, sha):
            assert repo.name == "kit.boost-reclone"
            raise BoostError("not our ref")
        monkeypatch.setattr(gitutil, "checkout_commit", refuse)
        assert tap(str(src), SHA) == "not our ref"
        self._kept(old)

    def test_a_signature_the_policy_refuses(self, sandbox, tmp_path,
                                            monkeypatch, tap):
        old = _old_clone("kit")
        src = _repo(tmp_path / "kit")
        monkeypatch.setattr(policy, "tap_signing_verdict",
                            lambda path, **_kw: (["unsigned"], None))
        monkeypatch.setattr(policy, "check_tap_signing",
                            lambda path: ["unsigned"])
        assert "failed provenance policy: unsigned" in tap(str(src))
        self._kept(old)

    @pytest.mark.parametrize("fails_on", [1, 2])
    def test_a_swap_that_fails_puts_it_back(self, sandbox, tmp_path,
                                            monkeypatch, tap, fails_on):
        old = _old_clone("kit")
        src = _repo(tmp_path / "kit")
        real, calls = registry.os.replace, []

        def replace(a, b):
            # Only the directory moves; config.json's own write is not one.
            if registry.RECLONE_SUFFIX in str(a) + str(b):
                calls.append(b)
                if len(calls) == fails_on:
                    raise OSError("busy")
            return real(a, b)
        monkeypatch.setattr(registry.os, "replace", replace)
        assert tap(str(src)) == ("could not move the new clone into %s"
                                 % paths.tilde(old))
        self._kept(old)


class TestTheSwap:
    def test_success_replaces_the_old_directory_whole(self, sandbox, tmp_path):
        old = _old_clone("kit")
        tap = registry.add(str(_repo(tmp_path / "kit")))
        assert tap.path == old
        assert (old / "skills" / "a" / "SKILL.md").is_file()
        assert not (old / "NOTES.txt").exists()
        assert _repos() == ["kit"]

    def test_batch_success_replaces_it_too(self, sandbox, tmp_path):
        old = _old_clone("kit")
        [res] = registry.add_many([str(_repo(tmp_path / "kit"))])
        assert res["ok"] is True
        assert not (old / "NOTES.txt").exists()
        assert _repos() == ["kit"]

    def test_an_interrupt_mid_swap_puts_the_old_directory_back(
            self, sandbox, monkeypatch):
        old = _old_clone("kit")
        staging = old.with_name("kit.boost-reclone")
        staging.mkdir()
        real = registry.os.replace

        def replace(a, b):
            if a == staging:
                raise KeyboardInterrupt
            return real(a, b)
        monkeypatch.setattr(registry.os, "replace", replace)
        with pytest.raises(KeyboardInterrupt):
            registry._swap_in(staging, old, "retry")
        assert (old / "NOTES.txt").is_file()

    def test_what_a_kill_mid_swap_leaves_is_not_offered_as_a_tap(
            self, sandbox, tmp_path):
        # Old directory set aside, new one not yet in place: the next tap
        # clears both leftovers and lands.
        src = _repo(tmp_path / "kit")
        path = registry.Tap(name="kit", url="").path
        paths.repos_dir().mkdir(parents=True)
        aside = registry._aside(path)
        _git("clone", "-q", str(src), str(aside), cwd=tmp_path)
        _git("clone", "-q", str(src), str(path) + registry.RECLONE_SUFFIX,
             cwd=tmp_path)
        assert registry.unlisted_clones() == []
        registry.add(str(src))
        assert _repos() == ["kit"]

    def test_an_interrupted_clone_leaves_no_staging(self, sandbox, tmp_path,
                                                    monkeypatch):
        old = _old_clone("kit")

        def stop(*_a, **_k):
            raise KeyboardInterrupt
        monkeypatch.setattr(policy, "tap_signing_verdict", stop)
        with pytest.raises(KeyboardInterrupt):
            registry.add(str(_repo(tmp_path / "kit")))
        assert (old / "NOTES.txt").is_file()
        assert _repos() == ["kit"]

    def test_an_old_directory_that_will_not_delete_is_not_a_failed_tap(
            self, sandbox, tmp_path, monkeypatch):
        path = _old_clone("kit")
        aside, real = registry._aside(path), util.remove_path

        def remove(p):
            if p == aside and aside.exists():
                raise OSError("busy")
            return real(p)
        monkeypatch.setattr(util, "remove_path", remove)
        registry.add(str(_repo(tmp_path / "kit")))
        assert (path / "skills").is_dir()
        assert [t.name for t in registry.list_taps()] == ["kit"]


class TestASourceInsideReposDir:
    def _tapped(self, tmp_path):
        src = _repo(tmp_path / "kit")
        tap = registry.add(str(src))
        (tap.path / "NOTES.txt").write_text("mine", encoding="utf-8")
        return src, tap

    def test_a_taps_own_clone_is_refused_naming_the_tap(self, sandbox,
                                                        tmp_path):
        _src, tap = self._tapped(tmp_path)
        with pytest.raises(BoostError) as ei:
            registry.add(str(tap.path))
        assert ei.value.message == (
            "%s is boost's own clone of tap kit, not a source to tap"
            % paths.tilde(tap.path))
        assert ei.value.hint == "run `boost update kit` to refresh it"
        [res] = registry.add_many([str(tap.path)])
        assert res["ok"] is False and "skipped" not in res
        assert res["error"] == ei.value.message
        assert (tap.path / "NOTES.txt").is_file()
        assert _repos() == ["kit"]

    def test_the_single_spec_command_refuses_it(self, sandbox, tmp_path,
                                                monkeypatch, boost):
        _src, tap = self._tapped(tmp_path)
        monkeypatch.chdir(tap.path)
        res = boost("tap", ".", expect=1)
        assert "boost's own clone of tap kit" in " ".join(res.err.split())
        res = boost("tap", "--dry-run", ".", expect=1)
        assert "would not tap kit" in res.out + res.err
        assert (tap.path / "NOTES.txt").is_file()

    def test_an_unlisted_clone_names_its_origin(self, sandbox, tmp_path):
        src, tap = self._tapped(tmp_path)
        config.save({"taps": []})
        with pytest.raises(BoostError) as ei:
            registry.add(str(tap.path))
        assert ei.value.message == (
            "%s is a clone boost made, which no configured tap lists, not a "
            "source to tap" % paths.tilde(tap.path))
        assert ei.value.hint == ("run `boost tap %s` to re-add it"
                                 % util.shell_arg(str(src.resolve())))
        assert (tap.path / "NOTES.txt").is_file()

    def test_an_unlisted_clone_with_no_origin_gets_words(self, sandbox):
        clone = _repo(paths.repos_dir() / "lost")
        with pytest.raises(BoostError) as ei:
            registry.add(str(clone))
        assert ei.value.hint == registry.readd_hint(clone, "")

    def test_a_directory_beside_repos_is_an_ordinary_source(self, sandbox):
        src = _repo(paths.boost_home() / "repos-mine")
        assert registry.add(str(src)).name == "repos-mine"

    def test_a_remote_is_not_asked(self, sandbox):
        assert registry._inside_repos("https://github.com/o/r") is None
        assert registry._inside_repos(str(paths.repos_dir())) is None


class TestWhatAKilledSwapSetAside:
    """The old directory, parked, with nothing at the tap's own path."""

    def _parked(self):
        path = _old_clone("kit")
        path.rename(registry._aside(path))
        return path

    @both
    def test_a_tap_that_then_fails_puts_it_back(self, sandbox, tmp_path,
                                                monkeypatch, tap):
        path = self._parked()

        def gone(*_a, **_k):
            raise BoostError("git clone failed: gone")
        monkeypatch.setattr(gitutil, "clone_shallow", gone)
        assert tap(str(_repo(tmp_path / "kit"))) == "git clone failed: gone"
        assert (path / "NOTES.txt").read_text(encoding="utf-8") == "mine"
        assert _repos() == ["kit"]

    def test_it_never_replaces_what_is_at_the_path(self, sandbox, tmp_path,
                                                   monkeypatch):
        path = self._parked()
        path.mkdir()
        (path / "new.txt").write_text("new", encoding="utf-8")

        def gone(*_a, **_k):
            raise BoostError("gone")
        monkeypatch.setattr(gitutil, "clone_shallow", gone)
        _single(str(_repo(tmp_path / "kit")))
        assert [p.name for p in path.iterdir()] == ["new.txt"]
