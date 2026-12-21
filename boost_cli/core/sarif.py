# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost audit --sarif FILE`: audit findings as a SARIF 2.1.0 log.

SARIF is what code-scanning dashboards and most CI security views read, so
this is how audit findings reach them. One rule per audit label, one result
per finding, located at the finding's file and line: relative to the repo for
a project copy (``%SRCROOT%``) and to the home directory for the store and
other user-scope files (``HOME``), so the log names no machine's paths.

Pure: findings in, a dict out. Nothing here reads the clock or the disk, and
everything is in a fixed order, so the same findings always write the same
bytes and a CI diff shows only what changed.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from urllib.parse import quote

SCHEMA = ("https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/"
          "schemas/sarif-schema-2.1.0.json")
SARIF_VERSION = "2.1.0"
INFORMATION_URI = "https://github.com/jonnyeclectic/boost"

#: An audit severity as a SARIF level.
LEVEL = {"HIGH": "error", "MED": "warning", "LOW": "note"}
_RANK = {"HIGH": 0, "MED": 1, "LOW": 2}
#: An audit severity as GitHub code scanning's ``security-severity``, which
#: reads 7.0 and up as high, 4.0 to 6.9 as medium and below that as low.
SECURITY_SEVERITY = {"HIGH": "8.0", "MED": "5.0", "LOW": "2.0"}
#: The ``partialFingerprints`` key a finding's baseline fingerprint goes in.
#: v2 is taken over the whole line and a rule's or workflow's item
#: (``installscan.BASELINE_VERSION`` 2); a v1 value is not comparable.
FINGERPRINT_KEY = "boostAuditFinding/v2"

_DRIVE = re.compile(r"[A-Za-z]:/")


def artifact_location(at: str) -> dict:
    """A SARIF ``artifactLocation`` for a finding's path ``at``.

    ``~/x`` is ``x`` under ``HOME``; an absolute path is a ``file:`` URI;
    anything else is relative to the repository, ``%SRCROOT%``.
    """
    if at.startswith("~/"):
        return {"uri": quote(at[2:]), "uriBaseId": "HOME"}
    if at.startswith("/"):
        return {"uri": "file://" + quote(at)}
    if _DRIVE.match(at):
        return {"uri": "file:///%s%s" % (at[:2], quote(at[2:]))}
    return {"uri": quote(at), "uriBaseId": "%SRCROOT%"}


def _result(name: str, f: Mapping, index: int) -> dict:
    result: dict = {"ruleId": f["label"], "ruleIndex": index,
                    "level": LEVEL[f["severity"]],
                    "message": {"text": "%s: %s" % (name, f["snippet"])}}
    if f["at"]:
        physical: dict = {"artifactLocation": artifact_location(f["at"])}
        if f["line"]:
            physical["region"] = {"startLine": f["line"]}
        result["locations"] = [{"physicalLocation": physical}]
    result["partialFingerprints"] = {FINGERPRINT_KEY: f["fingerprint"]}
    return result


def render(findings: Mapping[str, Sequence[Mapping]], version: str) -> dict:
    """The SARIF log for audit ``findings``, by item, in the order given
    within each item and by item name across them.

    Each finding carries ``severity``, ``label`` and ``snippet`` as audit
    prints them, plus ``at`` and ``line`` (``installscan.merge_located``;
    ``""`` and ``0`` when there is no file or no line) and ``fingerprint``
    (``installscan.stamp_fingerprints``). A rule's default level is the worst
    its findings have.
    """
    worst: dict[str, str] = {}
    for fs in findings.values():
        for f in fs:
            worst[f["label"]] = min(worst.get(f["label"], "LOW"),
                                    f["severity"], key=_RANK.__getitem__)
    labels = sorted(worst)
    index = {label: i for i, label in enumerate(labels)}
    rules = [{"id": label,
              "shortDescription": {"text": "boost audit: %s" % label},
              "defaultConfiguration": {"level": LEVEL[worst[label]]},
              "properties": {"tags": ["security"],
                             "security-severity":
                                 SECURITY_SEVERITY[worst[label]]}}
             for label in labels]
    results = [_result(name, f, index[f["label"]])
               for name in sorted(findings) for f in findings[name]]
    return {"$schema": SCHEMA, "version": SARIF_VERSION,
            "runs": [{"tool": {"driver": {"name": "boost", "version": version,
                                          "informationUri": INFORMATION_URI,
                                          "rules": rules}},
                      "results": results}]}


def dumps(log: Mapping) -> str:
    """``log`` as the text written to disk: indented, newline-terminated."""
    return json.dumps(log, indent=2) + "\n"
