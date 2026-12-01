# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
What Auto Captions (Sequencer) and Make Captions (Text Editor) remember, #749.  Make Captions opens Auto Captions' own
dialog for the transcript's clip, so there is one set of options and one memory:

* **Last run**: the options of a run that made captions, on the Sequencer's scene (``bfacw_caption_settings``, saved with
  the file), the rules of :mod:`wand.settings_memory`.  Not remembered: what is per run (the transcript file, Replace
  Edited Captions, the speaker rows) and what depends on the selection (A Channel per Speaker, Name Labels).
* **On the timeline**: when the selected clips already have Coworker captions, the dialog starts from what their tags say
  they were made with (:func:`from_tag`), for every option the tag holds; the rest comes from the last run.
* **Rules**: an option the caller passed wins over both; a value that doesn't fit (an old file, a hand-edited property) is
  dropped on its own; Reset to Defaults puts :data:`DEFAULTS` back.

No ``bpy`` here but the font names the caller hands in: the logic is the same in Blender and Bforartists.
"""

from __future__ import annotations

__all__ = ("DEFAULTS", "DIFFER", "FROM_LAST_RUN", "FROM_TIMELINE", "KEYS", "MEMORY", "PROP", "from_tag", "recall_into", "reset",
           "unread", "valid", "values_of")

from typing import Any, Callable, Iterable

from . import captions as cap
from .wand.settings_memory import Memory

PROP = "bfacw_caption_settings"           # the Sequencer scene's custom property (JSON)
MEMORY = Memory(PROP)
FROM_TIMELINE = "Settings of the captions on the timeline"
FROM_LAST_RUN = "Settings of your last run"

# What the dialog starts from, and what "Reset to Defaults" puts back.
DEFAULTS: dict[str, Any] = {
    "style": "CLEAN", "language": "auto", "max_chars": 0, "lines": "STYLE",
    "animate": "STYLE", "line_animation": "FADE", "word_animation": "HIGHLIGHT",
    "line_easing": cap.EASING_STYLE, "word_easing": cap.EASING_STYLE, "speed": cap.SPEED_NORMAL,
    "position": "BOTTOM", "margin": 0, "case": cap.STYLE_CASE,
    "font_choice": "STYLE", "font_file": "", "bold": "STYLE", "italic": "STYLE", "size": 1.0,
    "set_text_color": False, "text_color": [1.0, 1.0, 1.0, 1.0],
    "set_highlight_color": False, "highlight_color": [1.0, 0.82, 0.1, 1.0],
}
KEYS = tuple(DEFAULTS)
_COLOURS = ("text_color", "highlight_color")
_FONT_EXTENSIONS = (".ttf", ".otf", ".woff", ".woff2", ".ttc")


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def valid(name: str, value: Any, fonts: Iterable[str] = ()) -> bool:
    """Can option *name* hold *value* (a remembered value from an older file may not fit)?  *fonts*: the names of the
    fonts loaded in this file."""
    keyed: dict[str, Callable[[Any], Any]] = {
        "style": cap.style_key, "case": cap.case_key, "position": cap.position_key, "animate": cap.animate_key,
        "line_animation": cap.animation_key, "word_animation": cap.word_animation_key,
        "line_easing": cap.easing_key, "word_easing": cap.easing_key, "speed": cap.speed_key}
    if name in keyed:
        return isinstance(value, str) and keyed[name](value) == value
    if name == "language":
        return isinstance(value, str) and bool(value)
    if name == "lines":
        return value in ("STYLE", "1", "2")
    if name in ("bold", "italic"):
        return value in ("STYLE", "ON", "OFF")
    if name == "max_chars":
        return _number(value) and float(value).is_integer() and 0 <= value <= 80
    if name == "margin":
        return _number(value) and float(value).is_integer() and 0 <= value <= 45
    if name == "size":
        return _number(value) and cap.MIN_SIZE_SCALE <= value <= cap.MAX_SIZE_SCALE
    if name in ("set_text_color", "set_highlight_color"):
        return isinstance(value, bool)
    if name in _COLOURS:
        return isinstance(value, (list, tuple)) and len(value) == 4 and all(_number(v) and 0.0 <= v <= 1.0 for v in value)
    if name == "font_file":
        return isinstance(value, str)
    if name == "font_choice":
        if not isinstance(value, str):
            return False
        return value in ("STYLE", "FILE") or (value.startswith("FONT:") and value[len("FONT:"):] in set(fonts))
    return False


def values_of(op: Any) -> dict[str, Any]:
    """What a run remembers: the dialog's options as they are now (the font file only with the font file chosen)."""
    out: dict[str, Any] = {}
    for name in KEYS:
        value = getattr(op, name, None)
        if value is None:
            continue
        out[name] = [float(v) for v in value] if name in _COLOURS else (int(value) if name in ("max_chars", "margin")
                                                                         else value)
    if out.get("font_choice") != "FILE":
        out.pop("font_file", None)
    return out


def _set(op: Any, name: str, value: Any) -> bool:
    try:
        setattr(op, name, tuple(value) if name in _COLOURS else value)
    except (TypeError, ValueError, AttributeError, RuntimeError):
        return False                  # not one of the items this Blender offers: left as it is
    return True


# What a tag may not hold, by the name the dialog's first line gives it: the option that tells whether it was read.
_PROBES = {"animation": "animate", "position": "position", "easing and speed": "line_easing",
           "font": "font_choice", "characters per line": "max_chars", "lines": "lines"}
DIFFER = "The captions on the timeline differ"


def unread(timeline: dict[str, Any]) -> list[str]:
    """The names of what the captions' tags (*timeline*, :func:`from_tag`) did not say."""
    return [label for label, probe in _PROBES.items() if probe not in timeline] if timeline else []


def recall_into(op: Any, scene: Any, timeline: dict[str, Any], given: Callable[[str], bool], fonts: Iterable[str] = (),
                differ: bool = False) -> str:
    """Open *op* with the remembered settings, the captions on the timeline (*timeline*, :func:`from_tag`) first and the
    last run for every option they don't hold; an option *given* by the caller is kept.  *differ*: the captions over the
    selection were not made alike, so none of them speaks for the rest and the last run's settings are used.  Returns
    the line that says where the settings are from (``""`` when nothing is remembered)."""
    names = list(fonts)
    stored = {k: v for k, v in MEMORY.recall(scene).items() if k in DEFAULTS and valid(k, v, names)}
    seen = {} if differ else {k: v for k, v in timeline.items() if k in DEFAULTS and valid(k, v, names)}
    if not stored and not seen:
        return DIFFER + ": the defaults" if differ else ""
    for name, value in dict(stored, **seen).items():
        if not given(name):
            _set(op, name, value)
    if differ:
        return DIFFER + ": " + FROM_LAST_RUN[0].lower() + FROM_LAST_RUN[1:]
    if not seen:
        return FROM_LAST_RUN
    missing = unread(seen)
    if not missing:
        return FROM_TIMELINE
    return "{:s} ({:s} from {:s})".format(FROM_TIMELINE, ", ".join(missing),
                                          "your last run" if stored else "the defaults")


def reset(op: Any) -> None:
    """Every remembered option back to its default."""
    for name, value in DEFAULTS.items():
        _set(op, name, value)


# -- what the captions on the timeline were made with -------------------------------------------------------

def _animation(tag: dict, style: str) -> dict[str, str]:
    """Animate, Line Animation and Word Animation from the tag's resolved ``anim`` and ``wanim``; ``{}`` when the tag
    does not say or the three would not make the same captions again."""
    line, word = tag.get("anim"), tag.get("wanim")
    if not isinstance(line, str) or not isinstance(word, str):
        return {}
    own_word = "HIGHLIGHT" if cap.STYLES[style]["highlight"] else "NONE"
    out: dict[str, str] = {}
    if line == cap.ANIM_STYLE and word == own_word:
        out["animate"] = "STYLE"
    elif line == "NONE" and word == "NONE":
        out["animate"] = "NONE"
    elif word == "NONE":
        out.update(animate="LINE", line_animation=line)
    elif line == "NONE":
        out.update(animate="WORD", word_animation=word)
    else:
        out.update(animate="BOTH", line_animation=line, word_animation=word)
    own = out["animate"] == "STYLE"
    plan = cap.resolve_animation(style, out["animate"], None if own else out.get("line_animation"),
                                 None if own else out.get("word_animation"))
    return out if (plan["line"], plan["word"]) == (line, word) else {}


def from_tag(tag: Any, res: tuple[int, int], fonts: Iterable[str] = ()) -> dict[str, Any]:
    """The dialog's options a caption line's *tag* says it was made with (``{}`` for a tag that says nothing); what the
    tag does not hold is left out, so the last run's value stands.  *res*: the frame of the scene, for the characters per
    line; *fonts*: the names of the fonts loaded in this file."""
    if not isinstance(tag, dict):
        return {}
    style = cap.style_key(tag.get("style"))
    if style is None:
        return {}
    out: dict[str, Any] = {"style": style}
    animation = _animation(tag, style) if "anim" in tag else {}
    out.update(animation)
    if "anim" in tag:               # the look of #542: what it holds, and the defaults for what a tag leaves out
        if tag.get("position") is not None:
            out["position"] = tag["position"]
        if _number(tag.get("margin")):
            out["margin"] = int(round(float(tag["margin"]) * 100))
        out["line_easing"] = cap.easing_key(tag.get("ease")) or cap.EASING_STYLE
        out["word_easing"] = cap.easing_key(tag.get("wease")) or cap.EASING_STYLE
        out["speed"] = cap.speed_key(tag.get("speed")) or cap.SPEED_NORMAL
    choices = tag.get("choices") if isinstance(tag.get("choices"), dict) else {}
    out["case"] = cap.case_key(choices.get("case")) or cap.STYLE_CASE
    for name in ("bold", "italic"):
        out[name] = {True: "ON", False: "OFF"}.get(choices.get(name), "STYLE")
    out["size"] = float(choices["size"]) if _number(choices.get("size")) else 1.0
    for flag, key, colour in (("set_text_color", "color", "text_color"), ("set_highlight_color", "highlight",
                                                                         "highlight_color")):
        rgba = choices.get(key)
        out[flag] = rgba is not None
        if rgba is not None:
            out[colour] = [float(v) for v in rgba] if isinstance(rgba, (list, tuple)) else rgba
    font = choices.get("font")
    if not font:
        out["font_choice"] = "STYLE"
    elif font in set(fonts):
        out["font_choice"] = "FONT:" + font
    elif isinstance(font, str) and font.lower().endswith(_FONT_EXTENSIONS):
        out.update(font_choice="FILE", font_file=font)
    out.update(_size_of_lines(tag, style, res, choices, animation))
    return out


def _size_of_lines(tag: dict, style: str, res: tuple[int, int], choices: dict, animation: dict) -> dict[str, Any]:
    """Max Characters and Lines: the tag holds what was laid out, so a number that is what the style would have chosen
    by itself is "automatic" (0, As the Style)."""
    out: dict[str, Any] = {}
    chars, lines = tag.get("chars"), tag.get("lines")
    if _number(chars):
        auto = cap.default_max_chars(style, res[0], res[1], choices or None)
        out["max_chars"] = 0 if int(chars) == auto else int(chars)
    if animation and _number(lines) and int(lines) in (1, 2):         # "As the Style" is only known with the animation
        plan = cap.resolve_animation(style, animation.get("animate", "STYLE"),
                                     animation.get("line_animation"), animation.get("word_animation"))
        one = (cap.STYLES[style]["highlight"] and plan["words"] != "none") or cap.plan_one_line(plan)
        natural = 1 if one or cap.STYLES[style]["max_lines"] <= 1 else 2
        out["lines"] = "STYLE" if int(lines) == natural else str(int(lines))
    return out
