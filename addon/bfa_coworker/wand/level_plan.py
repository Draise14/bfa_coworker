# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice's plan (#697): which gain each sentence gets and where the volume curve's keys go.  Free of
``bpy`` (like ``cut_plan``), deterministic, and only numbers in, numbers out.

Input (all times in seconds from the start of the envelope, the same for every list):

* the **sentences** ``[(start, end)]`` of one sound strip (the transcript's, or phrases found in the sound,
  :func:`phrases`);
* the loudness **envelope** (dB per ``window_s`` window; what ``wand.sequencer._envelope`` reads) and the
  **peaks** (the largest sample per window, 1.0 = full scale);
* the **gaps**: stretches the reader could not read (they get no change);
* the settings: target, strength, the limit of the riding, whether to raise the whole strip.

Two parts, in this order:

1. **The whole strip** (``raise_whole``): one steady gain that brings the strip's speech loudness to the target.  The
   strip's loudness is the standard's (BS.1770) integrated loudness of the speech: 400 ms blocks every 100 ms,
   inside the sentences only, blocks under -70 dB and blocks more than 10 dB under the mean of the rest left out
   (plain power, no K-weighting: on the 2-hour test episode the weighting moved a sentence by 0.14 dB on average).
   It is limited only by the peak protection below.
2. **The riding**: each sentence is moved *around* that level: ``strength * (strip loudness - sentence loudness)``,
   held to plus or minus ``max_change_db``.  A sentence is measured as the strip is (the same blocks and gates), so a
   sentence at the strip's loudness is not moved.  With ``raise_whole`` off the first part is 0 dB and the sentences
   are evened out around the strip's present loudness.

The peak protection: a sentence's total gain is held to what keeps its loudest sample under ``ceiling_db`` (a
Sequencer sound strip has no limiter: a mixdown cuts every sample at full scale), never below 0 dB.  It also holds
everywhere between the sentences, not only in them: where the curve would push a loud sound (a laugh, a click, a
word the transcript has none for) over the ceiling, a short dip takes the gain down to what fits (:func:`guard`).

The curve: sentences closer than ``min_ramp_s`` share one gain (no room for a ramp); neighbouring sentences whose
gains lie within ``hysteresis_db`` of each other share one gain too (held to the smallest peak limit among them).  A
pause takes the **lower** gain of the two sentences beside it, and the ramp sits next to the sentence with the
higher gain, :data:`RAMP_OFFSET_S` off its words (across the pause when it is shorter), ``max(min_ramp_s, change /
RAMP_DB_PER_S)`` long.  Before the first sentence and after the last the gain of that sentence holds.  A sentence
far under the strip's loudness (:data:`QUIET_BELOW_DB`) is not speech to level (a stray word in the room): it
holds the gain of its neighbour.  A sentence over an unread stretch gets no change (0 dB).

Whole-strip gain also lifts the room noise by the same amount; the dialog says so.

The keys are ``(seconds, gain_dB)``: gains relative to what the strip's volume is now.
"""

from __future__ import annotations

__all__ = (
    "CEILING_DB",
    "DEFAULT_HEADROOM_DB",
    "DEFAULT_TARGET_DB",
    "HEADROOMS",
    "HYSTERESIS_DB",
    "MAX_CHANGE_DB",
    "MAX_HEADROOM_DB",
    "MIN_HEADROOM_DB",
    "MIN_RAMP_S",
    "Plan",
    "QUIET_BELOW_DB",
    "RAMP_DB_PER_S",
    "RAMP_OFFSET_S",
    "TARGETS",
    "db_to_volume",
    "expand_keys",
    "guard",
    "headroom_for",
    "measure",
    "phrase_threshold",
    "phrases",
    "plan",
    "preview_lines",
    "stats_of",
    "target_for",
    "target_label",
)

import bisect
import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import silences

# (id, plain name, loudness in dB, tooltip): what the dialog and the tool offer.  The numbers are loudness as a
# loudness meter reads it (integrated, the speech of the strip; checked with a BS.1770 meter on mixdowns); video sites
# ask for about -14 and podcasts for about -16.
TARGETS = (
    ("VIDEO", "Video sites", -14.0, "About what video sites play at (-14)"),
    ("PODCAST", "Podcast", -16.0, "About what podcasts are delivered at (-16)"),
    ("QUIET", "Quiet", -20.0, "A softer voice that leaves room for music and sound effects (-20)"),
)
DEFAULT_TARGET_DB = -16.0
MAX_CHANGE_DB = 12.0        # the most a sentence is moved around the strip's level (up or down)
CEILING_DB = -1.0           # the loudest sample stays under this (dB below full scale)
# (id, plain name, dB under full scale, tooltip): the Headroom the dialog offers (#748).  The first is CEILING_DB.
HEADROOMS = (
    ("STANDARD", "Standard", 1.0, "No sound is raised past 1 dB under full scale"),
    ("SAFE", "Safe", 3.0, "No sound is raised past 3 dB under full scale: more room for a later mix, music or a limiter"),
    ("EXTRA", "Extra Safe", 6.0, "No sound is raised past 6 dB under full scale: the most room, the voice lands lower"),
)
DEFAULT_HEADROOM_DB = -CEILING_DB
MIN_HEADROOM_DB = 0.5       # the chat tool takes any number between these
MAX_HEADROOM_DB = 12.0
HYSTERESIS_DB = 2.0
MIN_RAMP_S = 0.15
DIP_PAD_S = 0.05            # a dip is this much wider than the sound each side: Blender reads the curve once a frame, a dip
#                             shorter than a frame or two could fall between two readings
RAMP_OFFSET_S = 0.1         # a ramp starts this far from the sentence with the higher gain
RAMP_DB_PER_S = 40.0        # a 12 dB change takes 0.3 s
BLOCK_WINDOWS = 40          # 400 ms of 10 ms windows
HOP_WINDOWS = 10            # a block every 100 ms
ABSOLUTE_GATE_DB = -70.0    # blocks under this do not count
RELATIVE_GATE_DB = 10.0     # nor do blocks this far under the mean of the rest
QUIET_BELOW_DB = 40.0       # a sentence this far under the strip's loudness is left alone
_MIN_KEY_DB = 0.25          # a curve that never leaves 0 dB by more than this is not written


def target_for(name: Any) -> float | None:
    """The loudness of the target *name* (``"PODCAST"``, ``"Podcast"``, ``"podcast (-16)"``) or None."""
    text = str(name).strip().lower()
    for ident, label, value, _tip in TARGETS:
        if text in (ident.lower(), label.lower(), "{:s} ({:.0f})".format(label, value).lower()):
            return value
    return None


def headroom_for(ident: str) -> float:
    """The dB under full scale of the Headroom choice *ident* (the standard one for an unknown id)."""
    return next((v for i, _l, v, _t in HEADROOMS if i == ident), DEFAULT_HEADROOM_DB)


def target_label(value: float) -> str:
    """``"Podcast (-16)"`` for a named target, else ``"-18 dB"``."""
    for _ident, label, number, _tip in TARGETS:
        if abs(number - value) < 1e-9:
            return "{:s} ({:.0f})".format(label, number)
    return "{:.0f} dB".format(value)


def db_to_volume(base: float, gain_db: float, ceiling: float = 100.0) -> float:
    """The strip volume that is *gain_db* louder than the volume *base* (a Sequencer strip's volume goes to 100)."""
    return max(0.0, min(ceiling, base * 10.0 ** (gain_db / 20.0)))


def expand_keys(keys: Sequence[tuple[float, float]], max_step_db: float = 3.0) -> list[tuple[float, float]]:
    """*keys* with every ramp cut into steps of at most *max_step_db*, evenly in time and in dB.  A strip's volume is
    a factor, and Blender interpolates a factor linearly between keys: one key pair across a 16 dB ramp would play
    3 dB louder than planned in the middle.  With steps of 3 dB it is within 0.2 dB of the plan (and never lower)."""
    out: list[tuple[float, float]] = []
    for key in keys:
        if out and abs(key[1] - out[-1][1]) > max_step_db + 1e-9:
            (t0, g0), (t1, g1) = out[-1], key
            n = int(math.ceil(abs(g1 - g0) / max_step_db - 1e-9))
            out.extend((t0 + (t1 - t0) * i / n, g0 + (g1 - g0) * i / n) for i in range(1, n))
        out.append(key)
    return out


def _db(power: float) -> float:
    return 10.0 * math.log10(power) if power > 1e-20 else -200.0


def _blocks(env: Sequence[float], first: int, last: int) -> list[float]:
    """Mean power of the 400 ms blocks (every 100 ms) of windows *first*..*last*; a shorter stretch is one block."""
    if last <= first:
        return []
    powers = [10.0 ** (v / 10.0) for v in env[first:last]]
    n = len(powers)
    if n <= BLOCK_WINDOWS:
        return [sum(powers) / n]
    total = [0.0] + list(itertools.accumulate(powers))
    return [(total[i + BLOCK_WINDOWS] - total[i]) / BLOCK_WINDOWS for i in range(0, n - BLOCK_WINDOWS + 1, HOP_WINDOWS)]


def _gated(blocks: Sequence[float]) -> tuple[float | None, float | None]:
    """``(mean power, relative gate)`` of *blocks* the standard's way: over -70 dB, then within 10 dB of their mean."""
    loud = [p for p in blocks if _db(p) > ABSOLUTE_GATE_DB]
    if not loud:
        return None, None
    gate = sum(loud) / len(loud) * 10.0 ** (-RELATIVE_GATE_DB / 10.0)
    kept = [p for p in loud if p >= gate]
    return (sum(kept) / len(kept) if kept else sum(loud) / len(loud)), gate


def _peak_db(peaks: Sequence[float] | None, first: int, last: int) -> float | None:
    if peaks is None:
        return None
    top = max(peaks[first:min(last, len(peaks))], default=None)
    return None if top is None else _db(top ** 2)


def measure(env: Sequence[float], peaks: Sequence[float] | None, start: float, end: float,
            window_s: float = 0.01) -> tuple[float | None, float | None]:
    """``(loudness dB, peak dB)`` of the windows between *start* and *end* seconds: the mean power of the 400 ms
    blocks over -70 dB (the plain power, as a meter would read this stretch on its own, without the program's
    relative gate), and the loudest sample.  A loudness is ``None`` when no block counts, a peak when there are no peaks."""
    first = max(0, int(round(start / window_s)))
    last = min(len(env), int(round(end / window_s)))
    if last <= first:
        return None, None
    loud = [p for p in _blocks(env, first, last) if _db(p) > ABSOLUTE_GATE_DB]
    return (_db(sum(loud) / len(loud)) if loud else None), _peak_db(peaks, first, last)


def phrase_threshold(env: Sequence[float]) -> float:
    """Where speech starts in this recording, relative to its own noise floor and speech level (dB): above the 10th
    percentile plus 10 dB and above the 90th percentile minus 30 dB, whichever is higher, never above -30."""
    sample = sorted(env[::10] or env)
    if not sample:
        return -40.0
    low = sample[int(0.10 * (len(sample) - 1))]
    high = sample[int(0.90 * (len(sample) - 1))]
    return min(-30.0, max(low + 10.0, high - 30.0))


def phrases(env: Sequence[float], window_s: float = 0.01, threshold_db: float | None = None, min_pause_s: float = 0.4,
            min_length_s: float = 0.2) -> list[tuple[float, float]]:
    """Without a transcript: the stretches of sound above *threshold_db* (None: :func:`phrase_threshold`, relative to
    the recording's own noise floor) that no pause of *min_pause_s* or more cuts (the loudness reader's own speech
    detection, the complement of ``silences.find_silences``), at least *min_length_s* long."""
    total = len(env) * window_s
    if total <= 0:
        return []
    if threshold_db is None:
        threshold_db = phrase_threshold(env)
    quiet = silences.find_silences(env, window_s, threshold_db, min_pause_s, 0.0, 0.0, total_s=total)
    out, cursor = [], 0.0
    for a, b in quiet + [(total, total)]:
        if a - cursor >= min_length_s - 1e-9:
            out.append((cursor, a))
        cursor = max(cursor, b)
    return out


@dataclass
class Plan:
    """What :func:`plan` found: ``sentences`` (one dict each: start, end, level, peak, gain, kind, why), ``keys``
    (``[(seconds, gain_db)]``) and ``stats`` (the numbers the preview lines say)."""

    sentences: list[dict[str, Any]] = field(default_factory=list)
    keys: list[tuple[float, float]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def _percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    pos = share * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, lo + 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _overlaps(gaps: Sequence[tuple[float, float]], start: float, end: float) -> bool:
    return any(a < end and b > start for a, b in gaps)


def _groups(items: list[dict[str, Any]], hysteresis_db: float, min_ramp_s: float) -> list[list[dict[str, Any]]]:
    """Runs of neighbouring sentences that share one gain: gains within *hysteresis_db* from first to last, or too
    close (under *min_ramp_s* apart) for a ramp between them.  Unread ones only with their own kind."""
    groups: list[list[dict[str, Any]]] = []
    for item in items:
        if groups and groups[-1][0]["kind"] == item["kind"]:
            last = groups[-1][-1]
            gains = [m["want"] for m in groups[-1]] + [item["want"]]
            touching = item["start"] - last["end"] < min_ramp_s - 1e-9
            if item["kind"] == "unread" or touching or max(gains) - min(gains) <= hysteresis_db + 1e-9:
                groups[-1].append(item)
                continue
        groups.append([item])
    return groups


def plan(sentences: Sequence[tuple[float, float]], env: Sequence[float], peaks: Sequence[float] | None, *,
         target_db: float = DEFAULT_TARGET_DB, strength: float = 1.0, max_change_db: float = MAX_CHANGE_DB,
         ceiling_db: float = CEILING_DB, hysteresis_db: float = HYSTERESIS_DB, min_ramp_s: float = MIN_RAMP_S,
         gaps: Sequence[tuple[float, float]] = (), window_s: float = 0.01, base_db: float = 0.0,
         level_offset_db: float = 0.0, raise_whole: bool = True) -> Plan:
    """The gain of every sentence and the keys of the curve (see the module's text).

    *base_db*: the strip's own volume in dB (what the strip plays at before any levelling), so the loudness and the
    peaks are those of what is heard; the gains are relative to it.  *level_offset_db* is added to the loudness only (not
    the peaks): the reader mixes the channels down to mono, which reads 3 dB above a loudness meter for a voice on both
    channels, so the caller passes -3 there."""
    strength = max(0.0, min(1.0, float(strength)))
    limit = max(0.0, float(max_change_db))
    total = len(env) * window_s
    ordered = sorted((max(0.0, float(a)), min(total, float(b))) for a, b in sentences if b > a)
    items: list[dict[str, Any]] = []
    blocks: list[list[float]] = []
    cursor = 0.0
    for start, end in ordered:
        start = max(start, cursor)
        if end - start < window_s * 0.5:
            continue
        cursor = end
        first, last = int(round(start / window_s)), min(len(env), int(round(end / window_s)))
        unread = _overlaps(gaps, start, end)
        items.append({"start": start, "end": end, "level": None, "peak": _peak_db(peaks, first, last),
                      "gain": 0.0, "want": 0.0, "cap": math.inf, "kind": "unread" if unread else "level",
                      "why": "unread" if unread else ""})
        blocks.append([] if unread else _blocks(env, first, last))
    pooled = [p for b in blocks for p in b]
    strip_power, gate = _gated(pooled)
    shift = base_db + level_offset_db
    strip_level = None if strip_power is None else _db(strip_power) + shift
    whole = (target_db - strip_level) if (raise_whole and strip_level is not None) else 0.0
    for row, own in zip(items, blocks):
        if row["peak"] is not None:
            row["peak"] += base_db
        if row["kind"] == "unread":
            continue
        loud = [p for p in own if _db(p) > ABSOLUTE_GATE_DB]
        kept = [p for p in loud if gate is not None and p >= gate]
        power = (sum(kept) / len(kept)) if kept else ((sum(loud) / len(loud)) if loud else None)
        row["level"] = None if power is None else _db(power) + shift
        if row["level"] is None or strip_level is None or row["level"] < strip_level - QUIET_BELOW_DB:
            row.update(kind="quiet", why="quiet")
            continue
        ride = max(-limit, min(limit, strength * (strip_level - row["level"])))
        why = "limit" if abs(strength * (strip_level - row["level"])) > limit + 1e-9 else ""
        want = whole + ride
        if row["peak"] is not None:
            cap = max(0.0, ceiling_db - row["peak"])
            row["cap"] = cap
            if want > cap + 1e-9:
                want, why = cap, ("over" if row["peak"] > ceiling_db + 1e-9 else "peak")
        row.update(want=want, why=why)
    heard = [r for r in items if r["kind"] != "quiet"]
    groups = _groups(heard, hysteresis_db, min_ramp_s)
    for group in groups:
        gain = 0.0 if group[0]["kind"] == "unread" else min(sum(m["want"] for m in group) / len(group),
                                                            min(m["cap"] for m in group))
        for member in group:
            member["gain"] = gain
            if member["why"] == "peak" and abs(gain - member["cap"]) > 1e-6:
                member["why"] = ""            # held by a neighbour's limit, not its own: not counted as held back
    for index, row in enumerate(items):
        if row["kind"] == "quiet":
            row["gain"] = _neighbour_gain(items, index)
    keys = _keys([(g[0]["start"], g[-1]["end"], g[0]["gain"]) for g in groups], min_ramp_s, window_s)
    if keys and all(abs(g) < _MIN_KEY_DB for _t, g in keys):
        keys = []
    dips = 0
    if keys and peaks:
        keys, dips = guard(keys, peaks, window_s, ceiling_db - base_db, min_ramp_s)
    stats = stats_of(items, target_db, strength)
    stats.update(dips=dips, overall=whole if strip_level is not None else 0.0, strip_level=strip_level,
                 raise_whole=bool(raise_whole), limit=limit, headroom=-float(ceiling_db))
    return Plan(sentences=items, keys=keys, stats=stats)


def _curve_at(keys: Sequence[tuple[float, float]], times: Sequence[float], t: float) -> float:
    """The curve's gain at second *t*: linear between keys, held before the first and after the last."""
    i = bisect.bisect_right(times, t)
    if i <= 0:
        return keys[0][1]
    if i >= len(keys):
        return keys[-1][1]
    (t0, g0), (t1, g1) = keys[i - 1], keys[i]
    return g0 if t1 <= t0 else g0 + (g1 - g0) * (t - t0) / (t1 - t0)


def guard(keys: list[tuple[float, float]], peaks: Sequence[float], window_s: float, ceiling_db: float,
          ramp_s: float = MIN_RAMP_S) -> tuple[list[tuple[float, float]], int]:
    """Hold the peak limit over the whole curve: where a window's loudest sample times the curve's gain would pass
    *ceiling_db* (the peaks are those of the strip as it plays now), the gain dips to what fits (never below 0 dB:
    what is already over the ceiling is the recording's), ramped down and up over *ramp_s*.  Returns the keys and
    the number of dips."""
    if not keys or not peaks:
        return keys, 0
    top = max(g for _t, g in keys)
    if top <= 0.0:
        return keys, 0
    limit = 10.0 ** (ceiling_db / 20.0)
    floor = limit / 10.0 ** (top / 20.0)
    times = [t for t, _g in keys]
    events: list[list[float]] = []
    for k, peak in enumerate(peaks):
        if peak <= floor:
            continue
        t = (k + 0.5) * window_s
        gain = _curve_at(keys, times, t)
        if gain <= 0.0 or peak * 10.0 ** (gain / 20.0) <= limit:
            continue
        fits = max(0.0, ceiling_db - 20.0 * math.log10(peak))
        if events and t - events[-1][1] < 2.0 * ramp_s + window_s:
            events[-1][1] = t + window_s / 2.0 + DIP_PAD_S
            events[-1][2] = min(events[-1][2], fits)
        else:
            events.append([t - window_s / 2.0 - DIP_PAD_S, t + window_s / 2.0 + DIP_PAD_S, fits])
    if not events:
        return keys, 0
    shape = []
    for a, b, fits in events:
        lead = max(window_s, min(ramp_s, a))
        shape.append((a - lead, a, b, b + ramp_s, fits))

    def dipped(t: float, g: float) -> float:
        for before, a, b, after, fits in shape:
            if before <= t <= after:
                if t < a:
                    fall = g if t <= before else fits + (g - fits) * (a - t) / (a - before)
                    return min(g, fall)
                if t <= b:
                    return min(g, fits)
                return min(g, fits + (g - fits) * (t - b) / (after - b))
        return g
    pts = {round(t, 6): g for t, g in keys}
    for before, a, b, after, fits in shape:
        for t in (before, a, b, after):
            pts[round(t, 6)] = _curve_at(keys, times, t)
    out = [(t, dipped(t, g)) for t, g in sorted(pts.items())]
    out = [(max(0.0, t), g) for t, g in out]
    return out, len(events)


def _neighbour_gain(items: list[dict[str, Any]], index: int) -> float:
    """What a quiet sentence plays at: the gain of the nearest sentence that is not quiet (the one before it first)."""
    for step in range(1, len(items)):
        for k in (index - step, index + step):
            if 0 <= k < len(items) and items[k]["kind"] != "quiet":
                return float(items[k]["gain"])
    return 0.0


def _keys(segments: list[tuple[float, float, float]], min_ramp_s: float, window_s: float) -> list[tuple[float, float]]:
    """The curve: a key at the first segment's start, then two at each change.  The pause takes the lower of the two
    gains: the ramp sits next to the sentence with the higher gain, :data:`RAMP_OFFSET_S` off its words, or across the
    pause when it is shorter."""
    if not segments:
        return []
    keys = [(segments[0][0], segments[0][2])]
    for (_s0, e0, g0), (s1, _e1, g1) in zip(segments, segments[1:]):
        if abs(g1 - g0) < 1e-9:
            continue
        pause = max(0.0, s1 - e0)
        width = max(min(pause, max(min_ramp_s, abs(g1 - g0) / RAMP_DB_PER_S)), window_s)
        room = max(0.0, pause - width)
        offset = min(RAMP_OFFSET_S, room)
        if g0 > g1:             # the sentence before is the higher: it keeps its gain a little past its words
            begin = e0 + offset if pause >= width else e0 + (pause - width) / 2.0
        else:                   # the sentence after is the higher: the ramp ends a little before its words
            begin = s1 - offset - width if pause >= width else e0 + (pause - width) / 2.0
        keys.append((begin, g0))
        keys.append((begin + width, g1))
    out: list[tuple[float, float]] = []
    for key in keys:           # a key that changes nothing (same value before and after) is not needed
        if len(out) >= 2 and abs(out[-1][1] - key[1]) < 1e-9 and abs(out[-2][1] - key[1]) < 1e-9:
            out[-1] = key
        else:
            out.append(key)
    return out


def stats_of(items: list[dict[str, Any]], target_db: float, strength: float) -> dict[str, Any]:
    """The numbers of the preview lines for sentence rows (as :func:`plan` makes them)."""
    measured = [r for r in items if r["kind"] == "level"]
    levels = [r["level"] for r in measured]
    after = [r["level"] + r["gain"] for r in measured]
    stats: dict[str, Any] = {
        "sentences": len(items), "measured": len(measured), "quiet": sum(1 for r in items if r["kind"] == "quiet"),
        "unread": sum(1 for r in items if r["kind"] == "unread"), "target": target_db, "strength": strength,
        "limited_peak": sum(1 for r in measured if r["why"] == "peak"),
        "over_headroom": sum(1 for r in measured if r["why"] == "over"),
        "at_limit": sum(1 for r in measured if r["why"] == "limit"),
        "largest_gain": max([r["gain"] for r in measured], default=0.0),
        "smallest_gain": min([r["gain"] for r in measured], default=0.0),
    }
    for name, values in (("before", levels), ("after", after)):
        stats[name] = {"min": min(values, default=0.0), "p10": _percentile(values, 0.1),
                       "median": _percentile(values, 0.5), "p90": _percentile(values, 0.9),
                       "max": max(values, default=0.0), "p5": _percentile(values, 0.05),
                       "p95": _percentile(values, 0.95)}
    return stats


def _headroom_text(db: float) -> str:
    return "{:g} dB".format(round(float(db), 1))


def _signed(db: float) -> str:
    return "{:+.0f} dB".format(db) if abs(db) >= 0.5 else "0 dB"


def preview_lines(stats: dict[str, Any], label: str, what: str = "sentence", overall: Sequence[float] | None = None) -> list[str]:
    """The dialog's two lines in plain words.  The first is the whole strip ("Whole strip: +19 dB to reach Podcast (-16).
    Room noise comes up by the same."; *overall* lists the gains of several strips), the second sentence against
    sentence ("Sentence by sentence: 312 sentences evened out, 14 held at the limit, 4 held back by the headroom ...").  *label*
    names the target, *what* is ``"sentence"`` or ``"phrase"`` (no transcript)."""
    gains = list(overall) if overall else [float(stats.get("overall", 0.0))]
    if not stats.get("raise_whole", True):
        first = "Whole strip: left as it is; the sentences are evened out around its present loudness."
    else:
        low, high = min(gains), max(gains)
        said = _signed(low) if abs(high - low) < 0.5 else "{:+.0f} to {:+.0f} dB".format(low, high)
        if abs(high) < 0.5 and abs(low) < 0.5:
            first = "Whole strip: already at {:s}; no overall change.".format(label)
        else:
            noise = "comes up" if high > 0 else "goes down"
            first = "Whole strip: {:s} to reach {:s}. Room noise {:s} by the same.".format(said, label, noise)
    n = int(stats.get("sentences", 0))
    if not n:
        return [first, "No speech found to level."]
    noun = what if n == 1 else what + "s"
    parts = ["{:d} {:s} evened out".format(n, noun)] if stats.get("strength", 1.0) > 0 else ["no sentence-by-sentence change"]
    held = int(stats.get("at_limit", 0))
    if held:
        parts.append("{:d} held at the limit".format(held))
    peak = int(stats.get("limited_peak", 0))
    if peak:
        parts.append("{:d} held back by the headroom ({:s} under full scale)".format(
            peak, _headroom_text(stats.get("headroom", DEFAULT_HEADROOM_DB))))
    dips = int(stats.get("dips", 0))
    if dips:
        parts.append("{:d} loud sound{:s} between sentences dipped to stay under full scale".format(dips, "" if dips == 1 else "s"))
    lines = [first, "Sentence by sentence: " + ", ".join(parts) + "."]
    over = int(stats.get("over_headroom", 0))
    if over:
        lines.append("{:d} {:s} already louder than the headroom: left as {:s}.".format(
            over, what + " was" if over == 1 else what + "s were", "it is" if over == 1 else "they are"))
    return lines
