# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`frontmatter.with_block`: a block to splice into, only where there is none.

`boost evolve`'s heuristic revision bumps the version with `set_field`, which
leaves a text with no block unchanged (pinned in test_frontmatter.py). The
end-to-end evolve cases are in tests/functional/test_evolve_no_frontmatter.py.
"""
from __future__ import annotations

from boost_cli.core import frontmatter

FIELDS = {"name": "s", "version": "0.0.1"}


class TestWithBlock:
    def test_no_block_gets_one_above_the_body(self):
        assert frontmatter.with_block("# T\n\nbody\n", FIELDS) == (
            "---\nname: s\nversion: 0.0.1\n---\n\n# T\n\nbody\n")

    def test_an_empty_block_is_replaced(self):
        # Over the body as `split` returns it, which ends without the file's
        # last newline -- evolve rebuilds the end of the file anyway.
        assert frontmatter.with_block("---\n---\n\n# T\n", FIELDS) == (
            "---\nname: s\nversion: 0.0.1\n---\n\n# T")
        assert frontmatter.with_block("---\n\n---\n\n# T\nx\n", FIELDS) == (
            "---\nname: s\nversion: 0.0.1\n---\n\n# T\nx")

    def test_a_block_with_anything_in_it_is_left_byte_for_byte(self):
        for text in ("---\nname: x\n---\n# T\n",
                     "---\r\ndescription: \"d\"\r\n---\r\n\r\nbody",
                     "---\n  \n---\nbody\n",
                     "﻿---\nname: x\n---\n"):
            assert frontmatter.with_block(text, FIELDS) is text

    def test_an_unclosed_fence_keeps_its_lines_in_the_body(self):
        text = "---\nname: x\n# T\n"
        assert frontmatter.with_block(text, FIELDS) == (
            "---\nname: s\nversion: 0.0.1\n---\n\n---\nname: x\n# T\n")

    def test_a_bom_before_a_bodied_file_is_dropped_as_split_drops_it(self):
        assert frontmatter.with_block("﻿# T\n", {"version": "0.0.1"}) == (
            "---\nversion: 0.0.1\n---\n\n# T\n")

    def test_set_field_can_then_splice_a_version(self):
        seeded = frontmatter.with_block("# T\n", {"version": "0.0.1"})
        bumped = frontmatter.set_field(seeded, "version", "0.0.2")
        assert frontmatter.parse(bumped) == ({"version": "0.0.2"}, "# T")
