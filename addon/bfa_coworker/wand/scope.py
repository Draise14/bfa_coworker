# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The **Range** choice of the video tools (#750), defined once: Auto Captions, Edit Transcript, Level Voice and Remove
Silences (and their chat tools) offer the same three ways to say which part of the edit they work on, with the same
words in the same order.

* **Selected Strips** (``"SELECTED"``): the selected strips, each over the part it shows.
* **Scene Frame Range** (``"SCENE"``): the selected strips if any are selected, else every strip of the edit, limited to
  the scene's frame range (the preview range while that is on).  The tool reads and changes only those frames.
* **Whole Edit** (``"EDIT"``): every strip of the right kind in the edit, over the part it shows; needs no selection.

The identifiers are the ones Level Voice always had (``SELECTED``, ``EDIT``) plus ``SCENE``, so stored files and callers
keep working.  Which choice a dialog opens with: :func:`default` (Selected Strips when something fitting is selected,
else Whole Edit); Scene Frame Range, once chosen, is remembered by the tool's settings memory (:func:`remembered`,
:func:`with_range`).

No ``bpy``: strips and scenes are read by attribute, so the same code runs in Blender and Bforartists and in the tests.
"""

from __future__ import annotations

__all__ = (
    "DEFAULT_TOOL_VALUE",
    "EDIT",
    "ITEMS",
    "LABELS",
    "MEMORY_KEY",
    "Pick",
    "SCENE",
    "SELECTED",
    "TOOL_ARG",
    "TOOL_VALUES",
    "choice_for_tool",
    "clock",
    "covers_line",
    "default",
    "frame_range",
    "items",
    "normal",
    "overlapping",
    "pick",
    "remembered",
    "with_range",
    "wrap",
)

import textwrap
from typing import Any, Callable, Iterable, NamedTuple

SELECTED = "SELECTED"
SCENE = "SCENE"
EDIT = "EDIT"

LABELS = {SELECTED: "Selected Strips", SCENE: "Scene Frame Range", EDIT: "Whole Edit"}
_TIPS = {
    SELECTED: "Work on the selected strips, each over the part it shows",
    SCENE: "Work only on the frames of the scene's frame range (the preview range while it is on): on the selected "
           "strips if any are selected, else on every strip of the edit",
    EDIT: "Work on every strip of the edit, each over the part it shows; nothing needs to be selected",
}
_ICONS = {SELECTED: "RESTRICT_SELECT_OFF", SCENE: "TIME", EDIT: "SEQUENCE"}
ORDER = (SELECTED, SCENE, EDIT)
ITEMS = tuple((i, LABELS[i], _TIPS[i], _ICONS[i], n) for n, i in enumerate(ORDER))
MEMORY_KEY = "range"        # the key a tool's remembered settings hold when Scene Frame Range was its last choice

# What the chat tools take (one optional argument, the same for all of them).
TOOL_ARG = "scope"
TOOL_VALUES = ("selected", "scene_range", "whole_edit")
DEFAULT_TOOL_VALUE = "(none: as before)"
_ALIASES = {
    "selected": SELECTED, "selected strips": SELECTED, "selection": SELECTED,
    "scene range": SCENE, "scene": SCENE, "scene frame range": SCENE, "frame range": SCENE, "preview range": SCENE,
    "range": SCENE,
    "whole edit": EDIT, "edit": EDIT, "whole": EDIT, "all": EDIT,
}


def items(icon: Callable[[str], str] | None = None) -> list[tuple]:
    """The enum items of the Range property: ``(id, label, tip, icon, number)``; *icon* maps an icon name to one this
    build has."""
    return [(i, label, tip, icon(ic) if icon else ic, n) for i, label, tip, ic, n in ITEMS]


def normal(value: Any) -> str | None:
    """The identifier of a choice as a dialog, a script or a tool writes it (``"scene_range"``, ``"Whole Edit"``,
    ``"EDIT"``), or ``None`` when it is none of the three."""
    text = str(value or "").strip()
    if text.upper() in ORDER:
        return text.upper()
    return _ALIASES.get(" ".join(text.lower().replace("_", " ").replace("-", " ").split()))


def choice_for_tool(value: Any) -> tuple[str | None, str]:
    """``(identifier, problem)`` for the chat tools' ``scope`` argument: ``(None, "")`` when it was left out."""
    if value is None or str(value).strip() == "":
        return None, ""
    got = normal(value)
    if got is None:
        return None, "scope is \"selected\", \"scene_range\" or \"whole_edit\""
    return got, ""


# -- the frames -------------------------------------------------------------------------------------------

def frame_range(scene: Any) -> tuple[int, int, bool]:
    """``(first, end, preview)``: the frames of the scene's range, *end* exclusive; the preview range while the scene uses
    it (*preview* true)."""
    if bool(getattr(scene, "use_preview_range", False)):
        return (int(scene.frame_preview_start), int(scene.frame_preview_end) + 1, True)
    return int(scene.frame_start), int(scene.frame_end) + 1, False


def _left(strip: Any) -> int:
    return int(strip.left_handle)


def _right(strip: Any) -> int:
    return int(strip.right_handle)


def overlapping(strips: Iterable[Any], span: tuple[int, int] | None) -> list:
    """The *strips* with at least one frame inside *span* (all of them without one)."""
    if span is None:
        return list(strips)
    return [s for s in strips if _right(s) > span[0] and _left(s) < span[1]]


def clock(seconds: float) -> str:
    """``0:35``, ``12:40``, ``1:02:03``."""
    total = int(round(max(0.0, seconds)))
    if total >= 3600:
        return "{:d}:{:02d}:{:02d}".format(total // 3600, total // 60 % 60, total % 60)
    return "{:d}:{:02d}".format(total // 60, total % 60)


# -- the choice -------------------------------------------------------------------------------------------

class Pick(NamedTuple):
    """What a choice stands for: the strips (before the tool maps them to sounds, say), the frames ``(first, end)`` the
    tool keeps to (``None``: each strip over what it shows), the choice itself."""

    strips: list
    span: tuple[int, int] | None
    scope: str


def default(every: Iterable[Any], fits: Callable[[Any], bool]) -> str:
    """The choice a dialog opens with: Selected Strips when a fitting strip is selected, else Whole Edit."""
    return SELECTED if any(fits(s) and s.select for s in every) else EDIT


def pick(scope: Any, every: Iterable[Any], scene: Any, fits: Callable[[Any], bool], named: Iterable[Any] | None = None) -> Pick:
    """The strips of *every* (the level the artist looks at) that *scope* stands for, and its frames.  *fits*: is this
    kind of strip one the tool works on.  *named*: strips the caller named (a chat tool): they take the place of the
    selection and of the whole edit; Scene Frame Range still limits their frames."""
    choice = normal(scope) or default(every, fits)
    pool = list(every)
    if named:
        chosen = [s for s in named]
    elif choice == EDIT:
        chosen = [s for s in pool if fits(s)]
    else:
        chosen = [s for s in pool if fits(s) and s.select]
        if choice == SCENE and not chosen:
            chosen = [s for s in pool if fits(s)]
    if choice != SCENE:
        return Pick(chosen, None, choice)
    first, end, _preview = frame_range(scene)
    return Pick(overlapping(chosen, (first, end)), (first, end), choice)


def _union_frames(strips: Iterable[Any], span: tuple[int, int] | None) -> int:
    """The frames the *strips* take on the timeline inside *span*, each frame once (a movie and its sound are one stretch
    of the edit, not two)."""
    rows = []
    for s in strips:
        a, b = _left(s), _right(s)
        if span is not None:
            a, b = max(a, span[0]), min(b, span[1])
        if b > a:
            rows.append((a, b))
    total, end = 0, None
    for a, b in sorted(rows):
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def covers_line(scope: str, strips: list, span: tuple[int, int] | None, fps: float, preview: bool = False,
                noun: str = "strip") -> str:
    """The line every dialog shows before running, in plain words: ``"Selected Strips: 3 strips, 2:41 long"`` and
    ``"Scene Frame Range 0:10 to 0:45 (frames 240 to 1,080): 2 strips, 0:35 long"``.  The length is the time of the edit the
    strips take, each stretch once (a movie and its sound count as one)."""
    fps = fps if fps and fps > 0 else 24.0
    frames = _union_frames(strips, span)
    n = len(strips)
    label = LABELS.get(scope, "")
    if scope == SCENE and span is not None:
        where = " {:s} to {:s} (frames {:,d} to {:,d}{:s})".format(
            clock(span[0] / fps), clock(span[1] / fps), span[0], span[1] - 1, ", the preview range" if preview else "")
    else:
        where = ""
    if not n:
        return "{:s}{:s}: no {:s} to work on".format(label, where, noun)
    return "{:s}{:s}: {:d} {:s}{:s}, {:s} long".format(label, where, n, noun, "" if n == 1 else "s", clock(frames / fps))


def wrap(text: str, width: int = 46) -> list[str]:
    """The line of :func:`covers_line` as lines a dialog holds: whole when it fits; else cut where the words are (the
    place first, then what it covers) rather than anywhere."""
    if len(text) <= width:
        return [text]
    head, sep, tail = text.partition(": ")
    place, paren_sep, paren = head.partition(" (")
    segments = [place + (":" if sep and not paren_sep else "")]
    if paren_sep:
        segments.append("(" + paren + (":" if sep else ""))
    if tail:
        segments.append(tail)
    lines: list[str] = []
    for seg in segments:                   # neighbours that fit on one line share it
        if lines and len(lines[-1]) + 1 + len(seg) <= width:
            lines[-1] += " " + seg
        else:
            lines.append(seg)
    return [row for line in lines for row in (textwrap.wrap(line, width) or [""])]


# -- what is remembered -----------------------------------------------------------------------------------

def with_range(values: dict[str, Any], scope: Any) -> dict[str, Any]:
    """*values* (a tool's remembered settings) with Scene Frame Range kept when it is what was chosen; the other two
    are not remembered (the next dialog follows the selection)."""
    out = {k: v for k, v in values.items() if k != MEMORY_KEY}
    if normal(scope) == SCENE:
        out[MEMORY_KEY] = SCENE
    return out


def remembered(values: dict[str, Any] | None) -> str | None:
    """``"SCENE"`` when the remembered settings say Scene Frame Range was chosen last, else ``None``."""
    return SCENE if isinstance(values, dict) and values.get(MEMORY_KEY) == SCENE else None
