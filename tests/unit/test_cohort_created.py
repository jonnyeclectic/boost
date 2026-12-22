# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.cohort.created_stamp: what `cohort create` writes as `created`."""
from __future__ import annotations

from boost_cli.core import cohort

NOW = "2026-12-22T00:00:00Z"


def test_a_new_cohort_is_stamped_now():
    assert cohort.created_stamp(None, NOW) == NOW


def test_a_replaced_cohort_keeps_its_created():
    old = {"skills": ["a"], "percent": 5, "created": "2020-01-01T00:00:00Z"}
    assert cohort.created_stamp(old, NOW) == "2020-01-01T00:00:00Z"


def test_a_handwritten_cohort_without_created_is_stamped_now():
    # Valid by shape_error, which requires only skills and percent.
    old = {"skills": ["a"], "percent": 5}
    assert cohort.shape_error({"x": old}) is None
    assert cohort.created_stamp(old, NOW) == NOW


def test_a_present_created_is_kept_verbatim_even_when_empty():
    # Present is present: what `create` wrote back before a missing key
    # crashed it, so only the crash changes.
    assert cohort.created_stamp({"created": None}, NOW) is None
    assert cohort.created_stamp({"created": ""}, NOW) == ""
