# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The flags at the end of a line in the Text Editor as small rounded tags (#766), for Edit by Transcript and Edit Captions.
No ``bpy``: this works out where each tag goes and with which colours; ``transcript_edit_ops`` draws them.

One colour per kind; the label's colour comes from the fill's luminance, so it reads on the dark and on the light theme (the
fills are mid-tones, drawn with some transparency over the editor's own background).
"""

from __future__ import annotations

__all__ = ("BLOCKING", "KINDS", "KIND_ORDER", "layout", "place", "rounded_rect", "text_color")

from typing import Any, Callable, Sequence

# kind: (label, fill rgba).  Transcript: cut, no_audio, ambiguous, no_match.  Captions: new, edited, time, split, merged,
# bad_time, end_before_start, overlap, no_room.
KINDS: dict[str, tuple[str, tuple[float, float, float, float]]] = {
    "cut": ("cut", (0.80, 0.27, 0.24, 0.92)),
    "no_audio": ("no audio: add it in Edit Captions", (0.55, 0.36, 0.78, 0.92)),
    "ambiguous": ("which one?", (0.90, 0.64, 0.13, 0.92)),
    "no_match": ("doesn't match", (0.88, 0.45, 0.16, 0.92)),
    "new": ("new caption", (0.22, 0.62, 0.34, 0.92)),
    "edited": ("edited", (0.25, 0.52, 0.86, 0.92)),
    "time": ("time changed", (0.15, 0.62, 0.66, 0.92)),
    "split": ("split", (0.34, 0.42, 0.82, 0.92)),
    "merged": ("merged", (0.34, 0.42, 0.82, 0.92)),
    "bad_time": ("bad time", (0.80, 0.27, 0.24, 0.92)),
    "end_before_start": ("end before start", (0.80, 0.27, 0.24, 0.92)),
    "overlap": ("overlaps", (0.80, 0.27, 0.24, 0.92)),
    "no_room": ("no room", (0.80, 0.27, 0.24, 0.92)),
    "no_strip_room": ("another strip is there", (0.80, 0.27, 0.24, 0.92)),
    "no_clip": ("no clip plays here", (0.80, 0.27, 0.24, 0.92)),
    "many_changes": ("many changes: check", (0.88, 0.45, 0.16, 0.92)),
    "stale": ("timeline changed", (0.88, 0.45, 0.16, 0.92)),
}
# The kinds that stop Apply (or nothing happens on that line): they get the red mark at the line's left edge.  New, edited,
# time changed, split, merged and cut are only a note on what Apply will do.
BLOCKING = frozenset({"no_audio", "ambiguous", "no_match", "bad_time", "end_before_start", "overlap", "no_room",
                      "no_strip_room", "no_clip", "many_changes", "stale"})
KIND_ORDER = tuple(KINDS)
EDGE = (0.95, 0.35, 0.25, 0.85)         # the mark at the line's left edge of a flagged line


def _lin(v: float) -> float:
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def luminance(rgba: Sequence[float]) -> float:
    return 0.2126 * _lin(rgba[0]) + 0.7152 * _lin(rgba[1]) + 0.0722 * _lin(rgba[2])


def text_color(fill: Sequence[float]) -> tuple[float, float, float, float]:
    """Black or white, whichever reads better on *fill* (the one with the greater contrast ratio)."""
    lum = luminance(fill)
    on_white = 1.05 / (lum + 0.05)
    on_black = (lum + 0.05) / 0.05
    return (1.0, 1.0, 1.0, 1.0) if on_white >= on_black else (0.05, 0.05, 0.05, 1.0)


def layout(kinds: Sequence[str], right: float, line_height: float, scale: float,
           width_of: Callable[[str], float]) -> list[dict[str, Any]]:
    """The tags of one line, laid out from the right edge *right* (a pixel x) to the left, the first kind rightmost:
    ``{"kind", "label", "x0", "x1", "height", "fill", "text", "text_x", "radius"}``; the vertical place is the line's.
    *width_of*: the pixel width of a label at the tag's font size.  Sizes follow *scale* (the UI scale) and *line_height*."""
    pad = max(3.0, 5.0 * scale)
    gap = max(2.0, 3.0 * scale)
    height = max(8.0, line_height * 0.82)
    out: list[dict[str, Any]] = []
    x1 = right
    for kind in dict.fromkeys(kinds):
        if kind not in KINDS:
            continue
        label, fill = KINDS[kind]
        w = width_of(label) + 2 * pad
        x0 = x1 - w
        out.append({"kind": kind, "label": label, "x0": x0, "x1": x1, "height": height, "fill": fill,
                    "text": text_color(fill), "text_x": x0 + pad, "radius": height / 2.0})
        x1 = x0 - gap
    return out


def place(tags: list[dict[str, Any]], text_end: float, right: float, gap: float) -> list[dict[str, Any]]:
    """The *tags* of :func:`layout` moved to sit just after the line's text, which ends at *text_end* (*gap* between), as
    many of them (the first kinds first) as fit before *right*.  A tag never covers the words: with no room (a narrow
    editor, a long line) fewer tags are drawn, or none."""
    keep = list(tags)
    while keep:
        width = keep[0]["x1"] - keep[-1]["x0"]
        if text_end + gap + width <= right:
            shift = text_end + gap - keep[-1]["x0"]
            return [dict(t, x0=t["x0"] + shift, x1=t["x1"] + shift, text_x=t["text_x"] + shift) for t in keep]
        keep.pop()                              # the last kind goes first
    return []


def rounded_rect(x0: float, y0: float, x1: float, y1: float, radius: float, steps: int = 4) -> list[tuple[float, float]]:
    """The outline of a rounded rectangle as points in order (a triangle fan from its middle fills it)."""
    import math
    r = max(0.0, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    out: list[tuple[float, float]] = []
    for cx, cy, a0 in ((x1 - r, y1 - r, 0.0), (x0 + r, y1 - r, 90.0), (x0 + r, y0 + r, 180.0), (x1 - r, y0 + r, 270.0)):
        for k in range(steps + 1):
            a = math.radians(a0 + 90.0 * k / steps)
            out.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return out
