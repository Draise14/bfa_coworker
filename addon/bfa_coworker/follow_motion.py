# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Follow Subject: does the framing move at all, and where does it need keys (#758), bpy-free.

The model's face boxes wobble from sample to sample (a few per cent of the picture); a talking head in a corner camera
barely moves.  Keying every sample writes ten channels of keys that only carry the model's small disagreements.  So the
sampled track of a subject is judged first:

* **static**: the subject stays within a small share of the frame on every axis the framing can move on (the 10th to
  90th percentile range of the found positions, so a stray sample does not count): one framing at the median position, no keys.
  The share is :data:`ROOM_SHARE` of the room the frame has around the subject (a face in a corner camera fills a third of its
  frame and has plenty; a person who fills the frame has none), at most :data:`STATIC_SPREAD`, never below :data:`KEY_TOLERANCE`;
* **keys**: the smoothed track (``reframe_math.smooth_track``, the one smoother) is simplified so linear interpolation stays
  within :data:`KEY_TOLERANCE` of the frame of it (Ramer-Douglas-Peucker on frame against position): a slow drift is two keys
  and a line, a jump (a cut, the subject walking to the other side) keeps its keys.

Positions are fractions of the source picture.  *view* is the share of the source the frame shows on each axis (1 or more: the
frame shows it all, the framing has no room on that axis and the axis is ignored); the tolerances are shares of that.  A
position the framing cannot reach (the picture would not cover) is clamped first, so what cannot show does not count.
"""

from __future__ import annotations

__all__ = (
    "AUTOMATIC",
    "JITTER_SHARE",
    "KEY_TOLERANCE",
    "MIN_FOUND",
    "MIN_FOUND_SHARE",
    "MODES",
    "ROOM_SHARE",
    "allowed_spread",
    "STATIC",
    "FOLLOW",
    "STATIC_SPREAD",
    "Motion",
    "Samples",
    "decide",
    "jitter_of",
    "describe",
    "simplify",
    "spread_of",
    "sentence",
)

from typing import NamedTuple, Sequence

AUTOMATIC, STATIC, FOLLOW = "auto", "static", "follow"
MODES = (AUTOMATIC, STATIC, FOLLOW)
STATIC_SPREAD = 0.25     # the most a subject may spread (10th to 90th percentile, share of the frame) and still stay put: from the real face-camera tracks (0.04 and 0.21), see the PR
ROOM_SHARE = 0.4         # ... and at most this share of the room the frame has around the subject (1 minus its size in the frame)
KEY_TOLERANCE = 0.02     # a simplified track stays within this share of the frame of the smoothed one
MIN_FOUND = 3            # Automatic needs at least this many found samples ...
MIN_FOUND_SHARE = 0.5    # ... in at least this share of the shot's samples to call it static; fewer keep today's keys at the found samples
JITTER_SHARE = 3.0       # the simplified keys may stray this many sigmas of the track's own wobble from the smoothed track (the model's boxes wobble: that is not the subject moving)
MIN_JITTER_SAMPLES = 8   # the wobble is only estimated from this many samples (fewer: the keys keep the plain tolerance)
LOW, HIGH = 0.10, 0.90


class Motion(NamedTuple):
    """What to write for one subject: ``kind`` ``static`` (``position`` only), ``keys`` (``keys``: ``(frame, position)``) or
    ``none`` (nothing was found).  A position has one number per axis."""
    kind: str
    position: tuple[float, ...] = ()
    keys: tuple[tuple[int, tuple[float, ...]], ...] = ()
    spread: tuple[float, ...] = ()       # per axis, share of the frame (0 where the axis has no room)
    found: int = 0
    total: int = 0

    @property
    def key_count(self) -> int:
        """Key frames written (not points): 0 for a static framing."""
        return len(self.keys) if self.kind == "keys" else 0


class Samples(NamedTuple):
    """A subject's horizontal track for a plain strip: the sampled positions ``(frame, x or None)``, the smoothed keys
    ``(frame, x)`` they become (never smoothed across a cut), and the subject's width as a share of the source picture."""
    raw: tuple[tuple[int, float | None], ...]
    keys: tuple[tuple[int, float], ...]
    size: float | None = None


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    at = q * (len(sorted_values) - 1)
    lo = int(at)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (at - lo)


def _median(values: Sequence[float]) -> float:
    return _percentile(sorted(values), 0.5)


def _clamp(value: float, view: float) -> float:
    """*value* where the frame can look: its centre stays at least half of *view* from the picture's edges (no room: the middle)."""
    if view >= 1.0:
        return 0.5
    return min(max(float(value), view / 2.0), 1.0 - view / 2.0)


def _room(view: float) -> bool:
    return view < 0.999


def spread_of(values: Sequence[float], view: float) -> float:
    """The 10th to 90th percentile range of *values* (picture fractions) as a share of the frame (*view*); 0 without room."""
    if not values or not _room(view):
        return 0.0
    ordered = sorted(_clamp(v, view) for v in values)
    return (_percentile(ordered, HIGH) - _percentile(ordered, LOW)) / max(view, 1e-9)


def allowed_spread(size: float | None) -> float:
    """How much a subject of *size* (its box as a share of the frame, ``None``: not known) may spread and still stay put."""
    if size is None:
        return STATIC_SPREAD
    return max(KEY_TOLERANCE, min(STATIC_SPREAD, ROOM_SHARE * (1.0 - min(max(size, 0.0), 1.0))))


def jitter_of(values: Sequence[float]) -> float:
    """The standard deviation of the samples' own wobble (picture fractions): the second differences ``a - 2b + c`` of
    neighbours are zero on a straight drift and ``sqrt(6)`` sigmas of independent noise, and their median absolute value
    (x 1.4826) leaves a jump or a stray sample out.  Fewer than :data:`MIN_JITTER_SAMPLES` samples: 0."""
    if len(values) < MIN_JITTER_SAMPLES:
        return 0.0
    d2 = [abs(values[i - 1] - 2.0 * values[i] + values[i + 1]) for i in range(1, len(values) - 1)]
    return 1.4826 * _median(d2) / 6.0 ** 0.5


def simplify(keys: Sequence[tuple[int, Sequence[float]]], view: Sequence[float],
             tolerance: float | Sequence[float] = KEY_TOLERANCE) -> list[tuple[int, tuple[float, ...]]]:
    """The keys ``(frame, position)`` that keep linear interpolation within *tolerance* (a share of the frame, one for all axes
    or one per axis) of *keys* on every axis that has room; the first and the last always stay.  Positions are clamped first."""
    pts = sorted((int(f), tuple(_clamp(v, w) for v, w in zip(pos, view))) for f, pos in keys)
    merged: list[tuple[int, tuple[float, ...]]] = []
    for f, pos in pts:
        if merged and merged[-1][0] == f:
            merged[-1] = (f, pos)
        else:
            merged.append((f, pos))
    if len(merged) <= 2:
        return merged
    shares = list(tolerance) if isinstance(tolerance, (list, tuple)) else [tolerance] * len(view)
    tol = [t * w if _room(w) else float("inf") for t, w in zip(shares, view)]
    keep = {0, len(merged) - 1}
    stack = [(0, len(merged) - 1)]
    while stack:
        a, b = stack.pop()
        (fa, pa), (fb, pb) = merged[a], merged[b]
        worst, at = 0.0, -1
        for i in range(a + 1, b):
            f, pos = merged[i]
            t = (f - fa) / float(fb - fa)
            for ax, tl in enumerate(tol):
                miss = abs(pos[ax] - (pa[ax] + (pb[ax] - pa[ax]) * t)) / tl if tl != float("inf") else 0.0
                if miss > worst:
                    worst, at = miss, i
        if at >= 0 and worst > 1.0:
            keep.add(at)
            stack.extend(((a, at), (at, b)))
    return [merged[i] for i in sorted(keep)]


def decide(raw: Sequence[tuple[int, Sequence[float] | None]], smooth: Sequence[tuple[int, Sequence[float]]] | None,
           view: Sequence[float], mode: str = AUTOMATIC, size: Sequence[float | None] | None = None) -> Motion:
    """Static or keys for one subject.  *raw*: the sampled positions ``(frame, position or None)`` of the shot (``None``: not
    found; they do not count); *smooth*: the smoothed keys ``(frame, position)`` the keys come from (``None``: the found raw
    samples); *view*: the share of the picture the frame shows, per axis; *mode*: ``auto``, ``static`` or ``follow``; *size*: the
    subject's box as a share of the frame, per axis (``None``: unknown, the flat :data:`STATIC_SPREAD`)."""
    if mode not in MODES:
        raise ValueError("motion must be one of {:s}, not {!r}".format(", ".join(MODES), mode))
    found = [(int(f), tuple(float(v) for v in pos)) for f, pos in raw if pos is not None]
    total = len(raw)
    axes = len(view)
    if not found:
        return Motion("none", total=total)
    columns = [[pos[a] for _f, pos in found] for a in range(axes)]
    spread = tuple(spread_of(columns[a], view[a]) for a in range(axes))
    median = tuple(_clamp(_median(columns[a]), view[a]) for a in range(axes))
    still = (len(found) >= MIN_FOUND and len(found) >= MIN_FOUND_SHARE * total
             and all(s < allowed_spread(None if size is None else size[a]) for a, s in enumerate(spread)))
    if mode == STATIC or (mode == AUTOMATIC and still):
        return Motion("static", median, (), spread, len(found), total)
    # the keys stay within the larger of KEY_TOLERANCE and the track's own jitter (the model's boxes wobble by more than the
    # tolerance: that wobble is not a movement of the subject)
    tolerance = [max(KEY_TOLERANCE, JITTER_SHARE * jitter_of([_clamp(v, view[a]) for v in columns[a]]) / max(view[a], 1e-9))
                 for a in range(axes)]
    keys = simplify(smooth if smooth is not None else found, view, tolerance)
    return Motion("keys", median, tuple(keys), spread, len(found), total)


def describe(static: bool, keys: int, subject: str) -> str:
    """What was written, in plain words: ``the face stays put: framed once, no keys`` / ``follows the face: 6 keys``."""
    if static:
        return "the {:s} stays put: framed once, no keys".format(subject)
    return "follows the {:s}: {:d} key{:s}".format(subject, keys, "" if keys == 1 else "s")


def sentence(motion: Motion, subject: str) -> str:
    """:func:`describe` for what *motion* wrote."""
    return describe(motion.kind == "static", motion.key_count, subject)
