# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The installed set as a CycloneDX 1.6 or SPDX 2.3 JSON SBOM.

Supply-chain inventories ingest one of those two formats, and every lock row
already carries what they key on: the repository an item came from, the
commit it was installed at, the path inside that repository and boost's own
digest of the installed copy. So this module is pure — it renders rows the
caller read from the user and project locks, and reads nothing itself.

A component is the *item*, located inside its repository: a GitHub tap is
``pkg:github/<owner>/<repo>@<commit>#<path>``, any other tap a
``pkg:generic`` purl named for its repository, and an item with no tap behind
it (a path import, an adopted store directory) has no purl at all and is
flagged ``boost:local`` instead — inventing a locator for it would point a
scanner at nothing.

Output is deterministic: components are sorted, and the serial number and
document namespace are derived from the components, so the same installed set
always yields the same identity. Only the timestamp moves, and
``SOURCE_DATE_EPOCH`` pins that (:func:`created_at`).
"""
from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, NamedTuple
from urllib.parse import quote

from ..errors import BoostError

FORMATS = ("cyclonedx", "spdx")
#: What each format is called where a person reads it.
LABELS = {"cyclonedx": "CycloneDX 1.6", "spdx": "SPDX 2.3"}

#: The root every derived identifier hangs off. It names boost, not the user:
#: an SBOM is shared, so nothing machine-specific belongs in its identity.
NAMESPACE = "https://github.com/jonnyeclectic/boost/sbom/"

_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_SPDX_ID_UNSAFE = re.compile(r"[^A-Za-z0-9.]+")
#: The version an unversioned item records; it says nothing, so the commit
#: stands in for it.
_PLACEHOLDER_VERSION = "0.0.0"


class Item(NamedTuple):
    """One installed item: what it is, where it is installed, its lock row.

    ``url`` is the repository it came from as the caller resolved it (the
    row's ``tap_url``, or the configured tap's), or None when nothing names
    one. It is ignored for a local item (:func:`is_local`).
    """

    kind: str
    name: str
    scope: str
    entry: Mapping[str, Any]
    url: str | None = None


def is_local(entry: Mapping[str, Any]) -> bool:
    """Whether ``entry`` has no repository behind it.

    A path import or an adopted store directory: tap ``local`` with no
    ``source_url``. A URL import shares the tap name but records its repo,
    and a real tap may be named ``local`` — its row records a ``tap_url``.
    """
    return (entry.get("tap") == "local" and not entry.get("source_url")
            and not entry.get("tap_url"))


def version_of(entry: Mapping[str, Any]) -> str:
    """The item's declared version, else the commit it was installed at.

    Most items declare none and record ``0.0.0``; a document where every
    component is ``0.0.0`` distinguishes nothing, so the commit stands in.
    ``""`` when the row records neither.
    """
    declared = str(entry.get("version") or "")
    if declared and declared != _PLACEHOLDER_VERSION:
        return declared
    return str(entry.get("commit") or "")


def created_at(env: Mapping[str, str],
               now: datetime | None = None) -> str:
    """The document's creation time, ``YYYY-MM-DDTHH:MM:SSZ``.

    ``SOURCE_DATE_EPOCH`` when set (the reproducible-builds convention), so
    two runs over one installed set are byte-identical; else ``now`` (default:
    the current UTC time). A malformed epoch is refused rather than
    replaced by the clock — that would quietly defeat the reason it was set.
    """
    raw = env.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw:
        return _stamp(now or datetime.now(UTC))
    try:
        when = datetime.fromtimestamp(int(raw), UTC)
    except (ValueError, OverflowError, OSError):
        raise BoostError(
            "SOURCE_DATE_EPOCH is not a Unix timestamp: %r" % raw,
            hint="unset it, or set it to whole seconds since 1970 "
                 "(`date +%s` prints the current one)") from None
    return _stamp(when)


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


# --- locating an item -------------------------------------------------------

class _Remote(NamedTuple):
    scheme: str
    host: str
    path: str


def _remote(url: str | None) -> _Remote | None:
    """The scheme, host and repository path of a remote git URL.

    None for a local path or a ``file://`` URL: a directory on this machine
    locates nothing for whoever reads the SBOM. Credentials are dropped —
    an SBOM is meant to be shared — and so are a trailing slash and ``.git``.
    """
    if not url:
        return None
    if url.startswith("git@"):
        host, _, path = url[len("git@"):].partition(":")
        scheme = "ssh"
    else:
        match = _SCHEME.match(url)
        if match is None:
            return None
        scheme = url[:match.end() - 3].lower()
        if scheme == "file":
            return None
        authority, _, path = url[match.end():].partition("/")
        host = authority.rpartition("@")[2]
    return _Remote(scheme, host.lower(),
                   path.strip("/").removesuffix(".git"))


def _github(remote: _Remote | None) -> tuple[str, str] | None:
    """``(owner, repo)`` as spelled, when ``remote`` is on github.com.

    On any port: ``ssh://git@github.com:22/o/r`` is the same repository.
    """
    if remote is None or remote.host.partition(":")[0] != "github.com":
        return None
    owner, _, repo = remote.path.partition("/")
    return (owner, repo) if owner and repo and "/" not in repo else None


def _segments(path: str) -> list[str]:
    """``path``'s segments, without empty, ``.`` and ``..`` ones."""
    return [s for s in path.split("/") if s not in ("", ".", "..")]


def _encode(segments: Iterable[str]) -> str:
    return "/".join(quote(s, safe="") for s in segments)


def _subpath(item: Item) -> str:
    """The item's path inside its repository, purl-encoded; ``""`` at root."""
    entry = item.entry
    raw = str(entry.get("source_dir") or entry.get("source_file") or "")
    return _encode(_segments(raw))


def _version_part(item: Item) -> str:
    commit = str(item.entry.get("commit") or "")
    return "@" + quote(commit, safe="") if commit else ""


def _subpath_part(item: Item) -> str:
    sub = _subpath(item)
    return "#" + sub if sub else ""


def purl(item: Item) -> str | None:
    """The package URL of ``item``, or None for a local one.

    The package is the repository and the subpath the item inside it, so two
    items from one tap at one commit share everything before the ``#``.
    """
    if is_local(item.entry):
        return None
    remote = _remote(item.url)
    gh = _github(remote)
    if gh is not None:
        # purl-spec: a github namespace and name are case-blind, lowercased.
        head = "pkg:github/" + _encode(p.lower() for p in gh)
        return head + _version_part(item) + _subpath_part(item)
    # A directory tap, or a row whose tap nothing resolves any more: the
    # tap's own name is all that identifies the repository.
    name = ((_segments(remote.path) if remote else [])
            or _segments(str(item.entry.get("tap") or "")) or [item.name])
    qualifiers = ("?vcs_url=" + quote(_vcs(remote), safe=":/")
                  if remote else "")
    return ("pkg:generic/" + _encode(name) + _version_part(item) + qualifiers
            + _subpath_part(item))


def _vcs(remote: _Remote) -> str:
    """``git+<scheme>://<host>/<path>``, the purl/SPDX VCS locator form."""
    return "git+%s://%s/%s" % (remote.scheme, remote.host, remote.path)


def download_location(item: Item) -> str:
    """SPDX's ``downloadLocation``: a VCS locator, else ``NOASSERTION``."""
    if is_local(item.entry):
        return "NOASSERTION"
    remote = _remote(item.url)
    gh = _github(remote)
    if gh is not None:
        # The repository's own spelling: a locator is fetched, not compared.
        vcs = "git+https://github.com/%s/%s" % gh
    elif remote is not None:
        vcs = _vcs(remote)
    else:
        return "NOASSERTION"
    return vcs + _version_part(item) + _subpath_part(item)


# --- documents --------------------------------------------------------------

def _sorted(items: Iterable[Item]) -> list[Item]:
    return sorted(items, key=lambda i: (
        i.kind, i.name, i.scope, i.url or "", str(i.entry.get("commit") or ""),
        _subpath(i)))


def _unique(ids: Iterable[str]) -> list[str]:
    """``ids`` in order, a repeat suffixed ``-2``, ``-3``… to stay unique."""
    taken: set[str] = set()
    out = []
    for base in ids:
        cand, n = base, 1
        while cand in taken:
            n += 1
            cand = "%s-%d" % (base, n)
        taken.add(cand)
        out.append(cand)
    return out


def _properties(item: Item) -> list[tuple[str, str]]:
    props = [("boost:kind", item.kind), ("boost:scope", item.scope)]
    digest = str(item.entry.get("sha256") or "")
    if digest:
        props.append(("boost:tree-sha256", digest))
    if is_local(item.entry):
        props.append(("boost:local", "true"))
    return props


def _derived_uuid(what: str, rows: list[Item]) -> str:
    """A UUID that names exactly what ``rows`` describe, and nothing else.

    Not the clock and not boost's version: the same installed set exported
    twice is the same document, which is what lets a consumer de-duplicate.
    """
    described = [[i.kind, i.scope, i.name, version_of(i.entry), purl(i),
                  download_location(i), _properties(i)] for i in rows]
    canonical = json.dumps(described, separators=(",", ":"))
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          NAMESPACE + what + "/" + canonical))


def cyclonedx(items: Iterable[Item], *, tool_version: str,
              created: str) -> dict:
    """A CycloneDX 1.6 BOM of ``items``, one ``data`` component each."""
    rows = _sorted(items)
    refs = _unique("boost:%s:%s:%s" % (i.kind, i.scope, i.name) for i in rows)
    components = []
    for item, ref in zip(rows, refs, strict=True):
        comp: dict[str, Any] = {"type": "data", "bom-ref": ref,
                                "name": item.name}
        version = version_of(item.entry)
        if version:
            comp["version"] = version
        locator = purl(item)
        if locator:
            comp["purl"] = locator
        comp["properties"] = [{"name": k, "value": v}
                              for k, v in _properties(item)]
        components.append(comp)
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": "urn:uuid:" + _derived_uuid("cyclonedx", rows),
        "version": 1,
        "metadata": {
            "timestamp": created,
            "tools": {"components": [{"type": "application", "name": "boost",
                                      "version": tool_version}]}},
        "components": components,
    }


def spdx(items: Iterable[Item], *, tool_version: str, created: str) -> dict:
    """An SPDX 2.3 document of ``items``, one package each.

    SPDX has no free-form properties; the ones CycloneDX carries become
    ``OTHER`` annotations, ``key=value``, so neither format knows more.
    """
    rows = _sorted(items)
    tool = "Tool: boost-%s" % tool_version
    ids = _unique("SPDXRef-" + _SPDX_ID_UNSAFE.sub(
        "-", "%s-%s-%s" % (i.kind, i.scope, i.name)) for i in rows)
    packages = []
    for item, spdx_id in zip(rows, ids, strict=True):
        pkg: dict[str, Any] = {"SPDXID": spdx_id, "name": item.name}
        version = version_of(item.entry)
        if version:
            pkg["versionInfo"] = version
        pkg["downloadLocation"] = download_location(item)
        pkg["filesAnalyzed"] = False
        locator = purl(item)
        if locator:
            pkg["externalRefs"] = [{"referenceCategory": "PACKAGE-MANAGER",
                                    "referenceType": "purl",
                                    "referenceLocator": locator}]
        pkg["annotations"] = [{"annotationType": "OTHER", "annotator": tool,
                               "annotationDate": created,
                               "comment": "%s=%s" % kv}
                              for kv in _properties(item)]
        packages.append(pkg)
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "boost-installed",
        "documentNamespace": "%sspdx/boost-installed-%s" % (
            NAMESPACE, _derived_uuid("spdx", rows)),
        "creationInfo": {"created": created, "creators": [tool]},
        "packages": packages,
        "relationships": [{"spdxElementId": "SPDXRef-DOCUMENT",
                           "relationshipType": "DESCRIBES",
                           "relatedSpdxElement": p["SPDXID"]}
                          for p in packages],
    }


_BUILDERS: dict[str, Callable[..., dict]] = {"cyclonedx": cyclonedx,
                                             "spdx": spdx}


def render(fmt: str, items: Iterable[Item], *, tool_version: str,
           created: str) -> str:
    """``fmt``'s document as indented JSON with a trailing newline."""
    build = _BUILDERS.get(fmt)
    if build is None:
        raise ValueError("unknown SBOM format: %r" % fmt)
    return json.dumps(build(items, tool_version=tool_version,
                            created=created), indent=2) + "\n"
