# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: scripts/publish_eval_json.py -- a refresh that measured nothing new
must leave docs/eval-latest.json alone, so the scheduled run opens no PR (#1395).

The stamp (`generated`, `commit`) moves on every run; only the measurement
(metrics and the corpus/query/judgment counts) decides whether there is news.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "publish_eval_json.py"
spec = importlib.util.spec_from_file_location("publish_eval_json", SCRIPT)
pub = importlib.util.module_from_spec(spec)
sys.modules["publish_eval_json"] = pub
spec.loader.exec_module(pub)

OLD_STAMP = "2026-11-17T15:48:36Z"
NEW_STAMP = "2026-12-01T00:00:00Z"


def _results(recall5=0.5, entries=57, queries=36, judgments=107) -> dict:
    return {
        "primary": "bm25",
        "arms": {"bm25": {"mean": {"recall@5": recall5, "recall@10": 0.6, "MRR": 0.8,
                                   "nDCG@5": 0.7, "nDCG@10": 0.75}}},
        "corpus": {"entries": entries},
        "golden": {"queries": queries, "judgments": judgments},
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    out = tmp_path / "eval-latest.json"
    monkeypatch.setattr(pub, "OUT", out)
    monkeypatch.setattr(pub, "ROOT", tmp_path)
    monkeypatch.setattr(pub, "_commit", lambda: "cafe123")

    def write_results(**kw) -> str:
        p = tmp_path / "results.json"
        p.write_text(json.dumps(_results(**kw)), encoding="utf-8")
        return str(p)

    return out, write_results


def _committed(out: Path, write_results, **kw) -> bytes:
    """Commit a payload stamped `deadbee` / an older time; return its bytes."""
    payload = pub.build(Path(write_results(**kw)), OLD_STAMP)
    payload["commit"] = "deadbee"
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out.read_bytes()


def test_same_measurement_ignores_generated_and_commit():
    a = {"generated": "x", "commit": "a", "metrics": [{"value": 1}]}
    b = {"generated": "y", "commit": "b", "metrics": [{"value": 1}]}
    assert pub.same_measurement(a, b) is True
    assert a["generated"] == "x"  # inputs are not mutated


def test_a_moved_metric_is_a_new_measurement():
    a = {"generated": "x", "commit": "a", "metrics": [{"name": "MRR", "value": 0.8}]}
    b = copy.deepcopy(a)
    b["metrics"][0]["value"] = 0.81
    assert pub.same_measurement(a, b) is False


@pytest.mark.parametrize("key", ["entries", "queries", "judgments"])
def test_a_moved_corpus_is_a_new_measurement(key):
    a = {"generated": "x", "commit": "a", "metrics": [],
         "corpus": {"entries": 57, "queries": 36, "judgments": 107}}
    b = copy.deepcopy(a)
    b["corpus"][key] += 1
    assert pub.same_measurement(a, b) is False


def test_main_keeps_the_committed_file_when_only_the_stamp_moved(env, capsys):
    out, write_results = env
    before = _committed(out, write_results)
    rc = pub.main(["--results", write_results(), "--generated", NEW_STAMP])
    assert rc == 0
    assert out.read_bytes() == before
    assert "metrics unchanged; docs/eval-latest.json kept" in capsys.readouterr().out


def test_main_writes_when_a_metric_moved(env):
    out, write_results = env
    _committed(out, write_results)
    rc = pub.main(["--results", write_results(recall5=0.55), "--generated", NEW_STAMP])
    assert rc == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["generated"] == NEW_STAMP
    assert data["commit"] == "cafe123"
    assert data["metrics"][0]["value"] == 0.55


@pytest.mark.parametrize("kw", [{"entries": 58}, {"queries": 37}, {"judgments": 108}])
def test_main_writes_when_only_a_count_moved(env, kw):
    out, write_results = env
    before = _committed(out, write_results)
    assert pub.main(["--results", write_results(**kw), "--generated", NEW_STAMP]) == 0
    assert out.read_bytes() != before
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["generated"] == NEW_STAMP


@pytest.mark.parametrize("committed", [None, "{", "[]", '"x"', "null", "3"])
def test_main_writes_when_the_committed_file_is_missing_or_unparsable(env, committed):
    out, write_results = env
    if committed is not None:
        out.write_text(committed, encoding="utf-8")
    assert pub.main(["--results", write_results(), "--generated", NEW_STAMP]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["generated"] == NEW_STAMP
    assert data["commit"] == "cafe123"


@pytest.mark.parametrize("committed", ["[]", '"x"', "null", "3", "{"])
def test_main_without_generated_rewrites_a_non_object_committed_file(env, committed):
    out, write_results = env
    out.write_text(committed, encoding="utf-8")
    assert pub.main(["--results", write_results()]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["generated"] == ""
    assert data["commit"] == "cafe123"
