# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The Agent Skills spec's frontmatter rules, for `boost lint --spec`.

Default lint scores a skill and refuses only what boost itself cannot
install, so it passed `PDF--Tools_v2` in a directory called `my-tool`, which
the reference validator (skills-ref, `agentskills validate`) rejects. These
mirror skills-ref's ``validator.py`` (agentskills/agentskills, read
2026-12-13) and agentskills.io/specification:

* ``name``: 1-64 characters of a-z, 0-9 and ``-``, no leading, trailing or
  doubled hyphen, and equal to the skill's directory name;
* ``description``: 1-1024 characters;
* ``compatibility``, when present: at most 500 characters.

One rule is held back on purpose. skills-ref fails any top-level key outside
:data:`SPEC_KEYS`; here such a key is a warning, because default lint itself
asks for a top-level ``version`` and Claude Code reads fourteen keys of its
own. :func:`key_warnings` names the Claude Code ones as such, per the
frontmatter reference at code.claude.com/docs/en/skills (read 2026-12-13),
which also says claude.ai uploads and the Skills API refuse them.

Two other differences from skills-ref: a name is held to ASCII ``a-z`` where
skills-ref accepts any lowercase Unicode letter, and a ``name`` or
``description`` that is not a string is an error, where skills-ref's
strictyaml reads every scalar as text.
"""
from __future__ import annotations

import os
import re
from collections.abc import Collection
from pathlib import Path

from . import frontmatter, util

#: The only top-level keys the spec allows (skills-ref ``ALLOWED_FIELDS``).
SPEC_KEYS = frozenset({"name", "description", "license", "allowed-tools",
                       "metadata", "compatibility"})
#: Keys Claude Code documents for a skill beyond :data:`SPEC_KEYS`.
CLAUDE_CODE_KEYS = frozenset({
    "when_to_use", "argument-hint", "arguments", "disable-model-invocation",
    "user-invocable", "disallowed-tools", "model", "effort", "context",
    "agent", "background", "hooks", "paths", "shell"})
NAME_MAX = 64
DESCRIPTION_MAX = 1024
COMPATIBILITY_MAX = 500
#: A character a name may not use, once it is lowercase.
_BAD_NAME_CHAR = re.compile(r"[^a-z0-9-]")


def _too_long(what: str, length: int, limit: int) -> str | None:
    if length <= limit:
        return None
    return "%s is %d characters, over the limit of %d" % (what, length, limit)


def _name_violations(name: str, dirname: str) -> list[str]:
    found = list(dict.fromkeys(_BAD_NAME_CHAR.findall(name.lower())))
    checks = [
        _too_long("name %r" % name, len(name), NAME_MAX),
        "name %r must be lowercase" % name if name != name.lower() else None,
        ("name %r must not start or end with a hyphen" % name
         if name.startswith("-") or name.endswith("-") else None),
        ("name %r must not contain consecutive hyphens" % name
         if "--" in name else None),
        ("name %r may use only a-z, 0-9 and '-', not %s"
         % (name, ", ".join(repr(c) for c in found)) if found else None),
        ("name %r must match its directory %r" % (name, dirname)
         if name != dirname else None),
    ]
    return [c for c in checks if c]


def _compatibility_violation(value: object) -> str | None:
    """Why ``compatibility`` breaks the spec, or None when it does not."""
    if isinstance(value, dict | list):
        return "`compatibility` must be a string, not %s" % (
            "a map" if isinstance(value, dict) else "a list")
    # A number reads back as the text it was written as (the parser only
    # coerces losslessly), which is what skills-ref measures. An absent or
    # null field reads as "None", four characters, so it always passes.
    return _too_long("compatibility", len(str(value)), COMPATIBILITY_MAX)


def violations(meta: dict, dirname: str) -> list[str]:
    """What in ``meta`` the Agent Skills spec rejects, for a skill whose
    directory is called ``dirname``. Empty when it conforms.

    A missing or non-string ``name``/``description`` is reported with
    `util.string_field_error`'s wording, the same line `boost lint` already
    prints, so a caller can drop the repeat by comparing strings.
    """
    bad_name = util.string_field_error(meta, "name")
    out = ([bad_name] if bad_name
           else _name_violations(meta["name"].strip(), dirname))
    bad_desc = util.string_field_error(meta, "description")
    if bad_desc:
        out.append(bad_desc)
    else:
        long_desc = _too_long("description", len(meta["description"]),
                              DESCRIPTION_MAX)
        if long_desc:
            out.append(long_desc)
    bad_compat = _compatibility_violation(meta.get("compatibility"))
    if bad_compat:
        out.append(bad_compat)
    return out


def key_warnings(meta: dict) -> list[str]:
    """One note per top-level key outside the spec, in the file's order."""
    notes = []
    for key in meta:
        if key in SPEC_KEYS:
            continue
        if key in CLAUDE_CODE_KEYS:
            notes.append("`%s` is Claude Code only — not an Agent Skills "
                         "field, so claude.ai uploads and the Skills API "
                         "reject it" % key)
        elif key == "version":
            notes.append("`version` is not an Agent Skills field — the spec "
                         "keeps it under `metadata`, as `metadata.version`")
        else:
            notes.append("`%s` is not an Agent Skills field — a host that "
                         "checks the spec rejects it" % key)
    return notes


def clone_dirname(tap_name: str) -> str:
    """The directory `git clone` makes for the tap called ``tap_name``.

    A skill at the root of a tap's clone sits in ``owner__repo``, boost's own
    name for the clone, which its author never chose. skills-ref, run on a
    plain clone, compares the skill's ``name`` against ``repo``: the last
    ``/`` segment of the tap name, which already has any ``.git`` dropped.
    """
    return tap_name.rsplit("/", 1)[-1]


def check(skill_dir: Path, known: Collection[str] = (),
          dirname: str | None = None) -> tuple[list[str], list[str]]:
    """``(violations, key warnings)`` for the skill in ``skill_dir``.

    Violations already in ``known`` (the errors lint found on its own) are
    left out, so one cause prints one line. A missing or unreadable SKILL.md,
    or a fence that never closes, gives nothing: lint reports those itself,
    and there is no frontmatter to judge. ``name`` is compared against
    ``dirname`` when given (see :func:`clone_dirname`), else against the
    directory named from the absolute path, so `boost lint .` compares
    against the real name, not "".
    """
    try:
        text = (Path(skill_dir) / "SKILL.md").read_text(encoding="utf-8",
                                                        errors="replace")
    except OSError:
        return [], []
    if frontmatter.unclosed(text):
        return [], []
    meta = frontmatter.parse(text)[0]
    if dirname is None:
        dirname = os.path.basename(os.path.abspath(skill_dir))
    return ([v for v in violations(meta, dirname) if v not in known],
            key_warnings(meta))
