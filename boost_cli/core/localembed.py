# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The keyless local embedding backend: ONNX Runtime over a pinned BGE model.

``core.embed`` owns the provider chain; this owns the one thing that chain was
missing — a way to turn text into vectors with no API key. It is reached only
through ``embed.provider() == "local"`` and, like every other optional path in
this codebase, returns ``None`` rather than raising so the caller floors to
BM25.

Why the model is fetched rather than vendored
---------------------------------------------
The weights are 133 MB — far too large to ship in a wheel for a CLI whose whole
runtime is stdlib. So they are downloaded once, on first use, and cached under
``~/.boost/cache/models``. That download is the one part of boost that reaches
for something big at runtime, so it is pinned the same way the toolchain lock
is: a fixed repository *revision*, an expected byte length, and a **sha256 that
is verified before the file is used**. A mismatch deletes the download and
degrades rather than loading whatever arrived.

(For the record, because the number circulates: the "~30 MB" figure often
quoted for bge-small is the *quantized* rebuild third parties publish, not
BAAI's own export. This uses the authoritative one — a signed-supply-chain
repo has no business pulling model weights from a re-uploader to save a
one-time download. Quantization is a later optimisation, and it changes the
vectors, so it would need its own eval.)

Pooling
-------
BGE is a CLS-pooled model: the sentence embedding is the first token's hidden
state, L2-normalised — *not* a mean over tokens. Using mean pooling here would
still produce 384 plausible-looking floats and quietly worse retrieval, which
is the kind of bug an eval catches and a unit test does not, so the choice is
stated here and asserted against a known-good pair in the tests.

When the model cannot be had
----------------------------
A store built on one machine often gets searched on another — a CI runner, a
laptop behind a proxy — where the fetch fails. Nothing on disk says so, so
every ``boost search`` used to pay for the attempt again: measured at one
failed fetch and ~3.5 s per search against 0.1 s with dense switched off, while
``dense.status()`` still said "ready". A failed fetch or load is therefore
recorded (:func:`last_failure`): in this process, so a long-lived MCP server
stops retrying, and in a marker file beside the model, so the next process
does too. ``dense.status()`` reads that record to name the state.

The record expires for *retries* after :data:`RETRY_AFTER`, not for
reporting. A permanent record would keep a laptop on BM25 for good after one
fetch on a captive network, with the hint blaming a network that has since
recovered; no record at all is the per-search cost above. An hour costs one
failed attempt per hour on a machine that can never reach the host, and
``boost reindex --dense`` retries at once (:func:`forget_failure`). A failed
*fetch* stops holding anything back once the files are on disk — copied in by
hand, or fetched by another process — because loading them needs no network.

The record carries the time it was written, and that is not a detail of the
file format: the age is measured against ``time.time()``, so dating it by the
file's mtime instead compares two different clocks. On Windows under Python
3.12 the system clock is the coarse ``GetSystemTimeAsFileTime`` (~15.6 ms)
while NTFS stamps the write from a precise one, so a marker written moments
ago read as *future*-dated, the back-off was discarded as a clock set back,
and the fetch was paid on every search after all. The mtime remains the
fallback for a marker written before ``at`` existed, or one whose ``at``
cannot be read as a number — see :func:`_mtime_as_at` for the grace that
fallback needs and, just as much, for the limit on it.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import math
import shutil
import sys
import time
from pathlib import Path

from . import paths

# Pinned to a revision, not a branch: `main` moving would silently change every
# vector in every user's index, and the index only rebuilds when the *model
# name* changes — which it would not.
MODEL_REPO = "BAAI/bge-small-en-v1.5"
MODEL_REV = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
_BASE = "https://huggingface.co/%s/resolve/%s/" % (MODEL_REPO, MODEL_REV)

# path -> (bytes, sha256). Verified after download and again on every load, so
# a truncated or tampered cache cannot be used.
FILES = {
    "onnx/model.onnx": (
        133093490,
        "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35"),
    "tokenizer.json": (
        711396,
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"),
}

# BGE caps at 512 tokens; longer input is truncated rather than rejected, which
# matches how the chunker already feeds this.
MAX_TOKENS = 512

# Seconds a recorded failure holds back the next fetch. See the module
# docstring for why it is neither zero nor forever.
RETRY_AFTER = 3600
# How far a filesystem mtime may read ahead of `time.time()` and still be taken
# as "now" — clock *granularity*, not tolerance for a clock that is wrong. See
# `_mtime_as_at`; a second is three orders of magnitude over the ~15.6 ms the
# case it exists for needs, and still far under anything a real skew produces.
MTIME_GRACE = 1.0

_session = None
_tokenizer = None
# The last failed fetch or load in this process: {"stage", "error", "at"}. Kept
# beside the marker file, not instead of it, so a process whose cache dir is
# read-only still stops retrying.
_failure: dict | None = None
# Why the last `_fetch` returned False, for the record above.
_fetch_error = ""


def _deps():
    """(onnxruntime, tokenizers) or (None, None) when the extra is absent.

    Imported inside the function: ``scripts/import_budget.py`` gates CLI
    startup, and an ONNX runtime at module import would charge `boost --help`
    for a feature it never uses.
    """
    try:
        import onnxruntime
        import tokenizers
    except Exception:      # any import failure means "no backend"
        return None, None
    return onnxruntime, tokenizers


def available() -> bool:
    """True when the runtime and tokenizer libraries are importable."""
    return _deps()[0] is not None


def installed() -> bool:
    """True when both packages are on the path, *without* importing them.

    The same question `available` answers, asked by a caller that is only
    going to name the local model rather than run it: `dense.free_shard_path`
    words a hint for `boost search` and `boost doctor`, and importing an ONNX
    runtime to decide the wording charges every one of those runs for a
    backend they never touch. ``find_spec`` is a metapath lookup — it locates
    a module without executing it.

    A package that is present but broken answers True here and False in
    `available`; that is the right trade for a hint, and the embedding path
    still asks `available` before it embeds.
    """
    try:
        return all(importlib.util.find_spec(name) is not None
                   for name in ("onnxruntime", "tokenizers"))
    except (ImportError, ValueError):
        # find_spec raises for a namespace package with no spec, and for a
        # parent that is not importable. Either way there is no backend.
        return False


#: The first interpreter onnxruntime publishes no wheel for. The ``[rag]``
#: extra's marker in pyproject.toml (``python_version < '3.15'``) says the same
#: thing to pip, and `tests/unit/test_rag_python_ceiling.py` fails if the two
#: disagree. Measured 2026-10-28: onnxruntime 1.31.1 ships cp311-cp314 wheels
#: and **no sdist**, so on 3.15 the unmarked requirement made the whole extra
#: uninstallable rather than merely slower. Raise this, and drop the marker,
#: the day onnxruntime publishes cp315 wheels.
ONNX_WHEEL_CEILING = (3, 15)

#: The interpreter every "move boost to an older Python" hint names. 3.13 and
#: not 3.14: both carry onnxruntime wheels, but 3.13 is the one further from
#: the next Homebrew removal, which is how a working install lost its Python.
RECOMMENDED_PYTHON = "3.13"


def no_wheel_here(version: tuple[int, ...] | None = None) -> bool:
    """True when this interpreter is too new for onnxruntime *and* lacks it.

    Both halves matter. The version alone would also fire for someone who
    built onnxruntime from source, or for the first boost run after onnxruntime
    ships cp315 wheels and before :data:`ONNX_WHEEL_CEILING` is raised — and
    for them the local model works, so telling them to change interpreter would
    be a remedy for a state they are not in. The package alone cannot tell "the
    extra is not installed" (one command fixes it) from "the extra installed
    without its model runtime because pip skipped a marked requirement" (no
    command run on this interpreter fixes it).

    ``find_spec`` rather than an import, for the reason :func:`installed`
    gives: this words hints, and must not load an ONNX runtime to do it.
    """
    here = tuple(sys.version_info[:2]) if version is None else tuple(version)
    if here < ONNX_WHEEL_CEILING:
        return False
    try:
        return importlib.util.find_spec("onnxruntime") is None
    except (ImportError, ValueError):
        return True


def model_dir() -> Path:
    """Where the pinned weights are cached, keyed by revision."""
    return paths.cache_dir() / "models" / MODEL_REV


def _verified(path: Path, size: int, digest: str) -> bool:
    """True when `path` matches the pinned length and hash.

    Length first because it is free and rules out the common case (a truncated
    download) without reading 133 MB.
    """
    try:
        if path.stat().st_size != size:
            return False
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest() == digest
    except OSError:
        return False


def _fetch(rel: str, dest: Path, size: int, digest: str) -> bool:
    """Download one pinned file. False on any failure, leaving nothing behind.

    Downloads to a temporary name and only renames after the hash matches, so
    an interrupted fetch can never be mistaken for a complete one on the next
    run. The reason for a False is left in ``_fetch_error``.
    """
    global _fetch_error
    from . import nethttp
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with nethttp.urlopen(_BASE + rel, timeout=600) as resp, \
                tmp.open("wb") as out:
            shutil.copyfileobj(resp, out, 1 << 20)
    except Exception as exc:      # network/disk failure degrades to BM25
        tmp.unlink(missing_ok=True)
        _fetch_error = _describe(exc)
        return False
    if not _verified(tmp, size, digest):
        tmp.unlink(missing_ok=True)
        _fetch_error = "%s did not match its pinned size and sha256" % rel
        return False
    try:
        tmp.replace(dest)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        _fetch_error = _describe(exc)
        return False
    return True


def _describe(exc: BaseException) -> str:
    """One line naming an exception, short enough for a doctor row."""
    text = ("%s: %s" % (type(exc).__name__, exc)).splitlines()[0]
    return text[:160]


def failure_path() -> Path:
    """The marker recording a failed fetch or load of the pinned model.

    Inside :func:`model_dir`, so moving the pin to a new revision starts with
    no record, and outside the ``cache/*.json`` glob that ``boost clean``
    sweeps.
    """
    return model_dir() / "unavailable.json"


def _mtime_as_at(mtime: float) -> float:
    """A file's mtime read as the time the record in it was written.

    It is a *proxy*, off a different clock from the one :func:`backing_off`
    judges it against, so a reading that runs ahead of now by no more than
    :data:`MTIME_GRACE` means now — that gap is clock granularity, and on
    Windows under Python 3.12 it is the entire bug.

    A reading further ahead than that is not granularity, it is a wrong clock:
    a home directory restored with ``rsync -t`` from a box running fast, an
    exFAT or SMB mount stamping in the wrong timezone. That is left exactly as
    it reads, so :func:`backing_off` discards it and the next load tries. The
    cost is one fetch attempt, and that attempt is the cure — it rewrites the
    marker through :func:`_note_failure`, with an ``at`` from ``time.time()``,
    after which the filesystem's clock never decides this again. Clamping
    unconditionally is what the first draft did, and it holds the model back
    for as long as the skew lasts: ``at`` is recomputed as ``now`` on every
    read, so the age never reaches :data:`RETRY_AFTER`, no attempt is ever
    made, and nothing can migrate the record. Only ``boost reindex --dense``
    would clear it.
    """
    now = time.time()
    return now if 0 <= mtime - now <= MTIME_GRACE else mtime


def last_failure() -> dict | None:
    """The last failed fetch or load of the model, or None when there is none.

    ``{"stage": "fetch" | "load", "error": str, "at": epoch seconds}``. It
    stands until a load succeeds or :func:`forget_failure` runs — it is what
    last happened, whatever its age. Cheap enough for every search: a read of
    a file that is absent on a healthy machine.

    ``at`` is read out of the record and falls back to the file's mtime three
    ways: a marker written before the field existed, one this function could
    not parse at all, and one whose ``at`` is not a finite number. The last
    is not pedantry — ``inf`` survives the ``nan`` check and makes every age
    ``-inf``, which reads as expired and re-fetches on every search, and a
    400-digit JSON integer is a valid ``int`` that ``float()`` refuses, in a
    function whose contract is to return ``None`` rather than raise.

    The mtime is a different clock from the one :func:`backing_off` judges it
    against: on Windows under Python 3.12 the system clock ticks every
    ~15.6 ms while NTFS stamps the write from a precise one, so a marker
    written moments ago reads as dated in the future, the back-off is
    discarded as a clock set back, and every search pays the 133 MB fetch the
    record exists to stop. Measured by moving an mtime 16 ms ahead:
    ``backing_off()`` flips True -> False. Recording ``at`` fixes that for
    every marker written from here on and nothing already on disk — which is
    what the fallback is for — so :func:`_mtime_as_at` grants it a grace.
    Windows CI proved that gap rather than argument did: with ``at`` recorded
    and the fallback untouched, ``test_a_legacy_marker_falls_back_to_its_mtime``
    failed on the 3.12 leg and passed everywhere else.
    """
    if _failure is not None:
        return dict(_failure)
    p = failure_path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # A marker that exists but cannot be read still records a failure;
        # losing the detail must not lose the fact.
        rec = {}
    if not isinstance(rec, dict):
        rec = {}
    raw = rec.get("at")
    try:
        at = (float(raw) if isinstance(raw, (int, float))
              and not isinstance(raw, bool) else None)
    except OverflowError:
        # A JSON integer wider than a float. `math.isfinite` would raise the
        # same way, so the conversion has to be tried before it is asked.
        at = None
    if at is None or not math.isfinite(at):
        at = _mtime_as_at(mtime)
    return {"stage": str(rec.get("stage") or "fetch"),
            "error": str(rec.get("error") or ""), "at": at}


def backing_off(now: float | None = None) -> bool:
    """True while a recorded failure should stop the next load from trying.

    A record dated in the future (a clock set back) does not count: honouring
    it would hold the model back for however far ahead the clock was. That
    rule is absolute for a recorded ``at``, which comes from ``time.time()``
    and so can only be ahead by being wrong; a date inferred from the file's
    mtime gets :data:`MTIME_GRACE` of slack first, because there the two
    clocks are genuinely different. Nor does a failed fetch whose files have
    since arrived — see the module docstring.
    """
    rec = last_failure()
    if rec is None:
        return False
    age = (time.time() if now is None else now) - rec["at"]
    if not 0 <= age < RETRY_AFTER:
        return False
    return rec["stage"] != "fetch" or not _on_disk()


def _note_failure(stage: str, error: str) -> None:
    """Record a failed fetch or load, here and for the next process."""
    global _failure
    at = time.time()
    _failure = {"stage": stage, "error": error, "at": at}
    # Best effort: a cache dir that cannot be written still gets the
    # in-process record, which is what a long-lived MCP server needs.
    # `at` is written down rather than left to the file's mtime, so the next
    # process compares its own `time.time()` against this one — see
    # `last_failure`.
    with contextlib.suppress(OSError):
        p = failure_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"stage": stage, "error": error, "at": at}),
                     encoding="utf-8")


def forget_failure() -> None:
    """Drop the recorded failure, so the next load tries the fetch again."""
    global _failure
    _failure = None
    with contextlib.suppress(OSError):
        failure_path().unlink(missing_ok=True)


def _on_disk() -> bool:
    """True when every pinned file is present at its pinned size.

    Size only, never the hash: this decides whether a load would need the
    network, and :func:`ensure_model` verifies the bytes before any use.
    """
    root = model_dir()
    for rel, (size, _digest) in FILES.items():
        try:
            if (root / rel).stat().st_size != size:
                return False
        except OSError:
            return False
    return True


def ensure_model() -> Path | None:
    """The verified model directory, downloading it once if needed, or None."""
    root = model_dir()
    for rel, (size, digest) in FILES.items():
        dest = root / rel
        if _verified(dest, size, digest):
            continue
        if not _fetch(rel, dest, size, digest):
            return None
    return root


def _load():
    """Build and cache the session and tokenizer. False when unavailable.

    A failure is recorded (see :func:`last_failure`), and while it is recent
    the load is not tried again — a failed fetch was paid once per search
    before, and inside one MCP server once per query.
    """
    global _session, _tokenizer
    if _session is not None and _tokenizer is not None:
        return True
    onnxruntime, tokenizers = _deps()
    # Both, not just the first: they are returned as a pair and a partial
    # install (onnxruntime present, tokenizers missing) would otherwise reach
    # `tokenizers.Tokenizer` on a None.
    if onnxruntime is None or tokenizers is None:
        return False
    if backing_off():
        return False
    root = ensure_model()
    if root is None:
        _note_failure("fetch", _fetch_error or "the download failed")
        return False
    try:
        opts = onnxruntime.SessionOptions()
        # A CLI embedding a handful of chunks gains nothing from spawning a
        # thread per core, and an unbounded pool inside a `boost search` is a
        # surprise on a shared machine.
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        session = onnxruntime.InferenceSession(
            str(root / "onnx/model.onnx"), opts,
            providers=["CPUExecutionProvider"])
        tok = tokenizers.Tokenizer.from_file(str(root / "tokenizer.json"))
        if hasattr(tok, "enable_truncation"):        # tokenizers < 1.0
            tok.enable_truncation(max_length=MAX_TOKENS)
            tok.enable_padding()
        else:
            # tokenizers 1.0 dropped the enable_* setters and
            # Tokenizer.encode_batch: options are values set on the
            # tokenizer, and only the compiled tokenizer built from it
            # encodes. Same options, same ids: verified on the pinned weights.
            tok.truncation = tokenizers.Truncation(max_length=MAX_TOKENS)
            tok.padding = tokenizers.Padding()
            tok = tok.compile()
    except Exception as exc:      # a broken model degrades, never raises
        _note_failure("load", _describe(exc))
        return False
    _session, _tokenizer = session, tok
    if last_failure() is not None:
        forget_failure()
    return True


def reset() -> None:
    """Drop the cached session, tokenizer and in-process failure. For tests."""
    global _session, _tokenizer, _failure, _fetch_error
    _session = None
    _tokenizer = None
    _failure = None
    _fetch_error = ""


def encode(texts: list[str]) -> list[list[float]] | None:
    """Embed `texts`, or None on any failure.

    CLS pooling plus L2 normalisation, which is what BGE was trained for.
    """
    if not texts:
        return []
    if not _load():
        return None
    session, tok = _session, _tokenizer
    if session is None or tok is None:      # unreachable after _load(); for type narrowing
        return None
    try:
        encoded = tok.encode_batch(texts.copy())
        feed = {}
        wanted = {i.name for i in session.get_inputs()}
        cols = {
            "input_ids": [e.ids for e in encoded],
            "attention_mask": [e.attention_mask for e in encoded],
            "token_type_ids": [e.type_ids for e in encoded],
        }
        for name, col in cols.items():
            if name in wanted:
                feed[name] = _as_i64(col)
        return cls_pool(session.run(None, feed)[0])
    except Exception:      # inference failure degrades to BM25
        return None


def cls_pool(out) -> list[list[float]]:
    """Last hidden state -> one L2-normalised CLS vector per row.

    Kept pure and separate from :func:`encode` so the part that decides *what a
    sentence embedding is* can be tested without an ONNX runtime — it is the
    step most likely to be silently wrong, since taking the mean instead of the
    first token still yields plausible-looking vectors of the right width.

    ``out`` is (batch, tokens, hidden); ``row[0]`` is the [CLS] token.
    """
    return [_normalise([float(x) for x in row[0]]) for row in out]


def _as_i64(rows):
    """Token id matrix as the int64 array onnxruntime expects."""
    import numpy
    return numpy.array(rows, dtype=numpy.int64)


def _normalise(vec: list[float]) -> list[float]:
    """L2-normalise, leaving an all-zero vector alone rather than dividing by 0."""
    norm = sum(x * x for x in vec) ** 0.5
    if not norm:
        return vec
    return [x / norm for x in vec]
