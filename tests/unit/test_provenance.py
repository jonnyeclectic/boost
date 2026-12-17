# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: core/provenance.py — trusted-key store & tap verification."""
from __future__ import annotations

from boost_cli.core import jsonstate, paths, provenance

# ── trusted-key store ────────────────────────────────────────────────────

def test_empty_store_reads_as_no_keys(sandbox):
    assert provenance.trusted_keys() == []


def test_add_and_list_trusted_key(sandbox, signer):
    rec = provenance.add_trusted_key("acme", signer.public_key_text())
    assert rec["name"] == "acme"
    assert rec["fingerprint"] == "1122334455667788"
    names = [k["name"] for k in provenance.trusted_keys()]
    assert names == ["acme"]


def test_adding_same_name_replaces_not_duplicates(sandbox, signer):
    provenance.add_trusted_key("acme", signer.public_key_text())
    provenance.add_trusted_key("acme", signer.public_key_text())
    assert len(provenance.trusted_keys()) == 1


def _inline_key(key_id: bytes, key: bytes) -> str:
    import base64
    return base64.b64encode(b"Ed" + key_id + key).decode()


def test_same_key_under_a_second_name_is_refused(sandbox, signer):
    # Two names for one key: `trust remove acme` reported a revocation while
    # the key, still stored as acme2, went on verifying taps.
    import pytest

    from boost_cli.errors import BoostError
    provenance.add_trusted_key("acme", signer.public_key_text())
    with pytest.raises(BoostError) as exc:
        provenance.add_trusted_key("acme2", signer.public_key_text())
    assert exc.value.message == ("key 1122334455667788 is already trusted "
                                 "as acme")
    assert exc.value.hint == ("one key, one name: `boost trust remove acme` "
                              "first to rename it")
    assert [k["name"] for k in provenance.trusted_keys()] == ["acme"]


def test_same_fingerprint_with_other_key_bytes_is_refused(sandbox):
    # The key id is what `trust list` shows and what a signature names, so a
    # second key claiming a trusted id is refused even if its bits differ.
    import pytest

    from boost_cli.errors import BoostError
    provenance.add_trusted_key("acme", _inline_key(b"\x07" * 8, b"\x01" * 32))
    with pytest.raises(BoostError, match="already trusted as acme"):
        provenance.add_trusted_key("acme2",
                                   _inline_key(b"\x07" * 8, b"\x02" * 32))


def test_a_different_key_under_a_second_name_is_kept(sandbox, signer):
    provenance.add_trusted_key("acme", signer.public_key_text())
    rec = provenance.add_trusted_key(
        "bob", _inline_key(b"\x09" * 8, b"\x03" * 32))
    assert rec["fingerprint"] == "0909090909090909"
    assert [k["name"] for k in provenance.trusted_keys()] == ["acme", "bob"]


def test_parses_as_public_key_accepts_keys_with_a_slash(signer):
    import base64
    slashed = base64.b64encode(b"Ed" + b"\xff" * 8 + b"\x01" * 32).decode()
    assert "/" in slashed
    assert provenance.parses_as_public_key(slashed) is True
    assert provenance.parses_as_public_key(signer.public_key_text()) is True


def test_parses_as_public_key_rejects_paths_and_garbage():
    assert provenance.parses_as_public_key("keys/acme.pub") is False
    assert provenance.parses_as_public_key("") is False
    assert provenance.parses_as_public_key("not-a-key") is False


def test_add_rejects_garbage_key(sandbox):
    from boost_cli.errors import BoostError
    try:
        provenance.add_trusted_key("bad", "this is not a key")
    except BoostError:
        pass
    else:  # pragma: no cover - failure path
        raise AssertionError("expected BoostError")


def test_add_rejects_blank_name(sandbox, signer):
    from boost_cli.errors import BoostError
    try:
        provenance.add_trusted_key("   ", signer.public_key_text())
    except BoostError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected BoostError")


def test_remove_trusted_key(sandbox, signer):
    provenance.add_trusted_key("acme", signer.public_key_text())
    assert provenance.remove_trusted_key("acme") is True
    assert provenance.trusted_keys() == []


def test_remove_missing_key_returns_false(sandbox):
    assert provenance.remove_trusted_key("nope") is False


def test_corrupt_store_reads_as_empty(sandbox):
    paths.ensure_dirs()
    paths.trusted_keys_path().write_text("{not json", encoding="utf-8")
    assert provenance.trusted_keys() == []


def test_non_list_store_reads_as_empty(sandbox):
    paths.ensure_dirs()
    paths.trusted_keys_path().write_text('{"name": "x"}', encoding="utf-8")
    assert provenance.trusted_keys() == []


# ── store_error: an empty view is not always an empty store ─────────────

def test_store_error_none_when_missing_or_readable(sandbox, signer):
    assert provenance.store_error() is None
    provenance.add_trusted_key("acme", signer.public_key_text())
    assert provenance.store_error() is None


def test_store_error_names_a_corrupt_store_and_its_repair(sandbox):
    paths.ensure_dirs()
    p = paths.trusted_keys_path()
    p.write_text('[{"name": "old", "key": "k"}', encoding="utf-8")
    # The parser's own wording sits inside `read`; boost owns the rest.
    read = jsonstate.read_list(p)[1]
    assert read.startswith("%s: invalid JSON (" % p)
    assert provenance.store_error() == (
        "%s — boost reads it as no trusted keys, so no signed tap verifies; "
        "repair it, or re-add each key with `boost trust add <name> <key>` "
        "(the first add moves this file aside)" % read)


def test_store_error_names_a_non_list_store(sandbox):
    paths.ensure_dirs()
    p = paths.trusted_keys_path()
    p.write_text('{"name": "x"}', encoding="utf-8")
    assert provenance.store_error().startswith(
        "%s: expected a JSON array, found dict — boost reads it as no "
        "trusted keys" % p)


def test_store_error_for_an_unreadable_store_names_that_repair(sandbox):
    # `trust add` will not write over a file it cannot read, so "the first
    # add moves it aside" would be false here; the repair is the read.
    paths.ensure_dirs()
    p = paths.trusted_keys_path()
    p.mkdir()
    read = jsonstate.read_list(p)[1]
    assert isinstance(read, jsonstate.Unreadable)
    assert provenance.store_error() == (
        "%s — boost reads it as no trusted keys, so no signed tap verifies; "
        "move the directory %s aside (it is not a file)" % (read, p))


# ── verify_dir ───────────────────────────────────────────────────────────

def test_unsigned_when_no_signature(sandbox, tmp_path):
    clone = tmp_path / "clone"
    clone.mkdir()
    r = provenance.verify_dir(clone)
    assert r.status == provenance.UNSIGNED and not r.ok


def test_verified_with_trusted_key(sandbox, signer, tmp_path):
    provenance.add_trusted_key("acme", signer.public_key_text())
    clone = tmp_path / "clone"
    clone.mkdir()
    signer.write_signed(clone, manifest=b"boost-tap v1\n")
    r = provenance.verify_dir(clone)
    assert r.ok and r.status == provenance.VERIFIED
    assert r.key_name == "acme" and r.fingerprint == "1122334455667788"


def test_verified_prehashed_manifest(sandbox, signer, tmp_path):
    provenance.add_trusted_key("acme", signer.public_key_text())
    clone = tmp_path / "clone"
    clone.mkdir()
    signer.write_signed(clone, manifest=b"big\n", prehash=True)
    assert provenance.verify_dir(clone).ok


def test_untrusted_when_key_not_registered(sandbox, signer, tmp_path):
    clone = tmp_path / "clone"
    clone.mkdir()
    signer.write_signed(clone)                    # signed, but no key added
    r = provenance.verify_dir(clone)
    assert r.status == provenance.UNTRUSTED and not r.ok
    assert r.fingerprint == "1122334455667788"    # still reports whose key


def test_invalid_when_trusted_keys_content_tampered(sandbox, signer, tmp_path):
    """A manifest edited after a TRUSTED key signed it is INVALID, not merely
    UNTRUSTED — the signature's key id still matches a trusted key, so this is
    the tampering `trust verify` exists to catch, not an unknown signer."""
    provenance.add_trusted_key("acme", signer.public_key_text())
    clone = tmp_path / "clone"
    clone.mkdir()
    signer.write_signed(clone, manifest=b"original\n")
    (clone / provenance.SIGNED_FILE).write_bytes(b"tampered\n")
    r = provenance.verify_dir(clone)
    assert r.status == provenance.INVALID and not r.ok
    assert r.key_name == "acme"
    assert r.fingerprint == "1122334455667788"


def test_untrusted_when_content_tampered_and_key_unknown(sandbox, signer, tmp_path):
    """Tampering under a key that was never trusted stays UNTRUSTED — there is
    no trusted key to blame, so it reads as an unrecognised signer."""
    clone = tmp_path / "clone"
    clone.mkdir()
    signer.write_signed(clone, manifest=b"original\n")
    (clone / provenance.SIGNED_FILE).write_bytes(b"tampered\n")
    r = provenance.verify_dir(clone)
    assert r.status == provenance.UNTRUSTED
    assert r.fingerprint == "1122334455667788"


def test_invalid_when_signature_present_but_manifest_missing(sandbox, signer, tmp_path):
    clone = tmp_path / "clone"
    clone.mkdir()
    signer.write_signed(clone)
    (clone / provenance.SIGNED_FILE).unlink()
    assert provenance.verify_dir(clone).status == provenance.INVALID


def test_invalid_when_signature_malformed(sandbox, tmp_path):
    clone = tmp_path / "clone"
    (clone / ".boost").mkdir(parents=True)
    (clone / provenance.SIGNED_FILE).write_bytes(b"x\n")
    (clone / provenance.SIGNATURE_FILE).write_text("garbage", encoding="utf-8")
    assert provenance.verify_dir(clone).status == provenance.INVALID


def test_add_over_a_corrupt_store_quarantines_it(sandbox, signer, capsys):
    # The reader sees a truncated store as empty, so `trust add` used to
    # write one key over every key still sitting in the damaged file.
    paths.ensure_dirs()
    p = paths.trusted_keys_path()
    p.write_text('[{"name": "old", "key": "k"}', encoding="utf-8")
    provenance.add_trusted_key("acme", signer.public_key_text())
    moved = p.with_name(p.name + ".corrupt")
    assert moved.read_text(encoding="utf-8") == '[{"name": "old", "key": "k"}'
    assert [k["name"] for k in provenance.trusted_keys()] == ["acme"]
    err = capsys.readouterr().err
    assert "%s was corrupt and has been moved to %s" % (p, moved) in err


def test_add_over_a_valid_store_keeps_no_quarantine(sandbox, signer, capsys):
    provenance.add_trusted_key("acme", signer.public_key_text())
    provenance.add_trusted_key("beta", _inline_key(b"\x09" * 8, b"\x03" * 32))
    p = paths.trusted_keys_path()
    assert not p.with_name(p.name + ".corrupt").exists()
    assert sorted(k["name"] for k in provenance.trusted_keys()) == [
        "acme", "beta"]
    assert "corrupt" not in capsys.readouterr().err
