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
* the settings: target, strength, the caps.

Rules:

* Loudness is measured **only inside sentences**, as the mean power of the windows that count: windows more
  than :data:`GATE_DB` below the sentence's own mean power (the gaps between words) leave the average, as
  the standard loudness gate does (BS.1770).  Plain RMS, no K-weighting: on the 2-hour test episode the
  weighting moved a sentence by less than 1 dB (standard deviation 0.8 dB, correlation 0.996).
* ``gain = strength * (target - loudness)``, at most ``+max_boost_db`` and at least ``-max_cut_db``, and a
  boost is also held to what keeps the sentence's loudest sample under ``ceiling_db`` (a Sequencer sound
  strip has no limiter: a mixdown cuts every sample at full scale).
* A sentence quieter than :data:`QUIET_DB` is not speech to level (a stray word in silence): never boosted;
  it holds the gain of its neighbour.  A sentence over an unread stretch gets no change (0 dB).
* The peak limit holds **everywhere**, not only inside sentences (a laugh, a cough, a "hm" the transcript has no
  word for sits in a pause and would be boosted with its neighbour): where the curve would push a loud sound
  between sentences over the ceiling, a short dip takes the gain down to what fits, ramped in and out
  (:func:`guard`).  A sentence's own peak is read ``PEAK_MARGIN_S`` wider on each side, as transcript word times
  are not exact.
* Neighbouring sentences whose gains lie within ``hysteresis_db`` of each other share one gain (so the curve
  does not chatter), held to the smallest peak limit among them.
* Ramps sit in the pause between two sentences, centred in it, ``max(min_ramp_s, change / RAMP_DB_PER_S)``
  long; a shorter pause is ramped across; pauses and the stretches with no words hold the gain of the
  sentence next to them and are never boosted on their own.

The keys are ``(seconds, gain_dB)``: gains relative to what the strip's volume is now.
"""

from __future__ import annotations

__all__ = (
    "CEILING_DB",
    "DEFAULT_TARGET_DB",
    "GATE_DB",
    "HYSTERESIS_DB",
    "MAX_BOOST_DB",
    "MAX_CUT_DB",
    "MIN_RAMP_S",
    "PEAK_MARGIN_S",
    "Plan",
    "QUIET_DB",
    "RAMP_DB_PER_S",
    "TARGETS",
    "db_to_volume",
    "guard",
    "measure",
    "phrases",
    "plan",
    "preview_line",
    "stats_of",
    "target_for",
)

import bisect
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import silences

# (id, plain name, loudness in dB, tooltip): what the dialog and the tool offer.  The numbers are the reader's
# loudness (mean power of the sound mixed down to mono, full scale = 0 dB), which for speech is the
# integrated loudness in LUFS within a dB (the K-weighting adds 0.1 dB on average); video sites ask for
# about -14 and podcasts for about -16.
TARGETS = (
    ("VIDEO", "Video sites", -14.0, "About what video sites play at (-14 dB)"),
    ("PODCAST", "Podcast", -16.0, "About what podcasts are delivered at (-16 dB)"),
    ("QUIET", "Quiet", -20.0, "A softer voice that leaves room for music and sound effects (-20 dB)"),
)
DEFAULT_TARGET_DB = -16.0
MAX_BOOST_DB = 12.0         # a whispered aside does not drag the room noise up with it
MAX_CUT_DB = 12.0
CEILING_DB = -1.0           # the loudest sample of a boosted sentence stays under this (dB below full scale)
HYSTERESIS_DB = 1.0
PEAK_MARGIN_S = 0.1         # a sentence's peak is read this much wider than its words
MIN_RAMP_S = 0.15
RAMP_DB_PER_S = 40.0        # a 12 dB change takes 0.3 s
GATE_DB = 10.0              # windows this far under the sentence's mean power do not count
ABSOLUTE_GATE_DB = -70.0    # nor do windows under this
QUIET_DB = -65.0            # a sentence quieter than this is left alone
_MIN_KEY_DB = 0.25          # a curve that never leaves 0 dB by more than this is not written


def target_for(name: str) -> float | None:
    """The loudness of the target *name* (``"PODCAST"``, ``"Podcast"``, ``"podcast (-16)"``) or None."""
    text = str(name).strip().lower()
    for ident, label, value, _tip in TARGETS:
        if text in (ident.lower(), label.lower(), "{:s} ({:.0f})".format(label, value).lower()):
            return value
    return None


def db_to_volume(base: float, gain_db: float, ceiling: float = 100.0) -> float:
    """The strip volume that is *gain_db* louder than the volume *base* (a Sequencer strip's volume goes to 100)."""
    return max(0.0, min(ceiling, base * 10.0 ** (gain_db / 20.0)))


def _db(power: float) -> float:
    return 10.0 * math.log10(power) if power > 1e-20 else -200.0


def measure(env: Sequence[float], peaks: Sequence[float] | None, start: float, end: float,
            window_s: float = 0.01) -> tuple[float | None, float | None]:
    """``(loudness dB, peak dB)`` of the windows between *start* and *end* seconds: the gated mean power
    (see the module's text) and the loudest sample; ``None`` for a loudness when no window counts, and
    for a peak when there are no peaks (then the peak is not held)."""
    first = max(0, int(round(start / window_s)))
    last = min(len(env), int(round(end / window_s)))
    if last <= first:
        return None, None
    powers = [10.0 ** (v / 10.0) for v in env[first:last] if v > ABSOLUTE_GATE_DB]
    level = None
    if powers:
        mean = sum(powers) / len(powers)
        kept = [p for p in powers if p >= mean * 10.0 ** (-GATE_DB / 10.0)]
        level = _db(sum(kept) / len(kept)) if kept else _db(mean)
    peak = None
    if peaks is not None:
        top = max(peaks[first:min(last, len(peaks))], default=None)
        peak = _db(top ** 2) if top is not None else None
    return level, peak


def phrases(env: Sequence[float], window_s: float = 0.01, threshold_db: float = -40.0, min_pause_s: float = 0.4,
            min_length_s: float = 0.2) -> list[tuple[float, float]]:
    """Without a transcript: the stretches of sound above *threshold_db* that no pause of *min_pause_s* or more
    cuts (the loudness reader's own speech detection, the complement of ``silences.find_silences``), at least
    *min_length_s* long."""
    total = len(env) * window_s
    if total <= 0:
        return []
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
    (``[(seconds, gain_db)]``) and ``stats`` (the numbers the preview line says)."""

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


def _groups(items: list[dict[str, Any]], hysteresis_db: float) -> list[list[dict[str, Any]]]:
    """Runs of neighbouring sentences whose gains are within *hysteresis_db* (unread ones only with their own kind)."""
    groups: list[list[dict[str, Any]]] = []
    for item in items:
        if groups and groups[-1][0]["kind"] == item["kind"]:
            gains = [m["want"] for m in groups[-1]] + [item["want"]]
            if item["kind"] == "unread" or max(gains) - min(gains) <= hysteresis_db + 1e-9:
                groups[-1].append(item)
                continue
        groups.append([item])
    return groups


def plan(sentences: Sequence[tuple[float, float]], env: Sequence[float], peaks: Sequence[float] | None, *,
         target_db: float = DEFAULT_TARGET_DB, strength: float = 1.0, max_boost_db: float = MAX_BOOST_DB,
         max_cut_db: float = MAX_CUT_DB, ceiling_db: float = CEILING_DB, hysteresis_db: float = HYSTERESIS_DB,
         min_ramp_s: float = MIN_RAMP_S, gaps: Sequence[tuple[float, float]] = (), window_s: float = 0.01,
         base_db: float = 0.0, level_offset_db: float = 0.0) -> Plan:
    """The gain of every sentence and the keys of the curve (see the module's text).

    *base_db*: the strip's own volume in dB (what the strip plays at before any levelling), so the loudness
    and the peaks are those of what is heard; the gains are relative to it.  *level_offset_db* is added to the
    loudness only (not the peaks): the reader mixes the channels down to mono, which reads 3 dB above a loudness
    meter for a voice on both channels, so the caller passes -3 there."""
    strength = max(0.0, min(1.0, float(strength)))
    max_boost = max(0.0, float(max_boost_db))
    max_cut = max(0.0, float(max_cut_db))
    total = len(env) * window_s
    ordered = sorted((max(0.0, float(a)), min(total, float(b))) for a, b in sentences if b > a)
    items: list[dict[str, Any]] = []
    cursor = 0.0
    for start, end in ordered:
        start = max(start, cursor)
        if end - start < window_s * 0.5:
            continue
        cursor = end
        level, _own = measure(env, peaks, start, end, window_s)
        _quiet, peak = measure(env, peaks, start - PEAK_MARGIN_S, end + PEAK_MARGIN_S, window_s)
        row: dict[str, Any] = {"start": start, "end": end,
                               "level": None if level is None else level + base_db + level_offset_db,
                               "peak": None if peak is None else peak + base_db, "gain": 0.0, "want": 0.0,
                               "cap": math.inf, "kind": "level", "why": ""}
        if _overlaps(gaps, start, end):
            row.update(kind="unread", why="unread")
        elif level is None or row["level"] < QUIET_DB:
            row.update(kind="quiet", why="quiet")
        else:
            desired = strength * (target_db - row["level"])
            want = max(-max_cut, min(max_boost, desired))
            why = "boost" if desired > max_boost + 1e-9 else ("cut" if desired < -max_cut - 1e-9 else "")
            if row["peak"] is not None:
                cap = max(0.0, ceiling_db - row["peak"])
                row["cap"] = cap
                if want > cap + 1e-9:
                    want, why = cap, "peak"
            row.update(want=want, why=why)
        items.append(row)
    heard = [r for r in items if r["kind"] != "quiet"]
    groups = _groups(heard, hysteresis_db)
    for group in groups:
        gain = 0.0 if group[0]["kind"] == "unread" else min(sum(m["want"] for m in group) / len(group),
                                                            min(m["cap"] for m in group))
        for member in group:
            member["gain"] = gain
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
    stats["dips"] = dips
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
            events[-1][1] = t + window_s / 2.0
            events[-1][2] = min(events[-1][2], fits)
        else:
            events.append([t - window_s / 2.0, t + window_s / 2.0, fits])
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
    """The curve: a key at the first segment's start, then two at each change (a ramp in the pause between)."""
    if not segments:
        return []
    keys = [(segments[0][0], segments[0][2])]
    for (_s0, e0, g0), (s1, _e1, g1) in zip(segments, segments[1:]):
        pause = max(0.0, s1 - e0)
        width = min(pause, max(min_ramp_s, abs(g1 - g0) / RAMP_DB_PER_S))
        width = max(width, window_s)
        mid = e0 + pause / 2.0
        keys.append((mid - width / 2.0, g0))
        keys.append((mid + width / 2.0, g1))
    out: list[tuple[float, float]] = []
    for key in keys:           # a key that changes nothing (same value before and after) is not needed
        if len(out) >= 2 and abs(out[-1][1] - key[1]) < 1e-9 and abs(out[-2][1] - key[1]) < 1e-9:
            out[-1] = key
        else:
            out.append(key)
    return out


def stats_of(items: list[dict[str, Any]], target_db: float, strength: float) -> dict[str, Any]:
    """The numbers of the preview line for sentence rows (as :func:`plan` makes them)."""
    measured = [r for r in items if r["kind"] == "level"]
    levels = [r["level"] for r in measured]
    after = [r["level"] + r["gain"] for r in measured]
    stats: dict[str, Any] = {
        "sentences": len(items), "measured": len(measured), "quiet": sum(1 for r in items if r["kind"] == "quiet"),
        "unread": sum(1 for r in items if r["kind"] == "unread"), "target": target_db, "strength": strength,
        "limited_peak": sum(1 for r in measured if r["why"] == "peak"),
        "limited_boost": sum(1 for r in measured if r["why"] == "boost"),
        "limited_cut": sum(1 for r in measured if r["why"] == "cut"),
        "largest_boost": max([r["gain"] for r in measured], default=0.0),
        "largest_cut": -min([r["gain"] for r in measured], default=0.0),
    }
    for name, values in (("before", levels), ("after", after)):
        stats[name] = {"min": min(values, default=0.0), "p10": _percentile(values, 0.1),
                       "median": _percentile(values, 0.5), "p90": _percentile(values, 0.9),
                       "max": max(values, default=0.0), "p5": _percentile(values, 0.05),
                       "p95": _percentile(values, 0.95)}
    return stats


def preview_line(stats: dict[str, Any], what: str = "sentence") -> str:
    """The dialog's line: ``"312 sentences, mostly from -31 to -14 dB; levelled to -16 dB; largest boost +9 dB;
    4 sentences limited by a peak"``.  *what* is ``"sentence"`` or ``"phrase"`` (no transcript)."""
    n = int(stats.get("sentences", 0))
    noun = what if n == 1 else what + "s"
    if not n:
        return "No speech found to level"
    parts = ["{:d} {:s}".format(n, noun)]
    if stats["measured"] >= 2:
        before = stats["before"]
        parts[0] += ", mostly from {:.0f} to {:.0f} dB".format(before["p5"], before["p95"])
    parts.append("levelled to {:.0f} dB".format(stats["target"]))
    if stats["largest_boost"] >= 0.5:
        parts.append("largest boost +{:.0f} dB".format(stats["largest_boost"]))
    if stats["largest_cut"] >= 0.5:
        parts.append("largest cut -{:.0f} dB".format(stats["largest_cut"]))
    if not stats["largest_boost"] >= 0.5 and not stats["largest_cut"] >= 0.5:
        parts.append("nothing to change")
    for key, text in (("limited_peak", "limited by a peak"), ("limited_boost", "held by the boost limit")):
        count = int(stats.get(key, 0))
        if count:
            parts.append("{:d} {:s} {:s}".format(count, what if count == 1 else what + "s", text))
    dips = int(stats.get("dips", 0))
    if dips:
        parts.append("{:d} loud sound{:s} between sentences kept under full scale".format(dips, "" if dips == 1 else "s"))
    return "; ".join(parts)
