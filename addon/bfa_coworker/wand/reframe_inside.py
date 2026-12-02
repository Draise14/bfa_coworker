# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Frame Inside (#625), bpy-free: pan and zoom the picture inside one part of a split.

A split part is a strip whose crop and transform make its window.  What shows inside the window is
that strip's *framing* (``reframe_layout.Framing``: where in the picture the window looks, and the
zoom).  The artist's three sliders are that framing in friendlier numbers:

* ``x`` / ``y``: -1 .. 1 across the room the picture leaves at the current zoom (0 = centred, +x
  right, +y up, 0 where there is no room: the part already shows the picture's full width or height);
* ``zoom``: 1 (just covers the window) .. ``MAX_ZOOM``.

No compositor modifier is involved (the probe of #625 measured one at 100 to 140 ms per frame and
two framed parts at 4 to 6 fps; crop and transform play at full speed): the sliders rewrite the
part's crop and transform scale and offset.

A keyed pan: the strip's crop and transform are animated, but crop is a whole number and Blender rounds
it, while the offset (and the scale) move smoothly.  The visible edge is their combination, so between two
keys the picture can slip off the window by up to a pixel and black shows (measured, see the PR).  So the
artist's keys are kept as *anchors* (``{frame: (u, v, zoom)}``) and :func:`bake` turns them into the keys the
strip carries.  A keyed part is made with ``part_for(..., margin=True)`` (a source pixel of picture past the window), which
covers the rounding while the zoom stays the same: those stretches are the anchors alone.  Where the zoom changes
the stretch is keyed finely enough (:data:`ZOOM_LOG_STEP`, :data:`ZOOM_MAX_SPAN`).
"""

from __future__ import annotations

__all__ = (
    "MAX_ZOOM",
    "ZOOM_LOG_STEP",
    "ZOOM_MAX_SPAN",
    "Inside",
    "bake",
    "edge_count",
    "framing_from_inside",
    "inside_from_framing",
    "nudged",
    "zoom_stopped",
    "pan_anchors",
    "zoom_anchors",
)

import math
from typing import NamedTuple

from . import reframe_layout as rl

MAX_ZOOM = 4.0


class Inside(NamedTuple):
    """The sliders: pan *x*, *y* in -1 .. 1 and *zoom* in 1 .. MAX_ZOOM."""

    x: float = 0.0
    y: float = 0.0
    zoom: float = 1.0


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _halves(rect: rl.Rect, sw: int, sh: int, zoom: float) -> tuple[float, float]:
    """Half of the picture's width and height (as fractions) the window shows at *zoom*."""
    x0, y0, x1, y1 = rect
    scale = rl.cover_scale(x1 - x0, y1 - y0, sw, sh) * zoom
    return min(0.5, (x1 - x0) / (2.0 * scale) / sw), min(0.5, (y1 - y0) / (2.0 * scale) / sh)


def framing_from_inside(inside: Inside, rect: rl.Rect, sw: int, sh: int) -> rl.Framing:
    """The framing that shows *inside* in the window *rect* of a *sw* x *sh* picture."""
    zoom = _clamp(float(inside.zoom), 1.0, MAX_ZOOM)
    half_u, half_v = _halves(rect, sw, sh, zoom)
    return rl.Framing(0.5 + _clamp(float(inside.x), -1.0, 1.0) * (0.5 - half_u),
                      0.5 + _clamp(float(inside.y), -1.0, 1.0) * (0.5 - half_v), zoom)


def inside_from_framing(framing: rl.Framing, rect: rl.Rect, sw: int, sh: int) -> Inside:
    """The sliders that show *framing* (the inverse of :func:`framing_from_inside`)."""
    zoom = _clamp(float(framing.zoom), 1.0, MAX_ZOOM)
    half_u, half_v = _halves(rect, sw, sh, zoom)
    room_u, room_v = 0.5 - half_u, 0.5 - half_v
    x = _clamp((float(framing.u) - 0.5) / room_u, -1.0, 1.0) if room_u > 1e-9 else 0.0
    y = _clamp((float(framing.v) - 0.5) / room_v, -1.0, 1.0) if room_v > 1e-9 else 0.0
    return Inside(x, y, zoom)


def nudged(now: Inside, action: str, step: float) -> Inside:
    """*now* after one Pan / Zoom step of Reframe (#741): the same steps as on a plain strip.  A pan moves *step* of the room
    the picture leaves (``LEFT`` / ``DOWN`` negative), a zoom multiplies by ``1 + step`` (or divides); the limits are the
    sliders' (-1 .. 1, 1 .. ``MAX_ZOOM``).  ``ValueError`` for another action."""
    x, y, zoom = float(now.x), float(now.y), float(now.zoom)
    if action in ("LEFT", "RIGHT"):
        x = _clamp(x + (step if action == "RIGHT" else -step), -1.0, 1.0)
    elif action in ("UP", "DOWN"):
        y = _clamp(y + (step if action == "UP" else -step), -1.0, 1.0)
    elif action in ("ZOOM_IN", "ZOOM_OUT"):
        zoom = _clamp(zoom * ((1.0 + step) if action == "ZOOM_IN" else 1.0 / (1.0 + step)), 1.0, MAX_ZOOM)
    else:
        raise ValueError("not a pan or zoom action: {!r}".format(action))
    return Inside(x, y, zoom)


def zoom_anchors(anchors: dict[int, tuple[float, float, float]], action: str, step: float, rect: rl.Rect, sw: int,
                 sh: int) -> dict[int, tuple[float, float, float]]:
    """The artist's keyed *anchors* after a zoom step: every key zooms, none is added (as a keyed plain strip's zoom rescales
    its keys and adds no key).  Each key keeps the point of the picture it looks at, moved in only as far as the new zoom
    needs to stay inside the picture."""
    out: dict[int, tuple[float, float, float]] = {}
    for frame, (u, v, zoom) in anchors.items():
        was = inside_from_framing(rl.Framing(float(u), float(v), float(zoom)), rect, sw, sh)
        target = nudged(Inside(0.0, 0.0, was.zoom), action, step).zoom
        now = inside_from_framing(rl.Framing(float(u), float(v), target), rect, sw, sh)
        framing = framing_from_inside(now, rect, sw, sh)
        out[frame] = (framing.u, framing.v, framing.zoom)
    return out


def pan_anchors(anchors: dict[int, tuple[float, float, float]], action: str, step: float, rect: rl.Rect, sw: int,
                sh: int) -> dict[int, tuple[float, float, float]]:
    """The artist's keyed *anchors* after a pan step with Auto Keying off (#745): every key pans by the same step (a share of
    the room the picture leaves at its own zoom, each stopping at its own edge), none is added: the whole animation shifts."""
    out: dict[int, tuple[float, float, float]] = {}
    for frame, (u, v, zoom) in anchors.items():
        was = inside_from_framing(rl.Framing(float(u), float(v), float(zoom)), rect, sw, sh)
        framing = framing_from_inside(nudged(was, action, step), rect, sw, sh)
        out[frame] = (framing.u, framing.v, framing.zoom)
    return out


def moved_to(anchors: dict[int, tuple[float, float, float]], now: Inside, target: Inside, rect: rl.Rect, sw: int,
             sh: int) -> tuple[dict[int, tuple[float, float, float]], int]:
    """The keyed *anchors* after Zoom To with Auto Keying off (#769): every key moves and zooms by what the framing *now* needs
    to become *target*, none is added, each stopping at its own edge.  Returns the anchors and how many were stopped."""
    out: dict[int, tuple[float, float, float]] = {}
    stopped = 0
    by = target.zoom / now.zoom if now.zoom else 1.0
    for frame, (u, v, zoom) in anchors.items():
        was = inside_from_framing(rl.Framing(float(u), float(v), float(zoom)), rect, sw, sh)
        x, y, z = was.x + target.x - now.x, was.y + target.y - now.y, was.zoom * by
        if abs(x) > 1.0 + 1e-6 or abs(y) > 1.0 + 1e-6 or not 1.0 - 1e-6 <= z <= MAX_ZOOM + 1e-6:
            stopped += 1
        framing = framing_from_inside(Inside(_clamp(x, -1.0, 1.0), _clamp(y, -1.0, 1.0), _clamp(z, 1.0, MAX_ZOOM)), rect, sw, sh)
        out[frame] = (framing.u, framing.v, framing.zoom)
    return out, stopped


def edge_count(anchors: dict[int, tuple[float, float, float]], action: str, step: float, rect: rl.Rect, sw: int,
               sh: int) -> int:
    """How many of the *anchors* a pan of *step* (Auto Keying off) stops at the edge of the room: the keys whose pan would
    leave -1 .. 1.  A key already at the edge counts."""
    sign = {"RIGHT": 1.0, "UP": 1.0, "LEFT": -1.0, "DOWN": -1.0}[action]
    count = 0
    for u, v, zoom in anchors.values():
        was = inside_from_framing(rl.Framing(float(u), float(v), float(zoom)), rect, sw, sh)
        at = was.x if action in ("LEFT", "RIGHT") else was.y
        if abs(at + sign * float(step)) > 1.0 + 1e-9:
            count += 1
    return count


def zoom_stopped(anchors: dict[int, tuple[float, float, float]], action: str, step: float, rect: rl.Rect, sw: int,
                 sh: int) -> bool:
    """True when a zoom of *step* changes none of the *anchors* (every one is at 1 or at ``MAX_ZOOM`` already)."""
    for u, v, zoom in anchors.values():
        was = inside_from_framing(rl.Framing(float(u), float(v), float(zoom)), rect, sw, sh)
        if abs(nudged(Inside(0.0, 0.0, was.zoom), action, step).zoom - was.zoom) > 1e-9:
            return False
    return True


ZOOM_LOG_STEP = 0.004  # a stretch whose zoom changes is keyed so the zoom changes by at most this (a logarithm) between keys
ZOOM_MAX_SPAN = 30     # ... and no key is further than this many frames from the next (see :func:`bake`)


def bake(anchors: dict[int, tuple[float, float, float]]) -> list[tuple[int, rl.Framing]]:
    """The framings to key, ``[(frame, Framing)]`` by frame, for the artist's *anchors* (``frame -> (u, v, zoom)``).

    Keyed parts are made with ``part_for(..., margin=True)``: the picture reaches a source pixel past the part's edges, so
    the whole-pixel rounding of the animated crop between two keys cannot show black while the zoom stays the same (measured
    on every frame, ``tests/test_reframe_part_741.py``).  So a stretch between two anchors that only pans (the same zoom) is
    the two anchor keys and a straight line.  When the zoom changes the crop and the scale are interpolated separately and
    their product bows away from a line: such a stretch gets keys in between, enough that the zoom changes by at most
    ``ZOOM_LOG_STEP`` (a logarithm: 0.4 %) between two keys and no key is more than ``ZOOM_MAX_SPAN`` frames from the next
    (never more than one per frame), the framing interpolated linearly.
    Outside the first and last anchor the framing stays (the curves are constant there)."""
    frames = sorted(int(f) for f in anchors)
    out: list[tuple[int, rl.Framing]] = []
    for index, frame in enumerate(frames):
        u, v, zoom = anchors[frame]
        if out and out[-1][0] == frame:
            continue
        out.append((frame, rl.Framing(float(u), float(v), float(zoom))))
        if index + 1 < len(frames):
            nxt = frames[index + 1]
            u2, v2, zoom2 = anchors[nxt]
            if abs(float(zoom2) - float(zoom)) > 1e-9:
                span = nxt - frame
                count = min(span, max(math.ceil(abs(math.log(float(zoom2) / float(zoom))) / ZOOM_LOG_STEP),
                                      math.ceil(span / ZOOM_MAX_SPAN)))
                last = frame
                for k in range(1, count):
                    at = frame + round(span * k / count)
                    if at <= last or at >= nxt:
                        continue
                    last = at
                    t = (at - frame) / span
                    out.append((at, rl.Framing(u + (u2 - u) * t, v + (v2 - v) * t, zoom + (zoom2 - zoom) * t)))
    return out
