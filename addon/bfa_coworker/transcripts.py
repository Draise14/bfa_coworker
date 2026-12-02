# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Transcripts: the word list of a media file, cached as JSON (Tier 4, task "Video 1", #375).

The format is ``bfa_coworker.transcript/1``, frozen by the Video 0 spike (#374, plan 4v
section 6.4).  One file per media file, model and language::

    <blend dir>/coworker_transcripts/<media key>.<model>.<language>.json

(an unsaved .blend uses the add-on's cache folder, and a saved one keeps a copy there too, so
the transcript is still found after the .blend moves, #541).  The media key is the first 16
hex of sha1(size + first MiB + last MiB): fast on multi-GB movies, the same after a rename or
move.  A local transcript made before the pieces of #540 (:data:`PIECES_SCHEME`) isn't used.

Times are **seconds in the media file**, not the timeline: :func:`media_to_frame` turns one
into a timeline frame for a strip.  Captions (#376), Remove Silences and Suggest read the
same file, so nothing is transcribed twice.  They import this module lazily and use
:func:`load_for_media`, :func:`words` and :data:`SCHEMA`.

Words come from whisper-server's ``verbose_json`` (:func:`from_verbose_json`, the frozen
route: ``max_len=1`` + ``split_on_word`` on a server started with ``-nfa --dtw <preset>``) or
from an OpenAI-compatible ``/v1/audio/transcriptions`` answer (:func:`from_openai`).

Deliberately free of ``bpy`` (only :func:`load_for_media` asks Blender where the .blend is,
when it is not told).
"""

from __future__ import annotations

__all__ = (
    "SCHEMA",
    "DTW_OFFSET_S",
    "MAX_WORD_S",
    "PIECES_SCHEME",
    "EDGE_S",
    "GUARD_S",
    "MAX_SPANS",
    "OVERLAP_S",
    "MERGE_GAP_S",
    "WHOLE_FILE_BELOW_S",
    "WHOLE_FILE_MISSING_FRACTION",
    "WINDOW_MARGIN_S",
    "cache_dir",
    "cache_path",
    "covers",
    "doc_spans",
    "find_cached",
    "find_cached_both",
    "from_openai",
    "from_verbose_json",
    "is_current",
    "language_code",
    "load_for_media",
    "media_key",
    "media_to_frame",
    "cap_spans",
    "covered_seconds",
    "merge",
    "read_claim",
    "read_range",
    "remap",
    "replace_whole",
    "revision",
    "strip_covered",
    "strip_span",
    "merge_spans",
    "merge_windows",
    "missing",
    "plan_spans",
    "read",
    "shift_words",
    "spans_text",
    "strip_words",
    "validate",
    "verbose_json_words",
    "word_cap",
    "words",
    "write",
)

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

SCHEMA = "bfa_coworker.transcript/1"
CACHE_FOLDER = "coworker_transcripts"

# DTW onsets lag the speech by ~0.24 s (base, small and large-v3-turbo alike, spike #374).
DTW_OFFSET_S = -0.24
# A word ends at the next word's start, at most word_cap() after its own start (#540: never
# longer than this, and shorter for a short word, so the last word of a phrase isn't
# stretched across the pause after it).
MAX_WORD_S = 1.0
_CAP_BASE_S = 0.25
_CAP_PER_LETTER_S = 0.09
# Local transcripts made in pieces (#540) say so in their engine block ("pieces": {"scheme":
# 2, ...}); one made before -- a single whole-file request, which could loop -- isn't used
# from the cache: the file is transcribed again.  Remote and imported transcripts are kept.
PIECES_SCHEME = 2
# A transcript may cover only some spans of its file (#739): the optional ``"covered": [[a, b], ...]``
# (seconds in the media file, sorted, merged).  No field means the whole file, so every transcript made
# before stays valid.  A request reads only the part the strips show (plus WINDOW_MARGIN_S each side) unless
# the file is shorter than WHOLE_FILE_BELOW_S or what is missing is WHOLE_FILE_MISSING_FRACTION or more of it.
WHOLE_FILE_BELOW_S = 600.0
WHOLE_FILE_MISSING_FRACTION = 0.6
WINDOW_MARGIN_S = 2.0
MERGE_GAP_S = 30.0              # windows of one file closer than this are one span (Auto Captions)
MAX_SPANS = 8                   # a request is at most this many reads of a file (the join gap grows to keep it)
_SPAN_EPS_S = 0.05              # spans this close touch
_WHOLE_TOL_S = 0.5              # covered up to this near the file's start and end = the whole file
# The first and last seconds of a read are not to be trusted (live, #744: a phrase cut by the edge is dropped, and
# nothing comes back for the first 4 to 6 s after a cut).  A read goes EDGE_S past what it needs; only the read
# less GUARD_S at that edge counts as covered; next to a covered part it overlaps it by OVERLAP_S and both readings count in the overlap
# (from GUARD_S after the new read's own start).  The smallest values that gave
# no word lost at the seam of two parts on the live check (11 seams, both orders, a gap filled later; five
# sets from 5/3/8 to 12/8/16 compared): 9 / 6 / 14.
EDGE_S = 9.0
GUARD_S = 6.0
OVERLAP_S = 14.0
_MIB = 1 << 20
_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
_NAME_PART_RE = re.compile(r"[^A-Za-z0-9_.-]+")

# whisper answers with the language's English name; the cache and the format use the code.
_LANGUAGE_NAMES = {
    "english": "en", "spanish": "es", "french": "fr", "german": "de", "italian": "it",
    "portuguese": "pt", "dutch": "nl", "russian": "ru", "polish": "pl", "turkish": "tr",
    "ukrainian": "uk", "japanese": "ja", "chinese": "zh", "korean": "ko", "arabic": "ar",
    "hindi": "hi", "swedish": "sv", "danish": "da", "norwegian": "no", "finnish": "fi",
    "czech": "cs", "greek": "el", "hebrew": "he", "hungarian": "hu", "indonesian": "id",
    "romanian": "ro", "vietnamese": "vi", "thai": "th", "catalan": "ca", "persian": "fa",
}


# -- Media key and cache paths ------------------------------------------------------------

def media_key(path: str | os.PathLike) -> tuple[str, int]:
    """``(key, size)``: sha1 of the size, the first MiB and the last MiB, 16 hex chars.

    The same as the spike's reference converter (a file of 2 MiB or less is hashed once).
    """
    size = os.path.getsize(path)
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as fh:
        h.update(fh.read(_MIB))
        if size > 2 * _MIB:
            fh.seek(-_MIB, 2)
            h.update(fh.read(_MIB))
    return h.hexdigest()[:16], size


def _name_part(text: str) -> str:
    return _NAME_PART_RE.sub("-", str(text or "").strip()) or "auto"


def cache_dir(blend_path: str = "", fallback_dir: str | os.PathLike = "") -> Path:
    """``<blend dir>/coworker_transcripts``; for an unsaved .blend ``<fallback_dir>/coworker_transcripts``."""
    if blend_path:
        return Path(blend_path).resolve().parent / CACHE_FOLDER
    base = Path(fallback_dir) if fallback_dir else _default_fallback_dir()
    return base / CACHE_FOLDER


def _default_fallback_dir() -> Path:
    """The add-on's cache folder (the same root whisper_manager keeps its files in)."""
    return Path.home() / ".cache" / "bfa_coworker_whisper"


def cache_path(key: str, model: str, language: str, blend_path: str = "",
               fallback_dir: str | os.PathLike = "") -> Path:
    """``<cache dir>/<key>.<model>.<language>.json``."""
    return cache_dir(blend_path, fallback_dir) / "{:s}.{:s}.{:s}.json".format(
        key, _name_part(model), _name_part(language))


def _windows_of(window: Any) -> list[tuple[float, float]]:
    """*window* (one ``(a, b)``, a list of them, or ``None``) as a list."""
    if not window:
        return []
    if isinstance(window[0], (int, float)):
        return [(float(window[0]), float(window[1]))]
    return [(float(a), float(b)) for a, b in window]


def find_cached(key: str, model: str | None = None, language: str | None = None,
                blend_path: str = "", fallback_dir: str | os.PathLike = "", window: Any = None) -> Path | None:
    """The best valid cache file for *key* (any model / language when ``None`` or "auto").

    Without *window* the newest.  With *window* (``(a, b)`` seconds in the file, or a list of them; #739): one
    that covers all of it first, then the one that covers most of it, then the newest, so a newer partial
    transcript of another model or language does not hide an older one that has the part asked for."""
    folder = cache_dir(blend_path, fallback_dir)
    if not folder.is_dir():
        return None
    want_model = _name_part(model) if model and model != "auto" else None
    want_lang = _name_part(language) if language and language != "auto" else None
    found = []
    for path in folder.glob("{:s}.*.json".format(key)):
        parts = path.name[len(key) + 1:-len(".json")].rsplit(".", 1)
        if len(parts) != 2:
            continue
        p_model, p_lang = parts
        if want_model and p_model != want_model:
            continue
        if want_lang and p_lang != want_lang:
            continue
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    wanted = _windows_of(window)
    best: tuple[tuple[bool, float, float], Path] | None = None
    for mtime, path in sorted(found, reverse=True):
        try:
            doc = read(path)
            if validate(doc) or not is_current(doc):
                continue
        except (OSError, ValueError):
            continue
        if not wanted:
            return path
        got = sum(covered_seconds(doc, a, b) for a, b in wanted)
        full = all(covers(doc, a, b) for a, b in wanted)
        rank = (full, got, mtime)
        if best is None or rank > best[0]:
            best = (rank, path)
    return best[1] if best else None


def _rank(path: Path, wanted: list[tuple[float, float]]) -> tuple[bool, float, float]:
    try:
        doc = read(path)
        return (all(covers(doc, a, b) for a, b in wanted), sum(covered_seconds(doc, a, b) for a, b in wanted),
                path.stat().st_mtime)
    except (OSError, ValueError):
        return (False, 0.0, 0.0)


def find_cached_both(key: str, model: str | None = None, language: str | None = None, blend_path: str = "",
                     fallback_dir: str | os.PathLike = "", window: Any = None) -> Path | None:
    """:func:`find_cached` in the folder next to the .blend and in the add-on's cache folder (#541), the better of
    the two for *window* (a partial copy next to the .blend does not hide a fuller one in the cache folder)."""
    first = find_cached(key, model, language, blend_path, fallback_dir, window)
    if not blend_path:
        return first
    second = find_cached(key, model, language, "", fallback_dir, window)
    wanted = _windows_of(window)
    if first is None or second is None or not wanted or first == second:
        return first or second
    return first if _rank(first, wanted) >= _rank(second, wanted) else second


def is_current(doc: dict[str, Any]) -> bool:
    """False for a local (whisper.cpp) transcript made before the pieces (#540, see
    :data:`PIECES_SCHEME`); every other one is current."""
    engine = doc.get("engine") if isinstance(doc, dict) else None
    if not isinstance(engine, dict) or engine.get("name") != "whisper.cpp":
        return True
    pieces = engine.get("pieces")
    scheme = pieces.get("scheme") if isinstance(pieces, dict) else None
    return _is_number(scheme) and scheme >= PIECES_SCHEME


# -- The format ---------------------------------------------------------------------------

def validate(doc: Any) -> list[str]:
    """What is wrong with *doc* as a ``bfa_coworker.transcript/1``; ``[]`` when it is valid."""
    errs: list[str] = []
    if not isinstance(doc, dict):
        return ["not an object"]
    for name in ("schema", "media", "engine", "language", "words"):
        if name not in doc:
            errs.append("missing {:s}".format(name))
    if errs:
        return errs
    if doc["schema"] != SCHEMA:
        errs.append("schema is {!r}, not {:s}".format(doc["schema"], SCHEMA))
    media = doc["media"]
    if not isinstance(media, dict):
        errs.append("media is not an object")
    else:
        for name in ("path", "key", "duration_s"):
            if name not in media:
                errs.append("media.{:s} missing".format(name))
        if not isinstance(media.get("path", ""), str):
            errs.append("media.path is not a string")
        if "key" in media and not (isinstance(media["key"], str) and _KEY_RE.match(media["key"])):
            errs.append("media.key is not 16 hex characters")
        if "size" in media and not (isinstance(media["size"], int) and not isinstance(media["size"], bool)):
            errs.append("media.size is not an integer")
        if "duration_s" in media and not _is_number(media["duration_s"]):
            errs.append("media.duration_s is not a number")
    engine = doc["engine"]
    if not isinstance(engine, dict):
        errs.append("engine is not an object")
    else:
        for name in ("name", "model"):
            if not isinstance(engine.get(name), str):
                errs.append("engine.{:s} missing".format(name))
        if "timing" in engine and engine["timing"] not in ("dtw", "token", "remote"):
            errs.append("engine.timing is {!r}".format(engine["timing"]))
    if "revision" in doc and not (isinstance(doc["revision"], int) and not isinstance(doc["revision"], bool)):
        errs.append("revision is not an integer")
    if "growth" in doc and not isinstance(doc["growth"], list):
        errs.append("growth is not a list")
    if "covered" in doc and _spans_of(doc["covered"]) is None:
        errs.append("covered is not a list of [start, end] spans")
    if not isinstance(doc["language"], str):
        errs.append("language is not a string")
    if not isinstance(doc["words"], list):
        errs.append("words is not a list")
    else:
        for i, w in enumerate(doc["words"]):
            if not isinstance(w, dict) or not isinstance(w.get("w"), str) \
                    or not _is_number(w.get("start")) or not _is_number(w.get("end")):
                errs.append("words[{:d}] needs w, start and end".format(i))
                break
            if "p" in w and not _is_number(w["p"]):
                errs.append("words[{:d}].p is not a number".format(i))
                break
    return errs


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read(path: str | os.PathLike) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write(path: str | os.PathLike, doc: dict[str, Any]) -> Path:
    """Write *doc* (validated) atomically; returns the path."""
    errs = validate(doc)
    if errs:
        raise ValueError("not a {:s}: {:s}".format(SCHEMA, "; ".join(errs)))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def words(transcript: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The word list of *transcript* (``[]`` for ``None`` or a broken one)."""
    if not isinstance(transcript, dict) or not isinstance(transcript.get("words"), list):
        return []
    return [w for w in transcript["words"] if isinstance(w, dict) and "w" in w]


def language_code(name: str) -> str:
    """``"english"`` -> ``"en"``; a code stays a code."""
    low = str(name or "").strip().lower()
    return _LANGUAGE_NAMES.get(low, low)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _media_block(media_path: str, key: str, size: int, duration: float) -> dict[str, Any]:
    return {"path": str(media_path).replace("\\", "/"), "key": key, "size": int(size),
            "duration_s": round(float(duration or 0.0), 3)}


# -- Partial transcripts (#739) -----------------------------------------------------------

def _spans_of(raw: Any) -> list[tuple[float, float]] | None:
    """*raw* (a ``covered`` value) as sorted, merged ``(a, b)`` spans; ``None`` when it is not a list of them."""
    if not isinstance(raw, (list, tuple)):
        return None
    out = []
    for item in raw:
        if not (isinstance(item, (list, tuple)) and len(item) == 2 and _is_number(item[0]) and _is_number(item[1])
                and item[1] > item[0] >= 0):
            return None
        out.append((float(item[0]), float(item[1])))
    return merge_spans(out)


def merge_spans(spans: Any, gap: float = _SPAN_EPS_S) -> list[tuple[float, float]]:
    """*spans* sorted, with the ones closer than *gap* seconds joined."""
    out: list[tuple[float, float]] = []
    for a, b in sorted((float(a), float(b)) for a, b in spans if float(b) > float(a)):
        if out and a <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def cap_spans(spans: Any, gap: float = _SPAN_EPS_S, limit: int = MAX_SPANS) -> list[tuple[float, float]]:
    """*spans* joined where closer than *gap*; more than *limit* of them: the gap is doubled until at most *limit*
    are left (a request of 100 small parts is a few reads, not 100 seeks)."""
    gap = max(float(gap), _SPAN_EPS_S)
    out = merge_spans(spans, gap)
    while len(out) > limit and len(out) > 1:
        gap *= 2.0
        out = merge_spans(out, gap)
    return out


def merge_windows(windows: Any, gap: float = MERGE_GAP_S) -> list[tuple[float, float]]:
    """The union of the *windows* of one file: ones closer than *gap* seconds to each other are one, and when
    that leaves more than :data:`MAX_SPANS` spans the gap grows (doubled) until it does not."""
    return cap_spans(windows, gap)


def doc_spans(doc: Any) -> list[tuple[float, float]] | None:
    """The spans *doc* covers; ``None`` for the whole file (no ``covered`` field)."""
    if not isinstance(doc, dict) or "covered" not in doc:
        return None
    return _spans_of(doc["covered"]) or []


def _duration(doc: Any) -> float:
    media = doc.get("media") if isinstance(doc, dict) else None
    value = media.get("duration_s") if isinstance(media, dict) else 0
    return float(value) if _is_number(value) else 0.0


def covers(doc: Any, a: float, b: float) -> bool:
    """*doc* has the words of seconds *a* to *b* of its file: no ``covered`` field means all of it."""
    if not isinstance(doc, dict):
        return False
    spans = doc_spans(doc)
    if spans is None:
        return True
    return any(s <= a + _SPAN_EPS_S and e >= b - _SPAN_EPS_S for s, e in spans)


def covered_seconds(doc: Any, a: float, b: float) -> float:
    """How many of the seconds *a* to *b* *doc* covers."""
    if not isinstance(doc, dict) or b <= a:
        return 0.0
    spans = doc_spans(doc)
    if spans is None:
        return b - a
    return sum(max(0.0, min(e, b) - max(s, a)) for s, e in spans)


def missing(doc: Any, a: float, b: float) -> list[tuple[float, float]]:
    """The parts of seconds *a* to *b* that *doc* does not cover yet (all of it for ``None``)."""
    if b <= a:
        return []
    spans = doc_spans(doc) if isinstance(doc, dict) else []
    if spans is None:
        return []
    out, pos = [], a
    for s, e in spans:
        if e <= pos:
            continue
        if s >= b:
            break
        if s > pos + _SPAN_EPS_S:
            out.append((pos, min(s, b)))
        pos = max(pos, e)
        if pos >= b:
            break
    if pos < b - _SPAN_EPS_S:
        out.append((pos, b))
    return out


def strip_span(left: float, right: float, content_start: float, offset: float, fps: float, duration: float = 0.0,
               margin: float = 0.0) -> tuple[float, float] | None:
    """The seconds of its file a strip shows between its handles *left* and *right* (timeline frames), with
    *margin* seconds each side, clamped to the file when its *duration* is known; ``None`` when that can't be
    told.  One formula for it: Remove Silences' (``wand.silences.sound_window``), the one the captions use:
    a sound strip's *offset* (``sound_offset``) slips it."""
    if not fps or fps <= 0:
        return None
    from .wand import silences
    a, b = silences.sound_window(float(left), float(right), float(content_start), float(offset or 0.0), float(fps))
    if duration and duration > 0:
        b = min(b, duration)
    if b <= a:
        return None
    return max(0.0, a - margin), (min(duration, b + margin) if duration and duration > 0 else b + margin)


def strip_covered(doc: Any, left: float, right: float, content_start: float, offset: float, fps: float) -> bool:
    """*doc* has the words of the part of its file a strip shows (the shared test of "is this strip transcribed":
    Auto Captions, Edit by Transcript, the readers of the whole edit).  A whole transcript has every part; a partial
    one has it when its ``covered`` spans hold the strip's window (no margin: the words the strip plays)."""
    if not isinstance(doc, dict):
        return False
    if doc_spans(doc) is None:
        return True
    window = strip_span(left, right, content_start, offset, fps, _duration(doc))
    return window is not None and covers(doc, window[0], window[1])


def _letters(word: dict[str, Any]) -> str:
    return "".join(ch for ch in str(word.get("w", "")).lower() if ch.isalnum())


def _same_word(x: dict[str, Any], y: dict[str, Any]) -> bool:
    """*x* and *y* sit on the same stretch of sound and one is the start of the other ("hel" / "hello")."""
    inter = min(float(x["end"]), float(y["end"])) - max(float(x["start"]), float(y["start"]))
    shortest = min(float(x["end"]) - float(x["start"]), float(y["end"]) - float(y["start"]))
    a, b = _letters(x), _letters(y)
    return inter > 0.5 * max(shortest, 0.05) and bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))


def _union(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The words of a stretch both readings are trusted for (a part read twice): every word of the old reading, and
    every word of the new one that the old does not have.  A new word is the old one again when it is the same
    word starting within 0.4 s; "hel" and "hello" are one word and the whole one stays; a new word that sits on
    other old words (the readings disagree) is left out, the old reading stands.  So a word either reading
    found is kept once, and a word is never cut or doubled."""
    out = list(old)
    for wn in sorted(new, key=lambda w: float(w["start"])):
        letters_n = _letters(wn)
        twin = None
        for k, wo in enumerate(out):
            letters_o = _letters(wo)
            if letters_n and letters_o and (letters_n.startswith(letters_o) or letters_o.startswith(letters_n))                     and abs(float(wn["start"]) - float(wo["start"])) < 0.4:
                twin = k
                break
        if twin is not None:
            if len(letters_n) > len(_letters(out[twin])):
                out[twin] = wn              # the whole word, not the cut one
            continue
        if any(_overlaps(wn, wo) for wo in out):
            continue                        # another word there already: the readings disagree, the old stands
        out.append(wn)
    return sorted(out, key=lambda w: float(w["start"]))


def _overlaps(x: dict[str, Any], y: dict[str, Any]) -> bool:
    inter = min(float(x["end"]), float(y["end"])) - max(float(x["start"]), float(y["start"]))
    shortest = min(float(x["end"]) - float(x["start"]), float(y["end"]) - float(y["start"]))
    return inter > 0.5 * max(shortest, 0.05)


def _neighbours(doc: Any, a: float, b: float) -> tuple[bool, bool]:
    """Whether the transcript already has a part right before *a* and right after *b* (the span ``a`` to ``b`` is
    missing)."""
    spans = doc_spans(doc) if isinstance(doc, dict) else []
    if spans is None:
        return False, False
    left = any(e >= a - _SPAN_EPS_S and s < a for s, e in spans)
    right = any(s <= b + _SPAN_EPS_S and e > b for s, e in spans)
    return left, right


def read_range(doc: Any, span: tuple[float, float], duration: float = 0.0) -> tuple[float, float]:
    """The seconds to read for the missing *span*.  The first and the last seconds of a read are not reliable (a
    phrase the edge cuts is dropped, and nothing comes back for the first seconds after a cut), so a read goes
    :data:`EDGE_S` past the span on each side, and only the read less :data:`GUARD_S` at such an edge counts as
    covered.  Where a part the transcript already has lies next to the span the read goes :data:`OVERLAP_S` into
    it instead: both readings count in that overlap.  No edge at the start or the end of the file."""
    a, b = float(span[0]), float(span[1])
    spans = doc_spans(doc) if isinstance(doc, dict) else []
    if spans is None:
        return a, b
    left, right = _neighbours(doc, a, b)
    lo = max(0.0, a - (OVERLAP_S if left else EDGE_S))
    hi = b + (OVERLAP_S if right else EDGE_S)
    if duration:
        hi = min(duration, hi)
    return lo, hi


def read_claim(doc: Any, span: tuple[float, float], read: tuple[float, float], duration: float = 0.0
               ) -> tuple[float, float]:
    """What a read of *span* (as :func:`read_range` gave it) is trusted for: the read less :data:`GUARD_S` at an
    edge that is not the file's start or end; at a side next to a part already there, that part's own end."""
    a, b = float(span[0]), float(span[1])
    lo, hi = float(read[0]), float(read[1])
    left, right = _neighbours(doc, a, b)
    cl = a if left else (0.0 if lo <= _SPAN_EPS_S else lo + GUARD_S)
    ch = b if right else (max(b, duration) if duration and hi >= duration - _SPAN_EPS_S else hi - GUARD_S)
    return min(cl, a), max(ch, b)


MAX_GROWTH = 32             # the growth log keeps the newest entries; a position older than that can't be followed


def revision(doc: Any) -> int:
    """How many times the word list of *doc* changed by a merge (0 for a transcript made before, #739)."""
    value = doc.get("revision") if isinstance(doc, dict) else 0
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def remap(doc: Any, position: int, from_revision: int) -> int | None:
    """Where the word that was at *position* in *doc* at revision *from_revision* is now; ``None`` when that
    word was replaced (or the log can't tell).  Every merge logged ``[revision, index, removed, added]``: words
    from *index* on move by ``added - removed``, the removed ones are gone; a whole run after a partial one
    logged ``[revision, "map", [new index or -1, ...]]``."""
    now = revision(doc)
    from_revision = int(from_revision or 0)
    if from_revision == now:
        return int(position)
    if from_revision > now or from_revision < 0:
        return None
    log = {}
    for entry in (doc.get("growth") if isinstance(doc, dict) else None) or []:
        if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], int):
            log[entry[0]] = entry
    pos: int | None = int(position)
    for rev in range(from_revision + 1, now + 1):
        entry = log.get(rev)
        if entry is None or pos is None:
            return None
        if len(entry) == 3 and entry[1] == "map":
            table = entry[2]
            pos = int(table[pos]) if 0 <= pos < len(table) and table[pos] >= 0 else None
        elif len(entry) in (4, 5):
            at, removed, added = entry[1], entry[2], entry[3]
            if pos >= at + removed:
                pos += added - removed
            elif pos >= at:
                hit = entry[4][pos - at] if len(entry) == 5 and 0 <= pos - at < len(entry[4]) else -1
                if hit is None or hit < 0:
                    return None
                pos = at + hit
        else:
            return None
    return pos


def _pieces_sum(parts: list[dict[str, Any]]) -> dict[str, Any]:
    total: dict[str, Any] = {"scheme": PIECES_SCHEME, "count": 0, "sent": 0, "no_speech": 0, "retried": 0, "failed": []}
    for part in parts:
        pc = part.get("pieces") if isinstance(part, dict) else None
        if not isinstance(pc, dict):
            continue
        for k in ("count", "sent", "no_speech", "retried", "resent"):
            if _is_number(pc.get(k)):
                total[k] = total.get(k, 0) + int(pc[k])
        total["failed"].extend(f for f in pc.get("failed") or [] if isinstance(f, (list, tuple)))
        if _is_number(pc.get("scheme")):
            total["scheme"] = min(total["scheme"], pc["scheme"])
    return total


def _engine_with_part(base: dict[str, Any], part_doc: dict[str, Any], span: tuple[float, float]) -> dict[str, Any]:
    """*base*'s engine block with the facts about the pieces kept per span (``parts``) and added up
    (``pieces``): what a part left out stays known after other parts are added."""
    engine = dict(base.get("engine") or {})
    parts = [p for p in engine.get("parts") or [] if isinstance(p, dict) and isinstance(p.get("span"), list)]
    if not parts and isinstance(engine.get("pieces"), dict):
        whole = [0.0, round(_duration(base), 3)]
        parts = [{"span": whole, "pieces": engine["pieces"]}]
    new = (part_doc.get("engine") or {}).get("pieces") if isinstance(part_doc.get("engine"), dict) else None
    a, b = float(span[0]), float(span[1])
    parts = [p for p in parts if not (a - _SPAN_EPS_S <= p["span"][0] and p["span"][1] <= b + _SPAN_EPS_S)]
    if isinstance(new, dict):
        parts.append({"span": [round(a, 3), round(b, 3)], "pieces": new})
    parts.sort(key=lambda p: p["span"][0])
    engine["parts"] = parts
    if parts:
        engine["pieces"] = _pieces_sum(parts)
    return engine


def merge(doc: dict[str, Any] | None, part_doc: dict[str, Any], span: tuple[float, float],
          read: tuple[float, float] | None = None) -> dict[str, Any]:
    """*doc* with the words of the missing *span* (seconds in the file) taken from *part_doc* (times already in
    file time).  *read*: what was really read (:func:`read_range`): *span* and, past it, edges that are not
    trusted (:data:`GUARD_S`) or, next to a part the transcript already has, an overlap with it.  In that
    overlap both readings count: every word either found is kept once (:func:`_union`), so none is lost, cut or
    doubled.  ``covered`` grows by what the read is trusted for (:func:`read_claim`) and is dropped when it
    reaches the whole file (within :data:`_WHOLE_TOL_S`).  *doc* ``None`` (nothing before): *part_doc* covering
    that.  A *doc* that covers the whole file stays whole.  The word list's change is logged (``revision``,
    ``growth``: :func:`remap`)."""
    a, b = float(span[0]), float(span[1])
    ra, rb = (float(read[0]), float(read[1])) if read else (a, b)
    duration = max(_duration(doc), _duration(part_doc))
    base = dict(doc) if isinstance(doc, dict) else dict(part_doc, words=[])
    if not isinstance(doc, dict):
        for name in ("revision", "growth"):
            base.pop(name, None)
        base["engine"] = {k: v for k, v in (base.get("engine") or {}).items() if k not in ("pieces", "parts")}
    spans = doc_spans(base) if isinstance(doc, dict) else []
    old = list(base.get("words") or [])
    top_edge = bool(duration) and b >= duration - _WHOLE_TOL_S
    claim = (a, b)
    if read is None:
        low = 0.0 if a <= _WHOLE_TOL_S else a
        top = float("inf") if top_edge else b
    else:
        left, right = _neighbours(doc, a, b) if isinstance(doc, dict) else (False, False)
        claim = read_claim(doc if isinstance(doc, dict) else None, span, (ra, rb), duration)
        both = old + words(part_doc)
        start_edge = ra <= _SPAN_EPS_S
        end_edge = bool(duration) and rb >= duration - _SPAN_EPS_S
        new_words = words(part_doc)
        zones = []
        if left:
            low = ra if start_edge else ra + GUARD_S            # the part read twice: from the new read's trusted start
            zones.append((low, a))
        else:
            low = 0.0 if start_edge else claim[0]
        if right:
            top = rb if end_edge else rb - GUARD_S
            zones.append((b, top))
        else:
            top = float("inf") if end_edge else claim[1]
    starts = [float(w["start"]) for w in old]
    first = sum(1 for s in starts if s < low)
    removed = sum(1 for s in starts if low <= s < top)
    added = sorted((w for w in words(part_doc) if low <= float(w["start"]) < top), key=lambda w: float(w["start"]))
    for z0, z1 in (zones if read is not None else []):
        # in a part read twice both readings count: every word either found, once
        inside = [w for w in old if z0 <= float(w["start"]) < z1]
        rest = [w for w in added if not z0 <= float(w["start"]) < z1]
        fresh = [w for w in added if z0 <= float(w["start"]) < z1]
        added = sorted(rest + _union(inside, fresh), key=lambda w: float(w["start"]))
    base["words"] = old[:first] + added + old[first + removed:]
    media = dict(base.get("media") or {})
    if duration:
        media["duration_s"] = round(duration, 3)
    base["media"] = media
    base["engine"] = _engine_with_part(base, part_doc, span)
    rev = revision(base)
    if removed or added:
        rev += 1
        base["revision"] = rev
        # an old word the new reading has again (the same word within 0.15 s) keeps a position: where it went
        table, j = [], 0
        for wo in old[first:first + removed]:
            hit = -1
            for k in range(j, len(added)):
                if float(added[k]["start"]) > float(wo["start"]) + 0.15:
                    break
                if abs(float(added[k]["start"]) - float(wo["start"])) <= 0.15 and _letters(added[k])                         and _letters(added[k]) == _letters(wo):
                    hit, j = k, k + 1
                    break
            table.append(hit)
        entry = [rev, first, removed, len(added)] + ([table] if any(t >= 0 for t in table) else [])
        base["growth"] = ([e for e in base.get("growth") or [] if isinstance(e, list)] + [entry])[-MAX_GROWTH:]
    if spans is None:
        base.pop("covered", None)
        return base
    joined = merge_spans(spans + [claim])
    if duration and len(joined) == 1 and joined[0][0] <= _WHOLE_TOL_S and joined[-1][1] >= duration - _WHOLE_TOL_S:
        base.pop("covered", None)
    else:
        base["covered"] = [[round(s, 3), round(e, 3)] for s, e in joined]
    return base


def replace_whole(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """*new* (a transcript of the whole file) taking the place of *old*: its revision is one more and the log
    gets one entry that maps each old word position to the new word of the same text that starts within 0.05 s of
    it (``-1``: none, :func:`remap` says ``None``)."""
    if not isinstance(old, dict) or not old.get("words"):
        return new
    before, after = list(old.get("words") or []), list(new.get("words") or [])
    table, j = [], 0
    try:
        for w in before:
            s, text = float(w["start"]), str(w["w"])
            while j < len(after) and float(after[j]["start"]) < s - 0.05:
                j += 1
            hit, k = -1, j
            while k < len(after) and float(after[k]["start"]) <= s + 0.05:
                if str(after[k]["w"]) == text:
                    hit = k
                    break
                k += 1
            table.append(hit)
    except (KeyError, TypeError, ValueError):
        table = [-1] * len(before)
    rev = revision(old) + 1
    out = dict(new, revision=rev)
    out["growth"] = ([e for e in old.get("growth") or [] if isinstance(e, list)] + [[rev, "map", table]])[-MAX_GROWTH:]
    return out


def shift_words(doc: dict[str, Any], offset: float) -> dict[str, Any]:
    """*doc* with every word *offset* seconds later (a part read from the middle of a file)."""
    if offset:
        for w in words(doc):
            w["start"] = round(w["start"] + offset, 3)
            w["end"] = round(w["end"] + offset, 3)
    return doc


def plan_spans(doc: Any, need: Any, duration: float) -> list[tuple[float, float]] | None:
    """What a request has to transcribe: ``None`` the whole file, ``[]`` nothing, else the spans still missing.

    *need*: the spans (seconds in the file) the strips show, ``None`` for the whole file.  The whole file when
    its length is not known, is under :data:`WHOLE_FILE_BELOW_S`, or the missing spans are
    :data:`WHOLE_FILE_MISSING_FRACTION` of it or more.  More than :data:`MAX_SPANS` missing spans are joined
    (the gap doubled) until there are at most that many."""
    if need is None or duration <= 0:
        return [] if (isinstance(doc, dict) and doc_spans(doc) is None) else None
    todo: list[tuple[float, float]] = []
    for a, b in merge_spans(need):
        todo.extend(missing(doc, max(0.0, a), min(duration, b)))
    todo = cap_spans(todo)
    if not todo:
        return []
    if duration < WHOLE_FILE_BELOW_S or sum(e - s for s, e in todo) >= WHOLE_FILE_MISSING_FRACTION * duration:
        return None
    return todo


def spans_text(spans: Any, duration: float = 0.0) -> str:
    """"12:30 to 14:45 of 2:01:10": *spans* in plain words (at most three, then "and N more")."""
    def clock(seconds: float) -> str:
        seconds = max(0, int(round(seconds)))
        return "{:d}:{:02d}:{:02d}".format(seconds // 3600, seconds // 60 % 60, seconds % 60) if seconds >= 3600 \
            else "{:d}:{:02d}".format(seconds // 60, seconds % 60)
    rows = ["{:s} to {:s}".format(clock(a), clock(b)) for a, b in list(spans)[:3]]
    text = ", ".join(rows) + (" and {:d} more".format(len(spans) - 3) if len(spans) > 3 else "")
    return text + (" of " + clock(duration) if duration else "")


# -- whisper-server verbose_json -> words -------------------------------------------------

def _is_special(token_text: str) -> bool:
    t = str(token_text or "").strip()
    return t.startswith("[_") or t.startswith("<|")


def _has_letters(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def word_cap(text: str) -> float:
    """The longest a word may last (#540): 0.25 s + 0.09 s per letter or digit, at most
    :data:`MAX_WORD_S` -- "a" 0.34 s, "the" 0.52 s, "world" 0.70 s, eight letters or more 1 s."""
    letters = sum(1 for ch in str(text or "") if ch.isalnum())
    return min(MAX_WORD_S, _CAP_BASE_S + _CAP_PER_LETTER_S * max(1, letters))


def _finish(raw: list[list[Any]], duration: float) -> list[dict[str, Any]]:
    """Monotonic starts; end = the next start, at most :func:`word_cap` after the start."""
    for i in range(1, len(raw)):
        raw[i][0] = max(raw[i][0], raw[i - 1][0] + 0.01)
    out = []
    for i, (start, _end, text, p) in enumerate(raw):
        cap = word_cap(text)
        nxt = raw[i + 1][0] if i + 1 < len(raw) else (duration or start + cap)
        word = {"w": text, "start": round(start, 3), "end": round(max(start, min(nxt, start + cap)), 3)}
        if p is not None:
            word["p"] = round(p, 3)
        out.append(word)
    return out


def verbose_json_words(vj: dict[str, Any], dtw_offset_s: float = DTW_OFFSET_S) -> tuple[list[dict[str, Any]], str]:
    """``(words, timing)`` from a whisper-server ``verbose_json``.

    With ``max_len=1`` + ``split_on_word`` every non-empty segment is one word, and its
    first token carries the DTW onset (``t_dtw``, 10 ms units; -1 without DTW).  A segment
    that is only punctuation joins the word before it.  *timing* is "dtw" when every word
    had a DTW onset, else "token".
    """
    raw: list[list[Any]] = []
    all_dtw = True
    for seg in vj.get("segments") or []:
        text = str(seg.get("text") or "").strip()
        toks = [t for t in (seg.get("words") or []) if isinstance(t, dict) and not _is_special(t.get("word"))]
        if not text or not toks:
            continue
        probs = [float(t["probability"]) for t in toks if _is_number(t.get("probability"))]
        p = min(probs) if probs else None
        if raw and not _has_letters(text):
            prev = raw[-1]
            prev[2] += text
            if p is not None:
                prev[3] = p if prev[3] is None else min(prev[3], p)
            continue
        t_dtw = toks[0].get("t_dtw", -1)
        if _is_number(t_dtw) and t_dtw >= 0:
            start = t_dtw / 100.0 + dtw_offset_s
        else:
            all_dtw = False
            start = float(seg.get("start") or 0.0)
        raw.append([max(0.0, start), float(seg.get("end") or start), text, p])
    duration = float(vj.get("duration") or 0.0)
    return _finish(raw, duration), ("dtw" if all_dtw else "token")


def from_verbose_json(vj: dict[str, Any], media_path: str, key: str, size: int, model: str,
                      build: str = "", version: str = "", language: str = "") -> dict[str, Any]:
    """A ``bfa_coworker.transcript/1`` from whisper-server's ``verbose_json`` answer."""
    word_list, timing = verbose_json_words(vj)
    langs = vj.get("language_probabilities") or {}
    lang = max(langs, key=langs.get) if isinstance(langs, dict) and langs else language_code(
        vj.get("language") or language)
    engine: dict[str, Any] = {
        "name": "whisper.cpp", "model": model,
        "route": "whisper-server /inference verbose_json max_len=1 split_on_word -nfa --dtw",
        "timing": timing,
    }
    if version:
        engine["version"] = version
    if build:
        engine["build"] = build
    if timing == "dtw":
        engine["dtw_offset_s"] = DTW_OFFSET_S
    return {"schema": SCHEMA, "media": _media_block(media_path, key, size, vj.get("duration") or 0.0),
            "engine": engine, "language": lang or language_code(language) or "auto",
            "created": _now(), "words": word_list}


# -- OpenAI-compatible /v1/audio/transcriptions -> words ----------------------------------

def from_openai(resp: dict[str, Any], media_path: str, key: str, size: int, model: str,
                provider: str = "", language: str = "") -> dict[str, Any]:
    """A transcript from an OpenAI-style ``verbose_json`` with ``timestamp_granularities[]=word``.

    Its words carry no punctuation; the punctuation of the segment text is not re-attached.
    """
    raw: list[list[Any]] = []
    for w in resp.get("words") or []:
        if not isinstance(w, dict):
            continue
        text = str(w.get("word") or "").strip()
        if not text or not _is_number(w.get("start")):
            continue
        start = float(w["start"])
        end = float(w["end"]) if _is_number(w.get("end")) else start
        raw.append([max(0.0, start), end, text, None])
    for i in range(1, len(raw)):
        raw[i][0] = max(raw[i][0], raw[i - 1][0] + 0.01)
    duration = float(resp.get("duration") or 0.0)
    word_list = []
    for s, e, text, _p in raw:  # the provider's own ends
        word_list.append({"w": text, "start": round(s, 3), "end": round(max(e, s), 3)})
    engine = {"name": "remote", "model": model, "route": "/v1/audio/transcriptions verbose_json word",
              "timing": "remote"}
    if provider:
        engine["build"] = provider
    lang = language_code(resp.get("language") or "") or language_code(language) or "auto"
    return {"schema": SCHEMA, "media": _media_block(media_path, key, size, duration),
            "engine": engine, "language": lang, "created": _now(), "words": word_list}


# -- Media time -> timeline ---------------------------------------------------------------

def media_to_frame(t: float, content_start: float, fps: float) -> float:
    """The timeline frame of media time *t* (s) for a strip whose content starts at
    *content_start* (``strip.content_start``), media at the scene's frame rate *fps*."""
    return float(content_start) + float(t) * float(fps)


def strip_words(word_list: list[dict[str, Any]], content_start: float, fps: float,
                left_handle: float | None = None, right_handle: float | None = None) -> list[dict[str, Any]]:
    """*word_list* with ``frame_start`` / ``frame_end`` on the timeline; with the handles,
    only the words that start where the strip is visible (``left <= frame < right``)."""
    out = []
    for w in word_list:
        f0 = media_to_frame(w["start"], content_start, fps)
        f1 = media_to_frame(w["end"], content_start, fps)
        if left_handle is not None and f0 < left_handle:
            continue
        if right_handle is not None and f0 >= right_handle:
            continue
        out.append(dict(w, frame_start=round(f0, 2), frame_end=round(f1, 2)))
    return out


# -- For other features (#376 captions, Remove Silences, Suggest) -------------------------

def _blend_path() -> str:
    try:
        import bpy  # pylint: disable=import-outside-toplevel,import-error
        return str(bpy.data.filepath or "")
    except Exception:  # pylint: disable=broad-exception-caught
        return ""


def load_for_media(path: str, model: str | None = None, language: str | None = None,
                   blend_path: str | None = None, fallback_dir: str | os.PathLike = "",
                   window: Any = None) -> dict[str, Any] | None:
    """The cached transcript of the media file *path* (any model / language when ``None``),
    or ``None`` when it was never transcribed (or the file is gone).

    *blend_path* defaults to the open .blend (unsaved: the add-on's cache folder).
    """
    try:
        key, _size = media_key(path)
    except OSError:
        return None
    if blend_path is None:
        blend_path = _blend_path()
    found = find_cached_both(key, model, language, blend_path or "", fallback_dir, window)
    if found is None:
        return None
    try:
        return read(found)
    except (OSError, ValueError):
        return None
