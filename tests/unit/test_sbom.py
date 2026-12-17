# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.sbom: the installed set as a CycloneDX 1.6 or SPDX 2.3 document.

Supply-chain tools ingest one of those two formats, and boost's lock already
records what they want — repository, commit and tree digest per item — so the
renderers are pure functions over lock rows. Every field a consumer keys on is
asserted whole, because a near-miss purl or a drifting serial number is a
document that parses and identifies nothing.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

from boost_cli.core import sbom
from boost_cli.errors import BoostError

COMMIT = "0123456789abcdef0123456789abcdef01234567"
SHA = "f" * 64
CREATED = "2024-05-06T07:08:09Z"


def _skill(name="brainstorming", url="https://github.com/Anthropics/Skills.git",
           scope="user", **entry):
    row = {"tap": "anthropics/skills", "version": "0.0.0", "commit": COMMIT,
           "source_dir": "skills/%s" % name, "sha256": SHA}
    row.update(entry)
    return sbom.Item("skill", name, scope, row, url)


def _rule(name="house-style", url="https://github.com/o/rules", **entry):
    row = {"tap": "o/rules", "version": "1.2.0", "commit": COMMIT,
           "source_file": "rules/%s.mdc" % name, "sha256": SHA}
    row.update(entry)
    return sbom.Item("rule", name, "user", row, url)


def _local(name="mine"):
    return sbom.Item("skill", name, "user",
                     {"tap": "local", "version": "0.0.0", "commit": "",
                      "source_dir": "/Users/someone/private/mine",
                      "sha256": SHA}, None)


# --- purl -------------------------------------------------------------------

class TestPurl:
    def test_a_github_tap_is_a_github_purl_at_the_commit_and_dir(self):
        assert sbom.purl(_skill()) == (
            "pkg:github/anthropics/skills@%s#skills/brainstorming" % COMMIT)

    @pytest.mark.parametrize("url", [
        "git@github.com:Anthropics/Skills.git",
        "ssh://git@github.com/Anthropics/Skills",
        "https://user:secret@github.com/Anthropics/Skills/",
        "http://GitHub.com/anthropics/skills",
        "https://github.com:443/Anthropics/Skills",
        "ssh://git@github.com:22/Anthropics/Skills.git",
    ])
    def test_every_spelling_of_a_github_remote_is_the_same_purl(self, url):
        assert sbom.purl(_skill(url=url)) == (
            "pkg:github/anthropics/skills@%s#skills/brainstorming" % COMMIT)

    def test_a_rule_locates_its_source_file(self):
        assert sbom.purl(_rule()) == (
            "pkg:github/o/rules@%s#rules/house-style.mdc" % COMMIT)

    def test_a_skill_at_the_repo_root_has_no_subpath(self):
        assert sbom.purl(_skill(source_dir=".")) == (
            "pkg:github/anthropics/skills@%s" % COMMIT)

    def test_no_commit_leaves_the_version_off(self):
        assert sbom.purl(_skill(commit="")) == (
            "pkg:github/anthropics/skills#skills/brainstorming")

    def test_subpath_segments_are_encoded_and_dot_segments_dropped(self):
        got = sbom.purl(_skill(source_dir="./skills/../my skill/"))
        assert got == "pkg:github/anthropics/skills@%s#skills/my%%20skill" % COMMIT

    def test_another_forge_is_a_generic_purl_naming_its_repository(self):
        got = sbom.purl(_skill(url="https://user:tok@GitLab.com/grp/sub/repo.git"))
        assert got == (
            "pkg:generic/grp/sub/repo@%s"
            "?vcs_url=git%%2Bhttps://gitlab.com/grp/sub/repo"
            "#skills/brainstorming" % COMMIT)
        assert "tok" not in got

    def test_a_scp_style_remote_on_another_forge_is_ssh(self):
        got = sbom.purl(_skill(url="git@git.example.com:team/repo.git"))
        assert got == ("pkg:generic/team/repo@%s"
                       "?vcs_url=git%%2Bssh://git.example.com/team/repo"
                       "#skills/brainstorming" % COMMIT)

    def test_a_github_url_that_is_not_owner_repo_is_generic(self):
        got = sbom.purl(_skill(url="https://github.com/o/r/extra"))
        assert got == ("pkg:generic/o/r/extra@%s"
                       "?vcs_url=git%%2Bhttps://github.com/o/r/extra"
                       "#skills/brainstorming" % COMMIT)

    def test_a_directory_tap_is_generic_by_tap_name_and_leaks_no_path(self):
        got = sbom.purl(_skill(url="/Users/someone/fixture-tap",
                               tap="fixture-tap"))
        assert got == "pkg:generic/fixture-tap@%s#skills/brainstorming" % COMMIT

    def test_a_file_url_is_a_directory_too(self):
        got = sbom.purl(_skill(url="file:///srv/regs/team", tap="team"))
        assert got == "pkg:generic/team@%s#skills/brainstorming" % COMMIT

    def test_an_unresolved_tap_url_falls_back_to_the_tap_name(self):
        got = sbom.purl(_skill(url=None, tap="owner/repo"))
        assert got == "pkg:generic/owner/repo@%s#skills/brainstorming" % COMMIT

    def test_a_row_with_no_tap_name_is_named_for_itself(self):
        got = sbom.purl(_skill(url=None, tap=""))
        assert got == "pkg:generic/brainstorming@%s#skills/brainstorming" % COMMIT

    def test_a_row_recording_no_path_has_no_subpath(self):
        item = sbom.Item("workflow", "w", "user",
                         {"tap": "o/r", "commit": COMMIT},
                         "https://github.com/o/r")
        assert sbom.purl(item) == "pkg:github/o/r@%s" % COMMIT

    def test_a_local_item_has_no_purl(self):
        assert sbom.purl(_local()) is None

    def test_a_url_import_is_located_by_its_source_url(self):
        item = _skill(url="https://github.com/o/r", tap="local",
                      source_url="https://github.com/o/r")
        assert sbom.purl(item) == (
            "pkg:github/o/r@%s#skills/brainstorming" % COMMIT)


class TestIsLocal:
    def test_a_path_import_is_local(self):
        assert sbom.is_local({"tap": "local", "source_url": ""})

    def test_an_adopted_row_is_local(self):
        assert sbom.is_local({"tap": "local", "commit": ""})

    def test_a_url_import_is_not(self):
        assert not sbom.is_local({"tap": "local", "source_url": "https://x/y"})

    def test_a_tap_that_happens_to_be_named_local_is_not(self):
        assert not sbom.is_local({"tap": "local", "tap_url": "/srv/local"})

    def test_a_tap_row_is_not(self):
        assert not sbom.is_local({"tap": "o/r"})


class TestVersion:
    def test_a_declared_version_wins(self):
        assert sbom.version_of({"version": "1.2.0", "commit": COMMIT}) == "1.2.0"

    def test_the_placeholder_version_falls_back_to_the_commit(self):
        assert sbom.version_of({"version": "0.0.0", "commit": COMMIT}) == COMMIT

    def test_a_missing_version_falls_back_to_the_commit(self):
        assert sbom.version_of({"commit": COMMIT}) == COMMIT

    def test_nothing_recorded_is_empty(self):
        assert sbom.version_of({"version": "0.0.0", "commit": ""}) == ""


# --- timestamps -------------------------------------------------------------

class TestCreated:
    def test_source_date_epoch_is_honoured(self):
        assert sbom.created_at({"SOURCE_DATE_EPOCH": "1700000000"}) == (
            "2023-11-14T22:13:20Z")

    def test_epoch_zero_is_a_time_not_unset(self):
        assert sbom.created_at({"SOURCE_DATE_EPOCH": "0"}) == (
            "1970-01-01T00:00:00Z")

    @pytest.mark.parametrize("env", [{}, {"SOURCE_DATE_EPOCH": ""},
                                     {"SOURCE_DATE_EPOCH": "  "}])
    def test_unset_is_now_in_utc(self, env):
        now = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
        assert sbom.created_at(env, now=now) == "2025-01-02T03:04:05Z"

    def test_unset_without_a_clock_reads_the_current_time(self):
        got = sbom.created_at({})
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", got)
        assert abs(datetime.strptime(got, "%Y-%m-%dT%H:%M:%SZ")
                   .replace(tzinfo=UTC).timestamp()
                   - datetime.now(UTC).timestamp()) < 60

    @pytest.mark.parametrize("raw", ["soon", "1.5", "99999999999999999999"])
    def test_a_malformed_epoch_is_refused_by_name(self, raw):
        with pytest.raises(BoostError) as exc:
            sbom.created_at({"SOURCE_DATE_EPOCH": raw})
        assert str(exc.value) == (
            "SOURCE_DATE_EPOCH is not a Unix timestamp: %r" % raw)
        assert exc.value.hint == (
            "unset it, or set it to whole seconds since 1970 "
            "(`date +%s` prints the current one)")


# --- CycloneDX ----------------------------------------------------------------

def _cdx(items, created=CREATED, version="1.2.3"):
    return sbom.cyclonedx(items, tool_version=version, created=created)


def _spdx(items, created=CREATED, version="1.2.3"):
    return sbom.spdx(items, tool_version=version, created=created)


UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
#: What one GitHub skill derives to — see the two stability tests.
SERIAL = "cac14652-4f66-56cf-81e2-ebdc733f7fac"
NAMESPACE_UUID = "b5154396-18ad-5944-90b5-a19707eeb4c3"


class TestCycloneDX:
    def test_document_header(self):
        doc = _cdx([_skill()])
        assert list(doc) == ["$schema", "bomFormat", "specVersion",
                             "serialNumber", "version", "metadata",
                             "components"]
        assert doc["$schema"] == "http://cyclonedx.org/schema/bom-1.6.schema.json"
        assert doc["bomFormat"] == "CycloneDX"
        assert doc["specVersion"] == "1.6"
        assert doc["version"] == 1
        assert re.fullmatch("urn:uuid:" + UUID, doc["serialNumber"])
        assert doc["metadata"] == {
            "timestamp": CREATED,
            "tools": {"components": [{"type": "application", "name": "boost",
                                      "version": "1.2.3"}]}}

    def test_a_tap_component_whole(self):
        [comp] = _cdx([_skill()])["components"]
        assert comp == {
            "type": "data",
            "bom-ref": "boost:skill:user:brainstorming",
            "name": "brainstorming",
            "version": COMMIT,
            "purl": "pkg:github/anthropics/skills@%s#skills/brainstorming"
                    % COMMIT,
            "properties": [{"name": "boost:kind", "value": "skill"},
                           {"name": "boost:scope", "value": "user"},
                           {"name": "boost:tree-sha256", "value": SHA}]}

    def test_a_local_component_is_flagged_and_has_no_purl(self):
        [comp] = _cdx([_local()])["components"]
        assert comp == {
            "type": "data",
            "bom-ref": "boost:skill:user:mine",
            "name": "mine",
            "properties": [{"name": "boost:kind", "value": "skill"},
                           {"name": "boost:scope", "value": "user"},
                           {"name": "boost:tree-sha256", "value": SHA},
                           {"name": "boost:local", "value": "true"}]}

    def test_a_row_without_a_digest_omits_the_property(self):
        [comp] = _cdx([_rule(sha256="")])["components"]
        assert comp["version"] == "1.2.0"
        assert [p["name"] for p in comp["properties"]] == [
            "boost:kind", "boost:scope"]

    def test_components_are_ordered_by_kind_name_then_scope(self):
        items = [_skill("zeta"), _rule("alpha"), _skill("alpha", scope="project"),
                 _skill("alpha"),
                 sbom.Item("workflow", "aaa", "user", {"tap": "o/r"}, None)]
        refs = [c["bom-ref"] for c in _cdx(items)["components"]]
        assert refs == ["boost:rule:user:alpha", "boost:skill:project:alpha",
                        "boost:skill:user:alpha", "boost:skill:user:zeta",
                        "boost:workflow:user:aaa"]

    def test_same_named_rows_order_by_source_then_commit(self):
        items = [_skill(commit="b" * 40), _skill(url="https://github.com/a/a"),
                 _skill(commit="a" * 40)]
        for given in (items, list(reversed(items))):
            # By the URL as recorded ("…/Anthropics/…" < "…/a/a"), then commit.
            assert [c["purl"] for c in _cdx(given)["components"]] == [
                "pkg:github/anthropics/skills@%s#skills/brainstorming" % ("a" * 40),
                "pkg:github/anthropics/skills@%s#skills/brainstorming" % ("b" * 40),
                "pkg:github/a/a@%s#skills/brainstorming" % COMMIT]

    def test_identical_rows_still_get_distinct_refs(self):
        refs = [c["bom-ref"] for c in _cdx([_skill(), _skill()])["components"]]
        assert refs == ["boost:skill:user:brainstorming",
                        "boost:skill:user:brainstorming-2"]

    def test_input_order_and_clock_do_not_change_the_components_or_serial(self):
        items = [_skill("b"), _rule("a"), _local("c")]
        one = _cdx(items, created="2020-01-01T00:00:00Z", version="1")
        two = _cdx(list(reversed(items)), created="2030-01-01T00:00:00Z",
                   version="2")
        assert one["components"] == two["components"]
        assert one["serialNumber"] == two["serialNumber"]

    def test_the_serial_is_a_stable_function_of_the_set(self):
        # Pinned: a change here re-identifies every SBOM boost ever wrote.
        assert _cdx([_skill()])["serialNumber"] == (
            "urn:uuid:%s" % SERIAL)

    def test_a_different_set_is_a_different_serial(self):
        base = _cdx([_skill()])["serialNumber"]
        assert _cdx([_skill(commit="f" * 40)])["serialNumber"] != base
        assert _cdx([_skill(), _rule()])["serialNumber"] != base
        assert _cdx([])["serialNumber"] != base

    def test_an_empty_set_is_a_valid_empty_bom(self):
        doc = _cdx([])
        assert doc["components"] == []
        assert re.fullmatch("urn:uuid:" + UUID, doc["serialNumber"])


# --- SPDX ---------------------------------------------------------------------

class TestSPDX:
    def test_document_header(self):
        doc = _spdx([_skill()])
        assert list(doc) == ["spdxVersion", "dataLicense", "SPDXID", "name",
                             "documentNamespace", "creationInfo", "packages",
                             "relationships"]
        assert doc["spdxVersion"] == "SPDX-2.3"
        assert doc["dataLicense"] == "CC0-1.0"
        assert doc["SPDXID"] == "SPDXRef-DOCUMENT"
        assert doc["name"] == "boost-installed"
        assert re.fullmatch(
            r"https://github\.com/jonnyeclectic/boost/sbom/spdx/"
            r"boost-installed-" + UUID, doc["documentNamespace"])
        assert doc["creationInfo"] == {"created": CREATED,
                                       "creators": ["Tool: boost-1.2.3"]}

    def test_a_tap_package_whole(self):
        doc = _spdx([_skill()])
        assert doc["packages"] == [{
            "SPDXID": "SPDXRef-skill-user-brainstorming",
            "name": "brainstorming",
            "versionInfo": COMMIT,
            "downloadLocation": "git+https://github.com/Anthropics/Skills@%s"
                                "#skills/brainstorming" % COMMIT,
            "filesAnalyzed": False,
            "externalRefs": [{
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator":
                    "pkg:github/anthropics/skills@%s#skills/brainstorming"
                    % COMMIT}],
            "annotations": [
                {"annotationType": "OTHER", "annotator": "Tool: boost-1.2.3",
                 "annotationDate": CREATED, "comment": "boost:kind=skill"},
                {"annotationType": "OTHER", "annotator": "Tool: boost-1.2.3",
                 "annotationDate": CREATED, "comment": "boost:scope=user"},
                {"annotationType": "OTHER", "annotator": "Tool: boost-1.2.3",
                 "annotationDate": CREATED,
                 "comment": "boost:tree-sha256=%s" % SHA}]}]
        assert doc["relationships"] == [{
            "spdxElementId": "SPDXRef-DOCUMENT",
            "relationshipType": "DESCRIBES",
            "relatedSpdxElement": "SPDXRef-skill-user-brainstorming"}]

    def test_a_local_package_has_no_location_and_is_flagged(self):
        [pkg] = _spdx([_local()])["packages"]
        assert pkg["downloadLocation"] == "NOASSERTION"
        assert "externalRefs" not in pkg
        assert "versionInfo" not in pkg
        assert [a["comment"] for a in pkg["annotations"]] == [
            "boost:kind=skill", "boost:scope=user",
            "boost:tree-sha256=%s" % SHA, "boost:local=true"]

    def test_a_directory_tap_has_a_purl_but_no_download_location(self):
        [pkg] = _spdx([_skill(url="/Users/someone/fixture-tap",
                              tap="fixture-tap")])["packages"]
        assert pkg["downloadLocation"] == "NOASSERTION"
        assert pkg["externalRefs"][0]["referenceLocator"] == (
            "pkg:generic/fixture-tap@%s#skills/brainstorming" % COMMIT)

    def test_github_over_ssh_downloads_over_https_as_spelled(self):
        [pkg] = _spdx([_skill(url="git@github.com:Xo/RepX.git/")])["packages"]
        assert pkg["downloadLocation"] == (
            "git+https://github.com/Xo/RepX@%s#skills/brainstorming" % COMMIT)

    def test_another_forge_downloads_from_its_remote(self):
        [pkg] = _spdx([_skill(url="git@git.example.com:team/repo.git",
                              source_dir=".", commit="")])["packages"]
        assert pkg["downloadLocation"] == "git+ssh://git.example.com/team/repo"

    def test_spdx_ids_are_sanitized_and_kept_unique(self):
        items = [_skill("a_b"), _skill("a-b"), _skill("a.b c")]
        ids = [p["SPDXID"] for p in _spdx(items)["packages"]]
        # Sorted by name: "a-b" < "a.b c" < "a_b", and "a_b" is the repeat.
        assert ids == ["SPDXRef-skill-user-a-b", "SPDXRef-skill-user-a.b-c",
                       "SPDXRef-skill-user-a-b-2"]
        rel = [r["relatedSpdxElement"] for r in _spdx(items)["relationships"]]
        assert rel == ids

    def test_input_order_does_not_change_the_document(self):
        items = [_skill("b"), _rule("a"), _local("c")]
        assert _spdx(items) == _spdx(list(reversed(items)))

    def test_the_namespace_is_a_stable_function_of_the_set(self):
        assert _spdx([_skill()])["documentNamespace"] == (
            "https://github.com/jonnyeclectic/boost/sbom/spdx/"
            "boost-installed-%s" % NAMESPACE_UUID)

    def test_the_namespace_follows_the_content_not_the_clock(self):
        a = _spdx([_skill()], created="2020-01-01T00:00:00Z")
        b = _spdx([_skill()], created="2030-01-01T00:00:00Z")
        assert a["documentNamespace"] == b["documentNamespace"]
        assert _spdx([_rule()])["documentNamespace"] != a["documentNamespace"]

    def test_an_empty_set_is_a_valid_empty_document(self):
        doc = _spdx([])
        assert (doc["packages"], doc["relationships"]) == ([], [])


# --- render -------------------------------------------------------------------

class TestRender:
    @pytest.mark.parametrize("fmt, build", [("cyclonedx", sbom.cyclonedx),
                                            ("spdx", sbom.spdx)])
    def test_render_is_indented_json_with_a_newline(self, fmt, build):
        items = [_skill(), _local()]
        text = sbom.render(fmt, items, tool_version="9", created=CREATED)
        doc = build(items, tool_version="9", created=CREATED)
        assert text == json.dumps(doc, indent=2) + "\n"

    def test_formats_are_the_two_the_flag_offers(self):
        assert sbom.FORMATS == ("cyclonedx", "spdx")
        assert sbom.LABELS == {"cyclonedx": "CycloneDX 1.6",
                               "spdx": "SPDX 2.3"}

    def test_an_unknown_format_is_refused(self):
        with pytest.raises(ValueError) as exc:
            sbom.render("xml", [], tool_version="9", created=CREATED)
        assert str(exc.value) == "unknown SBOM format: 'xml'"
