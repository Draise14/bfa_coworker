# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Highlights H5 (#615), the part that needs no Blender: how a pick becomes a short.

A short is **a copy of the scene whose frame range is the pick**, its strips trimmed to the pick plus a handle (#694).  This module decides
the things around that copy:

* the name, ``Short 01: <title>`` (:func:`short_name`, :func:`next_number`), cut to Blender's 63 bytes;
* the tag on the copy, saying which scene and which words it came from (:func:`tag`);
* where the borders go: in the pause before the first word and after the last, not on a word
  (:func:`neighbours`, :func:`borders`);
* the polish chain's settings (:data:`SILENCES`, :func:`layout_for`), the hook title's frames and text
  (:func:`hook_frames`, :func:`hook_text`);
* the output file next to the .blend, named after the short (:func:`file_stem`, :func:`output_path`);
* one report line per step (:func:`step_line`).

Importing this module needs no ``bpy``.
"""

from __future__ import annotations

__all__ = (
    "HANDLE_SECONDS",
    "HOOK_SECONDS",
    "ID_BYTES",
    "LEAD_SECONDS",
    "SILENCES",
    "SILENCES_MAX_SHARE",
    "SILENCES_MIN_KEEP_S",
    "TAIL_SECONDS",
    "TOO_MUCH",
    "TAG_FROM",
    "TAG_WORDS",
    "borders",
    "file_stem",
    "fit_name",
    "handle_frames",
    "estimate_width",
    "font_covers",
    "fit_hook",
    "hook_frames",
    "hook_text",
    "layout_for",
    "neighbours",
    "next_number",
    "output_path",
    "range_problem",
    "short_name",
    "step_line",
    "tag",
    "tool_range",
    "trim_plan",
)

import json
import os
import re
import unicodedata
from typing import Any, Sequence

TAG_FROM = "coworker_short_of"          # on a short: the scene it was made from
TAG_WORDS = "coworker_short_words"      # on a short: JSON, the pick's words and title
ID_BYTES = 63                           # Blender's longest ID name
LEAD_SECONDS = 0.35                     # at most this much room before the first word
TAIL_SECONDS = 0.5                      # and after the last (a pause is never filled up: half of it at most)
HOOK_SECONDS = 3.0
HANDLE_SECONDS = 2.0                    # the strips of a short reach this far past the pick on each side (#694): the artist can drag the ends a little
HOOK_CHARS = 80
# The hook title's fit (#694): at most three lines, inside the frame with a margin, a block of at most a fifth of the height.
HOOK_MAX_LINES = 3
HOOK_MARGIN = 0.07                      # of the frame's width, on each side
HOOK_MAX_HEIGHT = 0.20                  # of the frame's height
HOOK_MAX_SIZE = 0.05                    # the largest size, of the frame's height (the old fixed size)
HOOK_MIN_SIZE = 0.027                   # the smallest sensible size (54 % of the largest): a title that needs less is shortened
HOOK_LINE_PITCH = 1.2                   # line pitch as a multiple of the size (Inter's, as the captions use)
HOOK_ELLIPSIS = "..."
# Width of a character in em when the font can't be measured: the average of Inter's regular face for English text is
# about 0.53 and of its bold face about 0.58; the estimate is a little wider so that the title errs on the small side.
_EM_REGULAR, _EM_BOLD = 0.56, 0.62
_WIDE_REGULAR, _WIDE_BOLD = 1.0, 1.15            # CJK, emoji and symbols: about an em; Blender's synthetic bold makes them wider (seen live)
# Remove Silences for a short: tighter than for a long edit (threshold dB, shortest silence s, padding s, shortest keep s).
SILENCES = (-40.0, 0.3, 0.1, 0.2)
# A short never loses more than this share of its pick to Remove Silences, and keeps at least this many seconds (#692).
SILENCES_MAX_SHARE = 0.6
SILENCES_MIN_KEEP_S = 3.0
TOO_MUCH = "skipped, it would take"     # the start of the step line when the guard fires: shown as a warning
_NUMBERED = re.compile(r"^Short (\d+): ")


def fit_name(text: str, limit: int = ID_BYTES) -> str:
    """*text* cut so it is at most *limit* bytes in UTF-8 (never in the middle of a character)."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", errors="ignore").rstrip()


def next_number(names: Sequence[str]) -> int:
    """The next free ``Short NN`` number among scene *names*."""
    used = [int(m.group(1)) for m in (_NUMBERED.match(n) for n in names) if m]
    return max(used, default=0) + 1


def short_name(number: int, title: str) -> str:
    """``Short 01: <title>``, at most 63 bytes."""
    clean = re.sub(r"\s+", " ", str(title or "")).strip() or "Untitled"
    return fit_name("Short {:02d}: {:s}".format(max(1, int(number)), clean))


def tag(scene_name: str, pick: dict[str, Any]) -> str:
    """The text kept on the short: where it came from (the pick's words are its identity, as in the picks list)."""
    return json.dumps({"scene": scene_name, "title": pick.get("title", ""), "first_word": pick.get("first_word"),
                       "last_word": pick.get("last_word"), "id": pick.get("id", "")},
                      separators=(",", ":"), ensure_ascii=True)


def neighbours(sentences: Sequence[dict], start: int, end: int) -> tuple[int | None, int | None]:
    """``(prev_end, next_start)``: where the sentence before the pick ends and the one after it starts
    (``None`` when there is none), from *sentences* as they play now."""
    before = [s["end"] for s in sentences if s["end"] <= start]
    after = [s["start"] for s in sentences if s["start"] >= end]
    return (max(before) if before else None), (min(after) if after else None)


def borders(start: int, end: int, prev_end: int | None, next_start: int | None, fps: float,
            lo: int, hi: int) -> tuple[int, int]:
    """``(first, last)`` frames of the short's range for a pick of the frames ``start..end`` (end exclusive).

    The borders go into the pauses: up to :data:`LEAD_SECONDS` before the first word and :data:`TAIL_SECONDS`
    after the last, never more than half of the pause on that side (so the neighbour's word is not touched),
    and never outside ``lo..hi`` (the edit).  *last* is the last frame that plays (Blender's range is inclusive)."""
    fps = fps if fps > 0 else 24.0
    lead, tail = int(round(LEAD_SECONDS * fps)), int(round(TAIL_SECONDS * fps))
    room_before = lead if prev_end is None else max(0, (start - prev_end) // 2)
    room_after = tail if next_start is None else max(0, (next_start - end) // 2)
    first = max(int(lo), int(start) - min(lead, room_before))
    last = min(int(hi), int(end) - 1 + min(tail, room_after))
    return first, max(first, last)


def tool_range(scene: Any) -> tuple[int, int] | None:
    """``(first, last)``, inclusive, the frames the tools keep to in *scene*, or ``None`` (no limit).

    Only a **short** (a scene that carries Make Short's tag :data:`TAG_FROM`, also one made by an older build that
    did not trim) limits the tools to its frame range (#694).  Every other scene gives ``None``: the tools use each
    strip's visible range as always, also when the End frame is still the 250 Blender leaves after Add Movie.  The
    preview range is ignored on purpose."""
    try:
        if scene.get(TAG_FROM) is None:
            return None
        first, last = scene.frame_start, scene.frame_end
    except (AttributeError, TypeError):
        return None
    if isinstance(first, int) and isinstance(last, int):
        return first, last
    return None


def handle_frames(fps: float) -> int:
    """The handle on each side of a short's range, in frames."""
    return max(1, int(round(HANDLE_SECONDS * (fps if fps > 0 else 24.0))))


def trim_plan(rows: Sequence[tuple[str, int, int]], first: int, last: int, handle: int) -> list[tuple[str, str, int, int]]:
    """What to do with each strip of a short so only the pick and its handles stay (#694).

    *rows*: ``(name, left, right)``, the strip's visible frames (end exclusive).  *first* / *last*: the short's
    range (inclusive), *handle*: frames kept on each side.  Returns ``(name, action, left, right)`` where the action
    is ``keep`` (inside), ``trim`` (cut to the new ``left`` / ``right``) or ``remove`` (outside, ``left`` / ``right``
    as they were)."""
    low, high = int(first) - int(handle), int(last) + 1 + int(handle)
    out = []
    for name, left, right in rows:
        if right <= low or left >= high:
            out.append((name, "remove", left, right))
        elif left < low or right > high:
            out.append((name, "trim", max(left, low), min(right, high)))
        else:
            out.append((name, "keep", left, right))
    return out


def range_problem(start: int, end: int, lo: int, hi: int) -> str:
    """Why a pick of the frames ``start..end`` (end exclusive) can't be made into a short of an edit whose
    scene range is ``lo..hi`` (inclusive), or ``""`` when it fits.  The picks come from the strips, which can
    reach past the scene range; a short made from a pick outside it would be empty or cut off without a word."""
    if end <= lo or start > hi:
        return ("The pick (frames {:d}-{:d}) lies outside the scene's range ({:d}-{:d}). "
                "Move the Start / End frame to include it, then try again.").format(start, end - 1, lo, hi)
    if start < lo:
        return ("The pick starts at frame {:d}, before the scene's Start frame ({:d}). "
                "Move the Start frame to include it, then try again.").format(start, lo)
    if end - 1 > hi:
        return ("The pick runs to frame {:d}, past the scene's End frame ({:d}). "
                "Extend the End frame to include it, then try again.").format(end - 1, hi)
    return ""


def layout_for(kind: str) -> str:
    """The Make Vertical mode a kind of video suggests: a tutorial shows a screen, so the whole shot stays
    visible (Blur Fill); a person talking is cropped to the middle.  Reframe (#606) changes it afterwards."""
    return "BLUR_FILL" if kind == "tutorial" else "CROP"


def hook_frames(fps: float, first: int, last: int) -> tuple[int, int]:
    """``(first, end)`` of the hook title: the first three seconds of the range, or all of a shorter one
    (end exclusive)."""
    n = int(round(HOOK_SECONDS * (fps if fps > 0 else 24.0)))
    return int(first), int(min(last + 1, first + n))


def hook_text(pick: dict[str, Any]) -> str:
    """The line over the first seconds: the pick's hook, else its title, cut to :data:`HOOK_CHARS`."""
    text = re.sub(r"\s+", " ", str(pick.get("hook") or pick.get("title") or "")).strip()
    if len(text) > HOOK_CHARS:
        text = text[:HOOK_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
    return text


def _wide(ch: str) -> bool:
    """A character that is about one em wide: East Asian wide and full-width forms, symbols and emoji."""
    cp = ord(ch)
    return (unicodedata.east_asian_width(ch) in ("W", "F") or cp >= 0x1F000 or 0x2190 <= cp <= 0x2BFF
            or unicodedata.category(ch) == "So")


def estimate_width(text: str, px: float, bold: bool = True) -> float:
    """The width of *text* at *px* when the font can't be measured: a per-character estimate, :data:`_EM_BOLD` (or
    :data:`_EM_REGULAR`) em a Latin character, 1.0 (bold: 1.15, measured live) em a wide one (CJK, emoji, symbols).  Inter's real average is 0.53 /
    0.58 em, so the estimate runs about 5 to 7 % wide; a line of capitals or of ``m`` and ``w`` is wider than the
    average by up to 25 %, a line of ``i``, ``l`` and ``t`` narrower by up to 40 %: the error of a line is about
    +/-20 %, and the margin of the fit (7 % each side) plus the estimate's own surplus take most of it.  CJK glyphs are
    one em in nearly every font (error a few %); an emoji is 1.0 to 1.3 em.  With the font measured (``blf``) the
    error is about a pixel."""
    em = _EM_BOLD if bold else _EM_REGULAR
    wide = _WIDE_BOLD if bold else _WIDE_REGULAR
    return sum(0.0 if unicodedata.combining(c) else (wide if _wide(c) else em) for c in str(text)) * float(px)


_COVERED = ((0x20, 0x7E), (0xA0, 0x17F), (0x370, 0x3FF), (0x400, 0x4FF), (0x2000, 0x206F))


def font_covers(text: str) -> bool:
    """Whether Blender's bundled Inter surely has a glyph for every character of *text*: Latin (with Latin-1 and
    Extended-A), Greek, Cyrillic, general punctuation (quotes, dashes, the ellipsis), digits and spaces.  A conservative
    test: anything else (CJK, Arabic, Hebrew, Thai, emoji, symbols) is "not sure", and the title is then left without
    an explicit font so that Blender's own fallback fonts draw it (a strip with a font set gets none)."""
    return all(any(a <= ord(c) <= b for a, b in _COVERED) for c in str(text))


def _break_word(word: str, width: float, px: float, measure: Any, cur: str) -> tuple[list[str], str]:
    """A word wider than a line, broken by characters: ``(full lines, the unfinished last one)``; *cur* is the line before
    it, which is closed first."""
    lines = [cur] if cur else []
    piece = ""
    for ch in word:
        if piece and measure(piece + ch, px) > width:
            lines.append(piece)
            piece = ch
        else:
            piece += ch
    return lines, piece


def _wrap(words: Sequence[str], width: float, px: float, measure: Any) -> list[str] | None:
    """Greedy lines of *words* no wider than *width* at *px*; a single word wider than a line (a long word, or CJK
    text that has no spaces) is broken by characters.  None only when not even one character fits."""
    lines: list[str] = []
    cur = ""
    for w in words:
        if measure(w, px) > width:
            if measure(w[:1], px) > width:
                return None
            more, cur = _break_word(w, width, px, measure, cur)
            lines += more
            continue
        trial = (cur + " " + w) if cur else w
        if cur and measure(trial, px) > width:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _balanced(words: Sequence[str], width: float, px: float, measure: Any, count: int) -> list[str]:
    """The wrap of *words* in *count* lines (or fewer) with the narrowest longest line: the smallest width at which
    the greedy wrap still gives no more lines (so no one-word last line when the lines can be level)."""
    best = _wrap(words, width, px, measure) or []
    lo, hi = 0.0, float(width)
    for _ in range(14):
        mid = (lo + hi) / 2.0
        got = _wrap(words, mid, px, measure)
        if got is not None and len(got) <= count:
            best, hi = got, mid
        else:
            lo = mid
    return best


def _fit_at_some_size(text: str, res_x: float, res_y: float, measure: Any) -> dict[str, Any] | None:
    """The largest size (steps of 4 % of the largest) at which *text* wraps into at most three lines that fit the width
    and the height, the lines balanced; None when even the smallest size is not enough."""
    width = float(res_x) * (1.0 - 2.0 * HOOK_MARGIN)
    top, bottom = float(res_y) * HOOK_MAX_SIZE, float(res_y) * HOOK_MIN_SIZE
    words = text.split()
    step = max(1.0, top * 0.04)
    px = top
    while True:
        size = max(8, int(round(px)))
        lines = _wrap(words, width, size, measure)
        if lines and len(lines) <= HOOK_MAX_LINES and len(lines) * size * HOOK_LINE_PITCH <= float(res_y) * HOOK_MAX_HEIGHT:
            return {"lines": _balanced(words, width, size, measure, len(lines)), "size": size}
        if px <= bottom:
            return None
        px = max(bottom, px - step)


def fit_hook(text: str, res_x: float, res_y: float, measure: Any = None, bold: bool = True) -> dict[str, Any]:
    """How the hook title is laid out in a frame of *res_x* x *res_y* pixels (#694), no ``bpy``.

    The title gets the largest font size (at most :data:`HOOK_MAX_SIZE` of the frame's height, down to
    :data:`HOOK_MIN_SIZE`) at which it wraps into at most :data:`HOOK_MAX_LINES` lines, each inside the frame's width
    less :data:`HOOK_MARGIN` on both sides, and the block (lines x size x :data:`HOOK_LINE_PITCH`) is at most
    :data:`HOOK_MAX_HEIGHT` of the height.  A title that does not fit at the smallest size is shortened at a word
    boundary (the longest start that fits) and ends with ``...``; a single word that is too wide is cut in the word.

    *measure*: ``measure(text, px) -> width`` of the title's font (``blf``), or None: then :func:`estimate_width`
    is used (``bold`` says which per-character width).  Returns ``{"text" (lines joined by a newline), "lines", "size",
    "shortened", "estimated", "width" (of the widest line, px), "height" (of the block, px)}``."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    estimated = measure is None
    if measure is None:
        def measure(t: str, px: float, _bold: bool = bold) -> float:       # type: ignore[misc]
            return estimate_width(t, px, _bold)
    out: dict[str, Any] = {"text": "", "lines": [], "size": max(8, int(round(float(res_y) * HOOK_MAX_SIZE))),
                           "shortened": False, "estimated": estimated, "width": 0.0, "height": 0.0}
    if not clean:
        return out
    shortened = False
    got = _fit_at_some_size(clean, res_x, res_y, measure)
    if got is None:
        shortened = True
        words = clean.split()
        for n in range(len(words) - 1, 0, -1):
            candidate = " ".join(words[:n]).rstrip(" ,;:-.") + HOOK_ELLIPSIS
            got = _fit_at_some_size(candidate, res_x, res_y, measure)
            if got is not None:
                break
        if got is None:                      # one word that is too wide: cut it in the word
            word = words[0]
            while len(word) > 1 and got is None:
                word = word[:-1]
                got = _fit_at_some_size(word + HOOK_ELLIPSIS, res_x, res_y, measure)
            if got is None:
                got = {"lines": [HOOK_ELLIPSIS], "size": max(8, int(round(float(res_y) * HOOK_MIN_SIZE)))}
    lines, size = got["lines"], got["size"]
    out.update(text=chr(10).join(lines), lines=lines, size=size, shortened=shortened,
               width=max(measure(ln, size) for ln in lines), height=len(lines) * size * HOOK_LINE_PITCH)
    return out


def file_stem(name: str) -> str:
    """A file name made from the short's name: letters, digits, space, dash and underscore only."""
    stem = re.sub(r"[^\w \-]", "", str(name), flags=re.UNICODE).replace(":", "")
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    return stem[:80].strip(" .") or "Short"


def output_path(blend_dir: str, name: str) -> str:
    """The file the short renders to: next to the .blend (*blend_dir*), named after the short, ``.mp4``.
    Blender writes ``<path>`` as it is when it ends in the extension."""
    return os.path.join(blend_dir, file_stem(name) + ".mp4")


def step_line(step: str, state: str, text: str = "") -> str:
    """One report line: ``Remove Silences: done, 4 silences (0:03) removed``; *state* is ``done``, ``skipped``
    (off, or nothing to do) or ``failed``."""
    return "{:s}: {:s}{:s}".format(step, state, ", " + text if text else "")
