# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Every unit test id is the same on a second collection in one process.

mutmut lists the suite and then runs each shard's clean tests in the same
process, by id, from the stats the planner collected. An id that changes
between two collections is one that run cannot find: pytest exits 4 and
mutmut stops the shard before a mutant runs. On PR #1498 that was five ids
passed through ``ids=[...]`` with an em dash in them, which pytest 9.2
escapes again on each pass, and it cost six of eighteen shards and a three
hour CI cycle. This check takes about ten seconds and fails here instead.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_SCRIPT = """\
import sys, pytest
seen = []
class P:
    def pytest_collection_modifyitems(self, items):
        seen.append({i.nodeid for i in items})
for _ in range(2):
    rc = pytest.main(['-qqq', '--collect-only', '-o', 'addopts=',
                      '-p', 'no:cacheprovider', '-p', 'no:randomly',
                      'tests/unit'], plugins=[P()])
    if rc != 0:
        sys.exit('collection failed: %s' % rc)
first, second = seen
for nodeid in sorted(first ^ second)[:20]:
    print(nodeid)
print('COUNT %d %d' % (len(first), len(second)))
sys.exit(0 if first == second else 1)
"""


def test_a_second_collection_in_one_process_finds_the_same_ids():
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT], cwd=root, capture_output=True,
        text=True, timeout=600, check=False)
    tail = done.stdout[-4000:] + done.stderr[-2000:]
    assert done.returncode == 0, tail
    # A collection that found nothing would also compare equal.
    counts = [line for line in done.stdout.splitlines()
              if line.startswith("COUNT ")]
    assert counts and int(counts[-1].split()[1]) > 1000, tail
